"""Deterministic indicator / structure extraction from OHLC bars (stdlib only).

Bars are dicts: {"t": epoch, "o": float, "h": float, "l": float, "c": float, "v": float}
ordered oldest -> newest.  Only CLOSED bars should be sent by the EA, so no
lookahead is ever introduced here.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple


def _as_bars(raw: Any) -> List[Dict[str, float]]:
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


def ema_series(values: List[float], period: int) -> List[float]:
    if not values or period <= 0:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def sma(values: List[float], period: int) -> Optional[float]:
    if len(values) < period or period <= 0:
        return None
    return sum(values[-period:]) / period


def rsi(closes: List[float], period: int = 14) -> Optional[float]:
    if len(closes) < period + 1:
        return None
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    avg_g = gains / period
    avg_l = losses / period
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        avg_g = (avg_g * (period - 1) + max(d, 0.0)) / period
        avg_l = (avg_l * (period - 1) + max(-d, 0.0)) / period
    if avg_l == 0:
        return 100.0 if avg_g > 0 else 50.0
    rs = avg_g / avg_l
    return 100.0 - (100.0 / (1.0 + rs))


def atr(bars: List[Dict[str, float]], period: int = 14) -> Optional[float]:
    if len(bars) < period + 1:
        return None
    trs: List[float] = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < period:
        return None
    # Wilder smoothing
    a = sum(trs[:period]) / period
    for tr in trs[period:]:
        a = (a * (period - 1) + tr) / period
    return a


def rsi_series(closes: List[float], period: int = 14) -> List[Optional[float]]:
    """Wilder RSI for every bar (last value equals rsi()); None until bar ``period``."""
    out: List[Optional[float]] = [None] * min(len(closes), period)
    if len(closes) < period + 1:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    avg_g, avg_l = gains / period, losses / period
    for i in range(period, len(closes)):
        if i > period:
            d = closes[i] - closes[i - 1]
            avg_g = (avg_g * (period - 1) + max(d, 0.0)) / period
            avg_l = (avg_l * (period - 1) + max(-d, 0.0)) / period
        if avg_l == 0:
            out.append(100.0 if avg_g > 0 else 50.0)
        else:
            out.append(100.0 - 100.0 / (1.0 + avg_g / avg_l))
    return out


def atr_series(bars: List[Dict[str, float]], period: int = 14) -> List[Optional[float]]:
    """Wilder ATR for every bar (last value equals atr()); None until bar ``period``."""
    out: List[Optional[float]] = [None] * min(len(bars), period)
    if len(bars) < period + 1:
        return out
    trs = [max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"])) for p, b in zip(bars, bars[1:])]
    a = sum(trs[:period]) / period
    out.append(a)
    for tr in trs[period:]:
        a = (a * (period - 1) + tr) / period
        out.append(a)
    return out


def adx(bars: List[Dict[str, float]], period: int = 14) -> Optional[float]:
    if len(bars) < period * 2 + 1:
        return None
    plus_dm: List[float] = []
    minus_dm: List[float] = []
    trs: List[float] = []
    for i in range(1, len(bars)):
        up = bars[i]["h"] - bars[i - 1]["h"]
        dn = bars[i - 1]["l"] - bars[i]["l"]
        plus_dm.append(up if (up > dn and up > 0) else 0.0)
        minus_dm.append(dn if (dn > up and dn > 0) else 0.0)
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))

    def _wilder(vals: List[float]) -> List[float]:
        if len(vals) < period:
            return []
        s = sum(vals[:period])
        out = [s]
        for v in vals[period:]:
            s = s - s / period + v
            out.append(s)
        return out

    tr_s = _wilder(trs)
    p_s = _wilder(plus_dm)
    m_s = _wilder(minus_dm)
    if not tr_s:
        return None
    dxs: List[float] = []
    for tr_v, p_v, m_v in zip(tr_s, p_s, m_s):
        if tr_v <= 0:
            continue
        pdi = 100.0 * p_v / tr_v
        mdi = 100.0 * m_v / tr_v
        denom = pdi + mdi
        if denom <= 0:
            continue
        dxs.append(100.0 * abs(pdi - mdi) / denom)
    if len(dxs) < period:
        return None
    a = sum(dxs[:period]) / period
    for d in dxs[period:]:
        a = (a * (period - 1) + d) / period
    return a


def _swings(bars: List[Dict[str, float]], lookback: int = 5) -> Tuple[Optional[float], Optional[float]]:
    """Fractal swing high/low over the last `lookback*2+1` bars (excluding current forming bar)."""
    if len(bars) < lookback * 2 + 2:
        return None, None
    seg = bars[-(lookback * 2 + 1):]
    mid = lookback
    is_high = all(seg[mid]["h"] >= seg[i]["h"] for i in range(len(seg)) if i != mid)
    is_low = all(seg[mid]["l"] <= seg[i]["l"] for i in range(len(seg)) if i != mid)
    return (seg[mid]["h"] if is_high else None, seg[mid]["l"] if is_low else None)


def compute_features(raw_bars: Any, point: float = 0.01, digits: int = 2) -> Dict[str, Any]:
    bars = _as_bars(raw_bars)
    out: Dict[str, Any] = {
        "bars_count": len(bars),
        "ready": False,
        "last_close": None,
        "ema20": None, "ema50": None, "ema200": None,
        "ema20_slope": None, "ema50_slope": None,
        "rsi14": None, "atr14": None, "atr_pct": None, "adx14": None,
        "macd": None, "macd_signal": None, "macd_hist": None,
        "bb_upper": None, "bb_lower": None, "bb_width_pct": None,
        "realized_vol_pct": None, "vol_ratio": None,
        "momentum_5_pct": None, "momentum_10_pct": None,
        "swing_high": None, "swing_low": None,
        "bos": "NONE", "trend": "RANGE", "range_pos": None,
        "recent_high": None, "recent_low": None,
        "last_bar": None, "point": point, "digits": digits,
    }
    if len(bars) < 10:
        return out
    closes = [b["c"] for b in bars]
    highs = [b["h"] for b in bars]
    lows = [b["l"] for b in bars]
    vols = [b["v"] for b in bars]
    last = closes[-1]
    out["last_close"] = last
    out["last_bar"] = bars[-1]

    e20 = ema_series(closes, 20)
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200) if len(closes) >= 200 else []
    out["ema20"] = e20[-1] if len(closes) >= 20 else None
    out["ema50"] = e50[-1] if len(closes) >= 50 else None
    out["ema200"] = e200[-1] if e200 else None
    if len(e20) >= 6:
        out["ema20_slope"] = e20[-1] - e20[-6]
    if len(e50) >= 6:
        out["ema50_slope"] = e50[-1] - e50[-6]

    out["rsi14"] = rsi(closes, 14)
    a = atr(bars, 14)
    out["atr14"] = a
    if a is not None and last:
        out["atr_pct"] = 100.0 * a / last
    out["adx14"] = adx(bars, 14)

    macd_line = None
    macd_sig = None
    if len(closes) >= 26:
        ema12 = ema_series(closes, 12)
        ema26 = ema_series(closes, 26)
        ml = [x - y for x, y in zip(ema12, ema26)]
        sl = ema_series(ml, 9)
        macd_line = ml[-1]
        macd_sig = sl[-1]
        out["macd"] = round(macd_line, digits + 4)
        out["macd_signal"] = round(macd_sig, digits + 4)
        out["macd_hist"] = round(macd_line - macd_sig, digits + 4)

    if len(closes) >= 20:
        m = sma(closes, 20)
        if m:
            var = sum((c - m) ** 2 for c in closes[-20:]) / 20.0
            sd = math.sqrt(var)
            out["bb_upper"] = m + 2 * sd
            out["bb_lower"] = m - 2 * sd
            if last:
                out["bb_width_pct"] = 100.0 * (4 * sd) / last

    if len(closes) >= 21:
        rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 20, len(closes)) if closes[i - 1] > 0]
        if rets:
            mean = sum(rets) / len(rets)
            out["realized_vol_pct"] = round(math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets)) * 100.0, 4)

    if len(vols) >= 21:
        avg_v = sum(vols[-21:-1]) / 20.0
        if avg_v > 0:
            out["vol_ratio"] = round(vols[-1] / avg_v, 3)

    if len(closes) > 10:
        base5 = closes[-6]
        base10 = closes[-11]
        if base5:
            out["momentum_5_pct"] = round(100.0 * (last - base5) / base5, 4)
        if base10:
            out["momentum_10_pct"] = round(100.0 * (last - base10) / base10, 4)

    sh, sl_ = _swings(bars[:-1], 5)
    out["swing_high"], out["swing_low"] = sh, sl_
    recent = bars[-20:]
    out["recent_high"] = max(b["h"] for b in recent)
    out["recent_low"] = min(b["l"] for b in recent)
    if out["recent_high"] > out["recent_low"]:
        out["range_pos"] = round((last - out["recent_low"]) / (out["recent_high"] - out["recent_low"]), 3)

    prev_high = max(b["h"] for b in bars[-21:-1]) if len(bars) > 21 else None
    prev_low = min(b["l"] for b in bars[-21:-1]) if len(bars) > 21 else None
    if prev_high is not None and last > prev_high:
        out["bos"] = "BULL"
    elif prev_low is not None and last < prev_low:
        out["bos"] = "BEAR"

    # trend classification
    trend = "RANGE"
    if out["ema20"] is not None and out["ema50"] is not None:
        if out["ema20"] > out["ema50"] and last > out["ema50"] and (out["ema20_slope"] or 0) > 0:
            trend = "TREND_UP"
        elif out["ema20"] < out["ema50"] and last < out["ema50"] and (out["ema20_slope"] or 0) < 0:
            trend = "TREND_DOWN"
        elif out["atr_pct"] is not None and out["atr_pct"] > 0.9:
            trend = "VOLATILE"
    out["trend"] = trend
    out["ready"] = len(bars) >= 50 and a is not None
    return out


def features_for_prompt(f: Dict[str, Any]) -> str:
    """Compact JSON-ish text of features (numbers rounded) for LLM grounding."""
    keys = [
        "bars_count", "ready", "last_close", "ema20", "ema50", "ema200", "ema20_slope",
        "rsi14", "atr14", "atr_pct", "adx14", "macd_hist", "bb_width_pct",
        "realized_vol_pct", "vol_ratio", "momentum_5_pct", "momentum_10_pct",
        "swing_high", "swing_low", "recent_high", "recent_low", "bos", "trend", "range_pos",
    ]
    parts = []
    for k in keys:
        v = f.get(k)
        if isinstance(v, float):
            parts.append(f"{k}={v:.5g}")
        else:
            parts.append(f"{k}={v}")
    return ", ".join(parts)
