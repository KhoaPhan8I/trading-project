"""Diagnose why session_breakout had 0 trades in 2026."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester
import pandas as pd


def check_asian_ranges():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2026.npz")

    # Check asian ranges and conditions
    times = pd.to_datetime(frame["time"], utc=True)
    opens = frame["open"].to_numpy(dtype="float64")
    highs = frame["high"].to_numpy(dtype="float64")
    lows = frame["low"].to_numpy(dtype="float64")
    closes = frame["close"].to_numpy(dtype="float64")

    asian_high = float("-inf")
    asian_low = float("inf")
    current_day = None

    range_stats = []

    for i in range(len(times)):
        t_i = times[i]
        day_i = t_i.date()
        hour_i = t_i.hour

        if day_i != current_day:
            if current_day is not None and asian_high > asian_low:
                rng = asian_high - asian_low
                range_stats.append((current_day, rng))
            current_day = day_i
            asian_high = float("-inf")
            asian_low = float("inf")

        if 0 <= hour_i < 8:
            asian_high = max(asian_high, float(highs[i]))
            asian_low = min(asian_low, float(lows[i]))

    if range_stats:
        ranges = [r for _, r in range_stats]
        print(f"Total days analyzed: {len(range_stats)}")
        print(f"Asian range mean: ${sum(ranges)/len(ranges):.2f}")
        print(f"Asian range min: ${min(ranges):.2f}, max: ${max(ranges):.2f}")
        exceed_50 = sum(1 for r in ranges if r > 50.0)
        below_1_5 = sum(1 for r in ranges if r < 1.5)
        between = sum(1 for r in ranges if 1.5 <= r <= 50.0)
        print(f"Ranges > $50.0: {exceed_50} ({exceed_50/len(ranges)*100:.1f}%)")
        print(f"Ranges < $1.5:  {below_1_5} ({below_1_5/len(ranges)*100:.1f}%)")
        print(f"Ranges valid [1.5, 50.0]: {between} ({between/len(ranges)*100:.1f}%)")


if __name__ == "__main__":
    check_asian_ranges()
