"""2024 only: did trend trades that fought the closed M5 EMA stack lose in both halves?"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.backtest_engine import GoldRealisticBacktester
from gold_trading_system.config import SystemConfig
from gold_trading_system.data_engine import calc_ema
from gold_trading_system.mt5_bridge import MT5GoldBridge
from scripts.slice_trend_2024 import CollectingBacktester


def main() -> None:
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2024.npz")
    m5 = bridge.load_cached_bars("M5", count=200000, npz_filename="Exness-MT5Real25_2024.npz")
    times = pd.to_datetime(frame["time"], utc=True)
    split = times.iloc[max(0, int(len(times) * 0.70) - 1)]
    ready = pd.DataFrame(
        {
            "time": pd.to_datetime(m5["time"], utc=True) + pd.Timedelta(minutes=5),
            "ema10": calc_ema(m5["close"].to_numpy(), 10),
            "ema30": calc_ema(m5["close"].to_numpy(), 30),
        }
    ).dropna()
    print(f"M5 {ready['time'].iloc[0]} -> {ready['time'].iloc[-1]} n={len(ready)}")

    tester = CollectingBacktester(config)
    tester.run_backtest(frame, strategy_mode="trend_pullback")
    entries = pd.DataFrame(
        {
            "time": [pd.to_datetime(t.entry_time, utc=True) for t in tester.collected],
            "direction": [t.direction for t in tester.collected],
            "net": [t.net_pnl_usc for t in tester.collected],
        }
    )
    merged = pd.merge_asof(entries.sort_values("time"), ready.sort_values("time"), on="time", direction="backward")
    missing = int(merged["ema10"].isna().sum())
    print(f"trades {len(merged)} missing_m5 {missing}")

    def side_ok(row) -> bool:
        if row.direction == "BUY":
            return float(row.ema10) >= float(row.ema30)
        return float(row.ema10) <= float(row.ema30)

    known = merged.dropna(subset=["ema10", "ema30"]).copy()
    known["ok"] = known.apply(side_ok, axis=1)
    for label, mask in (("aligned", known["ok"]), ("against", ~known["ok"])):
        part = known.loc[mask]
        for half, pred in (("IS", part["time"] <= split), ("OOS", part["time"] > split)):
            nets = part.loc[pred, "net"].to_numpy(dtype="float64")
            net = float(nets.sum()) if len(nets) else 0.0
            print(f"  {label} {half} n={len(nets)} net={net:.1f} neg={int(np.sum(nets < 0)) if len(nets) else 0}")


if __name__ == "__main__":
    main()
