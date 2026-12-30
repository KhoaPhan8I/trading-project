"""Slice 2024 VWAP trades across both time halves. Prints buckets only."""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from scripts.slice_trend_2024 import CollectingBacktester, _blank, add, emit


def main() -> None:
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2024.npz")
    times = pd.to_datetime(frame["time"], utc=True)
    split = times.iloc[max(0, int(len(times) * 0.70) - 1)]
    tester = CollectingBacktester(config)
    report = tester.run_backtest(frame, strategy_mode="vwap_fader")
    print(
        f"2024 vwap n={report.total_trades} pf={report.profit_factor} "
        f"is={report.in_sample_pf} oos={report.out_of_sample_pf} "
        f"oos_n={report.out_of_sample_trades} split={split}"
    )
    dims = {
        "hour": defaultdict(lambda: {"IS": _blank(), "OOS": _blank()}),
        "weekday": defaultdict(lambda: {"IS": _blank(), "OOS": _blank()}),
        "direction": defaultdict(lambda: {"IS": _blank(), "OOS": _blank()}),
        "exit": defaultdict(lambda: {"IS": _blank(), "OOS": _blank()}),
    }
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    for trade in tester.collected:
        entered = pd.to_datetime(trade.entry_time, utc=True)
        half = "IS" if entered <= split else "OOS"
        add(dims["hour"], f"h{entered.hour:02d}", half, trade.net_pnl_usc)
        add(dims["weekday"], names[entered.weekday()], half, trade.net_pnl_usc)
        add(dims["direction"], trade.direction, half, trade.net_pnl_usc)
        add(dims["exit"], trade.exit_reason, half, trade.net_pnl_usc)
    for title, buckets in dims.items():
        emit(title, buckets)


if __name__ == "__main__":
    main()
