"""Diagnose 2026 trades: examine every trade, exit reason, and candidate generation."""
from __future__ import annotations

import sys
from pathlib import Path
from dataclasses import asdict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester


def main():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2026.npz")

    tester = GoldRealisticBacktester(config)

    # Run custom trace on 2026
    # Let's inspect trades by running backtest
    rep = tester.run_backtest(frame, strategy_mode="unified_consensus")
    print(f"Report: n={rep.total_trades}, PF={rep.profit_factor:.2f}, Ret={rep.net_return_pct:.2f}%, DD={rep.max_drawdown_pct:.2f}%")

    # Let's look at trades by accessing the backtester's internal simulation
    # Or modifying run_backtest / accessing trades list
    print("\nRecent trades from sample:")
    for t in rep.trades_sample:
        pnl = t.get("realized_pnl_usc") or t.get("profit_loss_usd") or t.get("pnl") or 0.0
        print(f"  {t.get('strategy_id', '')[:25]} | {t.get('action')} | entry: {t.get('entry_time')} @ {t.get('entry_price')} | exit: {t.get('exit_time')} @ {t.get('exit_price')} | {t.get('exit_reason')} | pnl: {pnl} | keys: {list(t.keys())[:6]}")


if __name__ == "__main__":
    main()
