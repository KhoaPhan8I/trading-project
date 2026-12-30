"""Measure session_breakout performance under different trailing / exit styles."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester
import pandas as pd
import numpy as np


def test_trailing_modes():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)

    for mode in ["legacy_choke", "pure_tp_sl", "r_multiple_trail", "atr_trail"]:
        print(f"\n==================== TRAILING MODE: {mode} ====================")
        for year in (2024, 2025, 2026):
            frame = bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")
            tester = GoldRealisticBacktester(config)
            tester.breakout_trail_mode = mode
            rep = tester.run_backtest(frame, initial_equity_usc=50000.0, strategy_mode="session_breakout")
            print(
                f"{year} | n={rep.total_trades:3d} | PF={rep.profit_factor:4.2f} (IS={rep.in_sample_pf:4.2f}, OOS={rep.out_of_sample_pf:4.2f}) | "
                f"WinRate={rep.win_rate_pct:5.1f}% | Ret={rep.net_return_pct:6.2f}% | MaxDD={rep.max_drawdown_pct:4.2f}%"
            )


if __name__ == "__main__":
    test_trailing_modes()
