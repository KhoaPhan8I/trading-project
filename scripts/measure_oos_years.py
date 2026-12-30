"""Print a compact time-split report for each Exness year. No trade lists."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.backtest_engine import GoldRealisticBacktester
from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge

MODES = ("session_breakout", "trend_pullback", "vwap_fader", "unified_consensus")


def main() -> None:
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    backtester = GoldRealisticBacktester(config)
    for year in (2024, 2025, 2026):
        frame = bridge.load_cached_bars(
            "M15",
            count=40000,
            npz_filename=f"Exness-MT5Real25_{year}.npz",
        )
        start = str(frame["time"].iloc[0]) if len(frame) else ""
        end = str(frame["time"].iloc[-1]) if len(frame) else ""
        print(f"YEAR {year} bars {len(frame)} {start} -> {end}")
        backtester.disabled_strategies = set()
        for mode in ("trend_pullback", "unified_consensus"):
            report = backtester.run_backtest(frame, strategy_mode=mode)
            print(
                f"  {mode} n={report.total_trades} pf={report.profit_factor} "
                f"is={report.in_sample_pf} oos={report.out_of_sample_pf} "
                f"oos_n={report.out_of_sample_trades} ret={report.net_return_pct} "
                f"dd={report.max_drawdown_pct} {report.verdict}"
            )


if __name__ == "__main__":
    main()
