"""2024 only: pre-specified trend depth, RSI-half, and slope bins on both time halves."""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.data_engine import calc_ema, calc_wilder_atr, calc_wilder_rsi
from gold_trading_system.mt5_bridge import MT5GoldBridge
from scripts.slice_trend_2024 import CollectingBacktester


def depth_bin(value: float) -> str:
    if value < 0.25:
        return "depth<0.25"
    if value < 0.75:
        return "depth0.25-0.75"
    return "depth>=0.75"


def slope_bin(value: float) -> str:
    mag = abs(value)
    if mag < 2.5:
        return "slope<2.5"
    if mag < 5.0:
        return "slope2.5-5"
    return "slope>=5"


def rsi_half(direction: str, rsi: float) -> str:
    if direction == "BUY":
        return "rsi-low" if rsi < 55.0 else "rsi-high"
    return "rsi-low" if rsi < 45.0 else "rsi-high"


def main() -> None:
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2024.npz")
    times = pd.to_datetime(frame["time"], utc=True)
    split = times.iloc[max(0, int(len(times) * 0.70) - 1)]
    close = frame["close"].to_numpy(dtype="float64")
    high = frame["high"].to_numpy(dtype="float64")
    low = frame["low"].to_numpy(dtype="float64")
    ema20 = calc_ema(close, 20)
    ema200 = calc_ema(close, 200)
    atr = calc_wilder_atr(high, low, close, 14)
    rsi = calc_wilder_rsi(close, 14)
    index = {ts.isoformat(): i for i, ts in enumerate(times)}

    tester = CollectingBacktester(config)
    tester.atr_trail = True
    report = tester.run_backtest(frame, strategy_mode="trend_pullback")
    print(
        f"2024 trend n={report.total_trades} oos={report.out_of_sample_pf} "
        f"oos_n={report.out_of_sample_trades}"
    )
    buckets = {
        name: defaultdict(lambda: {"IS": [], "OOS": []})
        for name in ("depth", "rsi", "slope")
    }
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    for trade in tester.collected:
        entered = pd.to_datetime(trade.entry_time, utc=True)
        idx = index.get(entered.isoformat())
        if idx is None or idx < 10:
            continue
        decision = idx - 1
        touch = idx - 2
        atr_val = max(float(atr[decision]), 0.01)
        if trade.direction == "BUY":
            depth = (float(ema20[decision]) - float(low[touch])) / atr_val
        else:
            depth = (float(high[touch]) - float(ema20[decision])) / atr_val
        slope = float(ema200[decision] - ema200[decision - 8])
        half = "IS" if entered <= split else "OOS"
        buckets["depth"][depth_bin(depth)][half].append((trade.net_pnl_usc, names[entered.weekday()]))
        buckets["rsi"][rsi_half(trade.direction, float(rsi[decision]))][half].append(
            (trade.net_pnl_usc, names[entered.weekday()])
        )
        buckets["slope"][slope_bin(slope)][half].append((trade.net_pnl_usc, names[entered.weekday()]))

    for title, rows in buckets.items():
        print(title)
        for key in sorted(rows):
            for half in ("IS", "OOS"):
                nets = np.array([item[0] for item in rows[key][half]], dtype="float64")
                ex = np.array([item[0] for item in rows[key][half] if item[1] != "Mon"], dtype="float64")
                print(
                    f"  {key} {half} n={len(nets)} net={float(nets.sum()) if len(nets) else 0:.1f} "
                    f"exMon n={len(ex)} net={float(ex.sum()) if len(ex) else 0:.1f}"
                )


if __name__ == "__main__":
    main()
