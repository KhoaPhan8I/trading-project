"""Test combining session_breakout into unified consensus with equity scaling and vwap filters."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester


def test_unified_enhancement():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)

    # Test under realistic account balance ($100 USD = 10,000 USC)
    equity = 10000.0

    print(f"\n==================== EVALUATING PORTFOLIO WITH EQUITY = {equity} USC ($100 USD) ====================")
    for year in (2024, 2025, 2026):
        frame = bridge.load_cached_bars("M15", count=40000, npz_filename=f"Exness-MT5Real25_{year}.npz")

        # 1. Breakout only
        tester_bo = GoldRealisticBacktester(config)
        tester_bo.breakout_trail_mode = "pure_tp_sl"
        rep_bo = tester_bo.run_backtest(frame, initial_equity_usc=equity, strategy_mode="session_breakout")

        # 2. Trend pullback only
        tester_tp = GoldRealisticBacktester(config)
        rep_tp = tester_tp.run_backtest(frame, initial_equity_usc=equity, strategy_mode="trend_pullback")

        # 3. VWAP fader only
        tester_vf = GoldRealisticBacktester(config)
        rep_vf = tester_vf.run_backtest(frame, initial_equity_usc=equity, strategy_mode="vwap_fader")

        print(f"\n--- YEAR {year} ---")
        print(f"Session Breakout: n={rep_bo.total_trades:3d} | PF={rep_bo.profit_factor:4.2f} | WinRate={rep_bo.win_rate_pct:5.1f}% | Ret={rep_bo.net_return_pct:6.2f}% | MaxDD={rep_bo.max_drawdown_pct:4.2f}%")
        print(f"Trend Pullback  : n={rep_tp.total_trades:3d} | PF={rep_tp.profit_factor:4.2f} | WinRate={rep_tp.win_rate_pct:5.1f}% | Ret={rep_tp.net_return_pct:6.2f}% | MaxDD={rep_tp.max_drawdown_pct:4.2f}%")
        print(f"VWAP Fader      : n={rep_vf.total_trades:3d} | PF={rep_vf.profit_factor:4.2f} | WinRate={rep_vf.win_rate_pct:5.1f}% | Ret={rep_vf.net_return_pct:6.2f}% | MaxDD={rep_vf.max_drawdown_pct:4.2f}%")


if __name__ == "__main__":
    test_unified_enhancement()
