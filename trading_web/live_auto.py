"""Unattended LIVE AUTO helpers: persistent arming, deterministic guard rails,
live-only performance accounting and circuit breaker state.

All functions here are deterministic and stdlib-only.  Nothing in this module
touches MetaTrader 5 directly; the app orchestrates calls to ``LiveBroker``
(which in tests is always an injected mock, never a real order).
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .live_broker import _f, evaluate_live_order
from .onchart_bridge import risk as risk_mod

DEFAULT_MAGIC = 20261224
DEFAULT_ARM_TTL_SEC = 7 * 24 * 3600
HARD_MAX_RISK_PCT = 1.0


def _live_hard_cap(live_cfg: Optional[Dict[str, Any]]) -> float:
    """Per-trade risk hard cap. The legacy 1% ceiling applies unless a profile
    explicitly opts into a higher cap with min_target_lot>0, in which case the
    config value is honoured verbatim (x3 production profile uses 9.0%)."""
    raw = _f((live_cfg or {}).get("hard_max_risk_pct"), HARD_MAX_RISK_PCT) or HARD_MAX_RISK_PCT
    if _f((live_cfg or {}).get("min_target_lot"), 0.0) > 0 and raw > HARD_MAX_RISK_PCT:
        return raw
    return min(HARD_MAX_RISK_PCT, raw)


def iso_utc(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, tz=timezone.utc).isoformat(timespec="seconds")


def day_str(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts).strftime("%Y-%m-%d")


def atomic_write_json(path: str, obj: Any) -> None:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1, default=str)
        os.replace(tmp, path)
    except OSError:
        pass


# ---------------------------------------------------------------- state files
def load_live_auto_state(path: str, now: float) -> Dict[str, Any]:
    """Load persistent arm/circuit state and expire an outdated arm."""
    state: Dict[str, Any] = {
        "armed": False, "armed_at": None, "expires_at": None,
        "armed_by": None, "note": "",
        "circuit_open": False, "circuit_reason": None,
        "circuit_date": None, "circuit_tripped_at": None,
        "last_expired_at": None,
        "updated_at": iso_utc(now),
    }
    try:
        with open(path, "r", encoding="utf-8") as fh:
            obj = json.load(fh)
        if isinstance(obj, dict):
            state.update(obj)
    except (OSError, ValueError):
        pass
    # Clear a previous day's circuit breaker lock.
    today = day_str(now)
    if state.get("circuit_open") and state.get("circuit_date") != today:
        state["circuit_open"] = False
        state["circuit_reason"] = None
        state["circuit_date"] = None
        state["circuit_tripped_at"] = None
    # Expiry auto-disarm.
    expires = state.get("expires_at")
    try:
        exp = float(expires) if expires is not None else 0.0
    except (TypeError, ValueError):
        exp = 0.0
    if state.get("armed"):
        if exp <= 0 or now >= exp:
            state["armed"] = False
            state["last_expired_at"] = iso_utc(now)
            state["updated_at"] = iso_utc(now)
    return state


def save_live_auto_state(path: str, state: Dict[str, Any]) -> None:
    atomic_write_json(path, state or {})


def default_perf(now: float) -> Dict[str, Any]:
    return {
        "open": [],
        "closed": [],
        "day": {
            "date": day_str(now),
            "trades": 0,
            "realized_pnl": 0.0,
            "consecutive_losses": 0,
            "errors": 0,
            "last_attempt_ts": {},
        },
        "updated_at": iso_utc(now),
    }


def load_live_perf(path: str, now: float) -> Dict[str, Any]:
    perf = default_perf(now)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            obj = json.load(fh)
        if isinstance(obj, dict):
            if isinstance(obj.get("open"), list):
                perf["open"] = obj["open"]
            if isinstance(obj.get("closed"), list):
                perf["closed"] = obj["closed"]
            if isinstance(obj.get("day"), dict):
                day = obj["day"]
                if day.get("date") != day_str(now):
                    # New day: reset daily counters, keep consecutive losses streak.
                    perf["day"].update({
                        "date": day_str(now), "trades": 0, "realized_pnl": 0.0,
                        "errors": 0, "last_attempt_ts": {},
                        "consecutive_losses": int(_f(day.get("consecutive_losses"), 0)),
                    })
                else:
                    perf["day"].update({
                        "date": day.get("date"), "trades": int(_f(day.get("trades"), 0)),
                        "realized_pnl": _f(day.get("realized_pnl"), 0.0),
                        "consecutive_losses": int(_f(day.get("consecutive_losses"), 0)),
                        "errors": int(_f(day.get("errors"), 0)),
                        "last_attempt_ts": dict(day.get("last_attempt_ts") or {}),
                    })
    except (OSError, ValueError):
        pass
    return perf


def save_live_perf(path: str, perf: Dict[str, Any], now: Optional[float] = None) -> None:
    perf["updated_at"] = iso_utc(now)
    atomic_write_json(path, perf)


def compute_perf_summary(perf: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    """Compute live-only statistics from closed live trades (never PAPER stats)."""
    closed = [c for c in (perf.get("closed") or []) if isinstance(c, dict)]
    open_rows = [o for o in (perf.get("open") or []) if isinstance(o, dict)]
    wins = sum(1 for c in closed if str(c.get("outcome", "")).upper() == "WIN")
    losses = sum(1 for c in closed if str(c.get("outcome", "")).upper() == "LOSS")
    be = sum(1 for c in closed if str(c.get("outcome", "")).upper() == "BE")
    decided = wins + losses
    winrate = round(wins / decided, 4) if decided else 0.0
    total_pnl = round(sum(_f(c.get("pnl"), 0.0) for c in closed), 4)
    total_r = round(sum(_f(c.get("pnl_r"), 0.0) for c in closed), 4)
    expectancy = round(total_r / len(closed), 4) if closed else 0.0
    expectancy_ccy = round(total_pnl / len(closed), 4) if closed else 0.0
    gross_win = sum(max(0.0, _f(c.get("pnl"), 0.0)) for c in closed)
    gross_loss = sum(max(0.0, -_f(c.get("pnl"), 0.0)) for c in closed)
    if gross_loss > 0:
        profit_factor = round(gross_win / gross_loss, 3)
    elif gross_win > 0:
        profit_factor = 999.0
    else:
        profit_factor = 0.0
    # max drawdown in R on the live closed-trade sequence
    peak = 0.0
    cum = 0.0
    max_dd = 0.0
    for c in closed:
        cum += _f(c.get("pnl_r"), 0.0)
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
    day = perf.get("day") or {}
    today = day.get("date")
    today_trades = int(_f(day.get("trades"), 0))
    today_pnl = round(_f(day.get("realized_pnl"), 0.0), 4)
    return {
        "closed": len(closed), "open": len(open_rows),
        "trades": len(closed),
        "wins": wins, "losses": losses, "be": be,
        "winrate": winrate, "total_pnl": total_pnl, "total_pnl_r": total_r,
        "total_r": total_r,
        "expectancy_r": expectancy, "expectancy": expectancy_ccy,
        "profit_factor": profit_factor, "max_drawdown_r": round(max_dd, 4),
        "consecutive_losses": int(_f(day.get("consecutive_losses"), 0)),
        "errors": int(_f(day.get("errors"), 0)),
        "today": {"date": today, "trades": today_trades, "pnl": today_pnl,
                  "realized_pnl": today_pnl},
        "today_trades": today_trades, "today_pnl": today_pnl,
        "day_pl": today_pnl, "currency": perf.get("currency") or "",
        "open_tickets": [o.get("ticket") for o in open_rows],
        "open_symbols": [o.get("symbol") for o in open_rows],
        "updated_at": perf.get("updated_at"),
    }


# ------------------------------------------------------------------- sizing
def _quote_meta(quote: Dict[str, Any], symbol_cfg: Optional[Dict[str, Any]]) -> Dict[str, float]:
    symbol_cfg = symbol_cfg or {}
    def pick(key: str, default: float = 0.0) -> float:
        v = _f(quote.get(key))
        return v if v > 0 else _f(symbol_cfg.get(key), default)
    return {
        "tick_size": pick("tick_size", 0.0),
        "tick_value": pick("tick_value", 0.0),
        "contract_size": pick("contract_size", 1.0),
        "lot_min": pick("lot_min", 0.01),
        "lot_step": pick("lot_step", 0.01),
        "lot_max": pick("lot_max", 50.0),
    }


def size_live_volume(
    verdict: Dict[str, Any],
    *,
    account: Dict[str, Any],
    quote: Dict[str, Any],
    symbol_cfg: Optional[Dict[str, Any]],
    live_cfg: Dict[str, Any],
    risk_pct_cap: Optional[float] = None,
) -> Dict[str, Any]:
    """Size the live order from the real broker equity (not PAPER equity).

    Uses the same deterministic lot sizing as the Risk Manager
    (``risk.calc_lot``), capped by ``live.max_volume`` and by the council's
    own lot if it is smaller.  Returns ``{"ok", "volume", "reason", ...}``.
    """
    side = str(verdict.get("action") or verdict.get("side") or "").upper()
    sl = _f(verdict.get("sl"))
    bid = _f(quote.get("bid"))
    ask = _f(quote.get("ask"))
    entry = ask if side == "BUY" else bid
    if entry <= 0:
        return {"ok": False, "volume": 0.0, "reason": "no_market_price"}
    if sl <= 0:
        return {"ok": False, "volume": 0.0, "reason": "sl_required"}
    if (side == "BUY" and sl >= entry) or (side == "SELL" and sl <= entry):
        return {"ok": False, "volume": 0.0, "reason": "sl_tp_geometry: SL sai hướng so với giá thị trường"}
    equity = _f(account.get("equity"), _f(account.get("balance")))
    if equity <= 0:
        return {"ok": False, "volume": 0.0, "reason": "equity_positive: equity<=0"}
    meta = _quote_meta(quote, symbol_cfg)
    hard_cap = _live_hard_cap(live_cfg)
    live_max_risk = _f(live_cfg.get("max_risk_pct"), 0.5)
    risk_pct = min(live_max_risk, hard_cap)
    if risk_pct_cap is not None and _f(risk_pct_cap, 0.0) > 0:
        risk_pct = min(risk_pct, _f(risk_pct_cap))
    max_volume = _f(live_cfg.get("max_volume"), 1.0) or 1.0
    verdict_lot = _f(verdict.get("lot"), 0.0)
    cap = max_volume
    if verdict_lot > 0:
        cap = min(cap, verdict_lot)
    # Respect broker minimum lot step before sizing; calc_lot enforces min/hard cap.
    min_target_lot = _f(live_cfg.get("min_target_lot"), 0.0)
    rcfg = {
        "min_lot": meta["lot_min"] or 0.01,
        "lot_step": meta["lot_step"] or 0.01,
        "max_lot": cap,
        "hard_max_risk_pct": hard_cap,
        "min_target_lot": min_target_lot,
    }
    snap = {
        "account": {
            "equity": equity, "balance": _f(account.get("balance"), equity),
            "tick_size": meta["tick_size"], "tick_value": meta["tick_value"],
            "contract_size": meta["contract_size"], "lot_min": meta["lot_min"],
            "lot_step": meta["lot_step"], "lot_max": meta["lot_max"],
        },
        "symbol_info": {
            "tick_size": meta["tick_size"], "tick_value": meta["tick_value"],
            "contract_size": meta["contract_size"], "lot_min": meta["lot_min"],
            "lot_step": meta["lot_step"], "lot_max": meta["lot_max"],
        },
    }
    sl_distance = abs(entry - sl)
    sizing = risk_mod.calc_lot(equity, risk_pct, sl_distance, snap, rcfg)
    if not sizing.get("viable"):
        return {"ok": False, "volume": 0.0,
                "reason": f"lot_sizing: {sizing.get('reason') or 'not_viable'}",
                "sizing": sizing, "risk_pct_target": risk_pct}
    lot = _f(sizing.get("lot"))
    step = meta["lot_step"] or 0.01
    if lot > cap + 1e-9:
        # floor down to step and cap
        import math
        lot = math.floor((cap + 1e-12) / step) * step
    lot = round(lot, 8)
    if lot < (meta["lot_min"] or 0.01) - 1e-9:
        return {"ok": False, "volume": 0.0, "reason": "lot_sizing: below_min_lot_after_cap",
                "sizing": sizing, "risk_pct_target": risk_pct}
    return {"ok": True, "volume": lot, "reason": "", "sizing": sizing,
            "risk_pct_target": risk_pct, "cap": cap, "entry": entry}


# ------------------------------------------------------------------- guards
def vote_alignment(verdict: Dict[str, Any]) -> Optional[float]:
    """Signed alignment in [-1, 1] between council votes and verdict action."""
    side = str(verdict.get("action") or verdict.get("side") or "").upper()
    if side not in ("BUY", "SELL"):
        return None
    votes = verdict.get("votes") if isinstance(verdict.get("votes"), dict) else {}
    if votes.get("agent_alignment") is not None:
        try:
            return float(votes.get("agent_alignment"))
        except (TypeError, ValueError):
            pass
    bull = _f(votes.get("bull"), 0.0)
    bear = _f(votes.get("bear"), 0.0)
    return (bull - bear) if side == "BUY" else (bear - bull)


def evaluate_live_auto_entry(
    verdict: Dict[str, Any],
    *,
    account: Dict[str, Any],
    positions_own: List[Dict[str, Any]],
    quote: Dict[str, Any],
    day_state: Dict[str, Any],
    live_cfg: Dict[str, Any],
    risk_limits: Dict[str, Any],
    fcc_healthy: bool,
    symbol_cfg: Optional[Dict[str, Any]] = None,
    perf_day: Optional[Dict[str, Any]] = None,
    tracked_open: Optional[List[Dict[str, Any]]] = None,
    now: Optional[float] = None,
    market_stale: bool = False,
) -> Dict[str, Any]:
    """Deterministic live-auto entry gates.  Pure function (no I/O, no LLM).

    Combines the existing ``evaluate_live_order`` gates (whitelist, volume cap,
    spread filter, own-magic max positions, daily loss stop, mandatory SL &
    geometry, risk % hard-capped at 1%) with live-auto specific gates:
    FCC online, verdict risk approval, confidence / uncertainty / min RR /
    vote alignment (with evolution overrides), TP required, dedupe per symbol
    and max daily trades.
    """
    checks: List[Dict[str, Any]] = []
    reasons: List[str] = []

    def add_check(name: str, passed: bool, detail: str = "") -> bool:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})
        if not passed:
            reasons.append(f"{name}: {detail}" if detail else name)
        return bool(passed)

    symbol = str(verdict.get("symbol") or "").strip()
    side = str(verdict.get("action") or "").strip().upper()
    sl = _f(verdict.get("sl"))
    tp = _f(verdict.get("tp"))
    add_check("verdict_action", side in ("BUY", "SELL"), f"action={side or '-'}")
    add_check("fcc_online", bool(fcc_healthy), "FCC must be healthy to send live orders")
    add_check("stale_data", not bool(market_stale), "market data frozen/stale — no trade")
    vr = verdict.get("risk") if isinstance(verdict.get("risk"), dict) else {}
    add_check("verdict_risk_approved", bool(vr.get("approved")) and not bool(vr.get("veto")),
              f"veto={bool(vr.get('veto'))} reasons={'; '.join(str(x) for x in (vr.get('veto_reasons') or [])[:3])}")
    add_check("tp_required", tp > 0, f"tp={tp:g}")
    confidence = _f(verdict.get("confidence"), 0.0)
    uncertainty = _f(verdict.get("uncertainty"), 1.0)
    min_conf = _f(risk_limits.get("min_confidence"), 0.55)
    max_unc = _f(risk_limits.get("max_uncertainty"), 0.6)
    min_rr = _f(risk_limits.get("min_rr"), 1.5)
    add_check("confidence", confidence >= min_conf, f"confidence={confidence:.2f} min={min_conf:.2f}")
    add_check("uncertainty", uncertainty <= max_unc, f"uncertainty={uncertainty:.2f} max={max_unc:.2f}")
    try:
        rr = float(vr.get("rr") or 0.0)
    except (TypeError, ValueError):
        rr = 0.0
    if rr <= 0:
        entry_q = _f(quote.get("ask")) if side == "BUY" else _f(quote.get("bid"))
        if entry_q > 0 and sl > 0 and abs(entry_q - sl) > 0 and tp > 0:
            rr = abs(tp - entry_q) / abs(entry_q - sl)
    add_check("min_rr", rr >= min_rr, f"rr={rr:.2f} min={min_rr:.2f}")
    vma = risk_limits.get("vote_min_alignment")
    if vma is not None:
        try:
            vma_f = float(vma)
        except (TypeError, ValueError):
            vma_f = None
        if vma_f is not None:
            align = vote_alignment(verdict)
            ok_align = align is None or align >= vma_f
            add_check("vote_alignment", ok_align,
                      f"alignment={align if align is not None else 'n/a'} min={vma_f:.2f}")

    # dedupe per symbol: count own positions + tracked opens for this symbol.
    max_per_symbol = int(_f(live_cfg.get("max_positions_per_symbol"), 1) or 1)
    own_sym = [p for p in (positions_own or []) if str(p.get("symbol") or "") == symbol]
    tracked_sym = [t for t in (tracked_open or [])
                   if str(t.get("symbol") or "") == symbol and _f(t.get("volume") or t.get("lot"), 0.0) > 0]
    own_tickets = {p.get("ticket") for p in own_sym if p.get("ticket") is not None}
    for t in tracked_sym:
        if t.get("ticket") is not None and t.get("ticket") in own_tickets:
            continue
        own_sym.append({"ticket": t.get("ticket"), "symbol": symbol})
    add_check("one_position_per_symbol", len(own_sym) < max_per_symbol,
              f"own_symbol_positions={len(own_sym)} limit={max_per_symbol}")

    # daily trade cap (live auto counts its own opened trades today)
    day = perf_day or {}
    trades_today = int(_f(day.get("trades"), 0))
    max_daily_trades = int(_f(live_cfg.get("max_daily_trades"), _f(risk_limits.get("max_daily_trades"), 10)))
    add_check("max_daily_trades", trades_today < max_daily_trades,
              f"trades_today={trades_today} limit={max_daily_trades}")

    # sizing from the real broker equity
    target_equity_usc = _f(live_cfg.get("target_equity_usc"), 0.0)
    equity = _f(account.get("equity"), _f(account.get("balance")))
    add_check("target_equity_reached", not (target_equity_usc > 0 and equity >= target_equity_usc),
              f"equity={equity:.2f} target={target_equity_usc:.2f}")
    hard_cap = _live_hard_cap(live_cfg)
    risk_pct_cap = min(_f(live_cfg.get("max_risk_pct"), 0.5), _f(risk_limits.get("max_risk_pct"), 0.5), hard_cap)
    sizing = size_live_volume(verdict, account=account, quote=quote, symbol_cfg=symbol_cfg,
                              live_cfg=live_cfg, risk_pct_cap=risk_pct_cap)
    add_check("lot_sizing", bool(sizing.get("ok")),
              sizing.get("reason") or f"volume={sizing.get('volume')} risk_target={sizing.get('risk_pct_target')}%")
    volume = _f(sizing.get("volume"), 0.0)
    order = {"symbol": symbol, "side": side, "volume": volume, "sl": sl, "tp": tp}
    # Effective live config: risk % capped by config, evolution genome and hard cap 1%.
    eff_live_cfg = dict(live_cfg or {})
    eff_live_cfg["max_risk_pct"] = min(_f(live_cfg.get("max_risk_pct"), 0.5), risk_pct_cap, hard_cap)
    eff_live_cfg["hard_max_risk_pct"] = hard_cap
    base = evaluate_live_order(
        order, account=account, positions=positions_own, quote=quote,
        day_state=day_state, live_cfg=eff_live_cfg, symbol_cfg=symbol_cfg)
    checks.extend(base.get("checks") or [])
    for r in base.get("reasons") or []:
        if r not in reasons:
            reasons.append(r)
    return {
        "approved": not reasons,
        "reasons": reasons,
        "checks": checks,
        "order": order,
        "volume": volume,
        "sizing": sizing,
        "entry": base.get("entry"),
        "risk_pct": base.get("risk_pct"),
        "rr": base.get("rr"),
        "base_gates": base,
        "effective_max_risk_pct": eff_live_cfg["max_risk_pct"],
    }


# ------------------------------------------------------------ deal history
def summarize_deals_for_position(deals: List[Dict[str, Any]], ticket: Any) -> Optional[Dict[str, Any]]:
    """Aggregate MT5 deal history rows for a position ticket.

    Returns ``{"pnl", "exit", "entry", "closed_ts", "volume"}`` when a closing
    deal is found, else ``None``.
    """
    if not deals:
        return None
    try:
        tid = int(ticket)
    except (TypeError, ValueError):
        return None
    rows = []
    for d in deals:
        if not isinstance(d, dict):
            continue
        pid = d.get("position_id", d.get("position"))
        try:
            pid_i = int(pid) if pid is not None else None
        except (TypeError, ValueError):
            pid_i = None
        if pid_i == tid or (d.get("ticket") is not None and int(_f(d.get("ticket"))) == tid):
            rows.append(d)
    if not rows:
        return None
    closing = [d for d in rows if int(_f(d.get("entry"), 0)) in (1, 3) or str(d.get("entry")).upper() in ("OUT", "OUT_BY")]
    if not closing:
        # Some mock/broker rows only expose profit on the closing row.
        closing = [d for d in rows if abs(_f(d.get("profit"), 0.0)) > 0 or _f(d.get("price"), 0.0) > 0]
        if len(rows) <= 1:
            return None
        closing = closing[-1:]
    last = closing[-1]
    pnl = sum(_f(d.get("profit"), 0.0) + _f(d.get("swap"), 0.0)
              + _f(d.get("commission"), 0.0) + _f(d.get("fee"), 0.0) for d in rows)
    exit_price = _f(last.get("price"), 0.0)
    open_rows = [d for d in rows if int(_f(d.get("entry"), 0)) == 0]
    entry_price = _f(open_rows[0].get("price"), 0.0) if open_rows else 0.0
    closed_ts = _f(last.get("time"), 0.0)
    volume = sum(_f(d.get("volume"), 0.0) for d in open_rows) if open_rows else _f(last.get("volume"), 0.0)
    return {"pnl": round(pnl, 4), "exit": exit_price, "entry": entry_price,
            "closed_ts": closed_ts, "volume": volume, "deals": len(rows)}
