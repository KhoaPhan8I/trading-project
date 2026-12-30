"""Test H4 trend alignment filter on vwap_fader across 2024, 2025, and 2026."""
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


def test_h4_filter_on_vwap():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)

    for year in (2024, 2025, 2026):
        frame = bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")
        df = frame.copy()
        if not pd.api.types.is_datetime64_any_dtype(df["time"]):
            df["time"] = pd.to_datetime(df["time"], utc=True)
        df = df.sort_values("time").reset_index(drop=True)

        # Baseline tester
        tester = GoldRealisticBacktester(config)
        rep_base = tester.run_backtest(df, initial_equity_usc=10000.0, strategy_mode="vwap_fader")

        print(f"\nYear {year}: Baseline VWAP Fader -> n={rep_base.total_trades}, PF={rep_base.profit_factor:.2f}, Ret={rep_base.net_return_pct:.2f}%")

        # Let's inspect trades with H4 trend
        h4 = (
            df.set_index("time")
            .resample("4h", label="left", closed="left")
            .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
            .dropna(subset=["close"])
        )
        h4_ema200 = _closed_higher_frame(df, "4h", pd.Timedelta(hours=4), calc_ema(h4["close"].to_numpy(), 200))
        times = df["time"]
        closes = df["close"].to_numpy(dtype="float64")

        with_trend_pnl = 0.0
        with_trend_trades = 0
        with_trend_wins = 0

        counter_trend_pnl = 0.0
        counter_trend_trades = 0
        counter_trend_wins = 0

        for t in rep_base.trades:
            m_idx = np.where(times == pd.to_datetime(t.entry_time, utc=True))[0]
            if len(m_idx) == 0:
                continue
            idx = m_idx[0]
            c_prev = closes[idx - 1]
            h4_val = h4_ema200[idx]
            is_with_trend = (t.direction == "BUY" and c_prev > h4_val) or (t.direction == "SELL" and c_prev < h4_val)

            if is_with_trend:
                with_trend_trades += 1
                with_trend_pnl += t.net_pnl_usc
                if t.net_pnl_usc > 0:
                    with_trend_wins += 1
            else:
                counter_trend_trades += 1
                counter_trend_pnl += t.net_pnl_usc
                if t.net_pnl_usc > 0:
                    counter_trend_wins += 1

        print(f"  With H4 Trend   : n={with_trend_trades:2d} | WinRate={with_trend_wins/max(with_trend_trades,1)*100:4.1f}% | NetPnL={with_trend_pnl/100:6.2f} USD")
        print(f"  Counter H4 Trend: n={counter_trend_trades:2d} | WinRate={counter_trend_wins/max(counter_trend_trades,1)*100:4.1f}% | NetPnL={counter_trend_pnl/100:6.2f} USD")


if __name__ == "__main__":
    test_h4_filter_on_vwap()
