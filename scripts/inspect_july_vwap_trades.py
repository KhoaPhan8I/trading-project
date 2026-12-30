"""Inspect trade path, ATR, and MAE/MFE for July 2026 vwap_fader trades."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import (
    GoldRealisticBacktester,
    calc_wilder_atr,
    calc_ema,
)
import pandas as pd
import numpy as np


def inspect_july_trades():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2026.npz")

    tester = GoldRealisticBacktester(config)
    rep = tester.run_backtest(frame, strategy_mode="vwap_fader")

    times = pd.to_datetime(frame["time"], utc=True)
    highs = frame["high"].to_numpy(dtype="float64")
    lows = frame["low"].to_numpy(dtype="float64")
    closes = frame["close"].to_numpy(dtype="float64")
    atr14 = calc_wilder_atr(highs, lows, closes, 14)

    for t in rep.trades:
        if "2026-07" not in t.entry_time:
            continue
        entry_idx = np.where(times == pd.to_datetime(t.entry_time, utc=True))[0][0]
        exit_idx = np.where(times == pd.to_datetime(t.exit_time, utc=True))[0][0]
        atr = atr14[entry_idx]
        bars_held = exit_idx - entry_idx
        # Check next 20 bars to see if price eventually moved to TP
        sub_highs = highs[entry_idx : entry_idx + 30]
        sub_lows = lows[entry_idx : entry_idx + 30]
        max_favorable = max(sub_highs) - t.entry_price if t.direction == "BUY" else t.entry_price - min(sub_lows)
        max_adverse = t.entry_price - min(sub_lows) if t.direction == "BUY" else max(sub_highs) - t.entry_price

        print(
            f"Trade #{t.trade_id} | {t.direction} @ {t.entry_price:.2f} ({t.entry_time[11:16]}) | "
            f"ATR: {atr:.2f} | SL_dist: {abs(t.entry_price - t.stop_loss):.2f} | Bars: {bars_held} | "
            f"MFE (30 bars): ${max_favorable:.2f} | MAE (30 bars): ${max_adverse:.2f} | Exit: {t.exit_reason}"
        )


if __name__ == "__main__":
    inspect_july_trades()
