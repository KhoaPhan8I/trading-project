"""Command-Line Interface & Autonomous Daemon Launcher for the Unified Gold Trading System (`cli.py`).

Usage examples:
  python -X utf8 -m gold_trading_system.cli status
  python -X utf8 -m gold_trading_system.cli scan --lane fast
  python -X utf8 -m gold_trading_system.cli guardian
  python -X utf8 -m gold_trading_system.cli daemon --scan-interval 30 --guardian-interval 5
  python -X utf8 -m gold_trading_system.cli backtest --bars 3500
  python -X utf8 -m gold_trading_system.cli webhook-sim --action BUY
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon
from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.pipeline import GoldTradingSystem


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unified Gold Trading Agent System (MT5 Exness + FCC Server + TradingView)"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show live MT5, FCC Server, Laya System-1, and TradingView status")

    p_scan = sub.add_parser("scan", help="Run a live multi-timeframe Gold analysis & execution cycle")
    p_scan.add_argument("--lane", default="fast", choices=["fast", "deep"])
    p_scan.add_argument("--no-ai", action="store_true", help="Skip System-2 LLM call")
    p_scan.add_argument(
        "--live",
        action="store_true",
        help="Allow this one scan to send a real MT5 order when LIVE_UNLOCKED is configured",
    )

    sub.add_parser(
        "guardian",
        help="Run a one-shot Live Position Guardian pass (set missing TP & 2-stage profit lock)",
    )

    p_daemon = sub.add_parser(
        "daemon",
        help="Run the 24/7 Full Autonomous Live Gold Trading Daemon + Webhook Server (:8788)",
    )
    p_daemon.add_argument("--scan-interval", type=float, default=30.0)
    p_daemon.add_argument("--guardian-interval", type=float, default=5.0)
    p_daemon.add_argument("--max-cycles", type=int, default=None)
    p_daemon.add_argument("--no-webhook-server", action="store_true")

    p_bt = sub.add_parser("backtest", help="Run realistic Exness Gold backtest + WFO + Monte Carlo")
    p_bt.add_argument("--bars", type=int, default=3500, help="Number of M15 bars to test")
    p_bt.add_argument(
        "--strategy",
        default="unified_consensus",
        choices=[
            "unified_consensus",
            "session_breakout",
            "trend_pullback",
            "vwap_fader",
            "gold_session_breakout_v4_1",
            "gold_vwap_volatility_fader",
            "gold_trend_pullback_harvest_v44",
        ],
    )
    p_bt.add_argument("--cached", action="store_true", help="Use cached .npz Exness bars")

    p_tv = sub.add_parser("webhook-sim", help="Simulate a verified TradingView Pine v6 alert (in shadow mode)")
    p_tv.add_argument("--action", default="BUY", choices=["BUY", "SELL"])
    p_tv.add_argument("--no-ai", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "daemon":
        daemon = AutonomousGoldDaemon(
            scan_interval_sec=args.scan_interval,
            guardian_interval_sec=args.guardian_interval,
            enable_webhook_server=not args.no_webhook_server,
        )
        daemon.run_forever(max_cycles=args.max_cycles)
        return 0

    system = GoldTradingSystem()

    if args.cmd == "status":
        st = system.get_system_status()
        print(json.dumps(st, indent=2, default=str))
        return 0

    if args.cmd == "guardian":
        snap = system.data_engine.build_snapshot(prefer_live=True)
        mods = system.bridge.manage_live_positions(
            m15_atr_usd=snap.m15_atr14,
            h1_atr_usd=snap.h1_atr14,
            symbol=snap.symbol,
        )
        print(
            json.dumps(
                {
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                    "execution_mode": system.config.execution_mode.value,
                    "symbol": snap.symbol,
                    "bid": snap.bid,
                    "ask": snap.ask,
                    "m15_atr14": snap.m15_atr14,
                    "modifications": mods,
                },
                indent=2,
                default=str,
            )
        )
        return 0

    if args.cmd == "scan":
        # A manual scan must not place a live order unless the operator passes --live.
        if not args.live:
            system.config.execution_mode = ExecutionMode.READ_ONLY_LIVE
        res = system.run_trading_cycle(
            prefer_live_data=True,
            run_ai_review=not args.no_ai,
            ai_lane=args.lane,
        )
        print(json.dumps(res, indent=2, default=str))
        return 0

    if args.cmd == "backtest":
        rep = system.run_validation_backtest(
            bars_count=args.bars,
            strategy_mode=args.strategy,
            prefer_live_mt5_bars=not args.cached,
        )
        print(json.dumps(rep.to_dict(), indent=2, default=str))
        return 0

    if args.cmd == "webhook-sim":
        # Always run synthetic webhook simulation in READ_ONLY_LIVE so test alerts never hit the live account
        system.config.execution_mode = ExecutionMode.READ_ONLY_LIVE
        quote = system.bridge.get_live_quote()
        ref_px = (quote.ask if args.action == "BUY" else quote.bid) if quote else 4160.0
        sl_px = round(ref_px - 6.0 if args.action == "BUY" else ref_px + 6.0, 3)
        tp1_px = round(ref_px + 9.6 if args.action == "BUY" else ref_px - 9.6, 3)
        payload = {
            "secret": system.config.tradingview.webhook_secret,
            "symbol": "XAUUSD",
            "action": args.action,
            "strategy": "gold_session_breakout_v4_1",
            "price": ref_px,
            "sl": sl_px,
            "tp1": tp1_px,
            "atr": 5.0,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        res = system.process_tradingview_webhook(
            payload=payload, run_ai_review=not args.no_ai
        )
        print(json.dumps(res, indent=2, default=str))
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
