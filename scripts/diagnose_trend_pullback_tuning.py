"""Diagnose and optimize trend_pullback performance across 2024-2026."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester


def test_tp_variations():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)

    variations = [
        ("Baseline (Default)", {}),
        ("Normalize Slope = True", {"normalize_slope": True}),
        ("No Time Exit", {"time_exit_bars": 0}),
        ("No ATR Trail", {"atr_trail": False}),
        ("No Time Exit + Normalize Slope", {"time_exit_bars": 0, "normalize_slope": True}),
        ("Wider Trail (Trigger 1.5R, Lock 1.0R)", {"stage1_trigger_r": 1.5, "stage1_lock_r": 1.0, "stage2_trigger_r": 2.0, "stage2_lock_r": 1.5}),
        ("Pure TP/SL (Trigger 99R)", {"stage1_trigger_r": 99.0, "stage2_trigger_r": 99.0, "time_exit_bars": 0}),
    ]

    for name, params in variations:
        print(f"\n==================== {name} ====================")
        total_ret = 0.0
        for year in (2024, 2025, 2026):
            frame = bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")
            tester = GoldRealisticBacktester(config)
            tester.disabled_strategies = ["gold_session_breakout_v4_1", "gold_vwap_fader_v3_1"]
            for k, v in params.items():
                setattr(tester, k, v)
            rep = tester.run_backtest(frame, initial_equity_usc=10000.0, strategy_mode="trend_pullback")
            total_ret += rep.net_return_pct
            print(
                f"{year} | n={rep.total_trades:3d} | PF={rep.profit_factor:4.2f} | "
                f"WinRate={rep.win_rate_pct:5.1f}% | Ret={rep.net_return_pct:6.2f}% | MaxDD={rep.max_drawdown_pct:4.2f}%"
            )
        print(f"--> Total Return: {total_ret:+.2f}%")


if __name__ == "__main__":
    test_tp_variations()
