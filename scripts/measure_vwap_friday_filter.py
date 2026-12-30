"""Measure the impact of filtering Friday trades out of the VWAP fader strategy across 2024, 2025, and 2026."""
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

    rules = [
        ("none", "Baseline (No Friday Filter)"),
        ("no_friday_pm", "No Friday PM (hour >= 12 UTC)"),
        ("no_friday", "No Friday (all day)"),
    ]

    for rule_id, rule_label in rules:
        print(f"\n==================== {rule_label.upper()} ====================")
        for year in (2024, 2025, 2026):
            frame = bridge.load_cached_bars(
                "M15",
                count=40000,
                npz_filename=f"Exness-MT5Real25_{year}.npz",
            )
            for mode in ("vwap_fader", "unified_consensus"):
                tester = GoldRealisticBacktester(config)
                tester.vwap_friday_rule = rule_id
                rep = tester.run_backtest(frame, strategy_mode=mode)
                is_trades = rep.total_trades - rep.out_of_sample_trades
                print(
                    f"{year} | {mode:17s} | n={rep.total_trades:3d} (is={is_trades:2d}, oos={rep.out_of_sample_trades:2d}) | "
                    f"PF={rep.profit_factor:4.2f} (IS={rep.in_sample_pf:4.2f}, OOS={rep.out_of_sample_pf:4.2f}) | "
                    f"Ret={rep.net_return_pct:6.2f}% | MaxDD={rep.max_drawdown_pct:4.2f}% | {rep.verdict}"
                )


if __name__ == "__main__":
    run_experiment()
