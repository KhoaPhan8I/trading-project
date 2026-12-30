"""Market-structure extraction from CLOSED candles only (no lookahead).

Stdlib only. Reuses deterministic indicator helpers from onchart_bridge.
Produces:
- confirmed fractal swing highs/lows with HH/LH/HL/LL labels
- BOS / CHoCH events (swing breaks confirmed on candle close)
- supply / demand zones (shaded price bands derived from swing candles)
- ATR / volatility context

Bars are dicts ``{"t","o","h","l","c","v"}`` ordered oldest -> newest and MUST
be closed candles (the caller drops the still-forming last bar).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .onchart_bridge import indicators

LOOKBACK = 5


def _norm_bars(raw: Any) -> List[Dict[str, float]]:
    bars: List[Dict[str, float]] = []
    if not isinstance(raw, list):
        return bars
    for b in raw:
        if not isinstance(b, dict):
            continue
        try:
            bars.append({
                "t": float(b.get("t", 0) or 0),
                "o": float(b.get("o")),
                "h": float(b.get("h")),
                "l": float(b.get("l")),
                "c": float(b.get("c")),
                "v": float(b.get("v", 0) or 0),
            })
        except (TypeError, ValueError):
            continue
    return bars


def closed_bars_from_market(md: Dict[str, Any]) -> List[Dict[str, float]]:
    """Return only closed candles from a market payload (drops forming last bar)."""
    bars = _norm_bars((md or {}).get("bars") or [])
    if md and md.get("forming_last") and len(bars) > 60:
        return bars[:-1]
    return bars


def fractal_swings(bars: List[Dict[str, float]], lookback: int = LOOKBACK) -> Dict[str, Any]:
    """Confirmed fractal swings (a bar at i needs ``lookback`` bars after it)."""
    n = len(bars)
    highs: List[Dict[str, Any]] = []
    lows: List[Dict[str, Any]] = []
    if n < lookback * 2 + 1:
        return {"highs": highs, "lows": lows, "swings": []}
    for i in range(lookback, n - lookback):
        b = bars[i]
        win = bars[i - lookback:i + lookback + 1]
        others = [x for j, x in enumerate(win) if j != lookback]
        is_high = all(b["h"] >= x["h"] for x in others) and any(b["h"] > x["h"] for x in others)
        is_low = all(b["l"] <= x["l"] for x in others) and any(b["l"] < x["l"] for x in others)
        if is_high:
            highs.append({"idx": i, "t": bars[i]["t"], "price": b["h"], "kind": "HIGH",
                          "confirmed_idx": i + lookback})
        if is_low:
            lows.append({"idx": i, "t": bars[i]["t"], "price": b["l"], "kind": "LOW",
                         "confirmed_idx": i + lookback})
    # HH/LH and HL/LL labels relative to previous same-type swing.
    prev = None
    for h in highs:
        if prev is None:
            h["label"] = "H"
        else:
            h["label"] = "HH" if h["price"] > prev["price"] else "LH"
        prev = h
    prev = None
    for l in lows:
        if prev is None:
            l["label"] = "L"
        else:
            l["label"] = "HL" if l["price"] > prev["price"] else "LL"
        prev = l
    swings = sorted(highs + lows, key=lambda s: s["idx"])
    return {"highs": highs, "lows": lows, "swings": swings}


def _round(v: Any, digits: int) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:
        return None
    return round(f, max(0, int(digits) + 3))


def detect_events(bars: List[Dict[str, float]], swings: Dict[str, Any],
                  lookback: int = LOOKBACK, max_events: int = 16) -> List[Dict[str, Any]]:
    """Walk forward bar-by-bar and emit BOS/CHoCH when a CLOSE breaks a confirmed swing."""
    n = len(bars)
    highs = swings.get("highs") or []
    lows = swings.get("lows") or []
    events: List[Dict[str, Any]] = []
    hi_ptr = 0
    lo_ptr = 0
    last_hi: Optional[Dict[str, Any]] = None
    last_lo: Optional[Dict[str, Any]] = None
    hi_broken = False
    lo_broken = False
    trend = "UNKNOWN"
    for i in range(n):
        # Only expose swings that are already confirmed at bar i's close.
        while hi_ptr < len(highs) and highs[hi_ptr]["idx"] + lookback <= i:
            last_hi = highs[hi_ptr]
            hi_ptr += 1
            hi_broken = False
        while lo_ptr < len(lows) and lows[lo_ptr]["idx"] + lookback <= i:
            last_lo = lows[lo_ptr]
            lo_ptr += 1
            lo_broken = False
        c = bars[i]["c"]
        if last_hi and not hi_broken and c > last_hi["price"]:
            kind = "CHoCH" if trend == "BEAR" else "BOS"
            events.append({
                "idx": i, "t": bars[i]["t"], "kind": kind, "dir": "BULL",
                "price": last_hi["price"], "break_price": c,
                "swing_idx": last_hi["idx"], "swing_t": last_hi["t"],
                "label": f"{kind} ↑",
            })
            hi_broken = True
            trend = "BULL"
        if last_lo and not lo_broken and c < last_lo["price"]:
            kind = "CHoCH" if trend == "BULL" else "BOS"
            events.append({
                "idx": i, "t": bars[i]["t"], "kind": kind, "dir": "BEAR",
                "price": last_lo["price"], "break_price": c,
                "swing_idx": last_lo["idx"], "swing_t": last_lo["t"],
                "label": f"{kind} ↓",
            })
            lo_broken = True
            trend = "BEAR"
    return events[-max_events:]


def _build_zones(bars: List[Dict[str, float]], swings: Dict[str, Any], atr_val: Optional[float],
                 last_close: float, max_zones: int = 8) -> List[Dict[str, Any]]:
    zones: List[Dict[str, Any]] = []
    if not bars:
        return zones
    atr = float(atr_val) if atr_val and atr_val > 0 else max((bars[-1]["h"] - bars[-1]["l"]) * 2.0, 1e-9)
    for s in swings.get("swings") or []:
        idx = int(s["idx"])
        if idx < 0 or idx >= len(bars):
            continue
        b = bars[idx]
        if s["kind"] == "HIGH":
            top = b["h"]
            bottom = min(b["o"], b["c"])
            if top - bottom < atr * 0.25:
                bottom = top - atr * 0.35
            kind = "SUPPLY"
        else:
            bottom = b["l"]
            top = max(b["o"], b["c"])
            if top - bottom < atr * 0.25:
                top = bottom + atr * 0.35
            kind = "DEMAND"
        if top <= bottom:
            continue
        zones.append({
            "kind": kind, "top": top, "bottom": bottom,
            "start_idx": idx, "start_t": b["t"],
            "swing_label": s.get("label"), "touches": 1, "source": "SWING",
        })
    # Merge overlapping same-kind zones (touch cluster).
    merged: List[Dict[str, Any]] = []
    for z in sorted(zones, key=lambda x: (x["kind"], -x["top"], x["start_idx"])):
        found = None
        for m in merged:
            if m["kind"] != z["kind"]:
                continue
            overlap = min(m["top"], z["top"]) - max(m["bottom"], z["bottom"])
            ref = max(1e-9, min(m["top"] - m["bottom"], z["top"] - z["bottom"]))
            if overlap / ref >= 0.35 or (z["bottom"] <= m["top"] and z["top"] >= m["bottom"]):
                found = m
                break
        if found is not None:
            found["top"] = max(found["top"], z["top"])
            found["bottom"] = min(found["bottom"], z["bottom"])
            found["start_idx"] = min(found["start_idx"], z["start_idx"])
            found["start_t"] = min(found["start_t"], z["start_t"])
            found["touches"] += 1
        else:
            merged.append(dict(z))
    # Score zones by recency + touches; keep those near the current price.
    last_idx = len(bars) - 1
    for z in merged:
        mid = (z["top"] + z["bottom"]) / 2.0
        dist = abs(last_close - mid) / atr if last_close and atr > 0 else 99.0
        z["distance_atr"] = round(dist, 2)
        z["active"] = bool(z["bottom"] <= last_close <= z["top"])
        age_bars = last_idx - z["start_idx"]
        z["age_bars"] = age_bars
        z["score"] = round(z["touches"] * 1.5 + max(0.0, 3.0 - dist) + max(0.0, 1.0 - age_bars / 200.0), 3)
    merged.sort(key=lambda z: (-z["active"], -z["score"]))
    keep = merged[:max_zones]
    keep.sort(key=lambda z: z["start_idx"])
    return keep


def compute_structure(raw_bars: Any, point: float = 0.01, digits: int = 2,
                      lookback: int = LOOKBACK) -> Dict[str, Any]:
    """Compute the full structure block from CLOSED candles."""
    bars = _norm_bars(raw_bars)
    out: Dict[str, Any] = {
        "ok": True, "closed_bars": len(bars), "computed_from": "closed_candles", "lookahead": False,
        "swings": [], "swing_highs": [], "swing_lows": [],
        "events": [], "zones": [], "bos": "NONE", "trend": "RANGE",
        "swing_high": None, "swing_low": None, "recent_high": None, "recent_low": None,
        "range_pos": None, "last_close": None,
        "atr14": None, "atr_pct": None, "atr_ratio": None, "volatility": "UNKNOWN",
        "ema20": None, "ema50": None, "rsi14": None, "adx14": None,
    }
    if len(bars) < 10:
        return out
    closes = [b["c"] for b in bars]
    last_close = closes[-1]
    a = indicators.atr(bars, 14)
    # quick ATR proxy from the recent 50 bars for a deterministic volatility ratio
    trs = []
    for i in range(max(1, len(bars) - 50), len(bars)):
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    avg_tr = (sum(trs) / len(trs)) if trs else None
    atr_pct = (100.0 * a / last_close) if (a is not None and last_close) else None
    ratio = (a / avg_tr) if (a is not None and avg_tr and avg_tr > 0) else None
    vol = "UNKNOWN"
    if ratio is not None:
        vol = "HIGH" if ratio >= 1.25 else ("LOW" if ratio <= 0.8 else "NORMAL")
    swings = fractal_swings(bars, lookback)
    events = detect_events(bars, swings, lookback)
    zones = _build_zones(bars, swings, a, last_close)
    features = indicators.compute_features(bars, point, digits)
    out.update({
        "closed_bars": len(bars),
        "swings": [_round_swing(s, digits) for s in swings["swings"]][-48:],
        "swing_highs": [_round_swing(s, digits) for s in swings["highs"]][-24:],
        "swing_lows": [_round_swing(s, digits) for s in swings["lows"]][-24:],
        "events": [_round_event(e, digits) for e in events],
        "zones": [_round_zone(z, digits) for z in zones],
        "bos": features.get("bos") or "NONE",
        "trend": features.get("trend") or "RANGE",
        "swing_high": _round(features.get("swing_high"), digits),
        "swing_low": _round(features.get("swing_low"), digits),
        "recent_high": _round(features.get("recent_high"), digits),
        "recent_low": _round(features.get("recent_low"), digits),
        "range_pos": features.get("range_pos"),
        "last_close": _round(last_close, digits),
        "atr14": _round(a, digits),
        "atr_pct": round(atr_pct, 4) if atr_pct is not None else None,
        "atr_ratio": round(ratio, 3) if ratio is not None else None,
        "volatility": vol,
        "ema20": _round(features.get("ema20"), digits),
        "ema50": _round(features.get("ema50"), digits),
        "rsi14": round(features["rsi14"], 2) if features.get("rsi14") is not None else None,
        "adx14": round(features["adx14"], 2) if features.get("adx14") is not None else None,
        "last_event": out_event_summary(events[-1] if events else None),
    })
    return out


def _round_swing(s: Dict[str, Any], digits: int) -> Dict[str, Any]:
    return {
        "idx": int(s["idx"]), "t": s["t"], "price": _round(s["price"], digits),
        "kind": s.get("kind"), "label": s.get("label"), "confirmed_idx": s.get("confirmed_idx"),
    }


def _round_event(e: Dict[str, Any], digits: int) -> Dict[str, Any]:
    return {
        "idx": int(e["idx"]), "t": e["t"], "kind": e["kind"], "dir": e["dir"],
        "price": _round(e["price"], digits), "break_price": _round(e["break_price"], digits),
        "swing_idx": e.get("swing_idx"), "swing_t": e.get("swing_t"), "label": e.get("label"),
    }


def _round_zone(z: Dict[str, Any], digits: int) -> Dict[str, Any]:
    return {
        "kind": z["kind"], "top": _round(z["top"], digits), "bottom": _round(z["bottom"], digits),
        "start_idx": z["start_idx"], "start_t": z["start_t"], "touches": z["touches"],
        "distance_atr": z.get("distance_atr"), "active": bool(z.get("active")),
        "age_bars": z.get("age_bars"), "score": z.get("score"), "swing_label": z.get("swing_label"),
    }


def out_event_summary(e: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not e:
        return None
    return {"kind": e.get("kind"), "dir": e.get("dir"), "t": e.get("t"),
            "price": e.get("price"), "label": e.get("label")}


def structure_summary_text(st: Dict[str, Any]) -> str:
    """Short Vietnamese summary used by the AGI ask prompt / UI."""
    if not st or not st.get("ok"):
        return "chưa có cấu trúc"
    ev = st.get("last_event") or {}
    ev_txt = f"{ev.get('kind')} {ev.get('dir')}" if ev else "chưa có BOS/CHoCH"
    zones = st.get("zones") or []
    sup = next((z for z in zones if z.get("kind") == "SUPPLY" and z.get("top", 0) >= (st.get("last_close") or 0)), None)
    dem = next((z for z in zones if z.get("kind") == "DEMAND" and z.get("bottom", 0) <= (st.get("last_close") or 0)), None)
    bits = [
        f"trend={st.get('trend')}", f"BOS={st.get('bos')}", f"sự kiện={ev_txt}",
        f"ATR14={st.get('atr14')} ({st.get('atr_pct')}% · {st.get('volatility')})",
    ]
    if sup:
        bits.append(f"supply {sup.get('bottom')}-{sup.get('top')}")
    if dem:
        bits.append(f"demand {dem.get('bottom')}-{dem.get('top')}")
    return ", ".join(bits)
