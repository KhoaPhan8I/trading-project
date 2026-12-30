"""Analyze exact reasons why session_breakout generated 0 trades in 2026."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import (
    GoldRealisticBacktester,
    _closed_higher_frame,
    calc_ema,
    calc_wilder_atr,
    calc_wilder_rsi,
)
import pandas as pd
import numpy as np


def analyze_breakout_blockers():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2026.npz")

    df = frame.copy()
    if not pd.api.types.is_datetime64_any_dtype(df["time"]):
        df["time"] = pd.to_datetime(df["time"], utc=True)
    df = df.sort_values("time").reset_index(drop=True)

    times = df["time"]
    opens = df["open"].to_numpy(dtype="float64")
    highs = df["high"].to_numpy(dtype="float64")
    lows = df["low"].to_numpy(dtype="float64")
    closes = df["close"].to_numpy(dtype="float64")
    n = len(df)

    h4 = (
        df.set_index("time")
        .resample("4h", label="left", closed="left")
        .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
        .dropna(subset=["close"])
    )
    d1 = (
        df.set_index("time")
        .resample("1D", label="left", closed="left")
        .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
        .dropna(subset=["close"])
    )
    h1 = (
        df.set_index("time")
        .resample("1h", label="left", closed="left")
        .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
        .dropna(subset=["close"])
    )

    h4_ema200 = _closed_higher_frame(df, "4h", pd.Timedelta(hours=4), calc_ema(h4["close"].to_numpy(), 200))
    d1_atr20 = _closed_higher_frame(
        df, "1D", pd.Timedelta(days=1), calc_wilder_atr(d1["high"].to_numpy(), d1["low"].to_numpy(), d1["close"].to_numpy(), 20)
    )
    h1_rsi14 = _closed_higher_frame(df, "1h", pd.Timedelta(hours=1), calc_wilder_rsi(h1["close"].to_numpy(), 14))

    cur_day = None
    asian_high = -1e9
    asian_low = 1e9
    session_armed = False
    pending_buy = None
    pending_sell = None

    days_total = 0
    box_armed_count = 0
    reasons_box_failed = {
        "nan_indicators": 0,
        "box_size_out_of_bounds": 0,
        "frac_out_of_bounds": 0,
        "no_trend_alignment": 0,
    }
    pending_placed_count = 0
    hit_buy_count = 0
    hit_sell_count = 0
    both_hit_count = 0

    box_sizes = []
    fracs = []

    for i in range(205, n):
        t_i = times.iloc[i]
        day_i = t_i.date()
        hour_i = t_i.hour

        if cur_day is None or day_i != cur_day:
            cur_day = day_i
            asian_high = -1e9
            asian_low = 1e9
            session_armed = False
            pending_buy = None
            pending_sell = None
            days_total += 1

        t_prev = times.iloc[i - 1]
        if t_prev.date() == cur_day and 0 <= t_prev.hour < 9:
            asian_high = max(asian_high, float(highs[i - 1]))
            asian_low = min(asian_low, float(lows[i - 1]))

        if hour_i >= 9:
            if not session_armed and asian_high > asian_low:
                session_armed = True
                box_armed_count += 1
                rng = asian_high - asian_low
                box_sizes.append(rng)
                d1_atr = float(d1_atr20[i])
                h4_ema = float(h4_ema200[i])
                h1_rsi = float(h1_rsi14[i])
                frac = rng / d1_atr if d1_atr > 0 else float("nan")
                fracs.append(frac)
                c_prev = float(closes[i - 1])
                ref_scale = max(c_prev, 1000.0) / 2350.0
                min_box = 1.5 * ref_scale
                max_box = 50.0 * ref_scale

                if not (h4_ema == h4_ema and h1_rsi == h1_rsi):
                    reasons_box_failed["nan_indicators"] += 1
                elif not (min_box <= rng <= max_box):
                    reasons_box_failed["box_size_out_of_bounds"] += 1
                elif not (0.10 <= frac <= 0.75):
                    reasons_box_failed["frac_out_of_bounds"] += 1
                else:
                    buffer_pts = 0.20 * ref_scale
                    buy_ok = c_prev > h4_ema and h1_rsi > 45.0
                    sell_ok = c_prev < h4_ema and h1_rsi < 55.0
                    if buy_ok:
                        pending_buy = asian_high + buffer_pts
                    if sell_ok:
                        pending_sell = asian_low - buffer_pts
                    if not buy_ok and not sell_ok:
                        reasons_box_failed["no_trend_alignment"] += 1
                    else:
                        pending_placed_count += 1

            hit_buy = pending_buy is not None and float(highs[i]) >= pending_buy
            hit_sell = pending_sell is not None and float(lows[i]) <= pending_sell
            if hit_buy and hit_sell:
                both_hit_count += 1
            elif hit_buy:
                hit_buy_count += 1
                pending_buy = None
                pending_sell = None
            elif hit_sell:
                hit_sell_count += 1
                pending_buy = None
                pending_sell = None

    print(f"Total days: {days_total}")
    print(f"Boxes armed: {box_armed_count}")
    print(f"Box failed reasons: {reasons_box_failed}")
    print(f"Pending orders placed: {pending_placed_count}")
    print(f"Hit BUY count: {hit_buy_count}")
    print(f"Hit SELL count: {hit_sell_count}")
    print(f"Both hit (filtered out): {both_hit_count}")
    if box_sizes:
        print(f"Box size min={min(box_sizes):.2f}, mean={np.mean(box_sizes):.2f}, max={max(box_sizes):.2f}")
    if fracs:
        valid_fracs = [f for f in fracs if not np.isnan(f)]
        if valid_fracs:
            print(f"Frac min={min(valid_fracs):.2f}, mean={np.mean(valid_fracs):.2f}, max={max(valid_fracs):.2f}")


if __name__ == "__main__":
    analyze_breakout_blockers()
