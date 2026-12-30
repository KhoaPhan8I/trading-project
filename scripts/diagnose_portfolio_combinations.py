"""Compare strategy combinations across 2024, 2025, and 2026."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester


def run_combinations():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)

    combinations = {
        "1. Breakout + Trend Pullback (No VWAP Fader)": ["gold_vwap_fader_v3_1"],
        "2. All Three (Breakout + Trend Pullback + VWAP Fader)": [],
        "3. Breakout Only": ["gold_trend_pullback_harvest_v44", "gold_vwap_fader_v3_1"],
        "4. Trend Pullback Only": ["gold_session_breakout_v4_1", "gold_vwap_fader_v3_1"],
    }

    for name, disabled in combinations.items():
        print(f"\n==================== {name} ====================")
        total_pnl_pct = 0.0
        for year in (2024, 2025, 2026):
            frame = bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")
            tester = GoldRealisticBacktester(config)
            tester.breakout_trail_mode = "pure_tp_sl"
            tester.disabled_strategies = list(disabled)
            rep = tester.run_backtest(frame, initial_equity_usc=10000.0, strategy_mode="unified_consensus")
            total_pnl_pct += rep.net_return_pct
            print(
                f"{year} | n={rep.total_trades:3d} | "
                f"PF={rep.profit_factor:4.2f} (IS={rep.in_sample_pf:4.2f}, OOS={rep.out_of_sample_pf:4.2f}) | "
                f"WinRate={rep.win_rate_pct:5.1f}% | Ret={rep.net_return_pct:6.2f}% | MaxDD={rep.max_drawdown_pct:4.2f}% | {rep.verdict}"
            )
        print(f"--> 3-Year Cumulative Return: {total_pnl_pct:+.2f}%")


if __name__ == "__main__":
    run_combinations()
