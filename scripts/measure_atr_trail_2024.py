"""2024 only: does the live 1.10 ATR trail change both halves of the tested book?"""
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
    year = int(sys.argv[1]) if len(sys.argv) > 1 else 2024
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")
    print(f"YEAR {year}")
    for trail in (False, True):
        tester = GoldRealisticBacktester(config)
        tester.atr_trail = trail
        for mode in ("trend_pullback", "unified_consensus"):
            report = tester.run_backtest(frame, strategy_mode=mode)
            print(
                f"trail={trail} {mode} n={report.total_trades} pf={report.profit_factor} "
                f"is={report.in_sample_pf} oos={report.out_of_sample_pf} "
                f"oos_n={report.out_of_sample_trades} ret={report.net_return_pct} "
                f"dd={report.max_drawdown_pct} {report.verdict}"
            )


if __name__ == "__main__":
    main()
