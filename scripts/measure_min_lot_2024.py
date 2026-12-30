"""2024 book after the live minimum-lot exception became the only sizing rule.

The forced 0.01 lot and the live exception produced the same 2024 book, so
this script no longer compares the two."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.backtest_engine import GoldRealisticBacktester
from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge


def main() -> None:
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2024.npz")
    tester = GoldRealisticBacktester(config)
    for mode in ("trend_pullback", "unified_consensus"):
        report = tester.run_backtest(frame, strategy_mode=mode)
        print(
            f"{mode} n={report.total_trades} pf={report.profit_factor} "
            f"is={report.in_sample_pf} oos={report.out_of_sample_pf} "
            f"oos_n={report.out_of_sample_trades} ret={report.net_return_pct} "
            f"dd={report.max_drawdown_pct} {report.verdict}"
        )


if __name__ == "__main__":
    main()
