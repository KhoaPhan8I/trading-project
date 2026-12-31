"""SMC / ICT & Multi-Timeframe (MTF) Confluence Detectors for SuperChart AGI.

Stdlib only. Extends and reuses ``trading_web.structure`` (confirmed fractal
swings, BOS/CHoCH events, supply/demand zones, ATR) without duplicating swing
or break-of-structure logic. Operates strictly on CLOSED candles (no lookahead).

Detects:
- Bullish & Bearish Fair Value Gaps (FVG) with unfilled range & mitigation state
- Bullish & Bearish Order Blocks (OB) preceding displacement + BOS/CHoCH
- Liquidity Zones (EQH, EQL, completed UTC session highs/lows) & Liquidity Sweeps
- Horizontal multi-touch Support / Resistance zones (including S/R flips)
- Multi-Timeframe (MTF) Confluence projecting HTF + LTF objects tagged with
  their source timeframe for ``ChartObjectRegistry``.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from . import structure
from .market import TF_SECONDS
from .onchart_bridge import indicators

_EPOCH_CUTOFF = 100_000_000.0


def _fallback_atr(bars: List[Dict[str, float]]) -> float:
    if not bars:
        return 1.0
    a = indicators.atr(bars, 14)
    if a is not None and a > 0:
        return float(a)
    window = bars[-min(len(bars), 20):]
    avg_range = sum(max(0.0, b["h"] - b["l"]) for b in window) / max(1, len(window))
    if avg_range > 0:
        return float(avg_range)
    return max(abs(bars[-1]["c"]) * 0.001, 1e-6)


def _r(val: Optional[float], digits: int) -> Optional[float]:
    if val is None:
        return None
    return structure._round(val, digits)


def _zones_overlap(low_a: float, high_a: float, low_b: float, high_b: float, pad: float = 0.0) -> bool:
    return min(high_a + pad, high_b + pad) >= max(low_a - pad, low_b - pad)


# --------------------------------------------------------- 1. Fair Value Gaps
def detect_fvgs(raw_bars: Any, atr_val: Optional[float] = None,
                min_gap_atr: float = 0.05, digits: int = 2,
                max_fvgs: int = 24) -> List[Dict[str, Any]]:
    """Detect Bullish and Bearish 3-candle Fair Value Gaps with unfilled range and mitigation state."""
    bars = structure._norm_bars(raw_bars)
    n = len(bars)
    if n < 3:
        return []
    atr = float(atr_val) if (atr_val is not None and atr_val > 0) else _fallback_atr(bars)
    min_gap = max(1e-9, atr * max(0.0, float(min_gap_atr)))
    fvgs: List[Dict[str, Any]] = []

    for i in range(2, n):
        b0, b1, b2 = bars[i - 2], bars[i - 1], bars[i]
        bull_gap = b2["l"] - b0["h"]
        bear_gap = b0["l"] - b2["h"]

        if bull_gap >= min_gap and b1["c"] >= b1["o"]:
            gap_low = b0["h"]
            gap_high = b2["l"]
            span = max(gap_high - gap_low, 1e-9)
            unfilled_high = gap_high
            mitigated = False
            mitigated_idx: Optional[int] = None
            mitigated_t: Optional[float] = None
            for j in range(i + 1, n):
                if bars[j]["l"] < unfilled_high:
                    unfilled_high = max(gap_low, bars[j]["l"])
                if bars[j]["l"] <= gap_low:
                    mitigated = True
                    mitigated_idx = j
                    mitigated_t = bars[j]["t"]
                    unfilled_high = gap_low
                    break
            fill_pct = round(min(1.0, max(0.0, (gap_high - unfilled_high) / span)), 4)
            body_atr = abs(b1["c"] - b1["o"]) / max(atr, 1e-9)
            gap_atr = span / max(atr, 1e-9)
            prob = min(0.92, max(0.40, 0.50 + 0.12 * min(body_atr, 2.0) + 0.10 * min(gap_atr, 1.5) - 0.15 * fill_pct))
            fvgs.append({
                "bias": "BULLISH",
                "gap_low": _r(gap_low, digits),
                "gap_high": _r(gap_high, digits),
                "unfilled_low": _r(gap_low, digits),
                "unfilled_high": _r(unfilled_high, digits),
                "midpoint": _r((gap_low + gap_high) / 2.0, digits),
                "fill_pct": fill_pct,
                "mitigated": mitigated,
                "partially_mitigated": (not mitigated) and fill_pct > 0.0,
                "state": "mitigated" if mitigated else "active",
                "start_idx": i - 2,
                "formed_idx": i,
                "t0": b0["t"],
                "t1": b2["t"],
                "formed_at_t": b2["t"],
                "mitigated_idx": mitigated_idx,
                "mitigated_t": mitigated_t,
                "probability": round(prob, 4),
                "dedup_key": f"fvg:BULLISH:{int(b2['t'])}",
            })

        elif bear_gap >= min_gap and b1["c"] <= b1["o"]:
            gap_low = b2["h"]
            gap_high = b0["l"]
            span = max(gap_high - gap_low, 1e-9)
            unfilled_low = gap_low
            mitigated = False
            mitigated_idx = None
            mitigated_t = None
            for j in range(i + 1, n):
                if bars[j]["h"] > unfilled_low:
                    unfilled_low = min(gap_high, bars[j]["h"])
                if bars[j]["h"] >= gap_high:
                    mitigated = True
                    mitigated_idx = j
                    mitigated_t = bars[j]["t"]
                    unfilled_low = gap_high
                    break
            fill_pct = round(min(1.0, max(0.0, (unfilled_low - gap_low) / span)), 4)
            body_atr = abs(b1["c"] - b1["o"]) / max(atr, 1e-9)
            gap_atr = span / max(atr, 1e-9)
            prob = min(0.92, max(0.40, 0.50 + 0.12 * min(body_atr, 2.0) + 0.10 * min(gap_atr, 1.5) - 0.15 * fill_pct))
            fvgs.append({
                "bias": "BEARISH",
                "gap_low": _r(gap_low, digits),
                "gap_high": _r(gap_high, digits),
                "unfilled_low": _r(unfilled_low, digits),
                "unfilled_high": _r(gap_high, digits),
                "midpoint": _r((gap_low + gap_high) / 2.0, digits),
                "fill_pct": fill_pct,
                "mitigated": mitigated,
                "partially_mitigated": (not mitigated) and fill_pct > 0.0,
                "state": "mitigated" if mitigated else "active",
                "start_idx": i - 2,
                "formed_idx": i,
                "t0": b0["t"],
                "t1": b2["t"],
                "formed_at_t": b2["t"],
                "mitigated_idx": mitigated_idx,
                "mitigated_t": mitigated_t,
                "probability": round(prob, 4),
                "dedup_key": f"fvg:BEARISH:{int(b2['t'])}",
            })

    if len(fvgs) > max_fvgs:
        active = [f for f in fvgs if not f["mitigated"]]
        mit = [f for f in fvgs if f["mitigated"]]
        keep = active[-max_fvgs:]
        if len(keep) < max_fvgs:
            keep = mit[-(max_fvgs - len(keep)):] + keep
        keep.sort(key=lambda x: x["formed_idx"])
        return keep
    return fvgs


# ------------------------------------------------------------ 2. Order Blocks
def detect_order_blocks(raw_bars: Any, swings: Optional[Dict[str, Any]] = None,
                        events: Optional[List[Dict[str, Any]]] = None,
                        atr_val: Optional[float] = None,
                        lookback: int = structure.LOOKBACK,
                        digits: int = 2, max_obs: int = 16) -> List[Dict[str, Any]]:
    """Detect Bullish and Bearish Order Blocks preceding displacement + BOS/CHoCH."""
    bars = structure._norm_bars(raw_bars)
    n = len(bars)
    if n < lookback * 2 + 2:
        return []
    atr = float(atr_val) if (atr_val is not None and atr_val > 0) else _fallback_atr(bars)
    sw = swings if swings is not None else structure.fractal_swings(bars, lookback)
    evs = events if events is not None else structure.detect_events(bars, sw, lookback, max_events=32)

    by_key: Dict[str, Dict[str, Any]] = {}
    for ev in evs:
        break_idx = int(ev["idx"])
        if break_idx <= 0 or break_idx >= n:
            continue
        direction = str(ev.get("dir") or "").upper()
        if direction not in ("BULL", "BEAR"):
            continue
        bias = "BULLISH" if direction == "BULL" else "BEARISH"
        swing_idx = int(ev.get("swing_idx") if ev.get("swing_idx") is not None else max(0, break_idx - 15))
        search_floor = max(0, min(swing_idx, break_idx - 1), break_idx - 25)

        ob_idx: Optional[int] = None
        for k in range(break_idx - 1, search_floor - 1, -1):
            bk = bars[k]
            if bias == "BULLISH" and bk["c"] < bk["o"]:
                ob_idx = k
                break
            if bias == "BEARISH" and bk["c"] > bk["o"]:
                ob_idx = k
                break
        if ob_idx is None:
            window_indices = list(range(search_floor, break_idx))
            if not window_indices:
                continue
            if bias == "BULLISH":
                ob_idx = min(window_indices, key=lambda idx: bars[idx]["l"])
            else:
                ob_idx = max(window_indices, key=lambda idx: bars[idx]["h"])

        ob_bar = bars[ob_idx]
        if bias == "BULLISH":
            low = ob_bar["l"]
            high = max(ob_bar["o"], ob_bar["c"])
            if high - low < atr * 0.15:
                high = max(ob_bar["h"], low + atr * 0.20)
        else:
            high = ob_bar["h"]
            low = min(ob_bar["o"], ob_bar["c"])
            if high - low < atr * 0.15:
                low = min(ob_bar["l"], high - atr * 0.20)
        if high <= low:
            continue

        # Check displacement strength + FVG presence between ob_idx and min(n - 1, break_idx + 1)
        leg_end = min(n - 1, break_idx + 1)
        max_body = max((abs(bars[m]["c"] - bars[m]["o"]) for m in range(ob_idx + 1, leg_end + 1)), default=0.0)
        disp_atr = round(max_body / max(atr, 1e-9), 3)
        has_fvg = False
        for m in range(max(2, ob_idx + 2), leg_end + 1):
            if bias == "BULLISH" and bars[m]["l"] > bars[m - 2]["h"]:
                has_fvg = True
                break
            if bias == "BEARISH" and bars[m]["h"] < bars[m - 2]["l"]:
                has_fvg = True
                break

        # Walk forward after break_idx to evaluate retests (taps) or invalidation (close through OB)
        mitigated = False
        mitigated_t: Optional[float] = None
        tapped = False
        touches = 0
        for j in range(break_idx + 1, n):
            bj = bars[j]
            if bias == "BULLISH":
                if bj["c"] < low:
                    mitigated = True
                    mitigated_t = bj["t"]
                    break
                if bj["l"] <= high:
                    tapped = True
                    touches += 1
            else:
                if bj["c"] > high:
                    mitigated = True
                    mitigated_t = bj["t"]
                    break
                if bj["h"] >= low:
                    tapped = True
                    touches += 1

        ev_kind = str(ev.get("kind") or "BOS")
        prob = 0.56 + (0.08 if ev_kind == "CHoCH" else 0.04) + (0.10 if has_fvg else 0.0) + min(0.14, disp_atr * 0.07)
        prob = round(min(0.93, max(0.45, prob)), 4)
        dkey = f"ob:{bias}:{int(ob_bar['t'])}"
        by_key[dkey] = {
            "bias": bias,
            "low": _r(low, digits),
            "high": _r(high, digits),
            "midpoint": _r((low + high) / 2.0, digits),
            "ob_idx": ob_idx,
            "break_idx": break_idx,
            "t0": ob_bar["t"],
            "t1": bars[break_idx]["t"],
            "formed_at_t": bars[break_idx]["t"],
            "structure_event": ev_kind,
            "break_level": _r(ev.get("price"), digits),
            "displacement_atr": disp_atr,
            "has_fvg": has_fvg,
            "tapped": tapped,
            "touches": touches,
            "mitigated": mitigated,
            "mitigated_t": mitigated_t,
            "state": "mitigated" if mitigated else "active",
            "probability": prob,
            "dedup_key": dkey,
        }

    obs = sorted(by_key.values(), key=lambda x: x["ob_idx"])
    if len(obs) > max_obs:
        active = [o for o in obs if not o["mitigated"]]
        mit = [o for o in obs if o["mitigated"]]
        keep = active[-max_obs:]
        if len(keep) < max_obs:
            keep = mit[-(max_obs - len(keep)):] + keep
        keep.sort(key=lambda x: x["ob_idx"])
        return keep
    return obs


# ------------------------------------------- 3. Liquidity Zones & Sweeps
def _utc_session_key(ts: float) -> Optional[Tuple[str, str]]:
    if ts < _EPOCH_CUTOFF:
        return None
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    day = dt.strftime("%Y-%m-%d")
    hr = dt.hour
    if hr < 8:
        sess = "ASIA"
    elif hr < 16:
        sess = "LONDON"
    else:
        sess = "NY"
    return (day, sess)


def _cluster_equal_swings(swing_list: List[Dict[str, Any]], bars: List[Dict[str, float]],
                          tol: float, pool_kind: str, pool_side: str,
                          band_half: float, digits: int) -> List[Dict[str, Any]]:
    clusters: List[List[Dict[str, Any]]] = []
    for s in swing_list:
        placed = False
        for cl in clusters:
            ref_price = sum(x["price"] for x in cl) / len(cl)
            if abs(s["price"] - ref_price) <= tol:
                # Verify resting liquidity was not decisively broken between touches
                prev_idx = int(cl[-1]["idx"])
                cur_idx = int(s["idx"])
                intervening = bars[prev_idx + 1:cur_idx]
                if pool_side == "BSL":
                    broken = any(b["c"] > max(ref_price, s["price"]) + tol for b in intervening)
                else:
                    broken = any(b["c"] < min(ref_price, s["price"]) - tol for b in intervening)
                if not broken:
                    cl.append(s)
                    placed = True
                    break
        if not placed:
            clusters.append([s])

    zones: List[Dict[str, Any]] = []
    n = len(bars)
    for cl in clusters:
        if len(cl) < 2:
            continue
        prices = [float(x["price"]) for x in cl]
        formed_idx = int(cl[-1].get("confirmed_idx") or cl[-1]["idx"])
        if formed_idx >= n:
            continue
        raw_low = min(prices)
        raw_high = max(prices)
        level = sum(prices) / len(prices)
        if raw_high - raw_low < band_half:
            low = min(raw_low, level - band_half * 0.5)
            high = max(raw_high, level + band_half * 0.5)
        else:
            low, high = raw_low, raw_high
        # EQH = buy-side liquidity magnet / potential bearish sweep target; EQL = sell-side
        zones.append({
            "pool_kind": pool_kind,
            "pool_side": pool_side,
            "bias": "NEUTRAL",
            "level": _r(level, digits),
            "low": _r(low, digits),
            "high": _r(high, digits),
            "raw_outer": raw_high if pool_side == "BSL" else raw_low,
            "touches": len(cl),
            "start_idx": int(cl[0]["idx"]),
            "formed_idx": formed_idx,
            "t0": cl[0]["t"],
            "t1": cl[-1]["t"],
            "formed_at_t": bars[formed_idx]["t"],
            "state": "active",
            "consumed_at_t": None,
            "probability": round(min(0.90, 0.58 + 0.08 * min(len(cl), 4)), 4),
            "dedup_key": f"liq:{pool_kind}:{int(cl[0]['t'])}",
        })
    return zones


def detect_liquidity(raw_bars: Any, swings: Optional[Dict[str, Any]] = None,
                     atr_val: Optional[float] = None,
                     lookback: int = structure.LOOKBACK,
                     eq_tolerance_atr: float = 0.25,
                     digits: int = 2,
                     max_zones: int = 12,
                     max_sweeps: int = 12) -> Dict[str, List[Dict[str, Any]]]:
    """Detect EQH/EQL + completed UTC session highs/lows and wick-pierce Liquidity Sweeps."""
    bars = structure._norm_bars(raw_bars)
    n = len(bars)
    if n < lookback * 2 + 2:
        return {"zones": [], "sweeps": []}
    atr = float(atr_val) if (atr_val is not None and atr_val > 0) else _fallback_atr(bars)
    last_close = bars[-1]["c"]
    tol = max(atr * float(eq_tolerance_atr), abs(last_close) * 0.0004, 1e-9)
    band_half = max(atr * 0.12, 1e-9)
    sw = swings if swings is not None else structure.fractal_swings(bars, lookback)

    zones: List[Dict[str, Any]] = []
    zones.extend(_cluster_equal_swings(sw.get("highs") or [], bars, tol, "EQH", "BSL", band_half, digits))
    zones.extend(_cluster_equal_swings(sw.get("lows") or [], bars, tol, "EQL", "SSL", band_half, digits))

    # Completed UTC session highs and lows (no lookahead: exclude current active session)
    session_groups: List[Tuple[Tuple[str, str], List[Tuple[int, Dict[str, float]]]]] = []
    for idx, b in enumerate(bars):
        skey = _utc_session_key(b["t"])
        if skey is None:
            continue
        if not session_groups or session_groups[-1][0] != skey:
            session_groups.append((skey, [(idx, b)]))
        else:
            session_groups[-1][1].append((idx, b))

    if len(session_groups) >= 2:
        completed_sessions = [g for g in session_groups[:-1] if len(g[1]) >= 3][-2:]
        for (day, sess_name), sbars in completed_sessions:
            end_idx = sbars[-1][0]
            end_t = sbars[-1][1]["t"]
            hi_idx, hi_bar = max(sbars, key=lambda pair: pair[1]["h"])
            lo_idx, lo_bar = min(sbars, key=lambda pair: pair[1]["l"])
            hi_px = hi_bar["h"]
            lo_px = lo_bar["l"]
            zones.append({
                "pool_kind": "SESSION_HIGH",
                "pool_side": "BSL",
                "session": f"{day}:{sess_name}",
                "bias": "NEUTRAL",
                "level": _r(hi_px, digits),
                "low": _r(hi_px - band_half * 0.5, digits),
                "high": _r(hi_px, digits),
                "raw_outer": hi_px,
                "touches": 1,
                "start_idx": hi_idx,
                "formed_idx": end_idx,
                "t0": hi_bar["t"],
                "t1": end_t,
                "formed_at_t": end_t,
                "state": "active",
                "consumed_at_t": None,
                "probability": 0.64,
                "dedup_key": f"liq:SESSION_HIGH:{day}:{sess_name}",
            })
            zones.append({
                "pool_kind": "SESSION_LOW",
                "pool_side": "SSL",
                "session": f"{day}:{sess_name}",
                "bias": "NEUTRAL",
                "level": _r(lo_px, digits),
                "low": _r(lo_px, digits),
                "high": _r(lo_px + band_half * 0.5, digits),
                "raw_outer": lo_px,
                "touches": 1,
                "start_idx": lo_idx,
                "formed_idx": end_idx,
                "t0": lo_bar["t"],
                "t1": end_t,
                "formed_at_t": end_t,
                "state": "active",
                "consumed_at_t": None,
                "probability": 0.64,
                "dedup_key": f"liq:SESSION_LOW:{day}:{sess_name}",
            })

    sweeps_by_key: Dict[Tuple[int, str], Dict[str, Any]] = {}

    # Check liquidity zones for sweeps / consumption on subsequent bars
    for z in zones:
        outer = float(z.pop("raw_outer"))
        f_idx = int(z["formed_idx"])
        for j in range(f_idx + 1, n):
            bj = bars[j]
            if z["pool_side"] == "BSL" and bj["h"] > outer:
                z["state"] = "consumed"
                z["consumed_at_t"] = bj["t"]
                if bj["c"] < outer:
                    wick_depth = (bj["h"] - outer) / max(atr, 1e-9)
                    prob = round(min(0.92, max(0.55, 0.64 + 0.06 * z["touches"] + min(0.12, wick_depth * 0.15))), 4)
                    sweeps_by_key[(j, "BEARISH")] = {
                        "bias": "BEARISH",
                        "pool_kind": z["pool_kind"],
                        "pool_side": "BSL",
                        "swept_level": _r(outer, digits),
                        "wick_extreme": _r(bj["h"], digits),
                        "close_price": _r(bj["c"], digits),
                        "low": _r(outer, digits),
                        "high": _r(bj["h"], digits),
                        "sweep_idx": j,
                        "t0": z["t0"],
                        "t1": bj["t"],
                        "formed_at_t": bj["t"],
                        "probability": prob,
                        "dedup_key": f"sweep:BEARISH:{int(bj['t'])}",
                    }
                break
            if z["pool_side"] == "SSL" and bj["l"] < outer:
                z["state"] = "consumed"
                z["consumed_at_t"] = bj["t"]
                if bj["c"] > outer:
                    wick_depth = (outer - bj["l"]) / max(atr, 1e-9)
                    prob = round(min(0.92, max(0.55, 0.64 + 0.06 * z["touches"] + min(0.12, wick_depth * 0.15))), 4)
                    sweeps_by_key[(j, "BULLISH")] = {
                        "bias": "BULLISH",
                        "pool_kind": z["pool_kind"],
                        "pool_side": "SSL",
                        "swept_level": _r(outer, digits),
                        "wick_extreme": _r(bj["l"], digits),
                        "close_price": _r(bj["c"], digits),
                        "low": _r(bj["l"], digits),
                        "high": _r(outer, digits),
                        "sweep_idx": j,
                        "t0": z["t0"],
                        "t1": bj["t"],
                        "formed_at_t": bj["t"],
                        "probability": prob,
                        "dedup_key": f"sweep:BULLISH:{int(bj['t'])}",
                    }
                break

    # Also detect classic single-swing ICT stop sweeps (wick pierces confirmed swing high/low & closes inside)
    for sh in sw.get("highs") or []:
        c_idx = int(sh.get("confirmed_idx") or (sh["idx"] + lookback))
        lvl = float(sh["price"])
        if any(bars[k]["h"] > lvl for k in range(int(sh["idx"]) + 1, min(c_idx, n))):
            continue
        for j in range(c_idx, n):
            bj = bars[j]
            if bj["h"] > lvl:
                if bj["c"] < lvl and (j, "BEARISH") not in sweeps_by_key:
                    wick_depth = (bj["h"] - lvl) / max(atr, 1e-9)
                    sweeps_by_key[(j, "BEARISH")] = {
                        "bias": "BEARISH",
                        "pool_kind": "SWING_HIGH",
                        "pool_side": "BSL",
                        "swept_level": _r(lvl, digits),
                        "wick_extreme": _r(bj["h"], digits),
                        "close_price": _r(bj["c"], digits),
                        "low": _r(lvl, digits),
                        "high": _r(bj["h"], digits),
                        "sweep_idx": j,
                        "t0": sh["t"],
                        "t1": bj["t"],
                        "formed_at_t": bj["t"],
                        "probability": round(min(0.88, max(0.52, 0.60 + min(0.14, wick_depth * 0.15))), 4),
                        "dedup_key": f"sweep:BEARISH:{int(bj['t'])}",
                    }
                break

    for sl in sw.get("lows") or []:
        c_idx = int(sl.get("confirmed_idx") or (sl["idx"] + lookback))
        lvl = float(sl["price"])
        if any(bars[k]["l"] < lvl for k in range(int(sl["idx"]) + 1, min(c_idx, n))):
            continue
        for j in range(c_idx, n):
            bj = bars[j]
            if bj["l"] < lvl:
                if bj["c"] > lvl and (j, "BULLISH") not in sweeps_by_key:
                    wick_depth = (lvl - bj["l"]) / max(atr, 1e-9)
                    sweeps_by_key[(j, "BULLISH")] = {
                        "bias": "BULLISH",
                        "pool_kind": "SWING_LOW",
                        "pool_side": "SSL",
                        "swept_level": _r(lvl, digits),
                        "wick_extreme": _r(bj["l"], digits),
                        "close_price": _r(bj["c"], digits),
                        "low": _r(bj["l"], digits),
                        "high": _r(lvl, digits),
                        "sweep_idx": j,
                        "t0": sl["t"],
                        "t1": bj["t"],
                        "formed_at_t": bj["t"],
                        "probability": round(min(0.88, max(0.52, 0.60 + min(0.14, wick_depth * 0.15))), 4),
                        "dedup_key": f"sweep:BULLISH:{int(bj['t'])}",
                    }
                break

    zones_sorted = sorted(zones, key=lambda z: (z["state"] != "active", -z["touches"], -z["formed_idx"]))
    keep_zones = sorted(zones_sorted[:max_zones], key=lambda z: z["start_idx"])
    sweeps_sorted = sorted(sweeps_by_key.values(), key=lambda s: s["sweep_idx"])[-max_sweeps:]
    return {"zones": keep_zones, "sweeps": sweeps_sorted}


# ----------------------------------------- 4. Multi-touch Support / Resistance
def detect_support_resistance(raw_bars: Any, swings: Optional[Dict[str, Any]] = None,
                              atr_val: Optional[float] = None,
                              lookback: int = structure.LOOKBACK,
                              min_touches: int = 2, digits: int = 2,
                              max_zones: int = 8) -> List[Dict[str, Any]]:
    """Detect horizontal multi-touch Support / Resistance zones from confirmed swings."""
    bars = structure._norm_bars(raw_bars)
    n = len(bars)
    if n < lookback * 2 + 2:
        return []
    atr = float(atr_val) if (atr_val is not None and atr_val > 0) else _fallback_atr(bars)
    last_close = bars[-1]["c"]
    tol = max(atr * 0.35, abs(last_close) * 0.0005, 1e-9)
    sw = swings if swings is not None else structure.fractal_swings(bars, lookback)

    clusters: List[List[Dict[str, Any]]] = []
    for s in sw.get("swings") or []:
        placed = False
        for cl in clusters:
            mean_px = sum(float(x["price"]) for x in cl) / len(cl)
            if abs(float(s["price"]) - mean_px) <= tol:
                cl.append(s)
                placed = True
                break
        if not placed:
            clusters.append([s])

    zones: List[Dict[str, Any]] = []
    min_half = max(atr * 0.10, 1e-9)
    for cl in clusters:
        if len(cl) < int(min_touches):
            continue
        prices = [float(x["price"]) for x in cl]
        level = sum(prices) / len(prices)
        low = min(min(prices), level - min_half)
        high = max(max(prices), level + min_half)
        kinds = {str(x.get("kind") or "") for x in cl}
        is_flip = "HIGH" in kinds and "LOW" in kinds
        role = "SUPPORT" if last_close >= level else "RESISTANCE"
        bias = "BULLISH" if role == "SUPPORT" else "BEARISH"
        dist_atr = abs(last_close - level) / max(atr, 1e-9)
        formed_idx = int(cl[-1].get("confirmed_idx") or (cl[-1]["idx"] + lookback))
        formed_t = bars[min(formed_idx, n - 1)]["t"]
        score = len(cl) * 1.6 + (0.6 if is_flip else 0.0) + max(0.0, 3.0 - dist_atr)
        prob = round(min(0.92, max(0.50, 0.52 + 0.07 * min(len(cl), 5) + (0.06 if is_flip else 0.0))), 4)
        bucket = int(round(level / max(tol * 0.5, 1e-6)))
        zones.append({
            "role": role,
            "bias": bias,
            "is_flip": is_flip,
            "level": _r(level, digits),
            "low": _r(low, digits),
            "high": _r(high, digits),
            "touches": len(cl),
            "distance_atr": round(dist_atr, 2),
            "score": round(score, 3),
            "start_idx": int(cl[0]["idx"]),
            "last_touch_idx": int(cl[-1]["idx"]),
            "t0": cl[0]["t"],
            "t1": cl[-1]["t"],
            "formed_at_t": formed_t,
            "state": "active",
            "probability": prob,
            "dedup_key": f"sr:{bucket}",
        })

    zones.sort(key=lambda z: -z["score"])
    keep = zones[:max_zones]
    keep.sort(key=lambda z: z["level"] or 0.0)
    return keep


# ----------------------------------------- 5. Single-TF + MTF Confluence & Projection
def _derive_timeframe_bias(st: Dict[str, Any], events: List[Dict[str, Any]],
                           sweeps: List[Dict[str, Any]], n_bars: int) -> str:
    bull_score = 0.0
    bear_score = 0.0
    trend = str(st.get("trend") or "RANGE")
    if trend == "TREND_UP":
        bull_score += 2.0
    elif trend == "TREND_DOWN":
        bear_score += 2.0

    bos = str(st.get("bos") or "NONE")
    if bos == "BULL":
        bull_score += 1.0
    elif bos == "BEAR":
        bear_score += 1.0

    if events:
        last_ev = events[-1]
        weight = 2.2 if last_ev.get("kind") == "CHoCH" else 1.8
        if last_ev.get("dir") == "BULL":
            bull_score += weight
        elif last_ev.get("dir") == "BEAR":
            bear_score += weight

    if sweeps:
        last_sw = sweeps[-1]
        if n_bars - int(last_sw.get("sweep_idx") or 0) <= 8:
            if last_sw.get("bias") == "BULLISH":
                bull_score += 1.2
            elif last_sw.get("bias") == "BEARISH":
                bear_score += 1.2

    if bull_score - bear_score >= 1.2:
        return "BULLISH"
    if bear_score - bull_score >= 1.2:
        return "BEARISH"
    return "NEUTRAL"


def _build_registry_specs_for_tf(symbol: str, timeframe: str, projected_to: str,
                                 events: List[Dict[str, Any]],
                                 fvgs: List[Dict[str, Any]],
                                 order_blocks: List[Dict[str, Any]],
                                 liquidity: Dict[str, List[Dict[str, Any]]],
                                 sr_zones: List[Dict[str, Any]],
                                 origin: str = "smc_detector",
                                 decision_id: Optional[str] = None) -> List[Dict[str, Any]]:
    is_htf = timeframe != projected_to
    prefix = f"[{timeframe}] " if is_htf else ""
    src = {
        "agent_id": "agi_core",
        "strategy_id": "smc_mtf" if is_htf else "smc_structure",
        "decision_id": decision_id,
        "origin": "mtf_confluence" if is_htf else origin,
    }
    specs: List[Dict[str, Any]] = []

    for ev in events[-6:]:
        bias = "BULLISH" if ev.get("dir") == "BULL" else "BEARISH"
        specs.append({
            "kind": "bos_choch",
            "symbol": symbol,
            "timeframe": timeframe,
            "dedup_key": f"bos_choch:{ev['kind']}:{ev['dir']}:{int(ev['t'])}",
            "coords": {
                "t0": ev.get("swing_t", ev["t"]),
                "t1": ev["t"],
                "p0": ev["price"],
                "p1": ev.get("break_price", ev["price"]),
                "price": ev["price"],
            },
            "label": f"{prefix}{ev.get('label') or ev['kind']}",
            "bias": bias,
            "probability": 0.74 if ev["kind"] == "CHoCH" else 0.68,
            "state": "active",
            "source": dict(src),
            "meta": {
                "source_timeframe": timeframe,
                "projected_to": projected_to,
                "is_htf_projection": is_htf,
                "event_kind": ev["kind"],
                "formed_at_t": ev["t"],
            },
        })

    for f in fvgs:
        specs.append({
            "kind": "fvg",
            "symbol": symbol,
            "timeframe": timeframe,
            "dedup_key": f["dedup_key"],
            "coords": {
                "t0": f["t0"],
                "t1": f["t1"],
                "p0": f["unfilled_low"] if not f["mitigated"] else f["gap_low"],
                "p1": f["unfilled_high"] if not f["mitigated"] else f["gap_high"],
                "price": f["midpoint"],
            },
            "label": f"{prefix}{'Bull' if f['bias'] == 'BULLISH' else 'Bear'} FVG",
            "bias": f["bias"],
            "probability": f["probability"],
            "state": f["state"],
            "source": dict(src),
            "meta": {
                "source_timeframe": timeframe,
                "projected_to": projected_to,
                "is_htf_projection": is_htf,
                "gap_low": f["gap_low"],
                "gap_high": f["gap_high"],
                "unfilled_low": f["unfilled_low"],
                "unfilled_high": f["unfilled_high"],
                "fill_pct": f["fill_pct"],
                "partially_mitigated": f["partially_mitigated"],
                "formed_at_t": f["formed_at_t"],
                "mitigated_t": f["mitigated_t"],
            },
        })

    for ob in order_blocks:
        specs.append({
            "kind": "order_block",
            "symbol": symbol,
            "timeframe": timeframe,
            "dedup_key": ob["dedup_key"],
            "coords": {
                "t0": ob["t0"],
                "t1": ob["t1"],
                "p0": ob["low"],
                "p1": ob["high"],
                "price": ob["midpoint"],
            },
            "label": f"{prefix}{'Bull' if ob['bias'] == 'BULLISH' else 'Bear'} OB ({ob['structure_event']})",
            "bias": ob["bias"],
            "probability": ob["probability"],
            "state": ob["state"],
            "source": dict(src),
            "meta": {
                "source_timeframe": timeframe,
                "projected_to": projected_to,
                "is_htf_projection": is_htf,
                "structure_event": ob["structure_event"],
                "displacement_atr": ob["displacement_atr"],
                "has_fvg": ob["has_fvg"],
                "tapped": ob["tapped"],
                "touches": ob["touches"],
                "formed_at_t": ob["formed_at_t"],
                "mitigated_t": ob["mitigated_t"],
            },
        })

    for lz in liquidity.get("zones") or []:
        specs.append({
            "kind": "liquidity_zone",
            "symbol": symbol,
            "timeframe": timeframe,
            "dedup_key": lz["dedup_key"],
            "coords": {
                "t0": lz["t0"],
                "t1": lz["t1"],
                "p0": lz["low"],
                "p1": lz["high"],
                "price": lz["level"],
            },
            "label": f"{prefix}{lz['pool_kind']} ({lz['pool_side']})",
            "bias": lz["bias"],
            "probability": lz["probability"],
            "state": lz["state"],
            "source": dict(src),
            "meta": {
                "source_timeframe": timeframe,
                "projected_to": projected_to,
                "is_htf_projection": is_htf,
                "pool_kind": lz["pool_kind"],
                "pool_side": lz["pool_side"],
                "touches": lz["touches"],
                "session": lz.get("session"),
                "formed_at_t": lz["formed_at_t"],
                "consumed_at_t": lz["consumed_at_t"],
            },
        })

    for swp in liquidity.get("sweeps") or []:
        specs.append({
            "kind": "liquidity_sweep",
            "symbol": symbol,
            "timeframe": timeframe,
            "dedup_key": swp["dedup_key"],
            "coords": {
                "t0": swp["t0"],
                "t1": swp["t1"],
                "p0": swp["low"],
                "p1": swp["high"],
                "price": swp["swept_level"],
            },
            "label": f"{prefix}Sweep {swp['pool_kind']} ({'↑' if swp['bias'] == 'BULLISH' else '↓'})",
            "bias": swp["bias"],
            "probability": swp["probability"],
            "state": "active",
            "source": dict(src),
            "meta": {
                "source_timeframe": timeframe,
                "projected_to": projected_to,
                "is_htf_projection": is_htf,
                "pool_kind": swp["pool_kind"],
                "pool_side": swp["pool_side"],
                "swept_level": swp["swept_level"],
                "wick_extreme": swp["wick_extreme"],
                "close_price": swp["close_price"],
                "formed_at_t": swp["formed_at_t"],
            },
        })

    for sr in sr_zones:
        specs.append({
            "kind": "support_resistance",
            "symbol": symbol,
            "timeframe": timeframe,
            "dedup_key": sr["dedup_key"],
            "coords": {
                "t0": sr["t0"],
                "t1": sr["t1"],
                "p0": sr["low"],
                "p1": sr["high"],
                "price": sr["level"],
            },
            "label": f"{prefix}{'S/R Flip' if sr['is_flip'] else sr['role'].title()} ({sr['touches']}x)",
            "bias": sr["bias"],
            "probability": sr["probability"],
            "state": sr["state"],
            "source": dict(src),
            "meta": {
                "source_timeframe": timeframe,
                "projected_to": projected_to,
                "is_htf_projection": is_htf,
                "role": sr["role"],
                "is_flip": sr["is_flip"],
                "touches": sr["touches"],
                "formed_at_t": sr["formed_at_t"],
            },
        })

    return specs


def analyze_timeframe_smc(symbol: str, timeframe: str, raw_bars: Any,
                          point: float = 0.01, digits: int = 2,
                          lookback: int = structure.LOOKBACK,
                          projected_to: Optional[str] = None,
                          decision_id: Optional[str] = None) -> Dict[str, Any]:
    """Run structure + SMC/ICT detectors on a single timeframe's closed candles."""
    tf = str(timeframe).strip().upper()
    target_tf = str(projected_to or tf).strip().upper()
    bars = structure._norm_bars(raw_bars)
    st = structure.compute_structure(bars, point=point, digits=digits, lookback=lookback)
    atr = float(st["atr14"]) if (st.get("atr14") is not None and float(st["atr14"]) > 0) else _fallback_atr(bars)
    swings = structure.fractal_swings(bars, lookback)
    events = structure.detect_events(bars, swings, lookback, max_events=24)

    fvgs = detect_fvgs(bars, atr_val=atr, digits=digits)
    order_blocks = detect_order_blocks(bars, swings=swings, events=events, atr_val=atr, lookback=lookback, digits=digits)
    liquidity = detect_liquidity(bars, swings=swings, atr_val=atr, lookback=lookback, digits=digits)
    sr_zones = detect_support_resistance(bars, swings=swings, atr_val=atr, lookback=lookback, digits=digits)
    bias = _derive_timeframe_bias(st, events, liquidity["sweeps"], len(bars))

    objects = _build_registry_specs_for_tf(
        symbol=symbol,
        timeframe=tf,
        projected_to=target_tf,
        events=st.get("events") or [],
        fvgs=fvgs,
        order_blocks=order_blocks,
        liquidity=liquidity,
        sr_zones=sr_zones,
        decision_id=decision_id,
    )
    return {
        "symbol": symbol,
        "timeframe": tf,
        "bars_count": len(bars),
        "atr14": atr,
        "bias": bias,
        "structure": st,
        "fvgs": fvgs,
        "order_blocks": order_blocks,
        "liquidity_zones": liquidity["zones"],
        "liquidity_sweeps": liquidity["sweeps"],
        "support_resistance": sr_zones,
        "registry_objects": objects,
    }


def analyze_mtf_confluence(symbol: str, timeframe: str, raw_bars: Any,
                           mtf_bars: Optional[Dict[str, Any]] = None,
                           point: float = 0.01, digits: int = 2,
                           lookback: int = structure.LOOKBACK,
                           decision_id: Optional[str] = None) -> Dict[str, Any]:
    """Analyze primary (LTF) bars alongside optional HTF bars and project confluent SMC objects."""
    primary_tf = str(timeframe).strip().upper()
    primary = analyze_timeframe_smc(
        symbol, primary_tf, raw_bars, point=point, digits=digits,
        lookback=lookback, projected_to=primary_tf, decision_id=decision_id,
    )

    htf_analyses: Dict[str, Dict[str, Any]] = {}
    if isinstance(mtf_bars, dict):
        # Order higher timeframes from highest rank downward
        sorted_tfs = sorted(
            ((str(k).strip().upper(), v) for k, v in mtf_bars.items() if v is not None),
            key=lambda item: -TF_SECONDS.get(item[0], 0),
        )
        for tf_name, tf_raw in sorted_tfs:
            if tf_name == primary_tf:
                continue
            htf_analyses[tf_name] = analyze_timeframe_smc(
                symbol, tf_name, tf_raw, point=point, digits=digits,
                lookback=lookback, projected_to=primary_tf, decision_id=decision_id,
            )

    ltf_bias = primary["bias"]
    htf_biases = {tf: a["bias"] for tf, a in htf_analyses.items()}
    bull_htf = sum(1 for b in htf_biases.values() if b == "BULLISH")
    bear_htf = sum(1 for b in htf_biases.values() if b == "BEARISH")
    if bull_htf > bear_htf:
        htf_bias = "BULLISH"
    elif bear_htf > bull_htf:
        htf_bias = "BEARISH"
    else:
        htf_bias = "NEUTRAL"

    if not htf_analyses:
        overall_bias = ltf_bias
        alignment = f"SINGLE_TF_{ltf_bias}"
    elif htf_bias != "NEUTRAL" and htf_bias == ltf_bias:
        overall_bias = htf_bias
        alignment = f"ALIGNED_{htf_bias}"
    elif htf_bias != "NEUTRAL" and ltf_bias == "NEUTRAL":
        overall_bias = htf_bias
        alignment = "HTF_DOMINANT"
    elif htf_bias == "NEUTRAL":
        overall_bias = ltf_bias
        alignment = "LTF_LEADING" if ltf_bias != "NEUTRAL" else "NEUTRAL"
    else:
        overall_bias = htf_bias
        alignment = "COUNTER_TREND"

    # Cross-timeframe zone confluence: match active LTF zones/sweeps overlapping active HTF POIs
    htf_pois: List[Dict[str, Any]] = []
    for tf_name, analysis in htf_analyses.items():
        pad = analysis["atr14"] * 0.20
        for obj in analysis["registry_objects"]:
            if obj["state"] != "active":
                continue
            if obj["kind"] not in ("order_block", "fvg", "support_resistance", "liquidity_zone"):
                continue
            c = obj["coords"]
            if c.get("p0") is not None and c.get("p1") is not None:
                htf_pois.append({
                    "timeframe": tf_name,
                    "kind": obj["kind"],
                    "bias": obj["bias"],
                    "low": min(float(c["p0"]), float(c["p1"])),
                    "high": max(float(c["p0"]), float(c["p1"])),
                    "pad": pad,
                    "dedup_key": obj["dedup_key"],
                })
        # Also include HTF supply/demand zones from structure.py
        for z in (analysis["structure"].get("zones") or []):
            z_bias = "BEARISH" if z.get("kind") == "SUPPLY" else "BULLISH"
            if z.get("bottom") is not None and z.get("top") is not None:
                htf_pois.append({
                    "timeframe": tf_name,
                    "kind": f"structure_{str(z.get('kind', '')).lower()}",
                    "bias": z_bias,
                    "low": float(z["bottom"]),
                    "high": float(z["top"]),
                    "pad": pad,
                    "dedup_key": f"struct:{z.get('kind')}:{z.get('start_t')}",
                })

    confluent_matches: List[Dict[str, Any]] = []
    for obj in primary["registry_objects"]:
        if obj["state"] != "active":
            continue
        if obj["kind"] not in ("fvg", "order_block", "liquidity_sweep", "support_resistance"):
            continue
        c = obj["coords"]
        if c.get("p0") is None or c.get("p1") is None:
            continue
        low_l = min(float(c["p0"]), float(c["p1"]))
        high_l = max(float(c["p0"]), float(c["p1"]))
        matched_tfs: List[str] = []
        matched_pois: List[str] = []
        for poi in htf_pois:
            bias_compatible = (poi["bias"] == "NEUTRAL" or obj["bias"] == "NEUTRAL" or poi["bias"] == obj["bias"])
            if bias_compatible and _zones_overlap(low_l, high_l, poi["low"], poi["high"], pad=poi["pad"]):
                if poi["timeframe"] not in matched_tfs:
                    matched_tfs.append(poi["timeframe"])
                matched_pois.append(f"{poi['timeframe']}:{poi['kind']}")
        if matched_tfs:
            obj["probability"] = round(min(0.96, float(obj["probability"]) + 0.12), 4)
            obj["meta"]["htf_confluence"] = True
            obj["meta"]["confluent_timeframes"] = matched_tfs
            obj["meta"]["confluent_pois"] = matched_pois[:6]
            confluent_matches.append({
                "ltf_dedup_key": obj["dedup_key"],
                "ltf_kind": obj["kind"],
                "bias": obj["bias"],
                "price": c.get("price"),
                "htf_timeframes": matched_tfs,
                "htf_pois": matched_pois[:6],
            })

    base_score = 0.50
    if alignment.startswith("ALIGNED_"):
        base_score += 0.25
    elif alignment == "HTF_DOMINANT":
        base_score += 0.12
    elif alignment == "COUNTER_TREND":
        base_score -= 0.15
    base_score += min(0.20, 0.07 * len(confluent_matches))
    confluence_score = round(max(0.0, min(1.0, base_score)), 4)

    all_objects: List[Dict[str, Any]] = []
    for _tf_name, analysis in htf_analyses.items():
        all_objects.extend(analysis["registry_objects"])
    all_objects.extend(primary["registry_objects"])

    return {
        "symbol": symbol,
        "primary_timeframe": primary_tf,
        "htf_timeframes": list(htf_analyses.keys()),
        "ltf_bias": ltf_bias,
        "htf_bias": htf_bias,
        "htf_biases": htf_biases,
        "overall_bias": overall_bias,
        "alignment": alignment,
        "confluence_score": confluence_score,
        "confluent_matches": confluent_matches,
        "primary": primary,
        "htf": htf_analyses,
        "registry_objects": all_objects,
    }
