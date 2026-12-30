"""Diagnostic script for session_breakout and trend_pullback on cached Exness bars."""
import os
import sys
from pathlib import Path

# Add project root to path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester

def main():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)

    # 1. Test on 2026 cached bars (3500 bars)
    df_2026 = bridge.load_cached_bars("M15", count=3500, npz_filename="Exness-MT5Real25_2026.npz")
    print(f"Loaded 2026 bars: {len(df_2026)} bars from {df_2026['time'].iloc[0]} to {df_2026['time'].iloc[-1]}")

    # 2. Test session_breakout on 2026 with different initial equities and risk caps
    print("\n=== Session Breakout on 2026 Bars ===")
    for eq in [1000.0, 5000.0, 10000.0, 20000.0]:
        cfg = SystemConfig()
        cfg.risk.hard_max_risk_currency = max(20.0, eq * 0.02)
        tester = GoldRealisticBacktester(cfg)
        rep = tester.run_backtest(df_2026, strategy_mode="session_breakout", initial_equity_usc=eq)
        print(f"Equity: {eq:6.0f} USC | Trades: {rep.total_trades:3d} | WinRate: {rep.win_rate_pct:5.1f}% | PF: {rep.profit_factor:5.2f} | NetPnL: {rep.net_profit_usc:8.2f} USC | MaxDD: {rep.max_drawdown_pct:4.1f}%")

    # 3. Diagnose Trend Pullback on 2026 bars
    print("\n=== Trend Pullback Diagnostics on 2026 Bars ===")
    tester_trend = GoldRealisticBacktester(config)
    rep_trend = tester_trend.run_backtest(df_2026, strategy_mode="trend_pullback", initial_equity_usc=10000.0)
    print(f"2026 Trend Pullback Default: Trades={rep_trend.total_trades}, NetPnL={rep_trend.net_profit_usc}")

    # Inspect conditions for trend_pullback across 2026 bars
    from gold_trading_system.backtest_engine import (
        calc_ema, calc_wilder_atr, calc_wilder_rsi, TREND_ATR_CEILING_USD
    )
    closes = df_2026["close"].values
    highs = df_2026["high"].values
    lows = df_2026["low"].values
    times = pd.to_datetime(df_2026["time"], utc=True)

    ema20 = calc_ema(closes, 20)
    ema50 = calc_ema(closes, 50)
    ema200 = calc_ema(closes, 200)
    atr14 = calc_wilder_atr(highs, lows, closes, 14)
    rsi14 = calc_wilder_rsi(closes, 14)

    h_in_window = 0
    atr_ok = 0
    buy_align = 0
    buy_slope = 0
    buy_pullback = 0
    buy_rsi = 0
    sell_align = 0
    sell_slope = 0
    sell_pullback = 0
    sell_rsi = 0

    for i in range(200, len(df_2026)):
        h = times[i].hour
        if not (8 <= h < 18):
            continue
        h_in_window += 1
        if atr14[i-1] <= TREND_ATR_CEILING_USD:
            atr_ok += 1
            e200_slope = ema200[i-1] - ema200[i-9]
            # Buy check
            if closes[i-1] > ema200[i-1] and ema20[i-1] > ema50[i-1] > ema200[i-1]:
                buy_align += 1
                if e200_slope > 1.2:
                    buy_slope += 1
                    if lows[i-2] <= ema20[i-1] and closes[i-1] > highs[i-2]:
                        buy_pullback += 1
                        if 48.0 <= rsi14[i-1] <= 62.0:
                            buy_rsi += 1
            # Sell check
            if closes[i-1] < ema200[i-1] and ema20[i-1] < ema50[i-1] < ema200[i-1]:
                sell_align += 1
                if e200_slope < -1.2:
                    sell_slope += 1
                    if highs[i-2] >= ema20[i-1] and closes[i-1] < lows[i-2]:
                        sell_pullback += 1
                        if 38.0 <= rsi14[i-1] <= 52.0:
                            sell_rsi += 1

    print(f"Hours 8-18: {h_in_window} bars")
    print(f"ATR <= {TREND_ATR_CEILING_USD}: {atr_ok} bars")
    print(f"BUY: align={buy_align}, slope>1.2={buy_slope}, pullback={buy_pullback}, rsi_in_range={buy_rsi}")
    print(f"SELL: align={sell_align}, slope<-1.2={sell_slope}, pullback={sell_pullback}, rsi_in_range={sell_rsi}")

    # 4. Check on 2024 bars (full year)
    npz_2024 = "Exness-MT5Real25_2024.npz"
    if (Path(config.historical_npz_dir) / npz_2024).exists():
        print("\n=== Testing on Full Year 2024 Bars (40,000 bars) ===")
        df_2024 = bridge.load_cached_bars("M15", count=40000, npz_filename=npz_2024)
        print(f"Loaded 2024 bars: {len(df_2024)}")

        cfg_sb = SystemConfig()
        cfg_sb.risk.hard_max_risk_currency = 200.0
        rep_sb_2024 = GoldRealisticBacktester(cfg_sb).run_backtest(df_2024, strategy_mode="session_breakout", initial_equity_usc=10000.0)
        print(f"2024 Session Breakout: Trades={rep_sb_2024.total_trades}, WinRate={rep_sb_2024.win_rate_pct:.1f}%, PF={rep_sb_2024.profit_factor:.2f}, NetPnL={rep_sb_2024.net_profit_usc:.2f}")

        rep_tr_2024 = GoldRealisticBacktester(config).run_backtest(df_2024, strategy_mode="trend_pullback", initial_equity_usc=10000.0)
        print(f"2024 Trend Pullback:   Trades={rep_tr_2024.total_trades}, WinRate={rep_tr_2024.win_rate_pct:.1f}%, PF={rep_tr_2024.profit_factor:.2f}, NetPnL={rep_tr_2024.net_profit_usc:.2f}")

if __name__ == "__main__":
    main()
