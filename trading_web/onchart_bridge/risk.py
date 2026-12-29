"""Deterministic hard risk caps & lot sizing (the Risk Manager's veto power).

This module has NO LLM dependency: its rules are the final authority.  An
optional LLM risk review can add a veto, but can never override a deterministic
veto or raise a hard cap.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional


def _f(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _round_step_down(value: float, step: float) -> float:
    if step <= 0:
        return value
    n = math.floor((value + 1e-12) / step)
    return round(n * step, 8)


def calc_lot(
    equity: float,
    risk_pct: float,
    sl_distance: float,
    snapshot: Dict[str, Any],
    rcfg: Dict[str, Any],
) -> Dict[str, Any]:
    """Risk-based lot sizing with broker metadata from the snapshot when present."""
    acct = snapshot.get("account") or {}
    if not isinstance(acct, dict):
        acct = {}
    symbol_info = snapshot.get("symbol_info") if isinstance(snapshot.get("symbol_info"), dict) else {}
    min_lot = _f(rcfg.get("min_lot", 0.01), 0.01)
    min_target_lot = _f(rcfg.get("min_target_lot", 0.0), 0.0)
    lot_step = _f(rcfg.get("lot_step", 0.01), 0.01)
    max_lot = _f(rcfg.get("max_lot", 1.0), 1.0)
    hard_max_risk_pct = _f(rcfg.get("hard_max_risk_pct", 1.0), 1.0)

    # broker lot constraints (EA snapshot) override config minimums upward only
    for src in (acct, symbol_info):
        if _f(src.get("lot_min")) > 0:
            min_lot = max(min_lot, _f(src.get("lot_min")))
        if _f(src.get("lot_step")) > 0:
            lot_step = _f(src.get("lot_step"))
    if _f(acct.get("lot_max")) > 0:
        max_lot = min(max_lot, _f(acct.get("lot_max")))
    max_lot = max(max_lot, min_lot)

    out = {"lot": 0.0, "risk_amount": 0.0, "effective_risk_pct": 0.0,
           "loss_per_lot": 0.0, "viable": False, "reason": ""}
    if equity <= 0 or risk_pct <= 0 or sl_distance <= 0:
        out["reason"] = "invalid_inputs"
        return out

    tick_value = _f(acct.get("tick_value"))
    tick_size = _f(acct.get("tick_size"))
    contract_size = _f(acct.get("contract_size"))
    if tick_value > 0 and tick_size > 0:
        loss_per_lot = sl_distance * (tick_value / tick_size)
    elif contract_size > 0:
        loss_per_lot = sl_distance * contract_size
    else:
        out["reason"] = "no_instrument_metadata"
        return out
    if loss_per_lot <= 0:
        out["reason"] = "zero_loss_per_lot"
        return out
    out["loss_per_lot"] = round(loss_per_lot, 6)

    risk_amount = equity * risk_pct / 100.0
    raw_lot = risk_amount / loss_per_lot
    lot = _round_step_down(min(raw_lot, max_lot), lot_step)
    promoted_to_min_target = False
    if min_target_lot > 0:
        if min_target_lot > max_lot + 1e-9:
            out["reason"] = "min_target_lot_exceeds_max_volume"
            out["lot"] = 0.0
            return out
        if lot < min_target_lot - 1e-9:
            min_target_loss = min_target_lot * loss_per_lot
            risk_pct_at_min = (min_target_loss / equity * 100.0) if equity > 0 else 999.0
            if risk_pct_at_min <= hard_max_risk_pct + 1e-9:
                lot = _round_step_down(min_target_lot, lot_step)
                if lot < min_target_lot - 1e-9:
                    lot = round(min_target_lot, 8)
                promoted_to_min_target = True
            else:
                out["reason"] = "min_target_lot_exceeds_hard_risk"
                out["lot"] = 0.0
                out["effective_risk_pct"] = round(risk_pct_at_min, 4)
                return out
    elif lot < min_lot:
        # fall back to broker minimum, but only if it respects the hard risk cap
        min_loss = min_lot * loss_per_lot
        if equity > 0 and (min_loss / equity * 100.0) <= hard_max_risk_pct + 1e-9:
            lot = min_lot
        else:
            out["reason"] = "min_lot_exceeds_hard_risk_cap"
            out["lot"] = 0.0
            return out
    lot = _round_step_down(lot, lot_step)
    if min_target_lot > 0 and lot < min_target_lot - 1e-9:
        lot = round(min_target_lot, 8)
    elif lot < min_lot:
        lot = min_lot
    if lot <= 0:
        out["reason"] = "lot_zero"
        return out

    eff_risk = lot * loss_per_lot / equity * 100.0
    if eff_risk > hard_max_risk_pct + 1e-9:
        out["reason"] = "hard_risk_cap_exceeded"
        out["lot"] = 0.0
        out["effective_risk_pct"] = round(eff_risk, 4)
        return out
    out.update({
        "lot": round(lot, 8),
        "risk_amount": round(lot * loss_per_lot, 4),
        "effective_risk_pct": round(eff_risk, 4),
        "viable": True,
    })
    if promoted_to_min_target:
        out["promoted_to_min_target"] = True
    return out


def evaluate_risk(
    proposal: Dict[str, Any],
    snapshot: Dict[str, Any],
    features: Dict[str, Any],
    rcfg: Dict[str, Any],
    votes: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Apply deterministic hard caps. Returns a risk report and mutates *proposal*
    fields (action, side, entry, sl, tp, lot, risk_pct, abstain) in place."""
    acct = snapshot.get("account") or {}
    risk_state = snapshot.get("risk") or {}
    positions = snapshot.get("positions") or []
    if not isinstance(positions, list):
        positions = []
    symbol = str(snapshot.get("symbol", ""))
    market_symbol = snapshot.get("market") or {}
    point = _f(market_symbol.get("point"), 0.01) or 0.01
    bid = _f(market_symbol.get("bid"))
    ask = _f(market_symbol.get("ask"))
    spread_points = _f(market_symbol.get("spread_points"), _f(risk_state.get("spread_points")))
    atr = _f(features.get("atr14"))
    equity = _f(acct.get("equity"), _f(acct.get("balance")))

    max_risk_pct = _f(rcfg.get("max_risk_pct", 0.5), 0.5)
    hard_max_risk_pct = _f(rcfg.get("hard_max_risk_pct", 1.0), 1.0)
    daily_loss_stop_pct = _f(rcfg.get("daily_loss_stop_pct", 3.0), 3.0)
    max_positions = int(_f(rcfg.get("max_positions", 2), 2))
    max_spread_points = _f(rcfg.get("max_spread_points", 60), 60)
    max_daily_trades = int(_f(rcfg.get("max_daily_trades", 10), 10))
    min_confidence = _f(rcfg.get("min_confidence", 0.55), 0.55)
    max_uncertainty = _f(rcfg.get("max_uncertainty", 0.6), 0.6)
    min_rr = _f(rcfg.get("min_rr", 1.5), 1.5)
    min_sl_atr = _f(rcfg.get("min_sl_atr", 1.0), 1.0)
    max_sl_atr = _f(rcfg.get("max_sl_atr", 3.5), 3.5)
    default_sl_atr = _f(rcfg.get("default_sl_atr", 1.5), 1.5)
    default_rr = _f(rcfg.get("default_rr", 2.0), 2.0)

    action = str(proposal.get("action", "WAIT"))
    side = str(proposal.get("side", "NONE"))
    entry = _f(proposal.get("entry"))
    sl = _f(proposal.get("sl"))
    tp = _f(proposal.get("tp"))
    risk_pct = _f(proposal.get("risk_pct"))
    confidence = _f(proposal.get("confidence"))
    uncertainty = _f(proposal.get("uncertainty"))
    abstain = bool(proposal.get("abstain", False))

    daily_loss_pct = _f(risk_state.get("daily_loss_pct"))
    open_positions = int(_f(risk_state.get("open_positions"), len(positions)))
    trades_today = int(_f(risk_state.get("trades_today")))

    checks: List[Dict[str, Any]] = []
    veto_reasons: List[str] = []
    caps: List[str] = []

    def check(name: str, passed: bool, detail: str = "", block_entry: bool = True) -> bool:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})
        if not passed and block_entry:
            veto_reasons.append(f"{name}: {detail}" if detail else name)
        return passed

    # ---- global account guards (always reported; block NEW entries only) ----
    check("equity_positive", equity > 0, f"equity={equity:.2f}")
    check("daily_loss_stop", daily_loss_pct < daily_loss_stop_pct,
          f"daily_loss_pct={daily_loss_pct:.2f}% limit={daily_loss_stop_pct:.2f}%")
    check("spread_filter", spread_points <= max_spread_points,
          f"spread={spread_points:.1f}pts limit={max_spread_points:.1f}pts")
    check("max_positions", open_positions < max_positions,
          f"open={open_positions} limit={max_positions}")
    check("max_daily_trades", trades_today < max_daily_trades,
          f"trades_today={trades_today} limit={max_daily_trades}")

    report: Dict[str, Any] = {
        "approved": True, "veto": False, "veto_reasons": [], "checks": checks,
        "caps_applied": caps, "risk_pct": 0.0, "lot": 0.0, "rr": 0.0,
        "risk_amount": 0.0, "effective_risk_pct": 0.0,
        "llm_veto": False, "llm_reasons": [], "llm_notes": "",
    }

    if action not in ("BUY", "SELL"):
        # HOLD / CLOSE / WAIT never open new risk → allowed even when gates tripped.
        report["veto"] = False
        report["approved"] = True
        report["veto_reasons"] = []
        report["risk_pct"] = 0.0
        report["lot"] = 0.0
        proposal["lot"] = 0.0
        proposal["risk_pct"] = 0.0
        return report

    # ---- entry-specific checks ----
    if abstain:
        veto_reasons.append("abstain: council abstained")
    check("confidence", confidence >= min_confidence,
          f"confidence={confidence:.2f} min={min_confidence:.2f}", block_entry=False)
    if confidence < min_confidence:
        veto_reasons.append(f"low_confidence: confidence={confidence:.2f} min={min_confidence:.2f}")
    check("uncertainty", uncertainty <= max_uncertainty,
          f"uncertainty={uncertainty:.2f} max={max_uncertainty:.2f}", block_entry=False)
    if uncertainty > max_uncertainty:
        veto_reasons.append(f"high_uncertainty: uncertainty={uncertainty:.2f} max={max_uncertainty:.2f}")

    # council agreement
    if votes:
        bull = _f(votes.get("bull"))
        bear = _f(votes.get("bear"))
        neutral = _f(votes.get("neutral"))
        check("council_conflict", not (bull >= 0.30 and bear >= 0.30 and abs(bull - bear) < 0.20),
              f"bull={bull:.2f} bear={bear:.2f} neutral={neutral:.2f}", block_entry=False)
        if bull >= 0.30 and bear >= 0.30 and abs(bull - bear) < 0.20:
            veto_reasons.append(f"council_conflict: bull={bull:.2f} bear={bear:.2f}")
        if action == "BUY" and bear > bull:
            veto_reasons.append(f"council_opposes: bear({bear:.2f}) > bull({bull:.2f})")
        if action == "SELL" and bull > bear:
            veto_reasons.append(f"council_opposes: bull({bull:.2f}) > bear({bear:.2f})")
        alignment = round((bull - bear) if action == "BUY" else (bear - bull), 4)
        votes["agent_alignment"] = alignment
        # Optional genome gate: require votes to align with the trade side.
        if rcfg.get("vote_min_alignment") is not None:
            try:
                min_align = float(rcfg.get("vote_min_alignment"))
            except (TypeError, ValueError):
                min_align = None
            if min_align is not None:
                check("vote_alignment", alignment >= min_align,
                      f"alignment={alignment:.2f} min={min_align:.2f}", block_entry=False)
                if alignment < min_align:
                    veto_reasons.append(f"low_vote_alignment: alignment={alignment:.2f} min={min_align:.2f}")

    # ---- SL / TP geometry & ATR bounds ----
    ref_price = ask if action == "BUY" else bid
    if ref_price <= 0:
        ref_price = entry
    if ref_price <= 0:
        veto_reasons.append("no_market_price: bid/ask missing")
    if atr <= 0:
        veto_reasons.append("no_atr: insufficient bars for ATR14")
        atr = 0.0
    direction = 1.0 if action == "BUY" else -1.0

    if entry <= 0 or (atr > 0 and abs(entry - ref_price) > _f(rcfg.get("max_entry_atr", 1.5), 1.5) * atr):
        entry = ref_price
        caps.append("entry_snapped_to_market")
    if entry <= 0:
        entry = ref_price

    if atr > 0:
        dist = abs(entry - sl) if sl > 0 else default_sl_atr * atr
        if sl <= 0:
            caps.append("sl_defaulted_to_atr")
        lo = min_sl_atr * atr
        hi = max_sl_atr * atr
        if dist < lo:
            dist = lo
            caps.append("sl_min_atr_clamp")
        elif dist > hi:
            dist = hi
            caps.append("sl_max_atr_clamp")
        # enforce orientation
        if sl > 0 and ((action == "BUY" and sl >= entry) or (action == "SELL" and sl <= entry)):
            caps.append("sl_orientation_fixed")
        sl = round(entry - direction * dist, 6)
        # TP: keep orientation, enforce min RR
        rr_target = max(min_rr, _f(rcfg.get("min_rr", 1.5), 1.5))
        tp_dist = abs(tp - entry) if tp > 0 else 0.0
        if tp <= 0 or (action == "BUY" and tp <= entry) or (action == "SELL" and tp >= entry):
            tp_dist = max(rr_target * dist, default_rr * dist)
            caps.append("tp_defaulted_to_rr")
        elif tp_dist < rr_target * dist:
            tp_dist = rr_target * dist
            caps.append("tp_rr_clamped")
        tp = round(entry + direction * tp_dist, 6)
        rr = tp_dist / dist if dist > 0 else 0.0
    else:
        rr = 0.0
        if not (entry > 0 and ((action == "BUY" and sl > 0 and sl < entry and tp > entry) or
                               (action == "SELL" and sl > 0 and sl > entry and tp < entry))):
            veto_reasons.append("invalid_levels: SL/TP geometry invalid without ATR")

    # ---- risk % and lot ----
    if risk_pct <= 0:
        risk_pct = max_risk_pct
        caps.append("risk_pct_defaulted")
    if risk_pct > hard_max_risk_pct:
        veto_reasons.append(f"risk_above_hard_cap: {risk_pct:.3f}% > {hard_max_risk_pct:.3f}%")
    elif risk_pct > max_risk_pct:
        risk_pct = max_risk_pct
        caps.append("risk_pct_clamped_to_max")

    sl_distance = abs(entry - sl)
    sizing = calc_lot(equity, risk_pct, sl_distance, snapshot, rcfg)
    if not sizing["viable"]:
        veto_reasons.append(f"lot_sizing: {sizing['reason']}")
        lot = 0.0
        risk_amount = 0.0
        eff_risk = 0.0
    else:
        lot = sizing["lot"]
        risk_amount = sizing["risk_amount"]
        eff_risk = sizing["effective_risk_pct"]
        if eff_risk > hard_max_risk_pct + 1e-9:
            veto_reasons.append(f"effective_risk_cap: {eff_risk:.3f}% > {hard_max_risk_pct:.3f}%")
        if lot >= _f(rcfg.get("max_lot", 1.0), 1.0) - 1e-9:
            caps.append("lot_capped_at_max")

    # ---- finalize ----
    veto = bool(veto_reasons)
    report.update({
        "veto": veto,
        "approved": not veto,
        "veto_reasons": veto_reasons,
        "risk_pct": round(min(risk_pct, hard_max_risk_pct), 4),
        "lot": lot,
        "rr": round(rr, 3),
        "risk_amount": risk_amount,
        "effective_risk_pct": eff_risk,
        "sl_distance": round(sl_distance, 6),
        "atr": round(atr, 6),
        "sl_atr": round(sl_distance / atr, 4) if atr > 0 else 0.0,
    })
    proposal["entry"] = round(entry, 6)
    proposal["sl"] = round(sl, 6)
    proposal["tp"] = round(tp, 6)
    proposal["lot"] = lot
    proposal["risk_pct"] = report["risk_pct"] if not veto else 0.0
    if veto:
        report["approved"] = False
        proposal["original_action"] = action
        proposal["action"] = "WAIT"
        proposal["side"] = "NONE"
        proposal["abstain"] = True
        proposal["lot"] = 0.0
        proposal["risk_pct"] = 0.0
        report["lot"] = 0.0
    return report


def apply_llm_risk_review(report: Dict[str, Any], proposal: Dict[str, Any], llm_review: Optional[Dict[str, Any]]) -> None:
    """Merge an optional LLM Risk Manager review into the deterministic report.

    The LLM may only ADD a veto; it can never clear a deterministic veto.
    """
    if not llm_review:
        return
    report["llm_notes"] = str(llm_review.get("notes", "") or "")[:300]
    reasons = llm_review.get("reasons") or []
    if llm_review.get("veto"):
        report["llm_veto"] = True
        report["llm_reasons"] = list(reasons)
        was_entry = proposal.get("action") in ("BUY", "SELL")
        report["veto"] = True
        report["approved"] = False
        for r in reasons:
            msg = f"risk_manager_llm: {r}"
            if msg not in report["veto_reasons"]:
                report["veto_reasons"].append(msg)
        if was_entry:
            proposal["original_action"] = proposal.get("action")
            proposal["action"] = "WAIT"
            proposal["side"] = "NONE"
            proposal["abstain"] = True
            proposal["lot"] = 0.0
            proposal["risk_pct"] = 0.0
            report["lot"] = 0.0
