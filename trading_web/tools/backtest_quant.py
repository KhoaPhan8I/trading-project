"""Read-only walk-forward backtest harness for quant_gold on MT5 M5 bars.

Design invariants:
- Strictly READ-ONLY toward MetaTrader 5: only calls ``initialize``,
  ``symbol_select``, ``symbol_info``, ``copy_rates_from_pos``, and ``shutdown``.
  Never places, modifies, closes, or inspects live positions or orders.
- Reuses the real ``quant_gold.evaluate_quant_gold``, ``live_auto.compute_trailing_sl``,
  and ``live_auto.size_live_volume`` (no strategy or trailing re-implementation).
- Causal simulation: zero lookahead. SL wins ties when SL and TP both fall inside
  one bar's [low, high]. Trailing SL updates at bar close only apply from bar j+1.
- Honest timing comparison:
    * ``bar_close``: evaluates closed bars ``bars[:i+1]`` and enters at bar ``i+1``
      open (ask for BUY, bid for SELL).
    * ``forming``: evaluates ``bars[:i+1] + [first_tick_bar]`` where the forming
      bar is approximated by ``o=h=l=c=bar[i+1].o, v=1.0`` (zero lookahead) and
      enters at bar ``i+1`` open.
      Note: live ``TradingWebApp.build_council_snapshot`` strips ``bars[-1]`` when
      ``forming_last`` is True, so ``bar_close`` reflects the closed-bar feed
      while ``forming`` models the first tick of an unstripped forming bar.
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from trading_web import live_auto, quant_gold  # noqa: E402
from trading_web.app import load_config  # noqa: E402

DEFAULT_SYMBOL = "XAUUSDc"
DEFAULT_SPREAD_POINTS = 200.0
DEFAULT_START_EQUITY = 600.0
DEFAULT_MIN_FOLDS_TRADES = 30
DEFAULT_WARMUP = 50
DEFAULT_SYMBOL_INFO: Dict[str, Any] = {
    "symbol": DEFAULT_SYMBOL,
    "digits": 3,
    "point": 0.001,
    "tick_size": 0.001,
    "tick_value": 0.1,
    "contract_size": 1.0,
    "lot_min": 0.01,
    "lot_step": 0.01,
    "lot_max": 200.0,
    "spread": 200,
    "stops_level": 0,
}


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds")


def _month_str(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m")


def _vpp(symbol_info: Dict[str, Any]) -> float:
    ts = float(symbol_info.get("tick_size") or 0.0)
    tv = float(symbol_info.get("tick_value") or 0.0)
    if ts > 0 and tv > 0:
        return tv / ts
    cs = float(symbol_info.get("contract_size") or 1.0)
    return cs if cs > 0 else 1.0


# ------------------------------------------------------------------ MT5 I/O
def fetch_mt5_bars(
    symbol: str = DEFAULT_SYMBOL,
    target_bars: int = 100000,
    chunk_size: int = 50000,
) -> Tuple[List[Dict[str, float]], Dict[str, Any]]:
    """Read-only paged fetch from the local MetaTrader 5 terminal."""
    import MetaTrader5 as mt5  # type: ignore

    if not mt5.initialize():
        raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}")
    try:
        mt5.symbol_select(symbol, True)
        info = mt5.symbol_info(symbol)
        if info is None:
            raise RuntimeError(f"MT5 symbol_info returned None for {symbol}")
        sym_info = {
            "symbol": symbol,
            "digits": int(info.digits),
            "point": float(info.point or 0.001),
            "tick_size": float(info.trade_tick_size or info.point or 0.001),
            "tick_value": float(info.trade_tick_value or 0.1),
            "contract_size": float(info.trade_contract_size or 1.0),
            "lot_min": float(info.volume_min or 0.01),
            "lot_step": float(info.volume_step or 0.01),
            "lot_max": float(info.volume_max or 50.0),
            "spread": int(getattr(info, "spread", 0) or 0),
            "stops_level": int(getattr(info, "trade_stops_level", 0) or 0),
        }
        tf = mt5.TIMEFRAME_M5
        by_t: Dict[int, Dict[str, float]] = {}
        pos = 0
        while pos < target_bars:
            want = min(chunk_size, target_bars - pos)
            rates = mt5.copy_rates_from_pos(symbol, tf, pos, want)
            if rates is None or len(rates) == 0:
                found = False
                for fallback_sz in (10000, 1000, 100):
                    if fallback_sz >= want:
                        continue
                    rates = mt5.copy_rates_from_pos(symbol, tf, pos, fallback_sz)
                    if rates is not None and len(rates) > 0:
                        found = True
                        break
                if not found:
                    break
            for r in rates:
                t_val = int(r["time"])
                by_t[t_val] = {
                    "t": float(t_val),
                    "o": float(r["open"]),
                    "h": float(r["high"]),
                    "l": float(r["low"]),
                    "c": float(r["close"]),
                    "v": float(r["tick_volume"]),
                }
            pos += len(rates)
            if len(rates) < 100:
                break
        bars = [by_t[k] for k in sorted(by_t.keys())]
        return bars, sym_info
    finally:
        mt5.shutdown()


def save_bars_csv(bars: Sequence[Dict[str, float]], path: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["t", "o", "h", "l", "c", "v"])
        for b in bars:
            w.writerow([int(b["t"]), b["o"], b["h"], b["l"], b["c"], b["v"]])


def load_bars_csv(path: str) -> List[Dict[str, float]]:
    bars: List[Dict[str, float]] = []
    with open(path, "r", newline="", encoding="utf-8") as fh:
        r = csv.DictReader(fh)
        for row in r:
            bars.append({
                "t": float(row["t"]),
                "o": float(row["o"]),
                "h": float(row["h"]),
                "l": float(row["l"]),
                "c": float(row["c"]),
                "v": float(row.get("v", 0.0) or 0.0),
            })
    bars.sort(key=lambda x: x["t"])
    return bars


def load_or_fetch_data(
    csv_path: str,
    symbol: str = DEFAULT_SYMBOL,
    target_bars: int = 100000,
    refresh: bool = False,
) -> Tuple[List[Dict[str, float]], Dict[str, Any]]:
    meta_path = os.path.splitext(csv_path)[0] + "_symbol_info.json"
    if (not refresh) and os.path.isfile(csv_path):
        bars = load_bars_csv(csv_path)
        sym_info = dict(DEFAULT_SYMBOL_INFO)
        if os.path.isfile(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict):
                    sym_info.update(loaded)
            except (OSError, ValueError):
                pass
        return bars, sym_info
    bars, sym_info = fetch_mt5_bars(symbol=symbol, target_bars=target_bars)
    save_bars_csv(bars, csv_path)
    os.makedirs(os.path.dirname(meta_path) or ".", exist_ok=True)
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(sym_info, fh, indent=2)
    return bars, sym_info


# -------------------------------------------- O(N) exact feature streaming
@dataclass
class _IndState:
    count: int = 0
    prev_bar: Optional[Dict[str, float]] = None
    e20: float = 0.0
    e50: float = 0.0
    e200: float = 0.0
    e12: float = 0.0
    e26: float = 0.0
    macd_sig: float = 0.0
    gain_sum: float = 0.0
    loss_sum: float = 0.0
    avg_g: float = 0.0
    avg_l: float = 0.0
    tr_sum: float = 0.0
    atr_val: Optional[float] = None
    dm_tr_sum: float = 0.0
    dm_p_sum: float = 0.0
    dm_m_sum: float = 0.0
    dm_tr_s: float = 0.0
    dm_p_s: float = 0.0
    dm_m_s: float = 0.0
    dx_count: int = 0
    dx_sum: float = 0.0
    adx_val: Optional[float] = None

    def clone(self) -> "_IndState":
        return _IndState(**self.__dict__)


def _step_indicator_state(
    st: _IndState,
    bar: Dict[str, float],
    period: int = 14,
) -> Tuple[Optional[float], Optional[float], Optional[float], float]:
    """Advance Wilder/EMA state by one bar; matches indicators.py identically."""
    c = bar["c"]
    h = bar["h"]
    l = bar["l"]
    k20 = 2.0 / 21.0
    k50 = 2.0 / 51.0
    k200 = 2.0 / 201.0
    k12 = 2.0 / 13.0
    k26 = 2.0 / 27.0
    k9 = 2.0 / 10.0

    if st.count == 0:
        st.e20 = c
        st.e50 = c
        st.e200 = c
        st.e12 = c
        st.e26 = c
        st.macd_sig = 0.0
        st.count = 1
        st.prev_bar = bar
        return None, None, None, 0.0

    prev = st.prev_bar
    assert prev is not None
    pc = prev["c"]
    st.e20 = c * k20 + st.e20 * (1.0 - k20)
    st.e50 = c * k50 + st.e50 * (1.0 - k50)
    st.e200 = c * k200 + st.e200 * (1.0 - k200)
    st.e12 = c * k12 + st.e12 * (1.0 - k12)
    st.e26 = c * k26 + st.e26 * (1.0 - k26)
    macd_line = st.e12 - st.e26
    st.macd_sig = macd_line * k9 + st.macd_sig * (1.0 - k9)
    macd_hist = macd_line - st.macd_sig

    # RSI(14)
    d = c - pc
    g = d if d > 0.0 else 0.0
    ls = -d if d < 0.0 else 0.0
    rsi_val: Optional[float] = None
    if st.count < period:
        st.gain_sum += g
        st.loss_sum += ls
    elif st.count == period:
        st.gain_sum += g
        st.loss_sum += ls
        st.avg_g = st.gain_sum / period
        st.avg_l = st.loss_sum / period
        if st.avg_l == 0.0:
            rsi_val = 100.0 if st.avg_g > 0.0 else 50.0
        else:
            rsi_val = 100.0 - 100.0 / (1.0 + st.avg_g / st.avg_l)
    else:
        st.avg_g = (st.avg_g * (period - 1) + g) / period
        st.avg_l = (st.avg_l * (period - 1) + ls) / period
        if st.avg_l == 0.0:
            rsi_val = 100.0 if st.avg_g > 0.0 else 50.0
        else:
            rsi_val = 100.0 - 100.0 / (1.0 + st.avg_g / st.avg_l)

    # TR / ATR(14)
    tr = max(h - l, abs(h - pc), abs(l - pc))
    if st.count < period:
        st.tr_sum += tr
        st.atr_val = None
    elif st.count == period:
        st.tr_sum += tr
        st.atr_val = st.tr_sum / period
    else:
        st.atr_val = ((st.atr_val or 0.0) * (period - 1) + tr) / period

    # ADX(14) matching indicators.adx
    up = h - prev["h"]
    dn = prev["l"] - l
    pdm = up if (up > dn and up > 0.0) else 0.0
    mdm = dn if (dn > up and dn > 0.0) else 0.0
    if st.count < period:
        st.dm_tr_sum += tr
        st.dm_p_sum += pdm
        st.dm_m_sum += mdm
    else:
        if st.count == period:
            st.dm_tr_s = st.dm_tr_sum + tr
            st.dm_p_s = st.dm_p_sum + pdm
            st.dm_m_s = st.dm_m_sum + mdm
        else:
            st.dm_tr_s = st.dm_tr_s - st.dm_tr_s / period + tr
            st.dm_p_s = st.dm_p_s - st.dm_p_s / period + pdm
            st.dm_m_s = st.dm_m_s - st.dm_m_s / period + mdm
        if st.dm_tr_s > 0.0:
            pdi = 100.0 * st.dm_p_s / st.dm_tr_s
            mdi = 100.0 * st.dm_m_s / st.dm_tr_s
            denom = pdi + mdi
            if denom > 0.0:
                dx = 100.0 * abs(pdi - mdi) / denom
                st.dx_count += 1
                if st.dx_count < period:
                    st.dx_sum += dx
                elif st.dx_count == period:
                    st.dx_sum += dx
                    st.adx_val = st.dx_sum / period
                else:
                    st.adx_val = ((st.adx_val or 0.0) * (period - 1) + dx) / period

    st.count += 1
    st.prev_bar = bar
    # Wait: indicators.adx returns None if len(bars) < period * 2 + 1 (29)
    adx_out = st.adx_val if st.count >= period * 2 + 1 else None
    return rsi_val, st.atr_val, adx_out, macd_hist


def _assemble_feature_dict(
    *,
    bar_count: int,
    bar: Dict[str, float],
    recent_20: Sequence[Dict[str, float]],
    prev_20_high: Optional[float],
    prev_20_low: Optional[float],
    e20: float,
    e50: float,
    e200: float,
    e20_5ago: Optional[float],
    e50_5ago: Optional[float],
    c_5ago: Optional[float],
    rsi14: Optional[float],
    atr14: Optional[float],
    adx14: Optional[float],
    macd_hist: float,
    point: float,
    digits: int,
) -> Dict[str, Any]:
    last = bar["c"]
    out: Dict[str, Any] = {
        "bars_count": bar_count,
        "ready": False,
        "last_close": None,
        "ema20": None, "ema50": None, "ema200": None,
        "ema20_slope": None, "ema50_slope": None,
        "rsi14": None, "atr14": None, "atr_pct": None, "adx14": None,
        "macd": None, "macd_signal": None, "macd_hist": None,
        "momentum_5_pct": None,
        "bos": "NONE", "trend": "RANGE", "range_pos": None,
        "recent_high": None, "recent_low": None,
        "last_bar": None, "point": point, "digits": digits,
    }
    if bar_count < 10:
        return out
    out["last_close"] = last
    out["last_bar"] = bar
    out["ema20"] = e20 if bar_count >= 20 else None
    out["ema50"] = e50 if bar_count >= 50 else None
    out["ema200"] = e200 if bar_count >= 200 else None
    if e20_5ago is not None:
        out["ema20_slope"] = e20 - e20_5ago
    if e50_5ago is not None:
        out["ema50_slope"] = e50 - e50_5ago
    out["rsi14"] = rsi14
    out["atr14"] = atr14
    if atr14 is not None and last:
        out["atr_pct"] = 100.0 * atr14 / last
    out["adx14"] = adx14
    if bar_count >= 26:
        out["macd_hist"] = round(macd_hist, digits + 4)
    if bar_count > 10 and c_5ago:
        out["momentum_5_pct"] = round(100.0 * (last - c_5ago) / c_5ago, 4)

    rh = max(b["h"] for b in recent_20)
    rl = min(b["l"] for b in recent_20)
    out["recent_high"] = rh
    out["recent_low"] = rl
    if rh > rl:
        out["range_pos"] = round((last - rl) / (rh - rl), 3)

    if prev_20_high is not None and prev_20_low is not None:
        if last > prev_20_high:
            out["bos"] = "BULL"
        elif last < prev_20_low:
            out["bos"] = "BEAR"

    trend = "RANGE"
    if out["ema20"] is not None and out["ema50"] is not None:
        if out["ema20"] > out["ema50"] and last > out["ema50"] and (out["ema20_slope"] or 0.0) > 0.0:
            trend = "TREND_UP"
        elif out["ema20"] < out["ema50"] and last < out["ema50"] and (out["ema20_slope"] or 0.0) < 0.0:
            trend = "TREND_DOWN"
        elif out["atr_pct"] is not None and out["atr_pct"] > 0.9:
            trend = "VOLATILE"
    out["trend"] = trend
    out["ready"] = bar_count >= 50 and atr14 is not None
    return out


def precompute_features_series(
    bars: Sequence[Dict[str, float]],
    point: float = 0.001,
    digits: int = 3,
    include_forming: bool = False,
) -> Tuple[List[Dict[str, Any]], List[Optional[float]], List[Optional[Dict[str, Any]]]]:
    """Precompute exact closed-bar features (and optional first-tick forming features)."""
    n = len(bars)
    closed_feats: List[Dict[str, Any]] = []
    atr_closed: List[Optional[float]] = []
    forming_feats: List[Optional[Dict[str, Any]]] = [None] * n

    st = _IndState()
    e20_hist: List[float] = []
    e50_hist: List[float] = []
    c_hist: List[float] = []

    for i, b in enumerate(bars):
        if include_forming and i >= DEFAULT_WARMUP:
            # First-tick approximation of bar i before any H/L/C/V from bar i is known.
            fb = {"t": b["t"], "o": b["o"], "h": b["o"], "l": b["o"], "c": b["o"], "v": 1.0}
            f_st = st.clone()
            f_rsi, f_atr, f_adx, f_macd_h = _step_indicator_state(f_st, fb, period=14)
            f_recent = list(bars[max(0, i - 19):i]) + [fb]
            f_prev_h = max(x["h"] for x in bars[i - 20:i]) if i >= 21 else None
            f_prev_l = min(x["l"] for x in bars[i - 20:i]) if i >= 21 else None
            forming_feats[i] = _assemble_feature_dict(
                bar_count=i + 1,
                bar=fb,
                recent_20=f_recent,
                prev_20_high=f_prev_h,
                prev_20_low=f_prev_l,
                e20=f_st.e20,
                e50=f_st.e50,
                e200=f_st.e200,
                e20_5ago=e20_hist[i - 5] if i >= 5 else None,
                e50_5ago=e50_hist[i - 5] if i >= 5 else None,
                c_5ago=c_hist[i - 5] if i >= 5 else None,
                rsi14=f_rsi,
                atr14=f_atr,
                adx14=f_adx,
                macd_hist=f_macd_h,
                point=point,
                digits=digits,
            )

        rsi14, atr14, adx14, macd_h = _step_indicator_state(st, b, period=14)
        e20_hist.append(st.e20)
        e50_hist.append(st.e50)
        c_hist.append(b["c"])
        recent_20 = bars[max(0, i - 19):i + 1]
        prev_h = max(x["h"] for x in bars[i - 20:i]) if i >= 21 else None
        prev_l = min(x["l"] for x in bars[i - 20:i]) if i >= 21 else None
        feat = _assemble_feature_dict(
            bar_count=i + 1,
            bar=b,
            recent_20=recent_20,
            prev_20_high=prev_h,
            prev_20_low=prev_l,
            e20=st.e20,
            e50=st.e50,
            e200=st.e200,
            e20_5ago=e20_hist[i - 5] if i >= 5 else None,
            e50_5ago=e50_hist[i - 5] if i >= 5 else None,
            c_5ago=c_hist[i - 5] if i >= 5 else None,
            rsi14=rsi14,
            atr14=atr14,
            adx14=adx14,
            macd_hist=macd_h,
            point=point,
            digits=digits,
        )
        closed_feats.append(feat)
        atr_closed.append(atr14)

    return closed_feats, atr_closed, forming_feats


# -------------------------------------------- signal generation & replay
def generate_signals(
    bars: Sequence[Dict[str, float]],
    symbol_info: Dict[str, Any],
    rcfg: Dict[str, Any],
    closed_feats: Sequence[Dict[str, Any]],
    forming_feats: Optional[Sequence[Optional[Dict[str, Any]]]] = None,
    *,
    timing: str = "bar_close",
    spread_points: float = DEFAULT_SPREAD_POINTS,
    warmup: int = DEFAULT_WARMUP,
) -> Dict[int, Dict[str, Any]]:
    """Map entry_bar_idx -> qualified quant_gold output using the real evaluator."""
    point = float(symbol_info.get("point") or 0.001)
    digits = int(symbol_info.get("digits") or 3)
    symbol = str(symbol_info.get("symbol") or DEFAULT_SYMBOL)
    spread_price = float(spread_points) * point
    signals: Dict[int, Dict[str, Any]] = {}
    n = len(bars)
    if timing not in ("bar_close", "forming"):
        raise ValueError(f"unknown timing mode: {timing}")
    if timing == "forming" and forming_feats is None:
        raise ValueError("forming_feats required for timing='forming'")

    for entry_idx in range(max(1, warmup), n):
        bar_open = bars[entry_idx]["o"]
        bid = bar_open
        ask = round(bar_open + spread_price, digits)
        if timing == "bar_close":
            sig_idx = entry_idx - 1
            feat = closed_feats[sig_idx]
            if not feat.get("ready"):
                continue
            win = bars[max(0, sig_idx - 24):sig_idx + 1]
        else:
            feat = forming_feats[entry_idx]  # type: ignore[index]
            if not feat or not feat.get("ready"):
                continue
            fb = feat["last_bar"]
            win = list(bars[max(0, entry_idx - 24):entry_idx]) + [fb]
        snap = {
            "symbol": symbol,
            "timeframe": "M5",
            "point": point,
            "digits": digits,
            "market": {
                "bid": bid,
                "ask": ask,
                "spread_points": spread_points,
                "point": point,
                "digits": digits,
            },
            "bars": win,
            "risk": {"spread_points": spread_points},
        }
        q = quant_gold.evaluate_quant_gold(snap, features=feat, rcfg=rcfg)
        if q.get("qualified") and q.get("action") in ("BUY", "SELL"):
            signals[entry_idx] = q
    return signals


def simulate_trades(
    bars: Sequence[Dict[str, float]],
    symbol_info: Dict[str, Any],
    signals: Dict[int, Dict[str, Any]],
    atr_closed: Sequence[Optional[float]],
    *,
    spread_points: float = DEFAULT_SPREAD_POINTS,
    trailing_be_r: float = 1.0,
    trailing_start_r: float = 1.8,
    trailing_atr_mult: float = 1.0,
    be_atr_buffer: float = 0.15,
    max_open: int = 1,
    one_entry_per_signal_bar: bool = True,
    pyramid_requires_breakeven: bool = True,
    fold_bounds: Optional[Tuple[int, int]] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Causal bar-by-bar trade simulation calling real live_auto.compute_trailing_sl."""
    point = float(symbol_info.get("point") or 0.001)
    digits = int(symbol_info.get("digits") or 3)
    stops_level = int(symbol_info.get("stops_level") or 0)
    spread_price = float(spread_points) * point
    n = len(bars)
    start_idx = fold_bounds[0] if fold_bounds else DEFAULT_WARMUP
    end_idx = fold_bounds[1] if fold_bounds else n
    fold_span = max(1, (end_idx - start_idx))

    def _fold_for(idx: int) -> int:
        pos = max(0, min(fold_span - 1, idx - start_idx))
        return min(4, int(pos * 4 / fold_span) + 1)

    open_pos: List[Dict[str, Any]] = []
    closed: List[Dict[str, Any]] = []
    last_entry_bar = -1

    for j in range(start_idx, end_idx):
        b = bars[j]
        # 1) Open new position at bar j open if signal qualifies and gates allow.
        q = signals.get(j)
        if q is not None and len(open_pos) < max_open:
            side = str(q["action"]).upper()
            can_open = True
            if one_entry_per_signal_bar and last_entry_bar == j:
                can_open = False
            if can_open and open_pos and pyramid_requires_breakeven:
                for p in open_pos:
                    if p["side"] != side:
                        continue
                    if not live_auto.is_position_at_breakeven_or_better(p):
                        can_open = False
                        break
            if can_open:
                entry = float(q["entry"])
                init_sl = float(q["sl"])
                tp = float(q["tp"])
                init_dist = abs(entry - init_sl)
                if entry > 0 and init_sl > 0 and tp > 0 and init_dist > 0:
                    valid_geom = (
                        (side == "BUY" and init_sl < entry < tp)
                        or (side == "SELL" and tp < entry < init_sl)
                    )
                    if valid_geom:
                        open_pos.append({
                            "entry_idx": j,
                            "entry_t": float(b["t"]),
                            "side": side,
                            "entry": entry,
                            "sl": init_sl,
                            "initial_sl": init_sl,
                            "tp": tp,
                            "initial_risk_dist": init_dist,
                            "stage": "INITIAL",
                            "rsi14": q.get("rsi14"),
                            "adx14": q.get("adx14"),
                            "fold": _fold_for(j),
                        })
                        last_entry_bar = j

        # 2) Check SL/TP BEFORE updating trailing SL on bar j (SL wins ties).
        still_open: List[Dict[str, Any]] = []
        for p in open_pos:
            side = p["side"]
            sl = p["sl"]
            tp = p["tp"]
            entry = p["entry"]
            direction = 1.0 if side == "BUY" else -1.0
            exit_price: Optional[float] = None
            exit_reason: Optional[str] = None
            if side == "BUY":
                sl_hit = b["l"] <= sl
                tp_hit = b["h"] >= tp
                if sl_hit:
                    exit_price = min(sl, b["o"]) if b["o"] < sl else sl
                    exit_reason = "SL" if p["stage"] == "INITIAL" else p["stage"]
                elif tp_hit:
                    exit_price = max(tp, b["o"]) if b["o"] > tp else tp
                    exit_reason = "TP"
            else:
                sl_hit = (b["h"] + spread_price) >= sl
                tp_hit = (b["l"] + spread_price) <= tp
                if sl_hit:
                    ask_open = b["o"] + spread_price
                    exit_price = max(sl, ask_open) if ask_open > sl else sl
                    exit_reason = "SL" if p["stage"] == "INITIAL" else p["stage"]
                elif tp_hit:
                    ask_open = b["o"] + spread_price
                    exit_price = min(tp, ask_open) if ask_open < tp else tp
                    exit_reason = "TP"

            if exit_price is not None and exit_reason is not None:
                pnl_r = direction * (exit_price - entry) / p["initial_risk_dist"]
                closed.append({
                    "entry_idx": p["entry_idx"],
                    "exit_idx": j,
                    "entry_t": p["entry_t"],
                    "exit_t": float(b["t"]),
                    "month": _month_str(b["t"]),
                    "side": side,
                    "entry": round(entry, digits),
                    "initial_sl": round(p["initial_sl"], digits),
                    "exit_sl": round(sl, digits),
                    "tp": round(tp, digits),
                    "exit_price": round(exit_price, digits),
                    "initial_risk_dist": round(p["initial_risk_dist"], 6),
                    "pnl_r": round(pnl_r, 6),
                    "exit_reason": exit_reason,
                    "rsi14": p["rsi14"],
                    "adx14": p["adx14"],
                    "fold": p["fold"],
                })
                continue

            # 3) Bar-close trailing stop check via real live_auto.compute_trailing_sl.
            atr = atr_closed[j]
            if atr is not None and atr > 0:
                cur_px = b["c"] if side == "BUY" else (b["c"] + spread_price)
                plan = live_auto.compute_trailing_sl(
                    side=side,
                    entry=entry,
                    current_sl=sl,
                    current_tp=tp,
                    current_price=cur_px,
                    initial_risk_dist=p["initial_risk_dist"],
                    atr=atr,
                    point=point,
                    digits=digits,
                    stops_level=stops_level,
                    spread_points=spread_points,
                    trailing_be_r=trailing_be_r,
                    trailing_start_r=trailing_start_r,
                    trailing_atr_mult=trailing_atr_mult,
                    be_atr_buffer=be_atr_buffer,
                )
                if plan.get("should_modify"):
                    p["sl"] = float(plan["new_sl"])
                    p["stage"] = str(plan.get("stage") or p["stage"])
            still_open.append(p)
        open_pos = still_open

    unclosed_count = len(open_pos)
    closed.sort(key=lambda t: (t["exit_idx"], t["entry_idx"]))
    return closed, unclosed_count


# ----------------------------------------------- metrics & equity curves
def evaluate_equity_curves(
    trades: Sequence[Dict[str, Any]],
    symbol_info: Dict[str, Any],
    *,
    risk_pct: float = 12.0,
    start_equity: float = DEFAULT_START_EQUITY,
    spread_points: float = DEFAULT_SPREAD_POINTS,
    min_target_lot: float = 0.15,
    max_volume: float = 3.0,
    hard_max_risk_pct: float = 32.0,
    min_account_equity_usc: float = 100.0,
) -> Dict[str, Any]:
    """Compute fixed-fraction compounding and live-rule equity curves."""
    point = float(symbol_info.get("point") or 0.001)
    spread_price = float(spread_points) * point
    vpp = _vpp(symbol_info)
    live_cfg = {
        "min_target_lot": min_target_lot,
        "max_volume": max_volume,
        "max_risk_pct": risk_pct,
        "hard_max_risk_pct": hard_max_risk_pct,
        "min_account_equity_usc": min_account_equity_usc,
    }

    # Fixed-fraction compounding in trade-close order.
    eq_ff = float(start_equity)
    peak_ff = eq_ff
    min_ff = eq_ff
    max_dd_pct_ff = 0.0
    for tr in trades:
        eq_ff = max(0.0, eq_ff * (1.0 + (risk_pct / 100.0) * float(tr["pnl_r"])))
        if eq_ff > peak_ff:
            peak_ff = eq_ff
        if eq_ff < min_ff:
            min_ff = eq_ff
        if peak_ff > 0:
            dd = (peak_ff - eq_ff) / peak_ff * 100.0
            if dd > max_dd_pct_ff:
                max_dd_pct_ff = dd

    # Live-rule sizing processed chronologically by (bar_idx, close_before_open).
    events: List[Tuple[int, int, int, Dict[str, Any]]] = []
    for idx, tr in enumerate(trades):
        events.append((int(tr["exit_idx"]), 0, idx, tr))
        events.append((int(tr["entry_idx"]), 1, idx, tr))
    events.sort(key=lambda x: (x[0], x[1], x[2]))

    eq_live = float(start_equity)
    peak_live = eq_live
    min_live = eq_live
    max_dd_pct_live = 0.0
    live_trades = 0
    live_skipped = 0
    live_ruined = False
    open_vols: Dict[int, float] = {}

    for _bar_idx, kind, idx, tr in events:
        if kind == 1:
            if live_ruined or eq_live < min_account_equity_usc:
                live_ruined = True
                continue
            side = str(tr["side"]).upper()
            entry = float(tr["entry"])
            bid = (entry - spread_price) if side == "BUY" else entry
            ask = entry if side == "BUY" else (entry + spread_price)
            quote = {
                "bid": bid,
                "ask": ask,
                "spread_points": spread_points,
                "tick_size": symbol_info.get("tick_size", 0.001),
                "tick_value": symbol_info.get("tick_value", 0.1),
                "contract_size": symbol_info.get("contract_size", 1.0),
                "lot_min": symbol_info.get("lot_min", 0.01),
                "lot_step": symbol_info.get("lot_step", 0.01),
                "lot_max": symbol_info.get("lot_max", 200.0),
            }
            verdict = {
                "symbol": symbol_info.get("symbol", DEFAULT_SYMBOL),
                "action": side,
                "sl": float(tr["initial_sl"]),
                "tp": float(tr["tp"]),
            }
            sizing = live_auto.size_live_volume(
                verdict,
                account={"equity": eq_live, "balance": eq_live},
                quote=quote,
                symbol_cfg=symbol_info,
                live_cfg=live_cfg,
            )
            if not sizing.get("ok"):
                live_skipped += 1
                continue
            open_vols[idx] = float(sizing["volume"])
        else:
            vol = open_vols.pop(idx, None)
            if vol is None:
                continue
            direction = 1.0 if tr["side"] == "BUY" else -1.0
            pnl_ccy = direction * (float(tr["exit_price"]) - float(tr["entry"])) * vol * vpp
            eq_live = max(0.0, eq_live + pnl_ccy)
            live_trades += 1
            if eq_live > peak_live:
                peak_live = eq_live
            if eq_live < min_live:
                min_live = eq_live
            if peak_live > 0:
                dd = (peak_live - eq_live) / peak_live * 100.0
                if dd > max_dd_pct_live:
                    max_dd_pct_live = dd
            if eq_live < min_account_equity_usc:
                live_ruined = True

    return {
        "final_eq_ff": round(eq_ff, 2),
        "min_eq_ff": round(min_ff, 2),
        "max_dd_pct_ff": round(max_dd_pct_ff, 2),
        "final_eq_live": round(eq_live, 2),
        "min_eq_live": round(min_live, 2),
        "max_dd_pct_live": round(max_dd_pct_live, 2),
        "live_trades": live_trades,
        "live_skipped": live_skipped,
        "live_ruined": live_ruined,
    }


def summarize_trades(
    trades: Sequence[Dict[str, Any]],
    symbol_info: Dict[str, Any],
    *,
    risk_pct: float = 12.0,
    start_equity: float = DEFAULT_START_EQUITY,
    spread_points: float = DEFAULT_SPREAD_POINTS,
) -> Dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "trades": 0, "wins": 0, "losses": 0, "be": 0,
            "win_rate": 0.0, "avg_r": 0.0, "expectancy_r": 0.0, "total_r": 0.0,
            "profit_factor": 0.0, "max_dd_r": 0.0, "longest_losing_streak": 0,
            "final_eq_ff": round(start_equity, 2), "min_eq_ff": round(start_equity, 2),
            "max_dd_pct_ff": 0.0,
            "final_eq_live": round(start_equity, 2), "min_eq_live": round(start_equity, 2),
            "max_dd_pct_live": 0.0, "live_trades": 0, "live_skipped": 0, "live_ruined": False,
        }
    wins = 0
    losses = 0
    be = 0
    gross_win_r = 0.0
    gross_loss_r = 0.0
    cum_r = 0.0
    peak_r = 0.0
    max_dd_r = 0.0
    cur_streak = 0
    max_streak = 0
    for tr in trades:
        r = float(tr["pnl_r"])
        if r > 1e-6:
            wins += 1
            gross_win_r += r
            cur_streak = 0
        elif r < -1e-6:
            losses += 1
            gross_loss_r += -r
            cur_streak += 1
            if cur_streak > max_streak:
                max_streak = cur_streak
        else:
            be += 1
            cur_streak = 0
        cum_r += r
        if cum_r > peak_r:
            peak_r = cum_r
        dd_r = peak_r - cum_r
        if dd_r > max_dd_r:
            max_dd_r = dd_r

    total_r = gross_win_r - gross_loss_r
    pf = (gross_win_r / gross_loss_r) if gross_loss_r > 0 else (999.0 if gross_win_r > 0 else 0.0)
    eq = evaluate_equity_curves(
        trades, symbol_info, risk_pct=risk_pct, start_equity=start_equity, spread_points=spread_points,
    )
    return {
        "trades": n,
        "wins": wins,
        "losses": losses,
        "be": be,
        "win_rate": round(wins / n * 100.0, 2),
        "avg_r": round(total_r / n, 4),
        "expectancy_r": round(total_r / n, 4),
        "total_r": round(total_r, 3),
        "profit_factor": round(pf, 3),
        "max_dd_r": round(max_dd_r, 3),
        "longest_losing_streak": max_streak,
        **eq,
    }


def split_monthly(
    trades: Sequence[Dict[str, Any]],
    symbol_info: Dict[str, Any],
    *,
    risk_pct: float = 12.0,
    start_equity: float = DEFAULT_START_EQUITY,
    spread_points: float = DEFAULT_SPREAD_POINTS,
) -> List[Dict[str, Any]]:
    by_month: Dict[str, List[Dict[str, Any]]] = {}
    for tr in trades:
        by_month.setdefault(tr["month"], []).append(tr)
    rows: List[Dict[str, Any]] = []
    eq_ff = float(start_equity)
    for m in sorted(by_month.keys()):
        mtr = by_month[m]
        stats = summarize_trades(mtr, symbol_info, risk_pct=risk_pct, start_equity=eq_ff, spread_points=spread_points)
        rows.append({"month": m, **stats, "seq_ff_start": round(eq_ff, 2), "seq_ff_end": stats["final_eq_ff"]})
        eq_ff = stats["final_eq_ff"]
    return rows


def split_walk_forward(
    trades: Sequence[Dict[str, Any]],
    bars: Sequence[Dict[str, float]],
    symbol_info: Dict[str, Any],
    *,
    risk_pct: float = 12.0,
    start_equity: float = DEFAULT_START_EQUITY,
    spread_points: float = DEFAULT_SPREAD_POINTS,
    warmup: int = DEFAULT_WARMUP,
) -> List[Dict[str, Any]]:
    n = len(bars)
    span = max(1, n - warmup)
    folds: List[Dict[str, Any]] = []
    for k in range(1, 5):
        lo = warmup + int((k - 1) * span / 4)
        hi = warmup + int(k * span / 4) - 1 if k < 4 else n - 1
        ftr = [t for t in trades if int(t["fold"]) == k]
        stats = summarize_trades(ftr, symbol_info, risk_pct=risk_pct, start_equity=start_equity, spread_points=spread_points)
        folds.append({
            "fold": f"F{k}",
            "start_iso": _iso_utc(bars[lo]["t"]) if lo < n else "",
            "end_iso": _iso_utc(bars[hi]["t"]) if hi < n else "",
            "significant": stats["trades"] >= DEFAULT_MIN_FOLDS_TRADES,
            **stats,
        })
    return folds


def check_oos_pass(
    candidate_folds: Sequence[Dict[str, Any]],
    baseline_folds: Sequence[Dict[str, Any]],
    candidate_all: Dict[str, Any],
    baseline_all: Dict[str, Any],
    oos_trades_cand: Sequence[Dict[str, Any]],
    oos_trades_base: Sequence[Dict[str, Any]],
    symbol_info: Dict[str, Any],
    spread_points: float = DEFAULT_SPREAD_POINTS,
) -> Dict[str, Any]:
    """Strict walk-forward OOS pass rule across F2..F4."""
    oos_cand_folds = candidate_folds[1:]
    oos_base_folds = baseline_folds[1:]
    min_fold_n = min(f["trades"] for f in oos_cand_folds)
    sig_ok = all(f["trades"] >= DEFAULT_MIN_FOLDS_TRADES for f in oos_cand_folds)
    wins_folds = sum(
        1 for fc, fb in zip(oos_cand_folds, oos_base_folds)
        if fc["expectancy_r"] > fb["expectancy_r"]
    )
    oos_c = summarize_trades(oos_trades_cand, symbol_info, spread_points=spread_points)
    oos_b = summarize_trades(oos_trades_base, symbol_info, spread_points=spread_points)
    exp_better = oos_c["expectancy_r"] > oos_b["expectancy_r"]
    dd_oos_ok = oos_c["max_dd_r"] <= oos_b["max_dd_r"] + 1e-9
    dd_all_ok = candidate_all["max_dd_r"] <= baseline_all["max_dd_r"] + 1e-9
    passed = bool(sig_ok and exp_better and wins_folds >= 2 and dd_oos_ok and dd_all_ok)
    reasons: List[str] = []
    if not sig_ok:
        reasons.append(f"fold_trades<{DEFAULT_MIN_FOLDS_TRADES}(min={min_fold_n})")
    if not exp_better:
        reasons.append(f"oos_exp({oos_c['expectancy_r']:+.4f})<=base({oos_b['expectancy_r']:+.4f})")
    if wins_folds < 2:
        reasons.append(f"folds_beating_base={wins_folds}/3")
    if not dd_oos_ok:
        reasons.append(f"oos_dd_r({oos_c['max_dd_r']:.3f})>base({oos_b['max_dd_r']:.3f})")
    if not dd_all_ok:
        reasons.append(f"full_dd_r({candidate_all['max_dd_r']:.3f})>base({baseline_all['max_dd_r']:.3f})")
    return {
        "passed": passed,
        "oos_exp_r": oos_c["expectancy_r"],
        "base_oos_exp_r": oos_b["expectancy_r"],
        "oos_dd_r": oos_c["max_dd_r"],
        "base_oos_dd_r": oos_b["max_dd_r"],
        "oos_trades": oos_c["trades"],
        "folds_beating_base": wins_folds,
        "reasons": reasons,
    }


# ---------------------------------------------------- variant suite runner
def _v310_baseline_rcfg(base_rcfg: Dict[str, Any]) -> Dict[str, Any]:
    """Pin v3.1.0 baseline parameters so A_baseline stays invariant across profile upgrades."""
    rcfg = copy.deepcopy(base_rcfg)
    rcfg.update({
        "quant_adx_floor": 22.0,
        "quant_pullback_enabled": True,
        "quant_rsi_no_chase_floor": 20.0,
        "quant_max_dist_ema20_atr": 3.0,
    })
    return rcfg


def build_variant_specs(base_rcfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    v310_rcfg = _v310_baseline_rcfg(base_rcfg)

    def _spec(
        name: str,
        group: str,
        *,
        timing: str = "bar_close",
        rcfg_ov: Optional[Dict[str, Any]] = None,
        trailing_be_r: float = 1.0,
        trailing_start_r: float = 1.8,
        trailing_atr_mult: float = 1.0,
        risk_pct: float = 12.0,
        max_open: int = 1,
        pyramid_requires_breakeven: bool = True,
    ) -> Dict[str, Any]:
        rcfg = copy.deepcopy(v310_rcfg)
        if rcfg_ov:
            rcfg.update(rcfg_ov)
        return {
            "name": name,
            "group": group,
            "timing": timing,
            "rcfg": rcfg,
            "trailing_be_r": trailing_be_r,
            "trailing_start_r": trailing_start_r,
            "trailing_atr_mult": trailing_atr_mult,
            "risk_pct": risk_pct,
            "max_open": max_open,
            "pyramid_requires_breakeven": pyramid_requires_breakeven,
        }

    specs: List[Dict[str, Any]] = [
        # A: baseline & pyramiding diagnostic
        _spec("A_baseline", "A"),
        _spec("A_pyramid_be", "A", max_open=2, pyramid_requires_breakeven=True),
        # B: RSI no-chase & EMA20 distance
        _spec("B_rsi_22", "B", rcfg_ov={"quant_rsi_no_chase_floor": 22.0}),
        _spec("B_rsi_25", "B", rcfg_ov={"quant_rsi_no_chase_floor": 25.0}),
        _spec("B_rsi_28", "B", rcfg_ov={"quant_rsi_no_chase_floor": 28.0}),
        _spec("B_rsi_30", "B", rcfg_ov={"quant_rsi_no_chase_floor": 30.0}),
        _spec("B_ema_dist_1.0", "B", rcfg_ov={"quant_max_dist_ema20_atr": 1.0}),
        _spec("B_ema_dist_1.5", "B", rcfg_ov={"quant_max_dist_ema20_atr": 1.5}),
        _spec("B_ema_dist_2.0", "B", rcfg_ov={"quant_max_dist_ema20_atr": 2.0}),
        # C: timing
        _spec("C_forming", "C", timing="forming"),
        # D: single-axis trailing variants
        _spec("D_be_0.8", "D", trailing_be_r=0.8),
        _spec("D_be_1.2", "D", trailing_be_r=1.2),
        _spec("D_start_1.5", "D", trailing_start_r=1.5),
        _spec("D_start_2.2", "D", trailing_start_r=2.2),
        _spec("D_mult_0.8", "D", trailing_atr_mult=0.8),
        _spec("D_mult_1.5", "D", trailing_atr_mult=1.5),
        # E: ADX floor & pullback branch
        _spec("E_adx_18", "E", rcfg_ov={"quant_adx_floor": 18.0}),
        _spec("E_adx_28", "E", rcfg_ov={"quant_adx_floor": 28.0}),
        _spec("E_pullback_off", "E", rcfg_ov={"quant_pullback_enabled": False}),
        _spec("E_adx_28_pullback_off", "E", rcfg_ov={"quant_adx_floor": 28.0, "quant_pullback_enabled": False}),
        # F: risk %
        _spec("F_risk_6", "F", risk_pct=6.0),
        _spec("F_risk_9", "F", risk_pct=9.0),
        _spec("F_risk_12", "F", risk_pct=12.0),
        # G: combined OOS candidates (v3.2.0 adopted & v3.3.0 research reference)
        _spec("G_v320_adx28_ema2.0", "G", rcfg_ov={"quant_adx_floor": 28.0, "quant_max_dist_ema20_atr": 2.0}, risk_pct=12.0),
        _spec("G_v320_risk_6", "G", rcfg_ov={"quant_adx_floor": 28.0, "quant_max_dist_ema20_atr": 2.0}, risk_pct=6.0),
        _spec("G_v320_risk_9", "G", rcfg_ov={"quant_adx_floor": 28.0, "quant_max_dist_ema20_atr": 2.0}, risk_pct=9.0),
        _spec("G_v330_adx28_ema1.5_st2.2", "G", rcfg_ov={"quant_adx_floor": 28.0, "quant_max_dist_ema20_atr": 1.5}, trailing_start_r=2.2, risk_pct=12.0),
    ]
    return specs


def run_suite(
    bars: Sequence[Dict[str, float]],
    symbol_info: Dict[str, Any],
    base_rcfg: Dict[str, Any],
    *,
    spread_points: float = DEFAULT_SPREAD_POINTS,
    start_equity: float = DEFAULT_START_EQUITY,
    include_trailing_grid: bool = True,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    closed_feats, atr_closed, forming_feats = precompute_features_series(
        bars,
        point=float(symbol_info.get("point") or 0.001),
        digits=int(symbol_info.get("digits") or 3),
        include_forming=True,
    )
    sig_cache: Dict[Tuple[Any, ...], Dict[int, Dict[str, Any]]] = {}

    def _get_signals(timing: str, rcfg: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
        key = (
            timing,
            float(rcfg.get("quant_adx_floor", 22.0)),
            bool(rcfg.get("quant_pullback_enabled", True)),
            float(rcfg.get("quant_rsi_no_chase_floor", 20.0)),
            float(rcfg.get("quant_max_dist_ema20_atr", 3.0)),
        )
        if key not in sig_cache:
            sig_cache[key] = generate_signals(
                bars, symbol_info, rcfg, closed_feats, forming_feats,
                timing=timing, spread_points=spread_points,
            )
        return sig_cache[key]

    specs = build_variant_specs(base_rcfg)
    results: List[Dict[str, Any]] = []
    base_folds: List[Dict[str, Any]] = []
    base_all: Dict[str, Any] = {}
    base_oos_trades: List[Dict[str, Any]] = []
    base_monthly: List[Dict[str, Any]] = []

    for sp in specs:
        sigs = _get_signals(sp["timing"], sp["rcfg"])
        trades, unclosed = simulate_trades(
            bars, symbol_info, sigs, atr_closed,
            spread_points=spread_points,
            trailing_be_r=sp["trailing_be_r"],
            trailing_start_r=sp["trailing_start_r"],
            trailing_atr_mult=sp["trailing_atr_mult"],
            max_open=sp["max_open"],
            pyramid_requires_breakeven=sp["pyramid_requires_breakeven"],
        )
        summary = summarize_trades(
            trades, symbol_info, risk_pct=sp["risk_pct"],
            start_equity=start_equity, spread_points=spread_points,
        )
        folds = split_walk_forward(
            trades, bars, symbol_info, risk_pct=sp["risk_pct"],
            start_equity=start_equity, spread_points=spread_points,
        )
        monthly = split_monthly(
            trades, symbol_info, risk_pct=sp["risk_pct"],
            start_equity=start_equity, spread_points=spread_points,
        )
        oos_trades = [t for t in trades if int(t["fold"]) >= 2]
        if sp["name"] == "A_baseline":
            base_folds = folds
            base_all = summary
            base_oos_trades = oos_trades
            base_monthly = monthly
            oos_check = {"passed": False, "is_baseline": True, "reasons": ["baseline"]}
        else:
            oos_check = check_oos_pass(
                folds, base_folds, summary, base_all, oos_trades, base_oos_trades,
                symbol_info, spread_points=spread_points,
            )
        results.append({
            "name": sp["name"],
            "group": sp["group"],
            "timing": sp["timing"],
            "params": {
                "quant_adx_floor": sp["rcfg"].get("quant_adx_floor", 22.0),
                "quant_pullback_enabled": sp["rcfg"].get("quant_pullback_enabled", True),
                "quant_rsi_no_chase_floor": sp["rcfg"].get("quant_rsi_no_chase_floor", 20.0),
                "quant_max_dist_ema20_atr": sp["rcfg"].get("quant_max_dist_ema20_atr", 3.0),
                "trailing_be_r": sp["trailing_be_r"],
                "trailing_start_r": sp["trailing_start_r"],
                "trailing_atr_mult": sp["trailing_atr_mult"],
                "risk_pct": sp["risk_pct"],
                "max_open": sp["max_open"],
            },
            "unclosed": unclosed,
            "summary": summary,
            "folds": folds,
            "oos_check": oos_check,
            "monthly": monthly if sp["group"] in ("A", "F", "G") else [],
        })

    # Optional full 3x3x3 trailing grid on pinned v3.1.0 baseline signals.
    grid_rows: List[Dict[str, Any]] = []
    if include_trailing_grid:
        base_sigs = _get_signals("bar_close", _v310_baseline_rcfg(base_rcfg))
        for be_r in (0.8, 1.0, 1.2):
            for st_r in (1.5, 1.8, 2.2):
                for mult in (0.8, 1.0, 1.5):
                    trades, _ = simulate_trades(
                        bars, symbol_info, base_sigs, atr_closed,
                        spread_points=spread_points,
                        trailing_be_r=be_r, trailing_start_r=st_r, trailing_atr_mult=mult,
                    )
                    summary = summarize_trades(trades, symbol_info, risk_pct=12.0, start_equity=start_equity, spread_points=spread_points)
                    folds = split_walk_forward(trades, bars, symbol_info, risk_pct=12.0, start_equity=start_equity, spread_points=spread_points)
                    oos_trades = [t for t in trades if int(t["fold"]) >= 2]
                    oos_check = check_oos_pass(folds, base_folds, summary, base_all, oos_trades, base_oos_trades, symbol_info, spread_points=spread_points)
                    grid_rows.append({
                        "trailing_be_r": be_r,
                        "trailing_start_r": st_r,
                        "trailing_atr_mult": mult,
                        "f1_exp_r": folds[0]["expectancy_r"],
                        "f2_exp_r": folds[1]["expectancy_r"],
                        "f3_exp_r": folds[2]["expectancy_r"],
                        "f4_exp_r": folds[3]["expectancy_r"],
                        "summary": summary,
                        "oos_check": oos_check,
                    })
        grid_rows.sort(key=lambda r: (r["oos_check"]["passed"], r["oos_check"]["oos_exp_r"]), reverse=True)

    elapsed = round(time.perf_counter() - t0, 2)
    return {
        "meta": {
            "symbol": symbol_info.get("symbol", DEFAULT_SYMBOL),
            "timeframe": "M5",
            "bars_count": len(bars),
            "start_utc": _iso_utc(bars[0]["t"]) if bars else "",
            "end_utc": _iso_utc(bars[-1]["t"]) if bars else "",
            "spread_points": spread_points,
            "start_equity_usc": start_equity,
            "symbol_info": symbol_info,
            "elapsed_sec": elapsed,
        },
        "variants": results,
        "baseline_monthly": base_monthly,
        "trailing_grid_3x3x3": grid_rows,
    }


def format_summary_table(report: Dict[str, Any]) -> str:
    meta = report["meta"]
    lines = [
        f"Dataset: {meta['symbol']} {meta['timeframe']} | bars={meta['bars_count']} | "
        f"{meta['start_utc']} -> {meta['end_utc']} | spread={meta['spread_points']}pts | "
        f"start={meta['start_equity_usc']} USC | elapsed={meta['elapsed_sec']}s",
        "",
        "| Variant | Trades | Win% | Exp(R) | PF | MaxDD(R) | DD% FF | DD% Live | LoseStrk | Eq FF | Eq Live | OOS Pass |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for v in report["variants"]:
        s = v["summary"]
        oc = v["oos_check"]
        tag = "BASE" if oc.get("is_baseline") else ("PASS" if oc["passed"] else "NO")
        lines.append(
            f"| {v['name']} | {s['trades']} | {s['win_rate']:.2f} | {s['expectancy_r']:+.4f} | "
            f"{s['profit_factor']:.3f} | {s['max_dd_r']:.2f} | {s['max_dd_pct_ff']:.1f} | "
            f"{s['max_dd_pct_live']:.1f} | {s['longest_losing_streak']} | {s['final_eq_ff']:.1f} | "
            f"{s['final_eq_live']:.1f}{' (RUIN)' if s['live_ruined'] else ''} | {tag} |"
        )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only XAUUSDc M5 walk-forward backtest for quant_gold.")
    ap.add_argument("--cache", default=os.path.join(_ROOT, ".scratch", "xauusdc_m5_bars.csv"))
    ap.add_argument("--csv", default="", help="Alias for an existing CSV file (offline mode).")
    ap.add_argument("--symbol", default=DEFAULT_SYMBOL)
    ap.add_argument("--target-bars", type=int, default=100000)
    ap.add_argument("--spread-points", type=float, default=DEFAULT_SPREAD_POINTS)
    ap.add_argument("--start-equity", type=float, default=DEFAULT_START_EQUITY)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--no-grid", action="store_true")
    ap.add_argument("--report-json", default="")
    args = ap.parse_args(argv)

    csv_path = args.csv or args.cache
    bars, sym_info = load_or_fetch_data(
        csv_path,
        symbol=args.symbol,
        target_bars=args.target_bars,
        refresh=bool(args.refresh) and not bool(args.csv),
    )
    cfg = load_config(profile="xauusd_x10_live")
    report = run_suite(
        bars,
        sym_info,
        cfg["risk"],
        spread_points=args.spread_points,
        start_equity=args.start_equity,
        include_trailing_grid=not args.no_grid,
    )
    print(format_summary_table(report))
    if args.report_json:
        os.makedirs(os.path.dirname(args.report_json) or ".", exist_ok=True)
        with open(args.report_json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
