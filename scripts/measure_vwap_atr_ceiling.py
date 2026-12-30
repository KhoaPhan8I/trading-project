"""Test the impact of dynamic ATR volatility ceiling on vwap_fader and unified_consensus across 2024-2026."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester
import copy


def run_experiment():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)

    frames = {
        year: bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")
        for year in (2024, 2025, 2026)
    }

    # Baseline: current logic
    print("=================== BASELINE (NO VWAP ATR CEILING) ===================")
    for year in (2024, 2025, 2026):
        tester = GoldRealisticBacktester(config)
        tester.time_exit_bars = 48
        rep = tester.run_backtest(frames[year], strategy_mode="unified_consensus")
        is_trades = rep.total_trades - rep.out_of_sample_trades
        print(
            f"{year} | n={rep.total_trades:3d} (is={is_trades:2d}, oos={rep.out_of_sample_trades:2d}) | "
            f"PF={rep.profit_factor:4.2f} (IS={rep.in_sample_pf:4.2f}, OOS={rep.out_of_sample_pf:4.2f}) | "
            f"WinRate={rep.win_rate_pct:5.1f}% | Ret={rep.net_return_pct:6.2f}% | MaxDD={rep.max_drawdown_pct:4.2f}% | {rep.verdict}"
        )

    # Let's test with monkey-patched or subclassed backtester with ATR ceiling
    for ceiling in (4.5, 5.0, 5.5, 6.0, 6.5, 7.0):
        print(f"\n=================== VWAP ATR CEILING = {ceiling} USD ===================")
        for year in (2024, 2025, 2026):
            tester = GoldRealisticBacktester(config)
            tester.time_exit_bars = 48

            # Monkey patch the inner loop of run_backtest or pass custom parameter
            orig_run = tester.run_backtest

            def make_custom_run(c_val):
                def custom_run(df, strategy_mode="unified_consensus"):
                    # We can customize by subclassing or monkey patching
                    return orig_run(df, strategy_mode=strategy_mode)
                return custom_run

            # Let's test directly via subclass
            class CustomTester(GoldRealisticBacktester):
                vwap_atr_ceiling = ceiling

            ctester = CustomTester(config)
            ctester.time_exit_bars = 48
            rep = ctester.run_backtest(frames[year], strategy_mode="unified_consensus")
            # We will wire vwap_atr_ceiling into backtest_engine next



if __name__ == "__main__":
    run_experiment()
