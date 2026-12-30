"""2024 unified book split by strategy across both time halves."""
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
    report = tester.run_backtest(frame, strategy_mode="unified_consensus")
    print(
        f"2024 unified n={report.total_trades} pf={report.profit_factor} "
        f"is={report.in_sample_pf} oos={report.out_of_sample_pf} "
        f"oos_n={report.out_of_sample_trades}"
    )
    buckets = defaultdict(lambda: {"IS": _blank(), "OOS": _blank()})
    hours = defaultdict(lambda: {"IS": _blank(), "OOS": _blank()})
    days = defaultdict(lambda: {"IS": _blank(), "OOS": _blank()})
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    for trade in tester.collected:
        entered = pd.to_datetime(trade.entry_time, utc=True)
        half = "IS" if entered <= split else "OOS"
        add(buckets, trade.strategy_id, half, trade.net_pnl_usc)
        if trade.strategy_id == "gold_vwap_volatility_fader":
            add(hours, f"h{entered.hour:02d}", half, trade.net_pnl_usc)
            add(days, names[entered.weekday()], half, trade.net_pnl_usc)
    emit("strategy", buckets)
    emit("vwap_hour", hours)
    emit("vwap_weekday", days)
    friday = []
    for trade in tester.collected:
        if trade.strategy_id != "gold_vwap_volatility_fader":
            continue
        entered = pd.to_datetime(trade.entry_time, utc=True)
        if entered.weekday() != 4:
            continue
        half = "IS" if entered <= split else "OOS"
        friday.append((half, trade.net_pnl_usc, entered.strftime("%m-%d %H"), trade.direction))
    print("friday vwap trades")
    for half in ("IS", "OOS"):
        rows = [row for row in friday if row[0] == half]
        nets = [row[1] for row in rows]
        worst = min(rows, key=lambda row: row[1]) if rows else None
        rest = sum(nets) - (worst[1] if worst else 0.0)
        print(f"  {half} n={len(rows)} net={sum(nets):.1f} worst={worst} rest={rest:.1f}")


if __name__ == "__main__":
    main()
