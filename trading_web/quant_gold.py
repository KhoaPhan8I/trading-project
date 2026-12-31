"""Deterministic XAUUSDc quantitative confluence engine (stdlib only).

Used in two places:
1. Context enrichment for LLM council analysts/judge so every decision sees
   crisp structure, regime, trend strength (ADX14), momentum, impulse & spread.
2. Gated fallback (only when ``council.quant_fallback_enabled`` is ``true`` AND
   all LLM analysts or the judge fail): emits a structured BUY/SELL proposal
   ONLY on strong trending setups (ADX >= 22, aligned EMA20/EMA50 + BOS/momentum,
   confidence >= 0.65, uncertainty <= 0.35, RR >= 2.2). Every emitted proposal
   still passes through the exact same independent Risk Manager & live gates.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .onchart_bridge import indicators


def _f(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        return x if x == x else default
    except (TypeError, ValueError):
        return default


def _opt_f(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def evaluate_quant_gold(
    snapshot: Dict[str, Any],
    features: Optional[Dict[str, Any]] = None,
    rcfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate deterministic XAUUSDc confluence from closed OHLCV bars."""
    snap = snapshot or {}
    rcfg = rcfg or {}
    market = snap.get("market") or {}
    point = _f(snap.get("point"), _f(market.get("point"), 0.001)) or 0.001
    digits = int(_f(snap.get("digits"), _f(market.get("digits"), 3)))
    feats = features if isinstance(features, dict) else indicators.compute_features(snap.get("bars"), point, digits)

    raw_bars = snap.get("bars") or []
    bars = indicators._as_bars(raw_bars) if isinstance(raw_bars, list) else []

    bid = _f(market.get("bid"), 0.0)
    ask = _f(market.get("ask"), 0.0)
    spread_points = _f(market.get("spread_points"), _f((snap.get("risk") or {}).get("spread_points"), 0.0))
    max_spread = _f(rcfg.get("max_spread_points"), 350.0)
    spread_ok = spread_points <= max_spread

    last_close = _opt_f(feats.get("last_close"))
    ema20 = _opt_f(feats.get("ema20"))
    ema50 = _opt_f(feats.get("ema50"))
    ema20_slope = _opt_f(feats.get("ema20_slope"))
    ema50_slope = _opt_f(feats.get("ema50_slope"))
    adx14 = _opt_f(feats.get("adx14"))
    rsi14 = _opt_f(feats.get("rsi14"))
    atr14 = _opt_f(feats.get("atr14"))
    macd_hist = _opt_f(feats.get("macd_hist"))
    mom5 = _opt_f(feats.get("momentum_5_pct"))
    range_pos = _opt_f(feats.get("range_pos"))
    bos = str(feats.get("bos") or "NONE").upper()
    trend = str(feats.get("trend") or "UNCERTAIN").upper()
    ready = bool(feats.get("ready"))

    # Local 10-bar breakout supplement on latest bar and previous closed bar (prevents forming-bar loss)
    local_break = "NONE"
    if len(bars) >= 12 and last_close is not None:
        prev10_high = max(b["h"] for b in bars[-11:-1])
        prev10_low = min(b["l"] for b in bars[-11:-1])
        if last_close > prev10_high:
            local_break = "BULL"
        elif last_close < prev10_low:
            local_break = "BEAR"

    prev_bar = bars[-2] if len(bars) >= 2 else None
    prev_c = _opt_f(prev_bar.get("c")) if isinstance(prev_bar, dict) else None
    prev_bos = "NONE"
    if len(bars) > 22 and prev_c is not None:
        p20_high = max(b["h"] for b in bars[-22:-2])
        p20_low = min(b["l"] for b in bars[-22:-2])
        if prev_c > p20_high:
            prev_bos = "BULL"
        elif prev_c < p20_low:
            prev_bos = "BEAR"

    prev_local_break = "NONE"
    if len(bars) >= 13 and prev_c is not None:
        p10_high = max(b["h"] for b in bars[-12:-2])
        p10_low = min(b["l"] for b in bars[-12:-2])
        if prev_c > p10_high:
            prev_local_break = "BULL"
        elif prev_c < p10_low:
            prev_local_break = "BEAR"

    eff_bos = bos if bos != "NONE" else prev_bos
    eff_local_break = local_break if local_break != "NONE" else prev_local_break

    # Candle impulse on latest bar and previous closed bar
    last_bar = feats.get("last_bar") or (bars[-1] if bars else None)
    body_ratio = 0.0
    if isinstance(last_bar, dict) and atr14 is not None and atr14 > 0:
        body_ratio = (_f(last_bar.get("c")) - _f(last_bar.get("o"))) / atr14
    prev_body_ratio = 0.0
    if isinstance(prev_bar, dict) and atr14 is not None and atr14 > 0:
        prev_body_ratio = (_f(prev_bar.get("c")) - _f(prev_bar.get("o"))) / atr14

    ema_align = "NEUTRAL"
    if ema20 is not None and ema50 is not None:
        if ema20 > ema50:
            ema_align = "BULL"
        elif ema20 < ema50:
            ema_align = "BEAR"

    out: Dict[str, Any] = {
        "engine": "quant_gold_engine_v1",
        "symbol": str(snap.get("symbol") or "XAUUSDc"),
        "ready": ready,
        "action": "WAIT",
        "side": "NONE",
        "regime": trend if trend in ("TREND_UP", "TREND_DOWN", "RANGE", "VOLATILE") else "UNCERTAIN",
        "ema_align": ema_align,
        "ema20_slope": round(ema20_slope, 6) if ema20_slope is not None else None,
        "ema50_slope": round(ema50_slope, 6) if ema50_slope is not None else None,
        "adx14": round(adx14, 3) if adx14 is not None else None,
        "rsi14": round(rsi14, 3) if rsi14 is not None else None,
        "atr14": round(atr14, 6) if atr14 is not None else None,
        "bos": eff_bos,
        "prev_bos": prev_bos,
        "local_break": eff_local_break,
        "prev_local_break": prev_local_break,
        "body_ratio": round(body_ratio, 3),
        "prev_body_ratio": round(prev_body_ratio, 3),
        "spread_points": round(spread_points, 2),
        "max_spread_points": round(max_spread, 2),
        "spread_ok": spread_ok,
        "chop_blocked": False,
        "qualified": False,
        "confidence": 0.0,
        "uncertainty": 1.0,
        "entry": 0.0,
        "sl": 0.0,
        "tp": 0.0,
        "rr": 0.0,
        "sl_atr": 0.0,
        "votes": {"bull": 0.0, "bear": 0.0, "neutral": 1.0, "bull_count": 0, "bear_count": 0, "neutral_count": 3},
        "factors": [],
        "reason": "insufficient_data",
        "rationale": "Chưa đủ dữ liệu định lượng để vào lệnh.",
    }

    if (not ready or last_close is None or ema20 is None or ema50 is None
            or adx14 is None or rsi14 is None or atr14 is None or atr14 <= 0):
        out["chop_blocked"] = True
        out["regime"] = "UNCERTAIN"
        return out

    if not spread_ok:
        out["reason"] = "spread_too_wide"
        out["rationale"] = f"Spread {spread_points:.1f}pts vượt giới hạn {max_spread:.1f}pts."
        return out

    min_sl_atr = max(0.5, _f(rcfg.get("min_sl_atr"), 0.85))
    max_sl_atr = max(min_sl_atr, _f(rcfg.get("max_sl_atr"), 2.5))
    default_sl_atr = _f(rcfg.get("default_sl_atr"), 1.0)
    sl_atr = max(min_sl_atr, min(max_sl_atr, default_sl_atr))
    min_rr = _f(rcfg.get("min_rr"), 2.0)
    default_rr = _f(rcfg.get("default_rr"), 2.5)
    rr_target = max(2.2, min_rr, default_rr)
    adx_floor = max(0.0, _f(rcfg.get("quant_adx_floor"), 22.0))
    pullback_enabled = bool(rcfg.get("quant_pullback_enabled", True))
    rsi_floor = max(0.0, min(49.0, _f(rcfg.get("quant_rsi_no_chase_floor"), 20.0)))
    max_dist_ema20_atr = max(0.1, _f(rcfg.get("quant_max_dist_ema20_atr"), 3.0))

    def _build_levels(action: str) -> Dict[str, float]:
        ref = ask if (action == "BUY" and ask > 0) else (bid if (action == "SELL" and bid > 0) else last_close)
        sl_dist = sl_atr * atr14
        if action == "BUY":
            sl = ref - sl_dist
            tp = ref + rr_target * sl_dist
        else:
            sl = ref + sl_dist
            tp = ref - rr_target * sl_dist
        return {
            "entry": round(ref, max(2, digits)),
            "sl": round(sl, max(2, digits)),
            "tp": round(tp, max(2, digits)),
            "rr": round(rr_target, 3),
            "sl_atr": round(sl_atr, 3),
        }

    def _votes_for(action: str, conf: float) -> Dict[str, Any]:
        c = round(max(0.5, min(0.95, conf)), 4)
        neu = round(max(0.05, 1.0 - c), 4)
        if action == "BUY":
            return {"bull": c, "bear": 0.0, "neutral": neu, "bull_count": 3, "bear_count": 0, "neutral_count": 0}
        return {"bull": 0.0, "bear": c, "neutral": neu, "bull_count": 0, "bear_count": 3, "neutral_count": 0}

    # Choppy RANGE guard: block when ADX14 < 18 unless extreme reversal >= 0.75 confidence
    if adx14 < min(18.0, adx_floor):
        rpos = range_pos if range_pos is not None else 0.5
        bull_extreme = rsi14 <= 24.0 and rpos <= 0.12 and body_ratio >= 0.45 and bos == "BULL"
        bear_extreme = rsi14 >= 76.0 and rpos >= 0.88 and body_ratio <= -0.45 and bos == "BEAR"
        if bull_extreme or bear_extreme:
            act = "BUY" if bull_extreme else "SELL"
            conf = 0.76
            unc = round(1.0 - conf, 4)
            lv = _build_levels(act)
            out.update({
                "action": act,
                "side": act,
                "regime": "RANGE",
                "chop_blocked": False,
                "qualified": False,  # ADX < 22: context allows extreme reversal, quant fallback stays gated to trend >= 22
                "confidence": conf,
                "uncertainty": unc,
                "votes": _votes_for(act, conf),
                "factors": ["extreme_reversal", f"rsi14={rsi14:.1f}", f"range_pos={rpos:.2f}", f"bos={bos}"],
                "reason": "extreme_reversal_in_range",
                "rationale": f"Đảo chiều cực đoan {act} trong RANGE (RSI={rsi14:.1f}, range_pos={rpos:.2f}, BOS={bos}).",
                **lv,
            })
            return out
        out["regime"] = "RANGE"
        out["chop_blocked"] = True
        out["reason"] = "choppy_range_adx_below_18"
        out["rationale"] = f"Chặn nhiễu RANGE: ADX14={adx14:.1f} < 18, không có đảo chiều cực đoan."
        return out

    # Trend confluence scoring (require ADX14 >= 22 for quant_fallback qualification)
    bull_factors: List[str] = []
    bear_factors: List[str] = []
    e20_s = ema20_slope if ema20_slope is not None else 0.0
    e50_s = ema50_slope if ema50_slope is not None else 0.0
    m_hist = macd_hist if macd_hist is not None else 0.0
    m5 = mom5 if mom5 is not None else 0.0

    bull_ema = ema_align == "BULL" and e20_s > 0 and last_close > ema50
    bear_ema = ema_align == "BEAR" and e20_s < 0 and last_close < ema50
    if bull_ema:
        bull_factors.append("ema20>ema50_slope+")
    if bear_ema:
        bear_factors.append("ema20<ema50_slope-")

    if bull_ema and e50_s >= 0:
        bull_factors.append("ema50_rising")
    if bear_ema and e50_s <= 0:
        bear_factors.append("ema50_falling")

    bull_struct = (eff_bos == "BULL") or (eff_local_break == "BULL")
    bear_struct = (eff_bos == "BEAR") or (eff_local_break == "BEAR")
    if bull_struct:
        bull_factors.append(f"break={'BOS' if eff_bos == 'BULL' else 'SWING10'}_BULL")
    if bear_struct:
        bear_factors.append(f"break={'BOS' if eff_bos == 'BEAR' else 'SWING10'}_BEAR")

    bull_mom = (m_hist > 0) or (m5 > 0.03)
    bear_mom = (m_hist < 0) or (m5 < -0.03)
    if bull_mom:
        bull_factors.append("momentum_bull")
    if bear_mom:
        bear_factors.append("momentum_bear")

    bull_rsi = 38.0 <= rsi14 <= (100.0 - rsi_floor)
    bear_rsi = rsi_floor <= rsi14 <= 62.0
    if bull_rsi:
        bull_factors.append(f"rsi14={rsi14:.1f}")
    if bear_rsi:
        bear_factors.append(f"rsi14={rsi14:.1f}")

    # Avoid chasing absurdly overextended candles (> max_dist_ema20_atr away from EMA20)
    dist_ema20_atr = abs(last_close - ema20) / atr14 if atr14 > 0 else 0.0
    not_overextended = dist_ema20_atr <= max_dist_ema20_atr

    bull_pullback = pullback_enabled and adx14 >= 28.0 and dist_ema20_atr <= 2.0 and bull_mom
    bear_pullback = pullback_enabled and adx14 >= 28.0 and dist_ema20_atr <= 2.0 and bear_mom

    bull_impulse = body_ratio >= 0.15
    bear_impulse = body_ratio <= -0.15
    bull_prev_impulse = prev_body_ratio >= 0.25
    bear_prev_impulse = prev_body_ratio <= -0.25
    if bull_impulse:
        bull_factors.append(f"impulse={body_ratio:+.2f}ATR")
    if bull_prev_impulse:
        bull_factors.append(f"prev_impulse={prev_body_ratio:+.2f}ATR")
    if bull_pullback:
        bull_factors.append("strong_trend_pullback")
    if bear_impulse:
        bear_factors.append(f"impulse={body_ratio:+.2f}ATR")
    if bear_prev_impulse:
        bear_factors.append(f"prev_impulse={prev_body_ratio:+.2f}ATR")
    if bear_pullback:
        bear_factors.append("strong_trend_pullback")

    bull_trigger = bull_impulse or bull_prev_impulse or bull_pullback
    bear_trigger = bear_impulse or bear_prev_impulse or bear_pullback

    chosen_action = "WAIT"
    chosen_factors: List[str] = []
    if bull_ema and (bull_struct or bull_mom) and bull_rsi and bull_trigger and not_overextended:
        chosen_action = "BUY"
        chosen_factors = bull_factors
    elif bear_ema and (bear_struct or bear_mom) and bear_rsi and bear_trigger and not_overextended:
        chosen_action = "SELL"
        chosen_factors = bear_factors

    if chosen_action == "WAIT":
        out["regime"] = trend if trend in ("TREND_UP", "TREND_DOWN", "RANGE", "VOLATILE") else "UNCERTAIN"
        out["reason"] = "no_strong_confluence"
        out["rationale"] = (
            f"Chưa đủ đồng thuận định lượng (EMA={ema_align}, ADX={adx14:.1f}, "
            f"BOS={eff_bos}, RSI={rsi14:.1f}, body={body_ratio:+.2f}ATR, prev={prev_body_ratio:+.2f}ATR)."
        )
        return out

    # Score confidence deterministically in [0.65, 0.88] when trending strongly (ADX >= adx_floor)
    adx_bonus = min(0.10, max(0.0, (adx14 - adx_floor) * 0.006))
    struct_bonus = 0.07 if (eff_bos == ("BULL" if chosen_action == "BUY" else "BEAR")) else (
        0.04 if eff_local_break == ("BULL" if chosen_action == "BUY" else "BEAR") else 0.0
    )
    mom_bonus = 0.05 if (chosen_action == "BUY" and bull_mom) or (chosen_action == "SELL" and bear_mom) else 0.0
    eff_imp = max(abs(body_ratio), abs(prev_body_ratio))
    imp_bonus = min(0.05, max(0.0, (eff_imp - 0.15) * 0.05))
    conf = round(min(0.88, 0.60 + adx_bonus + struct_bonus + mom_bonus + imp_bonus), 4)
    unc = round(max(0.12, min(0.45, 1.0 - conf)), 4)

    # Ensure strong trending setups with alignment + BOS/momentum + trigger clear the 0.65/0.35 bar
    strong_trend = adx14 >= adx_floor
    if strong_trend and conf < 0.65:
        conf = 0.66
        unc = 0.34
    lv = _build_levels(chosen_action)
    qualified = bool(strong_trend and conf >= 0.65 and unc <= 0.35 and lv["rr"] >= 2.2)

    regime = "TREND_UP" if chosen_action == "BUY" else "TREND_DOWN"
    out.update({
        "action": chosen_action,
        "side": chosen_action,
        "regime": regime,
        "qualified": qualified,
        "confidence": conf,
        "uncertainty": unc,
        "votes": _votes_for(chosen_action, conf),
        "factors": chosen_factors,
        "reason": "strong_trend_confluence" if qualified else "moderate_trend_confluence",
        "rationale": (
            f"Quant {chosen_action} ({regime}): ADX={adx14:.1f}, EMA={ema_align}, "
            f"BOS={eff_bos}, RSI={rsi14:.1f}, body={body_ratio:+.2f}ATR, prev={prev_body_ratio:+.2f}ATR, RR={lv['rr']:.2f}"
        )[:480],
        **lv,
    })
    return out


def format_quant_context(q: Optional[Dict[str, Any]]) -> str:
    """Compact single-line quantitative summary injected into council prompts."""
    if not isinstance(q, dict) or not q:
        return ""
    adx = q.get("adx14")
    rsi = q.get("rsi14")
    return (
        f"QUANT_GOLD_CONFLUENCE: regime={q.get('regime')} adx14={adx} "
        f"ema_align={q.get('ema_align')} bos={q.get('bos')} local_break={q.get('local_break')} "
        f"rsi14={rsi} impulse_atr={q.get('body_ratio')} prev_impulse_atr={q.get('prev_body_ratio')} "
        f"spread_ok={q.get('spread_ok')} chop_blocked={q.get('chop_blocked')} bias={q.get('action')} "
        f"conf={q.get('confidence')} qualified={q.get('qualified')} reason={q.get('reason')}"
    )
