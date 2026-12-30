"""2024 only: were VWAP fades outside the session ±1.5 band the losing half?"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from scripts.slice_trend_2024 import CollectingBacktester


def causal_bands(frame: pd.DataFrame) -> pd.DataFrame:
    df = frame.copy()
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df["day"] = df["time"].dt.date
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    vol = np.maximum(df["tick_volume"].to_numpy(dtype="float64"), 1.0)
    df["vol"] = vol
    df["pv"] = typical * vol
    df["p2"] = vol * typical * typical
    grouped = df.groupby("day", sort=False)
    cv = grouped["vol"].cumsum()
    vwap = grouped["pv"].cumsum() / cv
    var = grouped["p2"].cumsum() / cv - vwap * vwap
    ready = pd.DataFrame(
        {
            "time": df["time"] + pd.Timedelta(minutes=15),
            "close": df["close"].to_numpy(dtype="float64"),
            "vwap": vwap.to_numpy(dtype="float64"),
            "std": np.sqrt(np.maximum(var.to_numpy(dtype="float64"), 0.0)),
        }
    )
    return ready


def main() -> None:
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2024.npz")
    times = pd.to_datetime(frame["time"], utc=True)
    split = times.iloc[max(0, int(len(times) * 0.70) - 1)]
    bands = causal_bands(frame)
    tester = CollectingBacktester(config)
    tester.run_backtest(frame, strategy_mode="unified_consensus")
    rows = pd.DataFrame(
        {
            "time": [pd.to_datetime(t.entry_time, utc=True) for t in tester.collected],
            "strategy": [t.strategy_id for t in tester.collected],
            "direction": [t.direction for t in tester.collected],
            "net": [t.net_pnl_usc for t in tester.collected],
        }
    )
    merged = pd.merge_asof(
        rows.sort_values("time"), bands.sort_values("time"), on="time", direction="backward"
    )
    vwap = merged[merged["strategy"] == "gold_vwap_volatility_fader"].dropna(subset=["vwap"]).copy()
    outside = np.where(
        vwap["direction"].eq("BUY"),
        vwap["close"] < vwap["vwap"] - 1.5 * vwap["std"],
        vwap["close"] > vwap["vwap"] + 1.5 * vwap["std"],
    )
    vwap["outside"] = outside
    print(f"unified vwap n={len(vwap)} outside={int(vwap['outside'].sum())}")
    for label, mask in (("outside", vwap["outside"]), ("inside", ~vwap["outside"])):
        part = vwap.loc[mask]
        for half, pred in (("IS", part["time"] <= split), ("OOS", part["time"] > split)):
            nets = part.loc[pred, "net"].to_numpy(dtype="float64")
            print(f"  {label} {half} n={len(nets)} net={float(nets.sum()) if len(nets) else 0:.1f}")


if __name__ == "__main__":
    main()
