"""Versioned ``onchart_state`` schema (v1) and validator.

The MT5 Expert Advisor ``AGI_OnChart.mq5`` and the companion bridge share
this contract.  Bump ``ONCHART_SCHEMA_VERSION`` for any breaking change and
update the EA parser alongside it.

Documented schema (see ``README.md`` for the full table)::

    {
      "schema": "onchart_state",
      "schema_version": 1,
      "generated_at": "2026-12-24T00:00:00+00:00",
      "seq": 12,
      "mode": "PAPER",                # PAPER | LIVE (LIVE = armed display, never auto-routed)
      "auto": true,
      "paused": false,
      "agi_mode": "AUTO",             # AUTO | PAPER | PAUSED | LIVE (derived)
      "symbol": "XAUUSDc",
      "timeframe": "M15",
      "fcc": {"status": "LIVE", "base_url": "...", "model": "...",
              "latency_ms": 120.0, "checked_at": "...", "error": ""},
      "account": {"equity": ..., "balance": ..., "floating_pnl": ...,
                  "daily_pnl": ..., "daily_pnl_pct": ...,
                  "daily_risk_used_pct": ..., "daily_loss_limit_pct": ...,
                  "currency": "USD", "day_start_equity": ...},
      "council": {"round_id": "...", "timestamp": "...", "trigger": "timer",
                  "regime": "TREND_UP", "votes": {"bull": 2, "bear": 1, "neutral": 0},
                  "roles": [{"role": "...", "stance": "BULL|BEAR|NEUTRAL",
                             "confidence": 0.7, "summary": "..."}],
                  "confidence": 0.74, "uncertainty": 0.24, "action": "BUY",
                  "rationale": "...", "lessons_used": ["..."],
                  "memory_note": "...", "model": "...", "latency_ms": 12.0},
      "proposal": {"proposed_action": "BUY", "action": "BUY",
                   "entry": 0.0, "sl": 0.0, "tp": 0.0, "lot": 0.0,
                   "risk_pct": 0.0, "risk_amount": 0.0, "rr": 0.0,
                   "sl_distance": 0.0, "tp_distance": 0.0,
                   "veto": false, "veto_reasons": [], "advisory_only": false,
                   "executed": false, "ticket": 0},
      "positions": [{"ticket": 1001, "symbol": "XAUUSDc", "side": "BUY",
                     "lot": 0.12, "entry": 0.0, "sl": 0.0, "tp": 0.0,
                     "pnl": 0.0, "opened_ts": 0.0, "opened_at": "...",
                     "regime": "...", "memory_note": "..."}],
      "equity_curve": [10000.0, 10000.0],
      "events": [{"ts": "...", "ts_epoch": 0.0, "level": "INFO", "msg": "..."}],
      "cycle": {"interval_sec": 60.0, "next_cycle_ts": 0.0,
                "seconds_to_next": 59, "last_cycle_ts": 0.0,
                "cycle_count": 0, "last_trigger": ""},
      "safety": {"paper_only": true, "live_armed": false,
                 "live_execution_enabled": false, "kill_switch": false,
                 "max_risk_pct": 0.5, "max_risk_per_trade_pct": 1.0,
                 "max_positions": 1, "max_daily_loss_pct": 3.0,
                 "max_spread": 0.6, "min_confidence": 0.55,
                 "max_uncertainty": 0.55},
      "health": {"bridge": "ok", "version": "1.0.0", "mock": false}
    }
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from typing import Any, Dict, List

ONCHART_SCHEMA = "onchart_state"
ONCHART_SCHEMA_VERSION = 1

STATE_ACTIONS = ("BUY", "SELL", "WAIT", "HOLD", "CLOSE")
ENTRY_ACTIONS = ("BUY", "SELL")
MODES = ("PAPER", "LIVE")
AGI_MODES = ("AUTO", "PAPER", "PAUSED", "LIVE")
FCC_STATUSES = ("LIVE", "OFFLINE")
EVENT_LEVELS = ("INFO", "WARN", "ERROR", "TRADE", "VETO")
REGIMES = ("TREND_UP", "TREND_DOWN", "RANGE", "HIGH_VOL", "UNCERTAIN")
STANCES = ("BULL", "BEAR", "NEUTRAL")

MAX_EVENTS_IN_STATE = 40
MAX_EQUITY_POINTS = 120
MAX_POSITIONS_IN_STATE = 8


def utc_now_iso(ts: float | None = None) -> str:
    """Return an ISO-8601 UTC timestamp."""
    dt = datetime.fromtimestamp(float(ts) if ts is not None else time.time(), tz=timezone.utc)
    return dt.isoformat(timespec="seconds")


def _is_num(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _need(errors: List[str], cond: bool, message: str) -> None:
    if not cond:
        errors.append(message)


def validate_state(state: Any) -> List[str]:
    """Validate an ``onchart_state`` document.

    Returns a list of human-readable error strings; an empty list means the
    state is schema-valid.  Never raises for bad input.
    """
    errors: List[str] = []
    if not isinstance(state, dict):
        return ["state must be a JSON object"]

    _need(errors, state.get("schema") == ONCHART_SCHEMA, "schema must equal 'onchart_state'")
    ver = state.get("schema_version")
    _need(errors, isinstance(ver, int) and ver == ONCHART_SCHEMA_VERSION,
          f"schema_version must be {ONCHART_SCHEMA_VERSION}")
    _need(errors, isinstance(state.get("generated_at"), str) and bool(state.get("generated_at")),
          "generated_at must be a non-empty string")
    _need(errors, isinstance(state.get("seq"), int) and not isinstance(state.get("seq"), bool)
          and state.get("seq") >= 0, "seq must be a non-negative int")
    _need(errors, state.get("mode") in MODES, "mode must be PAPER or LIVE")
    for bkey in ("auto", "paused"):
        _need(errors, isinstance(state.get(bkey), bool), f"{bkey} must be bool")
    _need(errors, state.get("agi_mode") in AGI_MODES, "agi_mode invalid")
    for skey in ("symbol", "timeframe"):
        _need(errors, isinstance(state.get(skey), str) and bool(state.get(skey)),
              f"{skey} must be a non-empty string")

    fcc = state.get("fcc")
    if not isinstance(fcc, dict):
        errors.append("fcc must be an object")
    else:
        _need(errors, fcc.get("status") in FCC_STATUSES, "fcc.status must be LIVE or OFFLINE")
        _need(errors, _is_num(fcc.get("latency_ms")) and float(fcc.get("latency_ms")) >= 0,
              "fcc.latency_ms must be a non-negative number")
        for k in ("base_url", "model", "error", "checked_at"):
            _need(errors, isinstance(fcc.get(k), str), f"fcc.{k} must be a string")

    account = state.get("account")
    if not isinstance(account, dict):
        errors.append("account must be an object")
    else:
        for k in ("equity", "balance", "floating_pnl", "daily_pnl", "daily_pnl_pct",
                  "daily_risk_used_pct", "daily_loss_limit_pct", "day_start_equity"):
            _need(errors, _is_num(account.get(k)), f"account.{k} must be a number")
        _need(errors, isinstance(account.get("currency"), str), "account.currency must be a string")

    council = state.get("council")
    if not isinstance(council, dict):
        errors.append("council must be an object")
    else:
        votes = council.get("votes")
        if not isinstance(votes, dict):
            errors.append("council.votes must be an object")
        else:
            for k in ("bull", "bear", "neutral"):
                v = votes.get(k)
                _need(errors, isinstance(v, int) and not isinstance(v, bool) and v >= 0,
                      f"council.votes.{k} must be a non-negative int")
        _need(errors, council.get("regime") in REGIMES, "council.regime invalid")
        _need(errors, _is_num(council.get("confidence")) and 0.0 <= float(council["confidence"]) <= 1.0,
              "council.confidence must be within [0, 1]")
        _need(errors, _is_num(council.get("uncertainty")) and 0.0 <= float(council["uncertainty"]) <= 1.0,
              "council.uncertainty must be within [0, 1]")
        _need(errors, council.get("action") in STATE_ACTIONS, "council.action invalid")
        _need(errors, isinstance(council.get("rationale"), str), "council.rationale must be a string")
        _need(errors, isinstance(council.get("lessons_used"), list), "council.lessons_used must be a list")
        roles = council.get("roles")
        if not isinstance(roles, list):
            errors.append("council.roles must be a list")
        else:
            for i, role in enumerate(roles):
                if not isinstance(role, dict):
                    errors.append(f"council.roles[{i}] must be an object")
                    continue
                _need(errors, isinstance(role.get("role"), str), f"council.roles[{i}].role must be a string")
                _need(errors, role.get("stance") in STANCES, f"council.roles[{i}].stance invalid")
                _need(errors, _is_num(role.get("confidence"))
                      and 0.0 <= float(role["confidence"]) <= 1.0,
                      f"council.roles[{i}].confidence must be within [0, 1]")
                _need(errors, isinstance(role.get("summary"), str),
                      f"council.roles[{i}].summary must be a string")

    proposal = state.get("proposal")
    if not isinstance(proposal, dict):
        errors.append("proposal must be an object")
    else:
        _need(errors, proposal.get("action") in STATE_ACTIONS, "proposal.action invalid")
        _need(errors, proposal.get("proposed_action") in STATE_ACTIONS, "proposal.proposed_action invalid")
        for k in ("entry", "sl", "tp", "lot", "risk_pct", "risk_amount", "rr",
                  "sl_distance", "tp_distance"):
            _need(errors, _is_num(proposal.get(k)), f"proposal.{k} must be a number")
        _need(errors, isinstance(proposal.get("veto"), bool), "proposal.veto must be bool")
        _need(errors, isinstance(proposal.get("veto_reasons"), list), "proposal.veto_reasons must be a list")
        _need(errors, isinstance(proposal.get("advisory_only"), bool), "proposal.advisory_only must be bool")
        _need(errors, isinstance(proposal.get("executed"), bool), "proposal.executed must be bool")

    positions = state.get("positions")
    if not isinstance(positions, list):
        errors.append("positions must be a list")
    else:
        _need(errors, len(positions) <= MAX_POSITIONS_IN_STATE,
              f"positions exceeds {MAX_POSITIONS_IN_STATE}")
        for i, pos in enumerate(positions):
            if not isinstance(pos, dict):
                errors.append(f"positions[{i}] must be an object")
                continue
            _need(errors, pos.get("side") in ENTRY_ACTIONS, f"positions[{i}].side invalid")
            for k in ("ticket", "lot", "entry", "sl", "tp", "pnl", "opened_ts"):
                _need(errors, _is_num(pos.get(k)), f"positions[{i}].{k} must be a number")
            _need(errors, isinstance(pos.get("symbol"), str), f"positions[{i}].symbol must be a string")

    curve = state.get("equity_curve")
    if not isinstance(curve, list):
        errors.append("equity_curve must be a list")
    else:
        _need(errors, len(curve) <= MAX_EQUITY_POINTS, f"equity_curve exceeds {MAX_EQUITY_POINTS}")
        _need(errors, all(_is_num(v) for v in curve), "equity_curve values must be numbers")

    events = state.get("events")
    if not isinstance(events, list):
        errors.append("events must be a list")
    else:
        _need(errors, len(events) <= MAX_EVENTS_IN_STATE, f"events exceeds {MAX_EVENTS_IN_STATE}")
        for i, ev in enumerate(events):
            if not isinstance(ev, dict):
                errors.append(f"events[{i}] must be an object")
                continue
            _need(errors, ev.get("level") in EVENT_LEVELS, f"events[{i}].level invalid")
            _need(errors, isinstance(ev.get("msg"), str), f"events[{i}].msg must be a string")
            _need(errors, isinstance(ev.get("ts"), str), f"events[{i}].ts must be a string")
            _need(errors, _is_num(ev.get("ts_epoch")), f"events[{i}].ts_epoch must be a number")

    cycle = state.get("cycle")
    if not isinstance(cycle, dict):
        errors.append("cycle must be an object")
    else:
        for k in ("interval_sec", "next_cycle_ts", "last_cycle_ts"):
            _need(errors, _is_num(cycle.get(k)), f"cycle.{k} must be a number")
        _need(errors, isinstance(cycle.get("seconds_to_next"), int)
              and not isinstance(cycle.get("seconds_to_next"), bool)
              and cycle.get("seconds_to_next") >= 0,
              "cycle.seconds_to_next must be a non-negative int")
        _need(errors, isinstance(cycle.get("cycle_count"), int)
              and not isinstance(cycle.get("cycle_count"), bool),
              "cycle.cycle_count must be an int")
        _need(errors, isinstance(cycle.get("last_trigger"), str), "cycle.last_trigger must be a string")

    safety = state.get("safety")
    if not isinstance(safety, dict):
        errors.append("safety must be an object")
    else:
        for bk in ("paper_only", "live_armed", "live_execution_enabled", "kill_switch"):
            _need(errors, isinstance(safety.get(bk), bool), f"safety.{bk} must be bool")
        for nk in ("max_risk_pct", "max_risk_per_trade_pct", "max_daily_loss_pct",
                   "max_spread", "min_confidence", "max_uncertainty"):
            _need(errors, _is_num(safety.get(nk)), f"safety.{nk} must be a number")
        _need(errors, isinstance(safety.get("max_positions"), int)
              and not isinstance(safety.get("max_positions"), bool)
              and safety.get("max_positions") >= 0,
              "safety.max_positions must be a non-negative int")

    health = state.get("health")
    if not isinstance(health, dict):
        errors.append("health must be an object")
    else:
        _need(errors, isinstance(health.get("bridge"), str), "health.bridge must be a string")
        _need(errors, isinstance(health.get("version"), str), "health.version must be a string")
        _need(errors, isinstance(health.get("mock"), bool), "health.mock must be bool")

    # Must be JSON-serialisable (no NaN/Infinity leaks).
    try:
        json.dumps(state, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:  # pragma: no cover - defensive
        errors.append(f"state is not JSON-serialisable: {exc}")
    return errors


def assert_valid_state(state: Dict[str, Any]) -> Dict[str, Any]:
    """Raise ``ValueError`` when ``state`` violates the v1 schema."""
    errors = validate_state(state)
    if errors:
        raise ValueError("invalid onchart_state: " + "; ".join(errors))
    return state
