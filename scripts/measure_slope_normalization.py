"""Compare unnormalized e200_slope vs normalized e200_slope across 2024, 2025, and 2026."""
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

    for normalize in (False, True):
        label = "PRICE-NORMALIZED SLOPE (slope * 2350 / price)" if normalize else "UNNORMALIZED SLOPE (raw USD)"
        print(f"\n==================== {label} ====================")
        for year in (2024, 2025, 2026):
            frame = bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")
            tester = GoldRealisticBacktester(config)
            tester.normalize_slope = normalize
            rep = tester.run_backtest(frame, strategy_mode="unified_consensus")
            is_trades = rep.total_trades - rep.out_of_sample_trades
            print(
                f"{year} | n={rep.total_trades:3d} (is={is_trades:2d}, oos={rep.out_of_sample_trades:2d}) | "
                f"PF={rep.profit_factor:4.2f} (IS={rep.in_sample_pf:4.2f}, OOS={rep.out_of_sample_pf:4.2f}) | "
                f"Ret={rep.net_return_pct:6.2f}% | MaxDD={rep.max_drawdown_pct:4.2f}% | {rep.verdict}"
            )


if __name__ == "__main__":
    run_experiment()
