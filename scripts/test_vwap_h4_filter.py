"""Test H4 EMA200 and macro trend filters on vwap_fader across 2024-2026."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import (
    GoldRealisticBacktester,
    calc_ema,
    calc_wilder_atr,
    calc_wilder_rsi,
    _closed_higher_frame,
    compute_dynamic_rollover_spread,
    SimulatedTrade,
    BacktestReport,
)
import pandas as pd
import numpy as np


def run_filter_tests():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)

    frames = {}
    for year in (2024, 2025, 2026):
        frames[year] = bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")

    modes = [
        ("1. Baseline (No H4 Filter)", "none"),
        ("2. Strict H4 EMA200 Alignment (BUY only if close > H4 EMA200, SELL only if close < H4 EMA200)", "strict_h4"),
        ("3. Block Counter-Trend if price > 1.02*H4 EMA200 for SELL or price < 0.98*H4 EMA200 for BUY", "buffer_h4"),
        ("4. Disable VWAP Fader completely", "disabled"),
    ]

    for label, mode in modes:
        print(f"\n==================== {label} ====================")
        cum_ret = 0.0
        for year in (2024, 2025, 2026):
            frame = frames[year]
            if mode == "disabled":
                print(f"{year} | n=  0 | PF=0.00 | WinRate=  0.0% | Ret=  0.00% | MaxDD=0.00%")
                continue

            tester = GoldRealisticBacktester(config)
            # Custom simulation with the filter
            df = frame.copy().reset_index(drop=True)
            h4 = (
                df.set_index("time")
                .resample("4h", label="left", closed="left")
                .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
                .dropna(subset=["close"])
            )
            h4_e200 = _closed_higher_frame(df, "4h", pd.Timedelta(hours=4), calc_ema(h4["close"].to_numpy(), 200))

            # Modify backtester to evaluate with custom filter
            # Let's run custom simulation for vwap_fader
            times = pd.to_datetime(df["time"], utc=True)
            opens = df["open"].to_numpy(dtype="float64")
            highs = df["high"].to_numpy(dtype="float64")
            lows = df["low"].to_numpy(dtype="float64")
            closes = df["close"].to_numpy(dtype="float64")
            spreads_pts = compute_dynamic_rollover_spread(times, base_spread=240.0)
            point = config.symbol_spec.point

            ema200 = calc_ema(closes, 200)
            rsi14 = calc_wilder_rsi(closes, 14)
            atr14 = calc_wilder_atr(highs, lows, closes, 14)

            equity = 10000.0
            peak_equity = equity
            max_dd_pct = 0.0
            trades = []
            open_pos = None

            for i in range(250, len(df)):
                t_i = times[i]
                hour_i = t_i.hour
                c_prev = float(closes[i - 1])
                atr_val = max(float(atr14[i - 1]), 2.5)
                rsi_val = float(rsi14[i - 1])
                e200 = float(ema200[i - 1])
                e200_slope = e200 - float(ema200[i - 9])
                h4_e200_val = float(h4_e200[i - 1])

                # Manage open pos
                if open_pos is not None:
                    # check SL/TP on bar i
                    d = open_pos["direction"]
                    entry = open_pos["entry_price"]
                    sl = open_pos["sl"]
                    tp = open_pos["tp"]
                    hit_sl = lows[i] <= sl if d == "BUY" else highs[i] >= sl
                    hit_tp = highs[i] >= tp if d == "BUY" else lows[i] <= tp
                    if hit_sl:
                        loss = -abs(entry - sl) * 1.0  # 1 lot or cent lot
                        pnl_usc = (loss / point) * 0.01 * 0.01 * 100 # standardized
                        equity += pnl_usc
                        trades.append((d, entry, sl, pnl_usc, "SL"))
                        open_pos = None
                    elif hit_tp:
                        gain = abs(tp - entry) * 1.0
                        pnl_usc = (gain / point) * 0.01 * 0.01 * 100
                        equity += pnl_usc
                        trades.append((d, entry, tp, pnl_usc, "TP"))
                        open_pos = None
                    continue

                if not (7 <= hour_i < 20):
                    continue
                if abs(e200_slope) > 2.5:
                    continue
                if atr_val > round(6.0 * (c_prev / 2350.0), 3):
                    continue

                signal = None
                sl_dist = round(max(1.20 * atr_val, 2.8), 2)
                tp_dist = round(max(2.00 * atr_val, sl_dist * 1.65), 2)

                if float(rsi14[i - 2]) < 26.0 <= rsi_val and c_prev > float(highs[i - 2]):
                    # Check H4 filter
                    if mode == "strict_h4" and c_prev < h4_e200_val:
                        pass
                    elif mode == "buffer_h4" and c_prev < 0.98 * h4_e200_val:
                        pass
                    else:
                        signal = "BUY"
                elif float(rsi14[i - 2]) > 74.0 >= rsi_val and c_prev < float(lows[i - 2]):
                    # Check H4 filter
                    if mode == "strict_h4" and c_prev > h4_e200_val:
                        pass
                    elif mode == "buffer_h4" and c_prev > 1.02 * h4_e200_val:
                        pass
                    else:
                        signal = "SELL"

                if signal:
                    entry = opens[i]
                    sl = entry - sl_dist if signal == "BUY" else entry + sl_dist
                    tp = entry + tp_dist if signal == "BUY" else entry - tp_dist
                    open_pos = {"direction": signal, "entry_price": entry, "sl": sl, "tp": tp}

            wins = [t for t in trades if t[3] > 0]
            losses = [t for t in trades if t[3] < 0]
            win_rate = (len(wins) / len(trades) * 100.0) if trades else 0.0
            gross_win = sum(t[3] for t in wins)
            gross_loss = abs(sum(t[3] for t in losses))
            pf = (gross_win / gross_loss) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
            net_pnl = sum(t[3] for t in trades)
            ret_pct = (net_pnl / 10000.0) * 100.0
            cum_ret += ret_pct
            print(f"{year} | n={len(trades):3d} | PF={pf:4.2f} | WinRate={win_rate:5.1f}% | Ret={ret_pct:6.2f}%")
        print(f"--> Cumulative Return: {cum_ret:+.2f}%")


if __name__ == "__main__":
    run_filter_tests()
