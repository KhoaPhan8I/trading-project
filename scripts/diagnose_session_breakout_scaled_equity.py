"""Test session_breakout under scaled equity across 2024, 2025, and 2026."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester


def run_experiment():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)

    equity_levels = [
        (50.0, 5_000.0, "$50 Micro"),
        (500.0, 50_000.0, "$500 Standard"),
        (2000.0, 200_000.0, "$2,000 Growth"),
        (10000.0, 1_000_000.0, "$10,000 Institutional"),
    ]

    for eq_usd, eq_usc, eq_name in equity_levels:
        print(f"\n==================== EQUITY: {eq_name} ({eq_usd:.0f} USD) ====================")
        for year in (2024, 2025, 2026):
            frame = bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")
            tester = GoldRealisticBacktester(config)
            rep = tester.run_backtest(frame, initial_equity_usc=eq_usc, strategy_mode="session_breakout")
            is_trades = rep.total_trades - rep.out_of_sample_trades
            print(
                f"{year} | n={rep.total_trades:3d} (is={is_trades:2d}, oos={rep.out_of_sample_trades:2d}) | "
                f"PF={rep.profit_factor:4.2f} (IS={rep.in_sample_pf:4.2f}, OOS={rep.out_of_sample_pf:4.2f}) | "
                f"WinRate={rep.win_rate_pct:5.1f}% | Ret={rep.net_return_pct:6.2f}% | MaxDD={rep.max_drawdown_pct:4.2f}% | {rep.verdict}"
            )


if __name__ == "__main__":
    run_experiment()
