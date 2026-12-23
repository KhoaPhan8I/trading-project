"""On-chart AGI engine: council cycle loop, risk gate, paper execution, state.

Thread-safe (RLock) and deterministic when a ``now_fn`` is injected.  The
engine never touches a live broker unless an explicit ``live_executor`` is
passed (never done by the shipped bridge CLI).  All execution defaults to the
simulated PAPER ledger in ``paper.py``.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from gold_trading_system.config import SystemConfig
from gold_trading_system.onchart import ONCHART_PACKAGE_VERSION
from gold_trading_system.onchart.fcc import FCCClient, FCCCompletion, FCCHealth
from gold_trading_system.onchart.market import (
    MT5MarketSource,
    MockMarketSource,
    timeframe_to_seconds,
)
from gold_trading_system.onchart.memory import OnChartMemory
from gold_trading_system.onchart.mock import MockFCCClient
from gold_trading_system.onchart.paper import PaperBroker
from gold_trading_system.onchart.prompts import (
    COUNCIL_ROLES,
    build_council_prompt,
    extract_json_object,
    load_role_skills,
    validate_council_json,
)
from gold_trading_system.onchart.risk import RiskDecision, RiskLimits, RiskManager
from gold_trading_system.onchart.schema import (
    EVENT_LEVELS,
    ONCHART_SCHEMA_VERSION,
    STATE_ACTIONS,
    utc_now_iso,
    validate_state,
)

log = logging.getLogger(__name__)

LIVE_CONFIRM_TOKEN = "CONFIRM_LIVE"
EVENT_KEEP = 120
STATE_EVENT_MAX = 20
EQUITY_CURVE_MAX = 60
BAR_CONTEXT_LIMIT = 24


class OnChartEngine:
    """Builds the versioned on-chart state and handles on-chart actions."""

    def __init__(
        self,
        *,
        config: Optional[SystemConfig] = None,
        fcc_client: Any = None,
        market_source: Any = None,
        memory: Optional[OnChartMemory] = None,
        state_path: Optional[Path | str] = None,
        memory_path: Optional[Path | str] = None,
        limits: Optional[RiskLimits] = None,
        mock: bool = False,
        symbol: Optional[str] = None,
        timeframe: Optional[str] = None,
        cycle_interval_sec: float = 60.0,
        trigger_new_bar: bool = True,
        now_fn: Optional[Callable[[], float]] = None,
        initial_balance: float = 10000.0,
        auto: bool = True,
        live_executor: Optional[Callable[..., Any]] = None,
        skills_dir: Optional[Path | str] = None,
        persist: bool = True,
    ) -> None:
        self.config = config or SystemConfig.from_env_or_file()
        self.mock = bool(mock or isinstance(fcc_client, MockFCCClient))
        self.symbol = (
            symbol
            or getattr(self.config, "strict_symbol_lock", None)
            or (self.config.active_symbols[0] if getattr(self.config, "active_symbols", None) else "XAUUSDc")
        )
        self.timeframe = (timeframe or "M15").upper()
        self.limits = limits or RiskLimits.from_system_config(self.config)
        self.risk = RiskManager(self.limits)
        self.now_fn: Callable[[], float] = now_fn or time.time
        self.cycle_interval_sec = max(1.0, float(cycle_interval_sec))
        self.trigger_new_bar = bool(trigger_new_bar)
        self.live_executor = live_executor

        if fcc_client is not None:
            self.fcc = fcc_client
        elif self.mock:
            self.fcc = MockFCCClient()
        else:
            self.fcc = FCCClient.from_system_config(self.config)

        if market_source is not None:
            self.market = market_source
        elif self.mock:
            self.market = MockMarketSource(symbol=self.symbol, timeframe=self.timeframe)
        else:
            self.market = MT5MarketSource(self.symbol, self.timeframe)

        data_dir = Path(self.config.workspace_root) / "data" / "onchart"
        if state_path is None and persist:
            state_path = data_dir / "onchart_state.json"
        if memory_path is None and persist:
            memory_path = data_dir / "onchart_memory.json"
        self.state_path: Optional[Path] = Path(state_path) if state_path else None
        self.memory = memory or OnChartMemory(memory_path)

        try:
            self.skills: Dict[str, str] = load_role_skills(skills_dir)
            self._skills_error = ""
        except FileNotFoundError as exc:
            self.skills = {}
            self._skills_error = str(exc)

        currency = str(getattr(getattr(self.config, "symbol_spec", None), "account_currency", "") or "USD")
        self.broker = PaperBroker(
            initial_balance=float(initial_balance),
            currency=currency if currency in ("USD", "USC", "EUR", "USDc") else "USD",
            contract_size=self.limits.contract_size,
            symbol=self.symbol,
        )

        now = float(self.now_fn())
        self.broker.roll_day(now)
        self.lock = threading.RLock()

        self.seq = 0
        self.events: List[Dict[str, Any]] = []
        self.equity_curve: List[float] = [self.broker.equity()]
        self.mode = "PAPER"
        self.auto = bool(auto)
        self.paused = False
        self.kill_switch = False
        self.live_armed = False
        self.cycle_count = 0
        self.last_trigger = ""
        self.last_cycle_ts = 0.0
        self.next_cycle_ts = now + self.cycle_interval_sec
        self.last_bar_key: Optional[int] = None
        self._last_quote: Optional[Dict[str, float]] = None
        self._last_indicators: Dict[str, float] = {}
        self.fcc_state: Dict[str, Any] = {
            "status": "OFFLINE",
            "base_url": str(getattr(self.fcc, "base_url", getattr(self.config.fcc, "fcc_base_url", ""))),
            "model": str(getattr(self.fcc, "primary_model", self.config.fcc.default_model)),
            "latency_ms": 0.0,
            "checked_at": utc_now_iso(now),
            "error": "not probed yet",
        }
        self.council = self._empty_council(now)
        self.proposal = self._empty_proposal()

        self._restore_previous(now)
        self._push_event("INFO", "BRIDGE ONLINE: AGI On-Chart sẵn sàng" + (" (MOCK DEMO)" if self.mock else ""), now)
        if self._skills_error:
            self._push_event("ERROR", "SKILLS MISSING: " + self._skills_error[:160], now)

        # Initial publish so a state file exists immediately.
        if self.state_path is not None:
            self._publish(now)

    # ----------------------------------------------------------- factories
    @classmethod
    def create(
        cls,
        *,
        mock: bool = False,
        config_path: Optional[Path | str] = None,
        **kwargs: Any,
    ) -> "OnChartEngine":
        cfg = SystemConfig.from_env_or_file(config_path)
        return cls(config=cfg, mock=mock, **kwargs)

    # -------------------------------------------------------------- state
    def _empty_council(self, now: float) -> Dict[str, Any]:
        return {
            "round_id": "",
            "timestamp": utc_now_iso(now),
            "trigger": "",
            "regime": "UNCERTAIN",
            "votes": {"bull": 0, "bear": 0, "neutral": 0},
            "roles": [
                {"role": r, "stance": "NEUTRAL", "confidence": 0.0, "summary": ""}
                for r in COUNCIL_ROLES
            ],
            "confidence": 0.0,
            "uncertainty": 1.0,
            "action": "WAIT",
            "rationale": "Chưa có chu kỳ hội đồng.",
            "lessons_used": [],
            "memory_note": "",
            "model": "",
            "latency_ms": 0.0,
        }

    @staticmethod
    def _empty_proposal() -> Dict[str, Any]:
        return {
            "proposed_action": "WAIT",
            "action": "WAIT",
            "entry": 0.0,
            "sl": 0.0,
            "tp": 0.0,
            "lot": 0.0,
            "risk_pct": 0.0,
            "risk_amount": 0.0,
            "rr": 0.0,
            "sl_distance": 0.0,
            "tp_distance": 0.0,
            "veto": False,
            "veto_reasons": [],
            "advisory_only": False,
            "executed": False,
            "ticket": 0,
        }

    def _restore_previous(self, now: float) -> None:
        if self.state_path is None or not self.state_path.exists():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict) and raw.get("schema") == "onchart_state":
            try:
                self.seq = max(0, int(raw.get("seq", 0)))
            except (TypeError, ValueError):
                self.seq = 0

    def _agi_mode(self) -> str:
        if self.paused or self.kill_switch:
            return "PAUSED"
        if self.mode == "LIVE":
            return "LIVE"
        return "AUTO" if self.auto else "PAPER"

    def _push_event(self, level: str, msg: str, now: float) -> None:
        lvl = str(level).upper()
        if lvl not in EVENT_LEVELS:
            lvl = "INFO"
        self.events.append({
            "ts": utc_now_iso(now),
            "ts_epoch": round(float(now), 3),
            "level": lvl,
            "msg": str(msg)[:240],
        })
        if len(self.events) > EVENT_KEEP:
            self.events = self.events[-EVENT_KEEP:]

    def _append_equity(self, equity: float) -> None:
        self.equity_curve.append(round(float(equity), 2))
        if len(self.equity_curve) > EQUITY_CURVE_MAX:
            self.equity_curve = self.equity_curve[-EQUITY_CURVE_MAX:]

    def _compose_state(self, now: float) -> Dict[str, Any]:
        account = self.broker.snapshot(self.limits.max_daily_loss_pct)
        remaining = 0
        if self.auto and not self.paused and not self.kill_switch:
            remaining = max(0, int(round(self.next_cycle_ts - now)))
        state: Dict[str, Any] = {
            "schema": "onchart_state",
            "schema_version": ONCHART_SCHEMA_VERSION,
            "generated_at": utc_now_iso(now),
            "seq": int(self.seq),
            "mode": self.mode,
            "auto": bool(self.auto),
            "paused": bool(self.paused or self.kill_switch),
            "agi_mode": self._agi_mode(),
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "fcc": dict(self.fcc_state),
            "account": account,
            "council": copy.deepcopy(self.council),
            "proposal": copy.deepcopy(self.proposal),
            "positions": self.broker.positions_dict(),
            "equity_curve": list(self.equity_curve[-EQUITY_CURVE_MAX:]),
            "events": [dict(e) for e in self.events[-STATE_EVENT_MAX:]],
            "cycle": {
                "interval_sec": self.cycle_interval_sec,
                "next_cycle_ts": round(float(self.next_cycle_ts), 3),
                "seconds_to_next": remaining,
                "last_cycle_ts": round(float(self.last_cycle_ts), 3),
                "cycle_count": int(self.cycle_count),
                "last_trigger": self.last_trigger,
            },
            "safety": {
                "paper_only": self.mode == "PAPER",
                "live_armed": bool(self.live_armed and self.mode == "LIVE"),
                "live_execution_enabled": bool(
                    self.mode == "LIVE" and self.live_executor is not None and not self.kill_switch
                ),
                "kill_switch": bool(self.kill_switch),
                "max_risk_pct": float(self.limits.risk_per_trade_pct),
                "max_risk_per_trade_pct": float(self.limits.max_risk_per_trade_pct),
                "max_positions": int(self.limits.max_positions),
                "max_daily_loss_pct": float(self.limits.max_daily_loss_pct),
                "max_spread": float(self.limits.max_spread_usd),
                "min_confidence": float(self.limits.min_confidence),
                "max_uncertainty": float(self.limits.max_uncertainty),
            },
            "health": {
                "bridge": "ok",
                "version": ONCHART_PACKAGE_VERSION,
                "mock": bool(self.mock),
            },
        }
        return state

    def _publish(self, now: float) -> Dict[str, Any]:
        state = self._compose_state(now)
        errors = validate_state(state)
        if errors:
            raise RuntimeError("invalid onchart_state: " + "; ".join(errors))
        if self.state_path is not None:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_name(self.state_path.name + f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(state, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.state_path)
        self.seq += 1
        return state

    def get_state(self, now: Optional[float] = None) -> Dict[str, Any]:
        with self.lock:
            ts = float(self.now_fn() if now is None else now)
            state = self._compose_state(ts)
            errors = validate_state(state)
            if errors:  # pragma: no cover - defensive
                raise RuntimeError("invalid onchart_state: " + "; ".join(errors))
            return state

    # -------------------------------------------------------- FCC health
    def _set_fcc_from_health(self, health: FCCHealth, now: float) -> None:
        self.fcc_state["status"] = "LIVE" if health.ok else "OFFLINE"
        self.fcc_state["latency_ms"] = round(float(health.latency_ms), 1)
        self.fcc_state["checked_at"] = utc_now_iso(now)
        self.fcc_state["base_url"] = health.base_url or self.fcc_state.get("base_url", "")
        if health.model:
            self.fcc_state["model"] = health.model
        self.fcc_state["error"] = "" if health.ok else (health.error or "unreachable")[:160]

    def _wait_council(self, rationale: str, model: str = "", latency_ms: float = 0.0) -> None:
        now = float(self.now_fn())
        council = self._empty_council(now)
        council["rationale"] = rationale[:280]
        council["model"] = model
        council["latency_ms"] = float(latency_ms)
        self.council = council
        self.proposal = self._empty_proposal()
        self.proposal["advisory_only"] = True

    # --------------------------------------------------------- closed trades
    def _record_closed(self, closed: List[Dict[str, Any]], now: float) -> None:
        for rec in closed:
            outcome = "WIN" if rec["pnl"] > 0 else ("LOSS" if rec["pnl"] < 0 else "FLAT")
            self.memory.record_outcome(
                ts=now,
                ticket=int(rec["ticket"]),
                symbol=str(rec.get("symbol", self.symbol)),
                regime=str(rec.get("regime", "UNCERTAIN")),
                action=str(rec["side"]),
                entry=float(rec["entry"]),
                exit_price=float(rec["exit"]),
                pnl=float(rec["pnl"]),
                reason=str(rec.get("reason", "CLOSE")),
            )
            self._push_event(
                "TRADE",
                f"{outcome} {rec['side']} #{rec['ticket']} {rec.get('reason', '')} PnL {rec['pnl']:+.2f} ({outcome})",
                now,
            )

    def _mark_to_market(self, now: float, quote: Dict[str, float]) -> List[Dict[str, Any]]:
        bid = float(quote.get("bid", 0.0))
        ask = float(quote.get("ask", 0.0))
        if bid <= 0 or ask <= 0:
            return []
        closed = self.broker.mark_to_market(bid, ask, now)
        if closed:
            self._record_closed(closed, now)
        return closed

    # ---------------------------------------------------------------- tick
    def tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        with self.lock:
            ts = float(self.now_fn() if now is None else now)
            self.broker.roll_day(ts)
            if self._last_quote:
                self._mark_to_market(ts, self._last_quote)
            due = False
            trigger = "timer"
            bar_key = int(ts // timeframe_to_seconds(self.timeframe))
            if self.auto and not self.paused and not self.kill_switch:
                if ts >= self.next_cycle_ts:
                    due, trigger = True, "timer"
                elif self.trigger_new_bar and self.last_bar_key is not None and bar_key != self.last_bar_key:
                    due, trigger = True, "bar_close"
            if due:
                return self._run_cycle_locked(ts, trigger)
            return self._publish(ts)

    # --------------------------------------------------------------- cycle
    def run_cycle(self, *, force: bool = True, trigger: str = "manual", now: Optional[float] = None) -> Dict[str, Any]:
        with self.lock:
            ts = float(self.now_fn() if now is None else now)
            return self._run_cycle_locked(ts, trigger)

    def _finalize_cycle(self, now: float) -> Dict[str, Any]:
        self.last_bar_key = int(now // timeframe_to_seconds(self.timeframe))
        self.last_cycle_ts = now
        self.next_cycle_ts = now + self.cycle_interval_sec
        acct = self.broker.snapshot(self.limits.max_daily_loss_pct)
        self._append_equity(acct["equity"])
        return self._publish(now)

    def _run_cycle_locked(self, now: float, trigger: str) -> Dict[str, Any]:
        self.broker.roll_day(now)
        self.cycle_count += 1
        self.last_trigger = trigger

        # 1) FCC health gate -------------------------------------------------
        try:
            health = self.fcc.health()
        except Exception as exc:  # pragma: no cover - defensive
            health = FCCHealth(False, 0.0, getattr(self.fcc, "base_url", ""), "", f"{type(exc).__name__}: {exc}")
        self._set_fcc_from_health(health, now)
        if not health.ok:
            self._push_event("ERROR", f"FCC OFFLINE: {health.error or 'unreachable'}"[:200], now)
            self._wait_council("FCC OFFLINE — hội đồng chưa thể họp; chờ kết nối lại.",
                               model=self.fcc_state.get("model", ""), latency_ms=health.latency_ms)
            self._push_event("INFO", f"CYCLE #{self.cycle_count} [{trigger}] WAIT (FCC offline)", now)
            return self._finalize_cycle(now)

        # 2) Market context ---------------------------------------------------
        try:
            ctx = self.market.get_context()
            bid = float(ctx["bid"])
            ask = float(ctx["ask"])
            spread = float(ctx.get("spread", max(0.0, ask - bid)))
        except Exception as exc:
            self._push_event("ERROR", f"MARKET OFFLINE: {type(exc).__name__}: {exc}"[:200], now)
            self._wait_council("MARKET OFFLINE — không có dữ liệu giá để phân tích.")
            self._push_event("INFO", f"CYCLE #{self.cycle_count} [{trigger}] WAIT (market offline)", now)
            return self._finalize_cycle(now)

        quote = {"bid": round(bid, 4), "ask": round(ask, 4), "spread": round(spread, 4)}
        self._last_quote = quote
        indicators = dict(ctx.get("indicators") or {})
        self._last_indicators = indicators

        # Manage open PAPER positions first (SL/TP hits produce lessons).
        self._mark_to_market(now, quote)

        # 3) Build bounded context + prompt ----------------------------------
        account = self.broker.snapshot(self.limits.max_daily_loss_pct)
        positions = self.broker.positions_dict()
        regime_hint = self.council.get("regime") if self.council.get("regime") in (
            "TREND_UP", "TREND_DOWN", "RANGE", "HIGH_VOL") else None
        lessons = self.memory.recent_lessons(regime_hint, limit=4, as_of_ts=now)
        bars_ctx = [
            {"t": int(b["t"]), "o": float(b["o"]), "h": float(b["h"]),
             "l": float(b["l"]), "c": float(b["c"])}
            for b in (ctx.get("bars") or [])[-BAR_CONTEXT_LIMIT:]
        ]
        context = {
            "schema_version": ONCHART_SCHEMA_VERSION,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "now_utc": utc_now_iso(now),
            "trigger": trigger,
            "price": quote,
            "account": {
                k: account[k] for k in (
                    "equity", "balance", "floating_pnl", "daily_pnl",
                    "daily_pnl_pct", "daily_risk_used_pct", "currency",
                )
            },
            "limits": {
                "risk_per_trade_pct": self.limits.risk_per_trade_pct,
                "max_risk_per_trade_pct": self.limits.max_risk_per_trade_pct,
                "max_daily_loss_pct": self.limits.max_daily_loss_pct,
                "max_positions": self.limits.max_positions,
                "min_confidence": self.limits.min_confidence,
                "max_uncertainty": self.limits.max_uncertainty,
                "min_rr": self.limits.min_rr,
                "max_spread": self.limits.max_spread_usd,
                "max_lot": self.limits.max_lot,
            },
            "positions": positions,
            "market": {
                "source": ctx.get("source", ""),
                "bars": bars_ctx,
                "indicators": indicators,
            },
            "memory": {
                "recent_lessons": lessons,
                "recent_journal": self.memory.recent_journal(limit=4, as_of_ts=now),
                "stats": self.memory.stats(),
            },
        }
        prompt = build_council_prompt(context, self.skills, lessons=lessons)

        # 4) FCC council call -------------------------------------------------
        try:
            comp = self.fcc.complete(prompt, max_tokens=1400)
        except Exception as exc:  # pragma: no cover - defensive
            comp = FCCCompletion(False, error=f"{type(exc).__name__}: {exc}"[:200])
        if not comp.ok:
            self.fcc_state["status"] = "OFFLINE"
            self.fcc_state["error"] = (comp.error or "completion failed")[:160]
            self.fcc_state["checked_at"] = utc_now_iso(now)
            self._push_event("ERROR", f"FCC CALL FAILED: {comp.error or 'unknown'}"[:200], now)
            self._wait_council("FCC không phản hồi — tạm WAIT và chờ chu kỳ sau.", model=comp.model,
                               latency_ms=comp.latency_ms)
            self._push_event("INFO", f"CYCLE #{self.cycle_count} [{trigger}] WAIT (FCC call failed)", now)
            return self._finalize_cycle(now)

        self.fcc_state["status"] = "LIVE"
        self.fcc_state["latency_ms"] = round(float(comp.latency_ms), 1)
        self.fcc_state["model"] = comp.model or self.fcc_state.get("model", "")
        self.fcc_state["checked_at"] = utc_now_iso(now)
        self.fcc_state["error"] = ""

        # 5) Strict JSON validation ------------------------------------------
        obj = extract_json_object(comp.text)
        if obj is None:
            self._push_event("ERROR", "FCC JSON INVALID: phản hồi không chứa JSON hợp lệ", now)
            self._wait_council("Phản hồi FCC không phải JSON hợp lệ — WAIT an toàn.",
                               model=comp.model, latency_ms=comp.latency_ms)
            self._push_event("INFO", f"CYCLE #{self.cycle_count} [{trigger}] WAIT (invalid JSON)", now)
            return self._finalize_cycle(now)
        ok, errors, norm = validate_council_json(obj)
        if not ok:
            self._push_event("ERROR", "FCC SCHEMA VETO: " + "; ".join(errors)[:160], now)
            self._wait_council("JSON hội đồng sai schema: " + "; ".join(errors)[:180],
                               model=comp.model, latency_ms=comp.latency_ms)
            self._push_event("INFO", f"CYCLE #{self.cycle_count} [{trigger}] WAIT (schema errors)", now)
            return self._finalize_cycle(now)

        # 6) Council state ----------------------------------------------------
        self.council = {
            "round_id": f"{int(now * 1000)}-{self.cycle_count}",
            "timestamp": utc_now_iso(now),
            "trigger": trigger,
            "regime": norm["regime"],
            "votes": dict(norm["votes"]),
            "roles": copy.deepcopy(norm["roles"]),
            "confidence": float(norm["confidence"]),
            "uncertainty": float(norm["uncertainty"]),
            "action": norm["action"],
            "rationale": norm["rationale"],
            "lessons_used": list(norm["lessons_used"]),
            "memory_note": norm["memory_note"],
            "model": comp.model,
            "latency_ms": round(float(comp.latency_ms), 1),
        }

        # 7) Deterministic Risk Manager veto ---------------------------------
        rd: RiskDecision = self.risk.evaluate(
            decision={
                "action": norm["action"],
                "entry": norm["entry"],
                "sl": norm["sl"],
                "tp": norm["tp"],
            },
            account=account,
            positions=positions,
            quote=quote,
            confidence=norm["confidence"],
            uncertainty=norm["uncertainty"],
            atr=indicators.get("atr14"),
            kill_switch=self.kill_switch,
            daily_entries=self.broker.entries_today,
        )

        # 8) PAPER execution (or advisory / locked LIVE) ---------------------
        executed = False
        ticket = 0
        advisory = False
        if rd.approved and rd.action in ("BUY", "SELL"):
            if not self.auto or self.paused or self.kill_switch:
                advisory = True
                self._push_event("INFO", f"ADVISORY_ONLY: {rd.action} {rd.lot} (AUTO tắt / tạm dừng)", now)
            elif self.mode == "LIVE":
                if self.live_executor is not None and not self.kill_switch:
                    try:
                        res = self.live_executor(
                            action=rd.action, lot=rd.lot, entry=norm["entry"],
                            sl=norm["sl"], tp=norm["tp"], symbol=self.symbol,
                        )
                        executed = True
                        ticket = int(res.get("ticket", 0)) if isinstance(res, dict) else 0
                        self._push_event("WARN", f"LIVE EXECUTED {rd.action} {rd.lot} ticket {ticket}", now)
                    except Exception as exc:
                        self._push_event("ERROR", f"LIVE EXECUTOR ERROR: {type(exc).__name__}: {exc}"[:200], now)
                else:
                    advisory = True
                    self._push_event("WARN", "LIVE_LOCKED: chưa gắn live executor — chỉ hiển thị đề xuất", now)
            else:
                fill = quote["ask"] if rd.action == "BUY" else quote["bid"]
                pos = self.broker.open(
                    rd.action, rd.lot, fill, norm["sl"], norm["tp"], now,
                    regime=norm["regime"], memory_note=norm["memory_note"],
                    confidence=norm["confidence"],
                )
                executed = True
                ticket = pos.ticket
                self.memory.record_decision(
                    ts=now, symbol=self.symbol, regime=norm["regime"], action=rd.action,
                    confidence=norm["confidence"], entry=fill, sl=norm["sl"], tp=norm["tp"],
                    lot=rd.lot, ticket=pos.ticket, note=norm["memory_note"],
                    lessons_used=norm["lessons_used"],
                )
                self._push_event(
                    "TRADE",
                    f"PAPER {rd.action} {rd.lot} @ {fill:.2f} SL {norm['sl']:.2f} TP {norm['tp']:.2f} R:R {rd.rr:.2f}",
                    now,
                )
        elif rd.approved and rd.action == "CLOSE":
            closed = self.broker.close_all(quote["bid"], quote["ask"], now, reason="AGI_CLOSE")
            self._record_closed(closed, now)
            executed = bool(closed)
        elif (not rd.approved) and rd.veto_reasons and norm["action"] in ("BUY", "SELL"):
            self._push_event("VETO", f"RISK VETO {norm['action']}: " + ", ".join(rd.veto_reasons)[:160], now)

        # 9) Proposal + summary event + publish -------------------------------
        self.proposal = {
            "proposed_action": norm["action"],
            "action": rd.action if rd.action in STATE_ACTIONS else "WAIT",
            "entry": float(norm["entry"]),
            "sl": float(norm["sl"]),
            "tp": float(norm["tp"]),
            "lot": round(float(rd.lot), 4),
            "risk_pct": round(float(rd.risk_pct), 4),
            "risk_amount": round(float(rd.risk_amount), 2),
            "rr": round(float(rd.rr), 3),
            "sl_distance": round(float(rd.sl_distance), 3),
            "tp_distance": round(float(rd.tp_distance), 3),
            "veto": bool(rd.veto_reasons),
            "veto_reasons": list(rd.veto_reasons),
            "advisory_only": bool(advisory),
            "executed": bool(executed),
            "ticket": int(ticket),
        }
        self._push_event(
            "INFO",
            f"CYCLE #{self.cycle_count} [{trigger}] {norm['regime']} {norm['action']}→{self.proposal['action']} "
            f"conf {norm['confidence']:.2f} unc {norm['uncertainty']:.2f}"
            + (" EXECUTED" if executed else ""),
            now,
        )
        self.memory.save()
        return self._finalize_cycle(now)

    # ------------------------------------------------------------ actions
    def _ok(self, action: str, now: float) -> Dict[str, Any]:
        acct = self.broker.snapshot(self.limits.max_daily_loss_pct)
        self._append_equity(acct["equity"])
        return {"ok": True, "action": action, "state": self._publish(now)}

    @staticmethod
    def _err(code: str, message: str) -> Dict[str, Any]:
        return {"ok": False, "error": code, "message": message}

    def handle_action(self, payload: Any, now: Optional[float] = None) -> Dict[str, Any]:
        """Dispatch an on-chart action (HTTP ``POST /action`` or file IPC).

        Never raises; always returns ``{"ok": bool, ...}`` with ``state`` on success.
        """
        if not isinstance(payload, dict):
            return self._err("BAD_REQUEST", "payload must be a JSON object")
        action = str(payload.get("action", "")).strip().lower()
        if not action:
            return self._err("MISSING_ACTION", "payload.action is required")
        with self.lock:
            ts = float(self.now_fn() if now is None else now)
            self.broker.roll_day(ts)

            if action in ("run_council", "run_cycle"):
                state = self._run_cycle_locked(ts, "manual")
                return {"ok": True, "action": "run_council", "state": state}

            if action == "toggle_auto":
                self.auto = not self.auto
                if self.auto:
                    self.next_cycle_ts = ts + self.cycle_interval_sec
                self._push_event("INFO", f"AUTO {'ON' if self.auto else 'OFF'}", ts)
                return self._ok(action, ts)

            if action == "set_auto":
                val = payload.get("value")
                if not isinstance(val, bool):
                    return self._err("INVALID_VALUE", "set_auto requires boolean 'value'")
                self.auto = val
                if self.auto:
                    self.next_cycle_ts = ts + self.cycle_interval_sec
                self._push_event("INFO", f"AUTO {'ON' if self.auto else 'OFF'}", ts)
                return self._ok(action, ts)

            if action == "set_paused":
                val = payload.get("value")
                if not isinstance(val, bool):
                    return self._err("INVALID_VALUE", "set_paused requires boolean 'value'")
                self.paused = val
                self._push_event("WARN" if val else "INFO", "PAUSED" if val else "RESUMED", ts)
                return self._ok(action, ts)

            if action == "close_all":
                if self.broker.positions and payload.get("confirm") is not True:
                    return self._err("CONFIRM_REQUIRED", "close_all requires confirm=true")
                if not self.broker.positions:
                    self._push_event("INFO", "NO_POSITIONS: không có vị thế để đóng", ts)
                    return self._ok(action, ts)
                quote = self._last_quote
                if not quote:
                    # Fall back to entry prices when no quote was ever cached.
                    prices = [float(p.entry) for p in self.broker.positions]
                    quote = {"bid": prices[0], "ask": prices[0], "spread": 0.0}
                closed = self.broker.close_all(float(quote["bid"]), float(quote["ask"]), ts, reason="MANUAL")
                self._record_closed(closed, ts)
                self._push_event("INFO", f"ĐÓNG TẤT CẢ {len(closed)} vị thế PAPER", ts)
                return self._ok(action, ts)

            if action == "set_mode":
                mode = str(payload.get("mode", "")).strip().upper()
                if mode not in ("PAPER", "LIVE"):
                    return self._err("INVALID_MODE", "mode must be PAPER or LIVE")
                if mode == "LIVE":
                    if payload.get("confirm_token") != LIVE_CONFIRM_TOKEN or payload.get("double_confirm") is not True:
                        return self._err(
                            "LIVE_CONFIRM_REQUIRED",
                            "LIVE requires confirm_token='CONFIRM_LIVE' and double_confirm=true",
                        )
                    self.mode = "LIVE"
                    self.live_armed = True
                    self._push_event(
                        "WARN",
                        "LIVE_MODE_ARMED: " + ("executor attached" if self.live_executor else "LIVE bị khóa — chưa gắn executor"),
                        ts,
                    )
                else:
                    self.mode = "PAPER"
                    self.live_armed = False
                    self._push_event("INFO", "MODE_PAPER: chỉ giao dịch mô phỏng", ts)
                return self._ok(action, ts)

            if action in ("kill_switch", "set_kill_switch"):
                val = payload.get("value")
                if val is None:
                    val = not self.kill_switch
                if not isinstance(val, bool):
                    return self._err("INVALID_VALUE", "kill_switch value must be boolean")
                self.kill_switch = val
                self.paused = val
                self._push_event("WARN" if val else "INFO",
                                 "KILL_SWITCH_ON: dừng khẩn cấp" if val else "KILL_SWITCH_OFF: đã mở khóa", ts)
                return self._ok(action, ts)

            return self._err("UNKNOWN_ACTION", f"unknown action: {action[:40]}")

    def skills_summary(self) -> Dict[str, Any]:
        return {
            "roles": list(COUNCIL_ROLES),
            "loaded": sorted(self.skills.keys()),
            "error": self._skills_error,
        }
