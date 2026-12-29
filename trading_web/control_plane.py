"""Protected control plane (Phase 6a, Deliverable 7): the only HTTP surface that changes server state.

The Agent acts in process and never needs HTTP; a viewer is read-only (every other non-GET
route answers 403 / 405 in ``server.py``). Each control action needs an explicit server-side
confirmation — the request's ``confirm`` must equal the action's phrase — and every attempt
(accepted or refused) is appended to ``control_audit.jsonl`` in the state dir with who, when,
what and result. LIVE keeps its own confirm-phrase pattern inside the app.
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from dataclasses import asdict
from typing import Any, Callable, Dict, List, Tuple

from .chart_registry import _atomic_write_json
from .live_broker import LiveAuditLog
from .risk_policy import RiskPolicyConfig

Handler = Callable[["ControlPlane", Dict[str, Any], str], Tuple[int, Dict[str, Any]]]
# Request / response fields that never reach the audit record: the live session token and the phrases.
_REDACT = ("token", "confirm", "confirm_phrase")


def _redact(d: Any) -> Any:
    return {k: v for k, v in d.items() if k not in _REDACT} if isinstance(d, dict) else d


def _pass(method: str) -> Handler:
    return lambda plane, body, who: getattr(plane.app, method)(body)


class ControlPlane:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.audit = LiveAuditLog(os.path.join(app.state_dir, "control_audit.jsonl"), max_rows=1_000_000)
        self._limits_path = os.path.join(app.state_dir, "control_limits.json")
        self._lock = threading.RLock()
        self.reapply()

    # ------------------------------------------------------------- dispatch
    def handle(self, action: str, body: Dict[str, Any], who: str = "") -> Tuple[int, Dict[str, Any]]:
        """Run one control action for the operator named in ``who``; every attempt is audited.

        ``who`` comes from the ``X-Control-Who`` header only (never from the body): a custom header
        cannot be sent cross-origin without a CORS preflight, which this server never approves.
        """
        phrase, run = ACTIONS[action]
        who = str(who or "").strip()[:64]
        with self._lock:
            if not who:
                code, res = 400, {"ok": False, "error": "who_required",
                                  "message": "control actions must carry the X-Control-Who header"}
            elif str(body.get("confirm") or "").strip().upper() != phrase:
                code, res = 403, {"ok": False, "error": "confirmation_required", "action": action,
                                  "required_confirm": phrase}
            else:
                args = {k: v for k, v in body.items() if k != "confirm"}
                try:
                    code, res = run(self, args, who)
                except Exception as exc:  # noqa: BLE001
                    code, res = 500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:240]}
            row = self.audit.append(action, {"who": who, "request": _redact(body), "status": code,
                                             "ok": bool(res.get("ok")), "result": _redact(res)})
        return code, {**res, "control": {"action": action, "who": who, "audit_id": row.get("id")}}

    def emergency_stopped(self) -> bool:
        """The operator's stop is in force: no order path (PAPER gate, LIVE order, LIVE AUTO) may send."""
        return self.app.loop.state()["state"] == "EMERGENCY_STOP" or self.app.paper.policy.emergency_stop_active

    def status(self) -> Dict[str, Any]:
        """Compact operator state for ``/api/state`` and ``/api/health``."""
        loop, policy = self.app.loop.state(), self.app.paper.policy
        stopped = loop["state"] == "EMERGENCY_STOP"
        return {
            "loop_state": loop,
            "agent_paused": loop["state"] == "PAUSED",
            "emergency_stop": self.emergency_stopped(),
            "emergency_stop_reason": loop.get("reason") if stopped else None,
            "circuit_breaker_open": policy.circuit_breaker_open,
            "live_trading_armed": self.app._live_session_armed(),
            "mode": self.app.mode,
        }

    def view(self) -> Dict[str, Any]:
        return {
            "ok": True, **self.status(),
            "live_execution_enabled": self.app.live_execution_enabled,
            "risk_limits": self.risk_limits(),
            "actions": {name: phrase for name, (phrase, _) in ACTIONS.items()},
            "audit_tail": self.audit.tail(10),
        }

    def risk_limits(self) -> Dict[str, Any]:
        return asdict(self.app.paper.policy.config)

    def reapply(self) -> None:
        """Re-apply the operator's decisions to a (re)built risk policy: saved limits, emergency stop."""
        policy, loop = self.app.paper.policy, self.app.loop.state()
        saved = self._load_limits()
        if saved:
            try:
                policy.config = RiskPolicyConfig.with_updates(policy.config, saved)
            except ValueError:
                pass
        if loop["state"] == "EMERGENCY_STOP":
            policy.activate_emergency_stop(str(loop.get("reason") or "operator_kill_switch"))

    def _load_limits(self) -> Dict[str, Any]:
        try:
            with open(self._limits_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            limits = raw.get("limits") if isinstance(raw, dict) else None
            return dict(limits) if isinstance(limits, dict) else {}
        except (OSError, ValueError):
            return {}

    # ---------------------------------------------------------- operator holds
    def pause(self, body: Dict[str, Any], who: str) -> Tuple[int, Dict[str, Any]]:
        app = self.app
        if app.loop.state()["state"] == "EMERGENCY_STOP":
            return 409, {"ok": False, "error": "emergency_stop đang bật — release trước khi pause"}
        reason = str(body.get("reason") or "").strip()[:200]
        st = app.loop.set_state("PAUSED", f"paused by {who}" + (f": {reason}" if reason else ""))
        app._log("warn", f"CONTROL pause by {who}: {st['reason']}")
        self._emit(app, "agent_paused", f"Agent PAUSED by {who}", {"control": "pause", "who": who})
        return 200, {"ok": True, "loop_state": st}

    def resume(self, body: Dict[str, Any], who: str) -> Tuple[int, Dict[str, Any]]:
        app = self.app
        if app.loop.state()["state"] == "EMERGENCY_STOP":
            return 409, {"ok": False, "error": "emergency_stop đang bật — release trước khi resume"}
        st = app.loop.set_state("RUNNING", f"resumed by {who}")
        app._log("warn", f"CONTROL resume by {who}")
        self._emit(app, "agent_resumed", f"Agent RESUMED by {who}", {"control": "resume", "who": who})
        return 200, {"ok": True, "loop_state": st}

    def emergency_stop(self, body: Dict[str, Any], who: str) -> Tuple[int, Dict[str, Any]]:
        app = self.app
        reason = str(body.get("reason") or "").strip()[:200] or "operator_kill_switch"
        # The gate comes first: from here every new order is rejected, whatever else happens below.
        app.paper.policy.activate_emergency_stop(f"{who}: {reason}")
        st = app.loop.set_state("EMERGENCY_STOP", f"{who}: {reason}")
        closed: List[str] = []
        note = None
        if body.get("close_positions"):
            if app.mode == "PAPER":
                trades = app.paper.close_symbol(None, app._paper_quotes(), reason="EMERGENCY_STOP")
                app._deliver_paper_closes(trades, app.watched["timeframe"], origin="emergency",
                                          meta={"rule": "emergency_stop", "who": who})
                closed = [t.get("id") for t in trades]
            else:
                note = "close_positions skipped: PAPER only in this phase"
        app._log("warn", f"CONTROL EMERGENCY STOP by {who}: {reason} closed={closed}"
                 + (f" ({note})" if note else ""))
        self._emit(app, "emergency_stop", f"EMERGENCY STOP by {who}: {reason}",
                   {"control": "emergency_stop", "who": who, "reason": reason, "closed": closed})
        return 200, {"ok": True, "loop_state": st, "closed": closed, "note": note}

    def emergency_release(self, body: Dict[str, Any], who: str) -> Tuple[int, Dict[str, Any]]:
        app = self.app
        cur = app.loop.state()["state"]
        if cur not in ("EMERGENCY_STOP", "SAFE_LOCK"):
            return 409, {"ok": False, "error": "emergency_stop/SAFE_LOCK không đang bật"}
        if app.paper.policy.emergency_stop_active:
            app.paper.policy.clear_emergency_stop()
        with app._lock:
            app._fcc_fail_streak = 0
            app._fcc_cooldown_until = 0.0
            app.auto_cycle["consecutive_failures"] = 0
            app.auto_cycle["cooldown_until"] = None
            app.auto_cycle["last_error"] = None
        if hasattr(app, "_save_auto_config"):
            app._save_auto_config()
        st = app.loop.set_state("RUNNING", f"{cur.lower()} released by {who}")
        app._log("warn", f"CONTROL {cur} released by {who}")
        self._emit(app, "emergency_released", f"{cur} released by {who}",
                   {"control": "emergency_release", "who": who, "previous_state": cur})
        return 200, {"ok": True, "loop_state": st, "previous_state": cur}

    def set_risk_limits(self, body: Dict[str, Any], who: str) -> Tuple[int, Dict[str, Any]]:
        app = self.app
        limits = body.get("limits")
        if not isinstance(limits, dict) or not limits:
            return 400, {"ok": False, "error": "limits phải là object không rỗng"}
        policy = app.paper.policy
        try:
            new = RiskPolicyConfig.with_updates(policy.config, limits)
        except ValueError as exc:
            return 400, {"ok": False, "error": f"risk limits không hợp lệ: {exc}"}
        policy.config = new
        _atomic_write_json(self._limits_path, {"limits": asdict(new), "set_by": who})
        app._log("warn", f"CONTROL risk limits set by {who}: {limits}")
        return 200, {"ok": True, "limits": asdict(new)}

    def _emit(self, app: Any, outcome: str, label: str, meta: Dict[str, Any]) -> None:
        try:
            app.chart_controller.emit_stage("ctl_" + uuid.uuid4().hex[:10], "RISK_CHECK", outcome,
                                            label=label, meta=meta)
        except Exception:  # noqa: BLE001
            pass


ACTIONS: Dict[str, Tuple[str, Handler]] = {
    "pause": ("PAUSE", ControlPlane.pause),
    "resume": ("RESUME", ControlPlane.resume),
    "emergency_stop": ("EMERGENCY_STOP", ControlPlane.emergency_stop),
    "emergency_release": ("EMERGENCY_RELEASE", ControlPlane.emergency_release),
    "risk_limits": ("SET_RISK_LIMITS", ControlPlane.set_risk_limits),
    "live/arm": ("ARM_LIVE", _pass("arm_live_execution")),
    "live/disarm": ("DISARM_LIVE", _pass("disarm_live_execution")),
    "live/auto/arm": ("ARM_LIVE_AUTO", _pass("arm_live_auto")),
    "live/auto/disarm": ("DISARM_LIVE_AUTO", _pass("disarm_live_auto")),
    "live/order": ("LIVE_ORDER", _pass("live_order")),
    "live/close": ("LIVE_CLOSE", _pass("live_close")),
    "live/close_all": ("LIVE_CLOSE_ALL", lambda plane, body, who: plane.app.live_close_all({**body, "confirm": True})),
    "auto": ("SET_AUTO", _pass("set_auto")),
    "mode": ("SET_MODE", _pass("set_mode")),
    "workspace": ("SET_WORKSPACE", _pass("update_config")),
    "council/run": ("RUN_COUNCIL", lambda plane, body, who: plane.app.run_council_async(
        body.get("symbol"), body.get("timeframe"), body.get("source") or "auto")),
    "ask": ("ASK", _pass("ask_async")),
    "paper/order": ("PAPER_ORDER", _pass("open_paper_order")),
    "paper/close": ("PAPER_CLOSE", _pass("close_paper_position")),
    "paper/reset": ("PAPER_RESET", lambda plane, body, who: plane.app.reset_paper({**body, "confirm": True})),
    "evolution/cycle": ("EVOLUTION_CYCLE", lambda plane, body, who: (200, plane.app.run_evolution_cycle())),
    "evolution/reflect": ("EVOLUTION_REFLECT", lambda plane, body, who: (200, plane.app.trigger_evolution_reflection())),
}
# Legacy POST routes (now 403 for viewers) -> the control action that replaced each one.
LEGACY_POST_ROUTES = {
    "/api/auto": "auto", "/api/mode": "mode", "/api/config": "workspace", "/api/council/run": "council/run",
    "/api/ask": "ask", "/api/live/arm": "live/arm", "/api/live/disarm": "live/disarm",
    "/api/live/order": "live/order", "/api/live/close": "live/close", "/api/live/close_all": "live/close_all",
    "/api/live/auto/arm": "live/auto/arm", "/api/live/auto-arm": "live/auto/arm",
    "/api/live/auto/disarm": "live/auto/disarm", "/api/live/auto-disarm": "live/auto/disarm",
    "/api/paper/order": "paper/order", "/api/paper/close": "paper/close", "/api/paper/reset": "paper/reset",
    "/api/evolution/cycle": "evolution/cycle", "/api/evolution/reflect": "evolution/reflect",
}
