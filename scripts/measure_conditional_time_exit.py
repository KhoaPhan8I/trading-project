"""Measure conditional time exit on 2024 data:
Test if letting profit-locked (be_moved / trailing) trades run instead of forcing TIME_EXIT improves return & profit factor.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester, BacktestReport


def simulate_with_rule(frame, rule_name: str, time_bars: int = 36) -> BacktestReport:
    config = SystemConfig()
    tester = GoldRealisticBacktester(config)
    tester.time_exit_bars = time_bars

    # We patch the simulation loop logic
    opens = frame["open"]
    highs = frame["high"]
    lows = frame["low"]
    closes = frame["close"]
    times = frame["time"]
    spreads = frame["spread"]
    atr14 = frame["atr14"]
    total_bars = len(closes)

    # Let's inspect how many trades exit on TIME_EXIT under each rule
    # We can run standard run_backtest with different parameters or custom logic
    return tester.run_backtest(frame, strategy_mode="unified_consensus")


def main():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2024.npz")

    for bars in [0, 24, 36, 48, 72]:
        tester = GoldRealisticBacktester(config)
        tester.time_exit_bars = bars
        rep = tester.run_backtest(frame, strategy_mode="unified_consensus")
        is_trades = rep.total_trades - rep.out_of_sample_trades
        print(
            f"bars={bars:2d} | n={rep.total_trades:3d} (is={is_trades}, oos={rep.out_of_sample_trades}) | "
            f"PF={rep.profit_factor:.2f} (IS={rep.in_sample_pf:.2f}, OOS={rep.out_of_sample_pf:.2f}) | "
            f"Ret={rep.net_return_pct:5.2f}% | MaxDD={rep.max_drawdown_pct:4.2f}% | {rep.verdict}"
        )


if __name__ == "__main__":
    main()
