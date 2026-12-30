"""Slice 2024 trend trades across both time halves. Prints buckets only."""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.backtest_engine import GoldRealisticBacktester
from gold_trading_system.config import SystemConfig
from gold_trading_system.data_engine import calc_wilder_atr
from gold_trading_system.mt5_bridge import MT5GoldBridge


class CollectingBacktester(GoldRealisticBacktester):
    def _compile_report(self, df, strategy_mode, initial_equity_usc, final_equity_usc, max_dd_usc, max_dd_pct, trades, timeframe="M15"):
        self.collected = list(trades)
        return super()._compile_report(
            df, strategy_mode, initial_equity_usc, final_equity_usc, max_dd_usc, max_dd_pct, trades, timeframe
        )


def atr_bin(value: float) -> str:
    if value < 3.0:
        return "atr<3"
    if value < 4.0:
        return "atr3-4"
    if value < 5.0:
        return "atr4-5"
    return "atr5-5.55"


def add(buckets, key, half, pnl):
    row = buckets[key]
    row[half]["n"] += 1
    row[half]["net"] += pnl
    if pnl < 0:
        row[half]["loss_n"] += 1
        row[half]["gross_loss"] += -pnl
    else:
        row[half]["gross_win"] += pnl


def emit(title, buckets):
    print(title)
    for key in sorted(buckets):
        left = buckets[key]["IS"]
        right = buckets[key]["OOS"]
        flag = ""
        if left["n"] >= 4 and right["n"] >= 4 and left["net"] < 0 and right["net"] < 0:
            flag = " BOTH_NEG"
        print(
            f"  {key} IS n={left['n']} net={left['net']:.1f} "
            f"OOS n={right['n']} net={right['net']:.1f}{flag}"
        )


def main() -> None:
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2024.npz")
    times = pd.to_datetime(frame["time"], utc=True)
    split = times.iloc[max(0, int(len(times) * 0.70) - 1)]
    atr = calc_wilder_atr(frame["high"], frame["low"], frame["close"], 14)
    time_to_idx = {ts.isoformat(): i for i, ts in enumerate(times)}

    tester = CollectingBacktester(config)
    report = tester.run_backtest(frame, strategy_mode="trend_pullback")
    print(
        f"2024 trend n={report.total_trades} pf={report.profit_factor} "
        f"oos={report.out_of_sample_pf} oos_n={report.out_of_sample_trades} split={split}"
    )

    dims = {
        "hour": defaultdict(lambda: {"IS": _blank(), "OOS": _blank()}),
        "weekday": defaultdict(lambda: {"IS": _blank(), "OOS": _blank()}),
        "direction": defaultdict(lambda: {"IS": _blank(), "OOS": _blank()}),
        "atr": defaultdict(lambda: {"IS": _blank(), "OOS": _blank()}),
        "exit": defaultdict(lambda: {"IS": _blank(), "OOS": _blank()}),
    }
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    for trade in tester.collected:
        entered = pd.to_datetime(trade.entry_time, utc=True)
        half = "IS" if entered <= split else "OOS"
        idx = time_to_idx.get(entered.isoformat())
        decision_atr = float(atr[idx - 1]) if idx is not None and idx > 0 else float("nan")
        add(dims["hour"], f"h{entered.hour:02d}", half, trade.net_pnl_usc)
        add(dims["weekday"], names[entered.weekday()], half, trade.net_pnl_usc)
        add(dims["direction"], trade.direction, half, trade.net_pnl_usc)
        add(dims["atr"], atr_bin(decision_atr), half, trade.net_pnl_usc)
        add(dims["exit"], trade.exit_reason, half, trade.net_pnl_usc)

    for title, buckets in dims.items():
        emit(title, buckets)

    print("atr4-5 trades")
    for half_name, pred in (("IS", lambda t: t <= split), ("OOS", lambda t: t > split)):
        rows = []
        for trade in tester.collected:
            entered = pd.to_datetime(trade.entry_time, utc=True)
            if not pred(entered):
                continue
            idx = time_to_idx.get(entered.isoformat())
            decision_atr = float(atr[idx - 1]) if idx is not None and idx > 0 else float("nan")
            if not (4.0 <= decision_atr < 5.0):
                continue
            rows.append((trade.net_pnl_usc, entered.strftime("%m-%d %H"), trade.direction, names[entered.weekday()]))
        nets = np.array([r[0] for r in rows], dtype="float64")
        if len(nets) == 0:
            print(f"  {half_name} empty")
            continue
        order = np.argsort(nets)
        worst = rows[int(order[0])]
        non_mon = np.array([r[0] for r in rows if r[3] != "Mon"], dtype="float64")
        print(
            f"  {half_name} n={len(nets)} neg={int(np.sum(nets < 0))} "
            f"median={float(np.median(nets)):.1f} worst={worst[0]:.1f} {worst[1]} {worst[2]} {worst[3]} "
            f"exMon n={len(non_mon)} net={float(non_mon.sum()) if len(non_mon) else 0:.1f}"
        )


def _blank():
    return {"n": 0, "net": 0.0, "loss_n": 0, "gross_loss": 0.0, "gross_win": 0.0}


if __name__ == "__main__":
    main()
