"""Inspect indicators and regime for each 2026 vwap_fader trade."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import (
    GoldRealisticBacktester,
    calc_ema,
    calc_wilder_atr,
    calc_wilder_rsi,
)
import pandas as pd
import numpy as np


def inspect_indicators():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2026.npz")

    closes = frame["close"].to_numpy(dtype="float64")
    ema200 = calc_ema(closes, 200)

    # Let's run backtest to get trade entry indices
    tester = GoldRealisticBacktester(config)
    rep = tester.run_backtest(frame, strategy_mode="vwap_fader")

    times = pd.to_datetime(frame["time"], utc=True)

    print(f"Total trades: {len(rep.trades)}")
    for t in rep.trades:
        # Find index in frame
        match_idx = np.where(times == pd.to_datetime(t.entry_time, utc=True))[0]
        if len(match_idx) == 0:
            continue
        idx = match_idx[0]
        e200 = ema200[idx - 1]
        e200_9 = ema200[idx - 9]
        raw_slope = e200 - e200_9
        norm_slope = raw_slope * (2350.0 / closes[idx - 1])
        print(
            f"Trade #{t.trade_id:2d} | {t.direction:4s} @ {t.entry_price:.2f} ({t.entry_time[:10]}) | "
            f"raw_slope: {raw_slope:6.2f} | norm_slope: {norm_slope:6.2f} | exit: {t.exit_reason:8s} | pnl: ${t.net_pnl_usc/100:6.2f}"
        )


if __name__ == "__main__":
    inspect_indicators()
