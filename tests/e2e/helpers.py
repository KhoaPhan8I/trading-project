"""Deterministic synthetic multi-timeframe (MTF) market data & cache helpers for E2E tests."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from gold_trading_system.config import BrokerSymbolSpec, get_default_symbol_spec
from gold_trading_system.mt5_bridge import SymbolLiveQuote

NPZ_BAR_DTYPE = np.dtype(
    [
        ("time", "<i8"),
        ("open", "<f8"),
        ("high", "<f8"),
        ("low", "<f8"),
        ("close", "<f8"),
        ("tick_volume", "<i8"),
        ("spread", "<i4"),
        ("real_volume", "<i8"),
    ]
)

MT5_TF_CODES: Dict[str, int] = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 16385,
    "H4": 16388,
    "D1": 16408,
}


@dataclass
class SyntheticMTFBundle:
    """Coherent M5/M15/M30/H1/H4/D1 frames, live quote, and MT5 structured rate arrays."""

    symbol: str
    spec: BrokerSymbolSpec
    scenario: str
    end_time: datetime
    df_m5: pd.DataFrame
    df_m15: pd.DataFrame
    df_m30: pd.DataFrame
    df_h1: pd.DataFrame
    df_h4: pd.DataFrame
    df_d1: pd.DataFrame
    quote: SymbolLiveQuote
    rates_by_tf: Dict[int, np.ndarray]


def _default_weekday_end_time(scenario: str) -> datetime:
    """Choose a deterministic weekday UTC timestamp appropriate for each scenario."""
    base_day = datetime(2026, 10, 13, 0, 0, 0, tzinfo=timezone.utc)  # Tuesday
    if scenario == "asian_breakout":
        return base_day.replace(hour=9, minute=30)
    if scenario == "liquidity_sweep":
        return base_day.replace(hour=10, minute=15)
    if scenario == "h4_breakout_pullback":
        return base_day.replace(hour=12, minute=0)
    if scenario == "m30_vwap_pullback":
        return base_day.replace(hour=14, minute=0)
    return base_day.replace(hour=14, minute=0)


def _df_to_mt5_rates(df: pd.DataFrame) -> np.ndarray:
    n = len(df)
    arr = np.zeros(n, dtype=NPZ_BAR_DTYPE)
    times = pd.to_datetime(df["time"], utc=True)
    arr["time"] = (times.astype("int64") // 10**9).to_numpy(dtype="<i8")
    arr["open"] = df["open"].to_numpy(dtype="<f8")
    arr["high"] = df["high"].to_numpy(dtype="<f8")
    arr["low"] = df["low"].to_numpy(dtype="<f8")
    arr["close"] = df["close"].to_numpy(dtype="<f8")
    arr["tick_volume"] = df["tick_volume"].to_numpy(dtype="<i8")
    arr["spread"] = df["spread"].to_numpy(dtype="<i4")
    arr["real_volume"] = 0
    return arr


def _resample_ohlcv(df_base: pd.DataFrame, rule: str, spread_pts: int) -> pd.DataFrame:
    indexed = df_base.set_index("time")
    agg = (
        indexed.resample(rule, label="left", closed="left")
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            tick_volume=("tick_volume", "sum"),
            spread=("spread", "mean"),
        )
        .dropna(subset=["open", "close"])
        .reset_index()
    )
    agg["tick_volume"] = agg["tick_volume"].astype("int64").clip(lower=1)
    agg["spread"] = agg["spread"].round().astype("int32")
    if agg.empty:
        return pd.DataFrame(columns=["time", "open", "high", "low", "close", "tick_volume", "spread"])
    return agg[["time", "open", "high", "low", "close", "tick_volume", "spread"]]


def _build_m5_from_m15(df_m15: pd.DataFrame, digits: int) -> pd.DataFrame:
    """Split each M15 bar into 3 coherent M5 bars matching OHLC envelope and final close."""
    rows = []
    for row in df_m15.itertuples(index=False):
        t0 = row.time
        o, h, l, c = float(row.open), float(row.high), float(row.low), float(row.close)
        vol = max(1, int(row.tick_volume) // 3)
        sp = int(row.spread)
        mid1 = round(o + (h - o) * 0.5, digits)
        mid2 = round(l + (c - l) * 0.5, digits)
        sub_bars = [
            (t0, o, h, min(o, mid1), mid1),
            (t0 + timedelta(minutes=5), mid1, max(mid1, mid2), l, mid2),
            (t0 + timedelta(minutes=10), mid2, max(mid2, c), min(mid2, c), c),
        ]
        for ts, bo, bh, bl, bc in sub_bars:
            bh_c = round(max(bh, bo, bc), digits)
            bl_c = round(min(bl, bo, bc), digits)
            rows.append((ts, round(bo, digits), bh_c, bl_c, round(bc, digits), vol, sp))
    return pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "tick_volume", "spread"])


def _enforce_ohlc(df: pd.DataFrame, digits: int) -> pd.DataFrame:
    out = df.copy()
    for col in ("open", "high", "low", "close"):
        out[col] = out[col].astype("float64").round(digits)
    out["high"] = np.maximum(out["high"], np.maximum(out["open"], out["close"])).round(digits)
    out["low"] = np.minimum(out["low"], np.minimum(out["open"], out["close"])).round(digits)
    out["tick_volume"] = out["tick_volume"].astype("int64").clip(lower=1)
    out["spread"] = out["spread"].astype("int32")
    return out


def generate_mtf_bundle(
    symbol: str = "XAUUSDm",
    scenario: str = "trending_bull",
    end_time: Optional[datetime] = None,
    m15_bars: int = 4400,
    seed: int = 42,
    include_forming_bar: bool = False,
    spread_points: Optional[int] = None,
) -> SyntheticMTFBundle:
    """Generate deterministic, cross-timeframe coherent OHLCV frames for XAUUSDm / BTCUSDm.

    `m15_bars >= 4400` yields `>= 275` H4 bars (`> 200` for H4 EMA200) and `>= 45` D1 bars,
    plus `> 2000` M15 bars required by `M15_HISTORY_BARS`.
    """
    spec = get_default_symbol_spec(symbol)
    is_btc = "BTC" in symbol.upper()
    is_fx = not ("XAU" in symbol.upper() or "GOLD" in symbol.upper() or is_btc)
    digits = spec.digits
    point = spec.point

    if end_time is None:
        as_of = _default_weekday_end_time(scenario)
    else:
        as_of = end_time if end_time.tzinfo is not None else end_time.replace(tzinfo=timezone.utc)
        as_of = as_of.astimezone(timezone.utc)

    # Align closed M15 bars so the last closed bar opens at as_of - 15m (or at as_of if forming bar requested)
    floored_min = (as_of.minute // 15) * 15
    bar_boundary = as_of.replace(minute=floored_min, second=0, microsecond=0)
    last_open = bar_boundary if include_forming_bar else (bar_boundary - timedelta(minutes=15))

    n_bars = max(2200, int(m15_bars))
    times = [last_open - timedelta(minutes=15 * (n_bars - 1 - i)) for i in range(n_bars)]

    base_price = 85000.0 if is_btc else (1.10000 if is_fx else 4150.0)
    bar_amp = 160.0 if is_btc else (0.0012 if is_fx else 3.2)
    default_spread_pts = 1150 if is_btc else (240 if not is_fx else 15)
    sp_pts = int(spread_points if spread_points is not None else default_spread_pts)

    rng = np.random.default_rng(seed)
    idx_arr = np.arange(n_bars, dtype="float64")

    if scenario == "ranging":
        center = base_price + (bar_amp * 1.5) * np.sin(idx_arr * 0.14) + rng.normal(0.0, bar_amp * 0.15, n_bars)
    elif scenario == "m30_vwap_pullback":
        # Strong steady uptrend so H4 Close > H4 EMA50 > H4 EMA200, then intraday oscillation around VWAP
        trend_step = (22.0 if is_btc else (0.0001 if is_fx else 0.08))
        center = (base_price - trend_step * n_bars * 0.5) + trend_step * idx_arr + (bar_amp * 0.4) * np.sin(idx_arr * 0.2)
    elif scenario == "h4_breakout_pullback":
        # Gentle uptrend over history so H4 EMA50 > H4 EMA200, then tight consolidation channel, breakout, pullback
        trend_step = (15.0 if is_btc else (0.00008 if is_fx else 0.05))
        center = (base_price - trend_step * n_bars * 0.5) + trend_step * idx_arr + (bar_amp * 0.35) * np.sin(idx_arr * 0.12)
    elif scenario == "asian_breakout":
        trend_step = (8.0 if is_btc else (0.00004 if is_fx else 0.025))
        center = (base_price - trend_step * n_bars * 0.4) + trend_step * idx_arr + (bar_amp * 0.3) * np.sin(idx_arr * 0.15)
    elif scenario == "liquidity_sweep":
        trend_step = (6.0 if is_btc else (0.00003 if is_fx else 0.02))
        center = (base_price - trend_step * n_bars * 0.3) + trend_step * idx_arr + (bar_amp * 0.25) * np.sin(idx_arr * 0.18)
    else:  # trending_bull
        trend_step = (18.0 if is_btc else (0.0001 if is_fx else 0.06))
        center = (base_price - trend_step * n_bars * 0.5) + trend_step * idx_arr + (bar_amp * 0.4) * np.sin(idx_arr * 0.16)

    opens = np.empty(n_bars, dtype="float64")
    closes = np.empty(n_bars, dtype="float64")
    highs = np.empty(n_bars, dtype="float64")
    lows = np.empty(n_bars, dtype="float64")
    vols = rng.integers(80, 260, size=n_bars, dtype="int64")

    opens[0] = center[0]
    for i in range(n_bars):
        if i > 0:
            opens[i] = closes[i - 1]
        closes[i] = center[i]
        wick_up = bar_amp * (0.35 + 0.25 * abs(np.sin(i * 0.31)))
        wick_dn = bar_amp * (0.35 + 0.25 * abs(np.cos(i * 0.27)))
        highs[i] = max(opens[i], closes[i]) + wick_up
        lows[i] = min(opens[i], closes[i]) - wick_dn

    df_m15 = pd.DataFrame(
        {
            "time": pd.DatetimeIndex(times, tz="UTC"),
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "tick_volume": vols,
            "spread": np.full(n_bars, sp_pts, dtype="int32"),
        }
    )

    # Scenario tail sculpting (strictly matching cross-timeframe constraints)
    if scenario == "h4_breakout_pullback":
        # H4 bar boundaries are 00, 04, 08, 12, 16, 20 UTC. With end_time=12:00 UTC,
        # the last closed H4 bar opens at 08:00 UTC (16 M15 bars per H4 bar).
        # H4 iloc[-25:-4] (bars -400..-64 in M15): tight channel below channel_high
        # H4 iloc[-3] (bars -48..-32 in M15): breakout close above channel_high + 0.6*H4_ATR
        # H4 iloc[-2..-1] (bars -32.. in M15): pullback back to [channel_high - 0.15*H4_ATR, channel_high + 0.25*H4_ATR]
        channel_anchor = float(df_m15["close"].iloc[-420])
        h4_step_atr = 900.0 if is_btc else 18.0
        chan_low = channel_anchor - 0.8 * h4_step_atr
        chan_high = channel_anchor + 0.4 * h4_step_atr

        # Bars -400..-49 (H4 -25..-4): bounded consolidation inside [chan_low, chan_high]
        for j in range(n_bars - 400, n_bars - 48):
            phase = ((j - (n_bars - 400)) % 32) / 32.0
            px = chan_low + 0.25 * h4_step_atr + (0.70 * h4_step_atr) * (0.5 + 0.4 * np.sin(phase * 2.0 * np.pi))
            prev_c = float(df_m15.loc[j - 1, "close"])
            df_m15.loc[j, "open"] = prev_c
            df_m15.loc[j, "close"] = min(chan_high - 0.15 * h4_step_atr, max(chan_low + 0.1 * h4_step_atr, px))
            df_m15.loc[j, "high"] = min(chan_high, max(df_m15.loc[j, "open"], df_m15.loc[j, "close"]) + 0.10 * h4_step_atr)
            df_m15.loc[j, "low"] = max(chan_low, min(df_m15.loc[j, "open"], df_m15.loc[j, "close"]) - 0.10 * h4_step_atr)

        # H4 iloc[-3] (M15 -48..-33): impulsive breakout above chan_high + 0.85 * h4_step_atr
        breakout_target = chan_high + 1.05 * h4_step_atr
        for k_idx, j in enumerate(range(n_bars - 48, n_bars - 32)):
            frac = (k_idx + 1) / 16.0
            prev_c = float(df_m15.loc[j - 1, "close"])
            c_val = prev_c + (breakout_target - prev_c) * (0.25 + 0.75 * frac)
            df_m15.loc[j, "open"] = prev_c
            df_m15.loc[j, "close"] = c_val
            df_m15.loc[j, "high"] = max(prev_c, c_val) + 0.08 * h4_step_atr
            df_m15.loc[j, "low"] = min(prev_c, c_val) - 0.05 * h4_step_atr

        # H4 iloc[-2] and iloc[-1] (M15 -32..-1): controlled pullback to retest chan_high + 0.10 * h4_step_atr
        retest_target = chan_high + 0.12 * h4_step_atr
        for k_idx, j in enumerate(range(n_bars - 32, n_bars)):
            frac = (k_idx + 1) / 32.0
            prev_c = float(df_m15.loc[j - 1, "close"])
            c_val = breakout_target + (retest_target - breakout_target) * frac
            df_m15.loc[j, "open"] = prev_c
            df_m15.loc[j, "close"] = c_val
            df_m15.loc[j, "high"] = max(prev_c, c_val) + 0.08 * h4_step_atr
            df_m15.loc[j, "low"] = min(prev_c, c_val) - 0.08 * h4_step_atr

    elif scenario == "m30_vwap_pullback":
        # Ensure today's M15 bars (00:00..13:45 UTC -> 56 bars, 28 M30 bars) oscillate cleanly around base
        # so M30 VWAP sits right around today's mean, M30[-2] dips slightly, and M30[-1] closes bullish near VWAP.
        today_date = as_of.date()
        today_mask = df_m15["time"].dt.date == today_date
        today_indices = df_m15.index[today_mask].tolist()
        amp_m30 = 260.0 if is_btc else 5.5
        vwap_anchor = float(df_m15.loc[today_indices[0] - 1, "close"]) + (0.2 * amp_m30)
        for pos_i, j in enumerate(today_indices[:-4]):
            prev_c = float(df_m15.loc[j - 1, "close"])
            wave = amp_m30 * np.sin(pos_i * 0.45)
            c_val = vwap_anchor + wave
            df_m15.loc[j, "open"] = prev_c
            df_m15.loc[j, "close"] = c_val
            df_m15.loc[j, "high"] = max(prev_c, c_val) + 0.35 * amp_m30
            df_m15.loc[j, "low"] = min(prev_c, c_val) - 0.35 * amp_m30
            df_m15.loc[j, "tick_volume"] = 180
        if len(today_indices) >= 4:
            # M30[-2] = today_indices[-4:-2]: dip below anchor
            j0, j1, j2, j3 = today_indices[-4:]
            df_m15.loc[j0, ["open", "high", "low", "close"]] = [vwap_anchor, vwap_anchor + 0.1 * amp_m30, vwap_anchor - 0.55 * amp_m30, vwap_anchor - 0.35 * amp_m30]
            df_m15.loc[j1, ["open", "high", "low", "close"]] = [vwap_anchor - 0.35 * amp_m30, vwap_anchor - 0.1 * amp_m30, vwap_anchor - 0.65 * amp_m30, vwap_anchor - 0.40 * amp_m30]
            # M30[-1] = today_indices[-2:]: bullish candle closing right around vwap_anchor + 0.05 * amp_m30
            df_m15.loc[j2, ["open", "high", "low", "close"]] = [vwap_anchor - 0.40 * amp_m30, vwap_anchor - 0.05 * amp_m30, vwap_anchor - 0.45 * amp_m30, vwap_anchor - 0.10 * amp_m30]
            df_m15.loc[j3, ["open", "high", "low", "close"]] = [vwap_anchor - 0.10 * amp_m30, vwap_anchor + 0.25 * amp_m30, vwap_anchor - 0.15 * amp_m30, vwap_anchor + 0.05 * amp_m30]

    elif scenario == "asian_breakout":
        # Asian session 00:00..08:45 UTC strictly inside [anchor - half_box, anchor + half_box]
        today_date = as_of.date()
        half_box = 450.0 if is_btc else 6.0
        anchor = float(df_m15["close"].iloc[-45])
        asia_mask = (df_m15["time"].dt.date == today_date) & (df_m15["time"].dt.hour < 9)
        asia_indices = df_m15.index[asia_mask].tolist()
        for k_i, j in enumerate(asia_indices):
            prev_c = float(df_m15.loc[j - 1, "close"])
            if k_i == 0:
                prev_c = anchor
            c_val = anchor + (half_box * 0.55) * np.sin(k_i * 0.35)
            df_m15.loc[j, "open"] = min(anchor + half_box * 0.85, max(anchor - half_box * 0.85, prev_c))
            df_m15.loc[j, "close"] = c_val
            df_m15.loc[j, "high"] = anchor + half_box if k_i == 5 else min(anchor + half_box * 0.95, max(df_m15.loc[j, "open"], c_val) + 0.1 * half_box)
            df_m15.loc[j, "low"] = anchor - half_box if k_i == 12 else max(anchor - half_box * 0.95, min(df_m15.loc[j, "open"], c_val) - 0.1 * half_box)

        # Post-Asia bars (09:00, 09:15): stay inside box near upper half so BUY_STOP triggers cleanly
        post_mask = (df_m15["time"].dt.date == today_date) & (df_m15["time"].dt.hour >= 9)
        post_indices = df_m15.index[post_mask].tolist()
        for j in post_indices:
            prev_c = float(df_m15.loc[j - 1, "close"])
            c_val = anchor + half_box * 0.45
            df_m15.loc[j, "open"] = prev_c
            df_m15.loc[j, "close"] = c_val
            df_m15.loc[j, "high"] = max(prev_c, c_val) + 0.1 * half_box
            df_m15.loc[j, "low"] = min(prev_c, c_val) - 0.1 * half_box

    elif scenario == "liquidity_sweep":
        today_date = as_of.date()
        if is_btc:
            # Swing low over [-29:-4] around swing_low_lvl; bar[-2] sweeps below & reclaims; bar[-1] confirms bullish
            swing_base = float(df_m15["close"].iloc[-35])
            swing_low_lvl = swing_base - 400.0
            for k_i, j in enumerate(range(n_bars - 29, n_bars - 4)):
                prev_c = float(df_m15.loc[j - 1, "close"])
                c_val = swing_low_lvl + 300.0 + 180.0 * np.sin(k_i * 0.5)
                df_m15.loc[j, "open"] = prev_c
                df_m15.loc[j, "close"] = c_val
                df_m15.loc[j, "high"] = max(prev_c, c_val) + 90.0
                df_m15.loc[j, "low"] = swing_low_lvl if k_i == 10 else max(swing_low_lvl + 40.0, min(prev_c, c_val) - 80.0)
            # Bars -4, -3 stay above swing_low_lvl
            for j in (n_bars - 4, n_bars - 3):
                prev_c = float(df_m15.loc[j - 1, "close"])
                c_val = swing_low_lvl + 140.0
                df_m15.loc[j, "open"] = prev_c
                df_m15.loc[j, "close"] = c_val
                df_m15.loc[j, "high"] = max(prev_c, c_val) + 60.0
                df_m15.loc[j, "low"] = swing_low_lvl + 50.0
            # Bar -2: sweep below swing_low_lvl by ~0.5 ATR (140) with wick ratio >= 0.4 and reclaim above swing_low_lvl
            j_sw = n_bars - 2
            df_m15.loc[j_sw, "open"] = swing_low_lvl + 100.0
            df_m15.loc[j_sw, "low"] = swing_low_lvl - 140.0
            df_m15.loc[j_sw, "close"] = swing_low_lvl + 160.0
            df_m15.loc[j_sw, "high"] = swing_low_lvl + 190.0
            # Bar -1: bullish confirmation
            j_cf = n_bars - 1
            df_m15.loc[j_cf, "open"] = swing_low_lvl + 160.0
            df_m15.loc[j_cf, "low"] = swing_low_lvl + 120.0
            df_m15.loc[j_cf, "close"] = swing_low_lvl + 280.0
            df_m15.loc[j_cf, "high"] = swing_low_lvl + 310.0
        else:
            # XAUUSDm Asian Box [box_low .. box_high], sweep below box_low at n-2 and reclaim, bullish confirm at n-1
            box_mid = float(df_m15["close"].iloc[-45])
            box_low = box_mid - 6.0
            box_high = box_mid + 6.0
            asia_mask = (df_m15["time"].dt.date == today_date) & (df_m15["time"].dt.hour < 9)
            asia_indices = df_m15.index[asia_mask].tolist()
            for k_i, j in enumerate(asia_indices):
                prev_c = float(df_m15.loc[j - 1, "close"])
                c_val = box_mid + 2.5 * np.sin(k_i * 0.35)
                df_m15.loc[j, "open"] = min(box_high - 0.5, max(box_low + 0.5, prev_c))
                df_m15.loc[j, "close"] = c_val
                df_m15.loc[j, "high"] = box_high if k_i == 6 else min(box_high - 0.3, max(df_m15.loc[j, "open"], c_val) + 0.6)
                df_m15.loc[j, "low"] = box_low if k_i == 14 else max(box_low + 0.3, min(df_m15.loc[j, "open"], c_val) - 0.6)
            # 09:00, 09:15, 09:30 bars stay inside box
            post_mask = (df_m15["time"].dt.date == today_date) & (df_m15["time"].dt.hour >= 9)
            post_indices = df_m15.index[post_mask].tolist()
            for j in post_indices[:-2]:
                prev_c = float(df_m15.loc[j - 1, "close"])
                c_val = box_low + 2.2
                df_m15.loc[j, "open"] = prev_c
                df_m15.loc[j, "close"] = c_val
                df_m15.loc[j, "high"] = max(prev_c, c_val) + 0.5
                df_m15.loc[j, "low"] = box_low + 0.5
            # n-2 (09:45): sweep box_low - 2.4 (pen_atr ~0.55) with strong lower wick and reclaim above box_low
            j_sw = n_bars - 2
            df_m15.loc[j_sw, "open"] = box_low + 1.8
            df_m15.loc[j_sw, "low"] = box_low - 2.4
            df_m15.loc[j_sw, "close"] = box_low + 2.6
            df_m15.loc[j_sw, "high"] = box_low + 3.2
            # n-1 (10:00): bullish follow-through bar
            j_cf = n_bars - 1
            df_m15.loc[j_cf, "open"] = box_low + 2.6
            df_m15.loc[j_cf, "low"] = box_low + 1.9
            df_m15.loc[j_cf, "close"] = box_low + 4.4
            df_m15.loc[j_cf, "high"] = box_low + 4.8

    df_m15 = _enforce_ohlc(df_m15, digits)
    df_m5 = _enforce_ohlc(_build_m5_from_m15(df_m15.iloc[-120:].copy(), digits), digits)
    df_m30 = _enforce_ohlc(_resample_ohlcv(df_m15, "30min", sp_pts), digits)
    df_h1 = _enforce_ohlc(_resample_ohlcv(df_m15, "1h", sp_pts), digits)
    df_h4 = _enforce_ohlc(_resample_ohlcv(df_m15, "4h", sp_pts), digits)
    df_d1 = _enforce_ohlc(_resample_ohlcv(df_m15, "1D", sp_pts), digits)

    last_close = float(df_m15["close"].iloc[-1])
    spread_usd = round(sp_pts * point, digits)
    bid = round(last_close, digits)
    ask = round(last_close + spread_usd, digits)

    quote = SymbolLiveQuote(
        symbol=symbol,
        bid=bid,
        ask=ask,
        spread_points=sp_pts,
        spread_usd=spread_usd,
        digits=digits,
        point=point,
        contract_size=spec.contract_size,
        trade_tick_value_raw=0.0,
        profit_per_dollar_per_001_lot=round(0.01 * spec.value_per_dollar_move_per_lot, 4),
        swap_long=spec.swap_long_points,
        swap_short=spec.swap_short_points,
        swap_rollover3days=spec.swap_rollover_3days_weekday,
        volume_min=spec.volume_min,
        volume_max=spec.volume_max,
        volume_step=spec.volume_step,
        timestamp=as_of,
    )

    rates_by_tf = {
        MT5_TF_CODES["M1"]: _df_to_mt5_rates(df_m5.iloc[-100:]),
        MT5_TF_CODES["M5"]: _df_to_mt5_rates(df_m5),
        MT5_TF_CODES["M15"]: _df_to_mt5_rates(df_m15),
        MT5_TF_CODES["M30"]: _df_to_mt5_rates(df_m30),
        MT5_TF_CODES["H1"]: _df_to_mt5_rates(df_h1),
        MT5_TF_CODES["H4"]: _df_to_mt5_rates(df_h4),
        MT5_TF_CODES["D1"]: _df_to_mt5_rates(df_d1),
    }

    return SyntheticMTFBundle(
        symbol=symbol,
        spec=spec,
        scenario=scenario,
        end_time=as_of,
        df_m5=df_m5,
        df_m15=df_m15,
        df_m30=df_m30,
        df_h1=df_h1,
        df_h4=df_h4,
        df_d1=df_d1,
        quote=quote,
        rates_by_tf=rates_by_tf,
    )


def write_offline_caches(
    bundle: SyntheticMTFBundle,
    cache_dir: Path,
    npz_filename: str = "Exness-MT5Real25_2026.npz",
    btc_json_filename: str = "m1_btcusd_bars_cache.json",
) -> Dict[str, Path]:
    """Write offline `.npz` (Gold) and `.json` (BTC) cache files matching verified schemas."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    written: Dict[str, Path] = {}

    if "BTC" in bundle.symbol.upper():
        # Match verified m1_btcusd_bars_cache.json schema: list[{time, open, high, low, close, tick_volume}]
        times = (pd.to_datetime(bundle.df_m15["time"], utc=True).astype("int64") // 10**9).tolist()
        records = [
            {
                "time": int(t),
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "tick_volume": int(v),
            }
            for t, o, h, l, c, v in zip(
                times,
                bundle.df_m15["open"],
                bundle.df_m15["high"],
                bundle.df_m15["low"],
                bundle.df_m15["close"],
                bundle.df_m15["tick_volume"],
            )
        ]
        json_path = cache_dir / btc_json_filename
        json_path.write_text(json.dumps(records), encoding="utf-8")
        written["btc_json"] = json_path
    else:
        # Match verified Exness-MT5Real25_2026.npz schema: np.savez(..., bars=<structured array>)
        bars_arr = _df_to_mt5_rates(bundle.df_m15)
        npz_path = cache_dir / npz_filename
        np.savez(npz_path, bars=bars_arr)
        written["gold_npz"] = npz_path

    return written
