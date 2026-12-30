"""Agent loop: one council cycle run as eleven machine-readable stages.

The loop runs in-process behind TradingWebApp (never over HTTP) and publishes one
LOOP_STAGE activity event per stage through AgentChartController, so a viewer can
follow OBSERVE -> LEARN with a monotonic seq and machine-readable stage/outcome.
"""
from __future__ import annotations

import copy
import json
import os
import threading
import traceback
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from . import live_auto, structure
from .chart_registry import _parse_ts
from .onchart_bridge import council, schema
from .trade_ledger import DEFAULT_MAGIC, TradeStatus

LOOP_STAGES = (
    "OBSERVE", "ANALYZE", "FORM_HYPOTHESIS", "VALIDATE", "RISK_CHECK", "EXECUTE",
    "MONITOR", "ADAPT", "CLOSE", "EVALUATE", "LEARN",
)
# RUNNING acts freely; every other state blocks new orders and Agent-initiated closes.
LOOP_STATES = ("RUNNING", "PAUSED", "EMERGENCY_STOP", "SAFE_LOCK")
# Operator holds set through the control plane: a held loop runs no stage at all.
HOLD_STATES = ("PAUSED", "EMERGENCY_STOP")
CONFLUENCE_TF = "H1"
# Agent-side exits only: SL/TP are enforced by the broker, a council HOLD never closes a position.
# CLOSE exits on a policy gate (these two account-level gates) or on the structure rule below.
RISK_EXIT_REASONS = {"max_daily_loss": "RISK_DAILY_LOSS_STOP", "max_drawdown": "RISK_MAX_DRAWDOWN"}
STRUCTURE_EXIT_REASON = "STRUCTURE_INVALIDATION"
_STAGE = Tuple[str, Dict[str, Any]]


def _plan_rr(action: str, entry: float, sl: float, tp: float) -> float:
    """Reward:risk of the plan's own levels (0 when the geometry is invalid)."""
    if entry <= 0 or sl <= 0 or tp <= 0 or abs(entry - sl) <= 0:
        return 0.0
    if (action == "BUY" and not (sl < entry < tp)) or (action == "SELL" and not (tp < entry < sl)):
        return 0.0
    return abs(tp - entry) / abs(entry - sl)


def _err(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:240]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


class AgentLoop:
    def __init__(self, app: Any) -> None:
        self.app = app
        self._lock = threading.RLock()
        self._cycle_lock = threading.Lock()
        self._path = os.path.join(app.state_dir, "loop_state.json")
        self._state: Dict[str, Any] = {"state": "RUNNING", "reason": None, "updated_at": None}
        self.cycles_completed = 0
        try:
            with open(self._path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict) and str(raw.get("state")) in LOOP_STATES:
                self._state.update({"state": str(raw["state"]), "reason": raw.get("reason"),
                                    "updated_at": raw.get("updated_at")})
        except (OSError, ValueError):
            pass
        # Orders a timeout left without a chart outcome, across a restart too: each is reported once
        # reconciliation (from any caller) resolves it.
        self._unresolved: Set[str] = set()
        try:
            self._unresolved = {t.order_id for t in app.paper.ledger.submitted_unconfirmed_trades(DEFAULT_MAGIC)}
        except Exception:  # noqa: BLE001
            self._unresolved = set()

    # ------------------------------------------------------------ loop state
    def state(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def set_state(self, name: str, reason: Any = None) -> Dict[str, Any]:
        if name not in LOOP_STATES:
            raise ValueError(f"unknown loop state: {name}")
        with self._lock:
            self._state = {"state": name, "reason": reason, "updated_at": _iso(self.app.clock())}
            try:
                tmp = self._path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(self._state, fh, ensure_ascii=False)
                os.replace(tmp, self._path)
            except OSError:
                pass
            return dict(self._state)

    # ---------------------------------------------------------------- cycle
    def run_cycle(self, symbol: str, tf: str, source: str = "auto", auto_run: bool = False,
                  job_id: Optional[str] = None) -> Dict[str, Any]:
        """Run one full cycle; always emits all eleven stage events in order."""
        cycle_id = "cyc_" + uuid.uuid4().hex[:10]
        ctx: Dict[str, Any] = {
            "symbol": symbol, "tf": tf, "source": source or "auto", "auto_run": bool(auto_run),
            "job_id": job_id, "cycle_id": cycle_id, "verdict": None, "closed": [], "error": None,
            "execution": {"auto": bool(auto_run), "opened": False, "closed": [], "note": ""},
        }
        stages: Dict[str, str] = {}
        meta: Dict[str, Dict[str, Any]] = {}
        with self._cycle_lock:
            held = self.state()["state"]
            paused: Optional[str] = held.lower() if held in HOLD_STATES else None
            for stage in LOOP_STAGES:
                m: Dict[str, Any] = {}
                if paused is not None:
                    outcome, m = "skipped", {"reason": f"cycle_paused:{paused}"}
                else:
                    try:
                        outcome, m = getattr(self, "_stage_" + stage.lower())(ctx)
                        paused = ctx.pop("pause", None)
                    except Exception as exc:  # noqa: BLE001
                        ctx["error"] = _err(exc)
                        outcome, m = "error", {"error": ctx["error"]}
                        paused = f"{stage.lower()}_error"
                        traceback.print_exc()
                        if self.state()["state"] not in HOLD_STATES:
                            self.set_state("SAFE_LOCK", f"{stage}: {ctx['error']}")
                self._emit(ctx, stage, outcome, m)
                stages[stage], meta[stage] = outcome, m
            self.cycles_completed += 1
        ctx["stages"], ctx["stage_meta"], ctx["paused"] = stages, meta, paused
        return ctx

    def _emit(self, ctx: Dict[str, Any], stage: str, outcome: str, meta: Dict[str, Any]) -> None:
        label = f"{stage}: {outcome}"
        if meta.get("reason"):
            label += f" ({meta['reason']})"
        elif meta.get("error"):
            label += f" ({meta['error']})"
        self.app.chart_controller.emit_stage(ctx["cycle_id"], stage, outcome, ctx["symbol"], ctx["tf"],
                                             label=label, meta=meta)

    def emit_hold(self, stage: str, outcome: str, symbol: str, tf: str, meta: Dict[str, Any]) -> None:
        """A safe state the scheduler reaches before any cycle runs is a stage outcome too."""
        ctx = {"cycle_id": "cyc_" + uuid.uuid4().hex[:10], "symbol": symbol, "tf": tf}
        self._emit(ctx, stage, outcome, meta)

    # -------------------------------------------------------------- stages
    def _stage_observe(self, ctx: Dict[str, Any]) -> _STAGE:
        app, symbol, tf = self.app, ctx["symbol"], ctx["tf"]
        md = app.market.get_market(symbol, tf, 300, source=ctx["source"], force=True)
        ctx["md"] = md
        ctx["h1"] = self._view(ctx, md)
        ctx["mtf_bars"] = {CONFLUENCE_TF: (ctx["h1"] or {}).get("bars") or []} if ctx["h1"] else None
        quotes = app._paper_quotes(md)
        quotes.setdefault(symbol, md)
        ctx["quotes"] = quotes
        # Broker-side SL/TP first, so the snapshot and every later stage see true positions.
        closed = app.paper.mark(quotes)
        app._deliver_paper_closes(closed, tf)
        self._collect(ctx, closed, "broker")
        resolved = self._report_resolved_orders(ctx)
        engine, loop_state = app.paper.engine, self.state()["state"]
        if engine.is_safe_locked:
            if loop_state == "RUNNING":
                self.set_state("SAFE_LOCK", f"broker_disconnected: {engine.last_error}")
        elif loop_state == "SAFE_LOCK":
            self.set_state("RUNNING", "recovered: broker reconciliation ok")
        ctx["snap"] = app.build_council_snapshot(symbol, tf, md)
        stale = app._market_stale_info(md=md, symbol=symbol, tf=tf, now=app.clock())
        ctx["stale_info"] = stale
        meta: Dict[str, Any] = {
            "market_source": md.get("source"), "last_bar_time": stale.get("last_bar_time"),
            "stale_sec": stale.get("stale_sec"), "stale_limit_sec": stale.get("stale_limit_sec"),
            "broker_closed": [t.get("id") for t in closed],
            "engine_connected": not engine.is_safe_locked,
        }
        if engine.is_safe_locked:
            meta["broker_error"] = engine.last_error
            ctx["pause"] = "broker_disconnected"
            return "broker_disconnected", meta
        if resolved:
            meta["orders_resolved"] = resolved
        if stale.get("market_stale"):
            meta["stale_symbol"] = symbol
            if ctx["auto_run"]:
                ctx["pause"] = "stale_data"
            return "stale_data", meta
        return "ok", meta

    def _report_resolved_orders(self, ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Orders a timeout left ORDER_SUBMITTED are resolved by reconciliation; only its result
        (broker ticket or rejection) may tell the chart what became of them."""
        app, ctl, ledger = self.app, self.app.chart_controller, self.app.paper.ledger
        out: List[Dict[str, Any]] = []
        for order_id in sorted(self._unresolved):
            rec = ledger.get_trade(order_id)
            if rec is None or rec.execution_status in (TradeStatus.ORDER_SUBMITTED, TradeStatus.ORDER_ACCEPTED):
                continue
            self._unresolved.discard(order_id)
            out.append({"order_id": rec.order_id, "status": rec.execution_status, "ticket": rec.broker_ticket})
            if rec.execution_status in (TradeStatus.ORDER_REJECTED, TradeStatus.ORDER_CANCELLED):
                ctl.notify_order_rejected(
                    rec.side, rec.entry, rec.volume, status=rec.execution_status,
                    block_reasons=[rec.reject_reason or "not_found_on_broker"], symbol=rec.symbol,
                    timeframe=ctx["tf"], decision_id=rec.decision_id, meta={"order_id": rec.order_id})
                continue
            ctl.notify_order_filled(
                rec.side, float(rec.actual_fill_price or rec.entry), float(rec.filled_volume or rec.volume),
                symbol=rec.symbol, timeframe=ctx["tf"], sl=rec.sl, tp=rec.tp, ticket=rec.broker_ticket,
                decision_id=rec.decision_id,
                t=_parse_ts(rec.timestamps.get(TradeStatus.POSITION_OPEN) or rec.timestamps.get(TradeStatus.FILLED)))
        return out

    def _view(self, ctx: Dict[str, Any], md: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """AI cursor + view events: observe the symbol, look at the higher timeframe, focus the price zone."""
        app, ctl = self.app, self.app.chart_controller
        symbol, tf = ctx["symbol"], ctx["tf"]
        bars = md.get("bars") or []
        last_t = float(bars[-1].get("t") or 0) or None if bars else None
        price = float(md.get("mid") or md.get("bid") or 0.0) or None
        ctl.set_symbol(symbol, tf, price=price, t=last_t, label=f"Observe {symbol} {tf}")
        h1 = None
        if tf != CONFLUENCE_TF and CONFLUENCE_TF in getattr(app, "timeframes", ()):
            try:
                h1 = app.market.get_market(symbol, CONFLUENCE_TF, 200, source=ctx["source"], force=True)
                hb = h1.get("bars") or []
                ctl.set_timeframe(CONFLUENCE_TF, symbol, price=float(h1.get("mid") or h1.get("bid") or 0.0) or None,
                                  t=float(hb[-1].get("t") or 0) or None if hb else None,
                                  label=f"Check {CONFLUENCE_TF} structure ({symbol})")
                ctl.set_timeframe(tf, symbol, price=price, t=last_t, label=f"Back to {tf} ({symbol})")
            except Exception:  # noqa: BLE001
                h1 = None
        recent = structure.closed_bars_from_market(md)[-12:]
        if recent:
            low = min(float(b["l"]) for b in recent)
            high = max(float(b["h"]) for b in recent)
            ctl.pan_to_price_zone(low, high, t0=float(recent[0]["t"]), t1=last_t, t=last_t,
                                  label=f"Focus zone {low:g}-{high:g} ({symbol} {tf})")
        return h1

    def _stage_analyze(self, ctx: Dict[str, Any]) -> _STAGE:
        app, snap = self.app, ctx["snap"]
        res = app.chart_controller.sync_market_analysis(
            ctx["symbol"], ctx["tf"], snap["bars"], mtf_bars=ctx.get("mtf_bars"),
            point=float(snap["point"]), digits=int(snap["digits"]))
        ctx["analysis"] = res
        meta: Dict[str, Any] = {k: res.get(k) for k in ("bias", "alignment", "confluence_score",
                                                        "created_count", "updated_count", "active_object_count")}
        meta.update(confluent_match_count=len(res.get("confluent_matches") or []),
                    confluent_matches=(res.get("confluent_matches") or [])[:5],
                    active_by_kind=res.get("active_by_kind"), htf_timeframes=sorted((ctx.get("mtf_bars") or {}).keys()),
                    watched_zone_count=len(res.get("watched_ids") or []), expired_count=len(res.get("expired_ids") or []))
        return "ok", meta

    def _stage_form_hypothesis(self, ctx: Dict[str, Any]) -> _STAGE:
        a = ctx.get("analysis") or {}
        direction = {"BULLISH": "LONG", "BEARISH": "SHORT"}.get(str(a.get("bias") or ""), "NEUTRAL")
        hyp = {"direction": direction, "bias": a.get("bias"), "alignment": a.get("alignment"),
               "confluence_score": a.get("confluence_score")}
        ctx["hypothesis"] = hyp
        return ("ok" if direction != "NEUTRAL" else "no_action"), hyp

    def _stage_validate(self, ctx: Dict[str, Any]) -> _STAGE:
        app, symbol, tf = self.app, ctx["symbol"], ctx["tf"]
        snap = ctx["snap"]
        ccfg = copy.deepcopy(app.cfg)
        ccfg["risk"] = app.risk_limits(symbol)
        verdict = council.run_council(snap, ccfg, app.client, app.skills, app.memory)
        schema.validate_verdict(verdict)
        ctx["verdict"] = verdict
        md, stale = ctx["md"], ctx["stale_info"]
        verdict.update({
            "market_source": md.get("source"), "market_source_label": md.get("source_label"),
            "is_demo_data": bool(md.get("is_demo")), "is_live_data": bool(md.get("is_live")),
            "auto_cycle": ctx["auto_run"], "job_id": ctx["job_id"],
            "stale_data": bool(stale.get("market_stale")), "stale_sec": stale.get("stale_sec"),
            "last_bar_time": stale.get("last_bar_time"), "stale_limit_sec": stale.get("stale_limit_sec"),
        })
        # council.run_council recorded the decision row before we knew staleness; stamp it now.
        try:
            if hasattr(app.memory, "update_decision"):
                app.memory.update_decision(str(verdict.get("id")), {
                    "stale_data": verdict["stale_data"], "stale_sec": verdict["stale_sec"],
                    "last_bar_time": verdict["last_bar_time"],
                })
        except Exception:  # noqa: BLE001
            pass
        if verdict.get("fallback"):
            # FCC offline, every analyst or the judge failed: no decision exists, so nothing may be ordered.
            err = str(verdict["fcc"].get("error") or verdict.get("rationale") or "council fallback")[:200]
            if self.state()["state"] not in HOLD_STATES:
                self.set_state("SAFE_LOCK", f"agent_error: {err}")
            ctx["pause"] = "agent_error"
            return "agent_error", {"decision_id": verdict.get("id"), "action": "WAIT", "error": err,
                                   "market_source": verdict.get("market_source"),
                                   "is_demo_data": verdict["is_demo_data"]}
        ctx["verdict"] = verdict
        app.chart_controller.sync_market_analysis(symbol, tf, snap["bars"], mtf_bars=ctx.get("mtf_bars"),
                                                  verdict=verdict, point=float(snap["point"]), digits=int(snap["digits"]))
        risk = verdict.get("risk") or {}
        meta: Dict[str, Any] = {"decision_id": verdict.get("id"), "action": verdict.get("action"),
                                "confidence": verdict.get("confidence"), "uncertainty": verdict.get("uncertainty"),
                                "rr": risk.get("rr"), "stale_data": verdict["stale_data"]}
        action = str(verdict.get("action") or "").upper()
        if action in ("BUY", "SELL"):
            # min_rr on the plan's own levels, before any order exists.
            ctx["plan_rr"] = rr = _plan_rr(action, float(verdict.get("entry") or 0.0),
                                           float(verdict.get("sl") or 0.0), float(verdict.get("tp") or 0.0))
            min_rr = float(app.risk_limits(symbol).get("min_rr") or 0.0)
            meta.update(rr=rr, min_rr=min_rr)
            if min_rr > 0 and rr < min_rr - max(1e-9, min_rr * 1e-3):
                ctx["plan_reject"] = "min_rr"
                meta["reason"] = "min_rr"
                return "rejected", meta
        return "ok", meta

    def _execution_gate(self, ctx: Dict[str, Any]) -> Optional[Tuple[str, str]]:
        """Why this cycle must not act on its own (None = may act); mirrors the legacy guards in order."""
        app, ex, verdict = self.app, ctx["execution"], ctx["verdict"]
        if not ex["auto"]:
            return "manual_run", "thủ công — không tự động vào lệnh"
        if not bool(app.auto_cycle.get("auto_execute", True)):
            return "auto_execute_off", "auto_execute đang tắt"
        if app.mode == "LIVE":
            return "live_mode", ""
        if app.mode != "PAPER":
            return "mode_not_paper", "không ở chế độ PAPER — bỏ qua thực thi"
        if verdict.get("stale_data"):
            return "stale_data", (f"stale_data — dữ liệu đông cứng (bar {verdict.get('last_bar_time')}), "
                                  "bỏ qua thực thi AUTO")
        return None

    def _stage_risk_check(self, ctx: Dict[str, Any]) -> _STAGE:
        app, ex, verdict = self.app, ctx["execution"], ctx["verdict"]
        gate = self._execution_gate(ctx)
        ctx["gate"] = gate[0] if gate else None
        if gate:
            code, note = gate
            if note:
                ex["note"] = note
            if code == "stale_data":
                return "blocked", {"block_reasons": ["stale_data"], "last_bar_time": verdict.get("last_bar_time")}
            return "no_action", {"reason": code}
        action = str(verdict.get("action") or "WAIT").upper()
        if action not in ("BUY", "SELL"):
            return "no_action", {"action": action}
        symbol = str(verdict.get("symbol") or "")
        risk = verdict.get("risk") or {}
        plan = {k: float(verdict.get(k) or 0.0) for k in ("lot", "entry", "sl", "tp")}
        features = app._decision_features(verdict)
        if ctx.get("plan_rr", 0.0) > 0:
            features["rr"] = ctx["plan_rr"]  # the ledger keeps the R:R of the order as placed
        ctx["order_payload"] = {
            "symbol": symbol, "side": action, "lot": plan["lot"], "entry": plan["entry"],
            "sl": plan["sl"], "tp": plan["tp"], "source": "AUTO", "timeframe": ctx["tf"],
            "decision_id": verdict.get("id"), "note": f"AUTO {verdict.get('id')}",
            "features": features,
        }
        limits = app.risk_limits(symbol)
        n_open = len(app.paper.view(ctx["quotes"])["positions"])
        max_pos = int(limits.get("max_positions", 2))
        loop_state = self.state()["state"]
        blockers: List[Tuple[str, str, str]] = []
        if ctx.get("plan_reject"):
            blockers.append((str(ctx["plan_reject"]),
                             f"RR {ctx['plan_rr']:.2f} < min_rr {limits.get('min_rr')} — không vào lệnh",
                             str(ctx["plan_reject"])))
        if risk.get("veto") or not risk.get("approved", False):
            blockers.append(("council_veto", "RISK VETO — không vào lệnh",
                             " ".join(str(r) for r in (risk.get("veto_reasons") or ["council_veto"]))))
        if min(plan.values()) <= 0:
            blockers.append(("invalid_plan", "kế hoạch vào lệnh không hợp lệ (lot/entry/sl/tp)", "invalid_plan"))
        if n_open >= max_pos:
            blockers.append(("max_positions", f"đã đủ max_positions ({n_open}/{max_pos}) — bỏ qua vào lệnh",
                             "max_positions"))
        if loop_state != "RUNNING":
            blockers.append((f"loop_state:{loop_state}", f"loop {loop_state} — không vào lệnh mới",
                             f"loop_state:{loop_state}"))
        # The independent policy previews its 11 gates on the traded symbol before any order exists.
        pre = app.paper.precheck(ctx["order_payload"], ctx["quotes"], decision=verdict)
        ctx["risk_preview"] = pre
        if not pre["approved"]:
            blockers.append(("risk_policy", f"RISK REJECTED — {', '.join(pre['block_reasons'])}", ""))
        ctx["block_reasons"] = [b[2] for b in blockers if b[2]] + (
            [str(c) for c in pre["block_reasons"]] if not pre["approved"] else [])
        if blockers:
            ex["note"] = blockers[0][1]
            blocked: Dict[str, Any] = {"block_reasons": ctx["block_reasons"]}
            if not pre["approved"]:
                # Rejected before any order exists: RISK_REJECTED with its block_reasons on the chart, never a trade.
                failed = [g for g in pre["gates"] if not g["passed"]]
                blocked.update(status="RISK_REJECTED", risk_gates=failed)
                app.chart_controller.notify_order_rejected(
                    action, plan["entry"], plan["lot"], status="RISK_REJECTED",
                    block_reasons=list(ctx["block_reasons"]), symbol=symbol, timeframe=ctx["tf"],
                    decision_id=verdict.get("id"),
                    t=float(ctx["snap"].get("bar_time") or 0.0) or None, meta={"risk_gates": failed})
            return "blocked", blocked
        ctx["risk_ok"] = True
        return "ok", {"approved": True, "risk_pct": pre["risk_pct"], "rr": pre["rr"],
                      "risk_amount": pre["risk_amount"], "open_positions": n_open, "max_positions": max_pos,
                      "gates": {g["name"]: g["passed"] for g in pre["gates"]}}

    def _stage_execute(self, ctx: Dict[str, Any]) -> _STAGE:
        app, ex, verdict = self.app, ctx["execution"], ctx["verdict"]
        gate = ctx.get("gate")
        if gate:
            if gate == "live_mode":
                ctx["execution"] = ex = app._process_live_auto_verdict(verdict, ctx.get("md"))
                return ("filled" if ex.get("opened") else "blocked"), {"note": ex.get("note"), "live": True}
            return "no_action", {"reason": gate}
        action = str(verdict.get("action") or "WAIT").upper()
        if action not in ("BUY", "SELL"):
            return "no_action", {"action": action}
        if not ctx.get("risk_ok"):
            return "blocked", {"block_reasons": ctx.get("block_reasons") or []}
        symbol = str(verdict.get("symbol") or "")
        payload = ctx["order_payload"]
        entry, lot = payload["entry"], payload["lot"]
        res, perr = app.paper.open_position(payload, ctx["quotes"], decision=verdict)
        chart_t = float(ctx["snap"].get("bar_time") or 0.0) or None
        if perr:
            if app.paper.engine.is_safe_locked:
                # Timeout or disconnect: the order's true state stays unknown until the next reconciliation.
                ctx["pause"] = "broker_disconnected"
                if self.state()["state"] == "RUNNING":
                    self.set_state("SAFE_LOCK", f"broker_disconnected: {app.paper.engine.last_error}")
            outcome = app.paper.last_outcome
            status = str(getattr(outcome, "status", None) or "REJECTED")
            codes = [str(c) for c in (getattr(outcome, "block_reasons", None) or [])] or [str(perr)]
            ex["note"] = f"không mở được lệnh PAPER: {perr}"
            if status == TradeStatus.ORDER_SUBMITTED:
                # Timeout or disconnect: neither rejected nor confirmed, so the chart shows "submitted"
                # only; reconciliation resolves it on the next OBSERVE.
                app.chart_controller.notify_order_submitted(
                    action, entry, lot, symbol=symbol, timeframe=ctx["tf"], sl=payload["sl"], tp=payload["tp"],
                    t=chart_t)
                trade = getattr(outcome, "trade", None)
                if trade is not None:
                    self._unresolved.add(trade.order_id)
            else:
                # Rejected: RISK_REJECTED with its block_reasons on the chart, never a trade.
                app.chart_controller.notify_order_rejected(
                    action, entry, lot, status=status, block_reasons=codes, symbol=symbol,
                    timeframe=ctx["tf"], decision_id=verdict.get("id"), t=chart_t,
                    meta={"error": perr})
            return "blocked", {"status": status, "block_reasons": codes}
        pos = res["position"]
        app._remember_position_features(pos.get("id"), verdict.get("id"), app._decision_features(verdict))
        ex.update({"opened": True, "position_id": pos.get("id"), "order_id": res["order"].get("id"),
                   "side": action, "lot": pos.get("lot"), "entry": pos.get("entry"),
                   "sl": pos.get("sl"), "tp": pos.get("tp"),
                   "note": f"đã tự động mở PAPER {action} {pos.get('lot')} lot {symbol} @ {pos.get('entry')}"})
        app.memory.record_event("info", f"AUTO mở lệnh PAPER {action} {pos['lot']} {symbol} @ {pos['entry']} "
                                         f"(SL {pos['sl']}, TP {pos['tp']})", symbol)
        app._log("trade", f"AUTO OPEN {symbol} {action} lot={pos['lot']} entry={pos['entry']} "
                          f"sl={pos['sl']} tp={pos['tp']} decision={verdict.get('id')}")
        app.chart_controller.notify_order_filled(
            action, float(pos.get("entry") or entry), float(pos.get("lot") or lot),
            symbol=symbol, timeframe=ctx["tf"], sl=pos.get("sl"), tp=pos.get("tp"),
            ticket=pos.get("ticket"), decision_id=verdict.get("id"), t=chart_t)
        return "filled", {"position_id": pos.get("id"), "order_id": ex["order_id"], "side": action,
                          "lot": pos.get("lot"), "entry": pos.get("entry"), "sl": pos.get("sl"),
                          "tp": pos.get("tp")}

    def _stage_monitor(self, ctx: Dict[str, Any]) -> _STAGE:
        app = self.app
        pv = app.paper.view(ctx.get("quotes") or {})
        meta: Dict[str, Any] = {"open_positions": len(pv["positions"]), "floating_pnl": pv.get("floating_pnl"),
                                "equity": pv.get("equity"),
                                "broker_closed": [t.get("id") for t, o, _ in ctx["closed"] if o == "broker"]}
        if ctx.get("gate") or not pv["positions"]:
            return "ok", meta
        # The policy's own account-level gates, read on a probe order (no ledger row, no broker write).
        pre = app.paper.precheck({"symbol": ctx["symbol"], "side": "BUY", "timeframe": ctx["tf"]}, ctx["quotes"])
        account_gates = {g["name"]: g["passed"] for g in pre["gates"] if g["name"] in RISK_EXIT_REASONS}
        breaches = [{"gate": g["name"], "exit_reason": RISK_EXIT_REASONS[g["name"]], "detail": g["detail"]}
                    for g in pre["gates"] if g["name"] in RISK_EXIT_REASONS and not g["passed"]]
        ctx["risk_breaches"] = breaches
        meta["risk_gates"] = account_gates
        if breaches:
            meta["risk_breaches"] = breaches
            return "risk_breach", meta
        return "ok", meta

    def _stage_adapt(self, ctx: Dict[str, Any]) -> _STAGE:
        return "no_action", {}

    def _structure_invalidations(self, ctx: Dict[str, Any], positions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Strategy rule: a break of structure against an open position's side that the analysis first
        reported after the position opened invalidates the hypothesis it was entered on. A break the
        entry cycle had already drawn was part of the entry decision and does not count."""
        registry = self.app.chart_controller.registry
        out: List[Dict[str, Any]] = []
        for p in positions:
            against = "BEARISH" if str(p.get("side") or "").upper() == "BUY" else "BULLISH"
            for obj in registry.list_objects(symbol=p["symbol"], kind="bos_choch", state="active"):
                first_seen = _parse_ts(obj.get("created_at"))
                if (obj["timeframe"] not in (ctx["tf"], CONFLUENCE_TF) or obj.get("bias") != against
                        or first_seen is None or first_seen <= float(p.get("opened_ts") or 0.0)):
                    continue
                out.append({"position_id": p["id"], "side": p.get("side"), "object_id": obj["id"],
                            "break_timeframe": obj["timeframe"], "break_bias": against,
                            "break_time": (obj.get("meta") or {}).get("formed_at_t"),
                            "break_first_seen": obj["created_at"]})
                break
        return out

    def _close(self, ctx: Dict[str, Any], trades: List[Dict[str, Any]], *, origin: str, reason: str,
               meta: Optional[Dict[str, Any]], note: str) -> _STAGE:
        app, ex = self.app, ctx["execution"]
        app._deliver_paper_closes(trades, ctx["tf"], origin=origin, meta=meta)
        self._collect(ctx, trades, origin)
        ex["closed"] = [t.get("id") for t in trades]
        if trades:
            ex["note"] = note
            app._log("trade", f"AUTO CLOSE reason={reason} origin={origin} trades={ex['closed']}")
        return ("closed" if trades else "no_action"), {"reason": reason, "closed": ex["closed"], **(meta or {})}

    def _stage_close(self, ctx: Dict[str, Any]) -> _STAGE:
        app, ex, verdict = self.app, ctx["execution"], ctx["verdict"]
        if ctx.get("gate"):
            return "no_action", {"reason": ctx["gate"]}
        action = str(verdict.get("action") or "WAIT").upper()
        positions = app.paper.view(ctx["quotes"])["positions"]
        if not positions:
            return "no_action", {"action": action, "open_positions": 0}
        breaches = ctx.get("risk_breaches") or []
        if breaches:
            # (c) risk gate: decided by the policy's account-level gate; everything open goes.
            first = breaches[0]
            return self._close(ctx, app.paper.close_symbol(None, ctx["quotes"], reason=first["exit_reason"]),
                               origin="risk", reason=first["exit_reason"], note=f"RISK {first['gate']} — đã đóng vị thế PAPER",
                               meta={"rule": "risk_gate", "risk_gate": first["gate"], "risk_detail": first["detail"]})
        if action == "CLOSE":
            symbol = str(verdict.get("symbol") or "")
            trades = app.paper.close_symbol(symbol, ctx["quotes"], reason="COUNCIL_CLOSE")
            outcome = self._close(ctx, trades, origin="council", reason="COUNCIL_CLOSE", meta=None,
                                  note=f"hội đồng CLOSE — đã đóng {len(trades)} vị thế PAPER")
            if not trades:
                ex["note"] = "hội đồng CLOSE — không có vị thế PAPER nào để đóng"
            return outcome
        invalid = self._structure_invalidations(ctx, positions)
        if invalid:
            # (b) explicit strategy rule: structure broke against the position after it opened.
            trades = [app.paper.close_position(i["position_id"], ctx["quotes"], reason=STRUCTURE_EXIT_REASON)[0]
                      for i in invalid]
            return self._close(ctx, [t for t in trades if t], origin="strategy", reason=STRUCTURE_EXIT_REASON,
                               note="cấu trúc đảo chiều — giả thuyết vô hiệu, đã đóng vị thế PAPER",
                               meta={"rule": "structure_invalidation", "invalidated_by": invalid})
        if action in ("BUY", "SELL") and not (verdict.get("risk") or {}).get("veto"):
            symbol = str(verdict.get("symbol") or "")
            opposite = [p for p in positions if str(p.get("symbol") or "") == symbol
                        and str(p.get("side") or "").upper() in ("BUY", "SELL")
                        and str(p.get("side") or "").upper() != action]
            flippable = []
            for p in opposite:
                ok_flip, _why = live_auto.can_flip_opposite_position(p, verdict, app.clock(), app.cfg)
                if ok_flip:
                    flippable.append(p)
            if flippable:
                closed_trades = []
                for p in flippable:
                    t, _err = app.paper.close_position(p["id"], ctx["quotes"], reason="COUNCIL_FLIP")
                    if t:
                        closed_trades.append(t)
                if closed_trades:
                    return self._close(
                        ctx, closed_trades, origin="council", reason="COUNCIL_FLIP",
                        meta={"rule": "confirmed_opposite_flip", "new_action": action,
                              "confidence": verdict.get("confidence"), "uncertainty": verdict.get("uncertainty")},
                        note=f"hội đồng đảo chiều {action} có xác nhận — đã đóng {len(closed_trades)} vị thế PAPER",
                    )
        if action == "HOLD":
            # A council HOLD keeps the position; only the broker's SL/TP or a rule above ends it.
            ex["note"] = "hội đồng HOLD — giữ vị thế PAPER"
            return "no_action", {"action": "HOLD", "open_positions": len(positions)}
        return "no_action", {"action": action, "open_positions": len(positions)}

    def _collect(self, ctx: Dict[str, Any], trades: List[Dict[str, Any]], origin: str,
                 action: str = "") -> None:
        """Stash the closes the broker already confirmed; ``app._deliver_paper_closes`` reported them."""
        for t in trades or []:
            ctx["closed"].append((t, origin, action))

    def _stage_evaluate(self, ctx: Dict[str, Any]) -> _STAGE:
        ids = [t.get("id") for t, _, _ in ctx["closed"]]
        return ("ok" if ids else "no_action"), {"closed": ids, "recorded": len(ids)}

    def _stage_learn(self, ctx: Dict[str, Any]) -> _STAGE:
        mem = self.app.memory
        if not ctx["closed"]:
            return "no_action", {}
        return "ok", {"outcomes_total": len(mem.recent_outcomes(100000)),
                      "lessons_total": len(mem.lessons(100000))}
