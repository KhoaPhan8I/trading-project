"""Measure combined performance of session_breakout and m30_vwap_pullback across 2024-2026."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester
import pandas as pd


def evaluate_dual_strategy():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)

    print("================================================================================")
    print("PORTFOLIO EVALUATION: SESSION BREAKOUT + M30 VWAP PULLBACK (2024-2026)")
    print("================================================================================")

    for year in (2024, 2025, 2026):
        frame = bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")

        # 1. Run Session Breakout
        tester_bo = GoldRealisticBacktester(config)
        tester_bo.breakout_trail_mode = "pure_tp_sl"
        tester_bo.disabled_strategies = ["gold_trend_pullback_harvest_v44", "gold_vwap_fader_v3_1"]
        rep_bo = tester_bo.run_backtest(frame, initial_equity_usc=10000.0, strategy_mode="session_breakout")

        # 2. Run M30 VWAP Pullback
        tester_vwap = GoldRealisticBacktester(config)
        rep_vwap = tester_vwap.run_m30_vwap_pullback(frame, initial_equity_usc=10000.0)

        # Merge trades chronologically to calculate true combined equity & drawdown
        trades_bo = [t for t in rep_bo.trades]
        trades_vwap = [t for t in rep_vwap.trades]
        all_trades = sorted(trades_bo + trades_vwap, key=lambda x: x.exit_time)

        initial_equity = 10000.0
        equity = initial_equity
        peak = equity
        max_dd_usc = 0.0
        max_dd_pct = 0.0

        for t in all_trades:
            equity += t.net_pnl_usc
            peak = max(peak, equity)
            dd_u = peak - equity
            dd_p = (dd_u / peak) * 100.0 if peak > 0 else 0.0
            max_dd_usc = max(max_dd_usc, dd_u)
            max_dd_pct = max(max_dd_pct, dd_p)

        wins = [t for t in all_trades if t.net_pnl_usc > 0]
        losses = [t for t in all_trades if t.net_pnl_usc < 0]
        win_rate = (len(wins) / len(all_trades) * 100.0) if all_trades else 0.0
        gross_win = sum(t.net_pnl_usc for t in wins)
        gross_loss = abs(sum(t.net_pnl_usc for t in losses))
        pf = (gross_win / gross_loss) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
        net_ret_pct = ((equity - initial_equity) / initial_equity) * 100.0

        print(f"\n--- NĂM {year} ---")
        print(f"  * Breakout   : n={rep_bo.total_trades:3d} | PF={rep_bo.profit_factor:4.2f} | Ret={rep_bo.net_return_pct:+6.2f}% | MaxDD={rep_bo.max_drawdown_pct:4.2f}%")
        print(f"  * M30 VWAP   : n={rep_vwap.total_trades:3d} | PF={rep_vwap.profit_factor:4.2f} | Ret={rep_vwap.net_return_pct:+6.2f}% | MaxDD={rep_vwap.max_drawdown_pct:4.2f}%")
        print(f"  ==> COMBINED : n={len(all_trades):3d} | PF={pf:4.2f} | WinRate={win_rate:5.1f}% | Ret={net_ret_pct:+6.2f}% | MaxDD={max_dd_pct:4.2f}%")


if __name__ == "__main__":
    evaluate_dual_strategy()
