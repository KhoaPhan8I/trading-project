"""Diagnose all trades of vwap_fader in 2026."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.backtest_engine import GoldRealisticBacktester


def inspect_trades():
    config = SystemConfig()
    bridge = MT5GoldBridge(config)
    frame = bridge.load_cached_bars("M15", count=40000, npz_filename="Exness-MT5Real25_2026.npz")
    tester = GoldRealisticBacktester(config)
    rep = tester.run_backtest(frame, strategy_mode="vwap_fader")

    print(f"Total trades: {len(rep.trades)}, PF: {rep.profit_factor:.2f}, Ret: {rep.net_return_pct:.2f}%")
    for t in rep.trades:
        print(
            f"#{t.trade_id:2d} | {t.direction:4s} | lot: {t.lot:.2f} | "
            f"entry: {t.entry_time} @ {t.entry_price:.2f} (SL={t.stop_loss:.2f}, TP={t.take_profit:.2f}) | "
            f"exit: {t.exit_time} @ {t.exit_price:.2f} | pnl: ${t.net_pnl_usc / 100:6.2f} | "
            f"reason: {t.exit_reason}"
        )


if __name__ == "__main__":
    inspect_trades()
