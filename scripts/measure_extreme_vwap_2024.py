"""2024 only: VWAP trades taken while the live extreme-vol proxy was already true."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from scripts.slice_trend_2024 import CollectingBacktester

DANGER = 88.0 * 1.35


def causal_regime8(frame: pd.DataFrame) -> pd.Series:
    """p80 of 40-hour swings inside each 300-hour window, known only after that hour closes."""
    indexed = frame.set_index("time")
    h1 = (
        indexed.resample("1h", label="left", closed="left")
        .agg(high=("high", "max"), low=("low", "min"))
        .dropna()
    )
    swing = h1["high"].rolling(40).max() - h1["low"].rolling(40).min()
    regime = swing.rolling(261).quantile(0.80)
    ready = regime.copy()
    ready.index = ready.index + pd.Timedelta(hours=1)
    return ready.dropna()


def main() -> None:
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2024.npz")
    times = pd.to_datetime(frame["time"], utc=True)
    split = times.iloc[max(0, int(len(times) * 0.70) - 1)]
    regime = causal_regime8(frame).rename("regime").reset_index()
    if "time" not in regime.columns:
        regime = regime.rename(columns={regime.columns[0]: "time"})

    tester = CollectingBacktester(config)
    tester.run_backtest(frame, strategy_mode="unified_consensus")
    rows = pd.DataFrame(
        {
            "time": [pd.to_datetime(t.entry_time, utc=True) for t in tester.collected],
            "strategy": [t.strategy_id for t in tester.collected],
            "net": [t.net_pnl_usc for t in tester.collected],
        }
    )
    merged = pd.merge_asof(rows.sort_values("time"), regime.sort_values("time"), on="time", direction="backward")
    vwap = merged[merged["strategy"] == "gold_vwap_volatility_fader"].copy()
    print(f"unified vwap n={len(vwap)} missing={int(vwap['regime'].isna().sum())} danger={DANGER:.1f}")
    known = vwap.dropna(subset=["regime"])
    for label, mask in (("extreme", known["regime"] >= DANGER), ("normal", known["regime"] < DANGER)):
        part = known.loc[mask]
        for half, pred in (("IS", part["time"] <= split), ("OOS", part["time"] > split)):
            nets = part.loc[pred, "net"].to_numpy(dtype="float64")
            print(f"  {label} {half} n={len(nets)} net={float(nets.sum()) if len(nets) else 0:.1f}")


if __name__ == "__main__":
    main()
