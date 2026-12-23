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
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# Under pythonw.exe on Windows, sys.stdout/sys.stderr can be None.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

# Ensure root workspace directory is in sys.path when invoked directly as a script
_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon
from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.pipeline import GoldTradingSystem


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unified Gold Trading Agent System (MT5 Exness + FCC Server + TradingView)"
    )
    parser.add_argument(
        "--config",
        "-c",
        default=None,
        help="Path to custom system config JSON file (e.g. config/trial_config.json)",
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
    p_scan.add_argument(
        "--universe",
        action="store_true",
        help="Scan the entire multi-asset universe (XAUUSDc, EURUSDc, GBPUSDc, BTCUSDc, USDJPYc)",
    )
    p_scan.add_argument(
        "--symbols",
        nargs="+",
        default=None,
        help="Custom list of symbols to scan (e.g. XAUUSDc EURUSDc BTCUSDc)",
    )

    p_univ = sub.add_parser(
        "universe",
        help="Scan multi-asset universe for opportunities across Gold, Forex, and Crypto",
    )
    p_univ.add_argument(
        "--symbols",
        nargs="+",
        default=None,
        help="Custom list of symbols to scan (defaults to standard universe)",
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
    p_daemon.add_argument("--port", type=int, default=None, help="Webhook server port (overrides config)")
    p_daemon.add_argument("--pid-suffix", type=str, default=None, help="Suffix for heartbeat/pid/log files")
    p_daemon.add_argument("--ledger-db", type=str, default=None, help="Custom SQLite ledger DB path")

    p_bt = sub.add_parser("backtest", help="Run realistic Exness Gold backtest + WFO + Monte Carlo")
    p_bt.add_argument("--bars", type=int, default=3500, help="Number of M15 bars to test")
    p_bt.add_argument(
        "--strategy",
        default="unified_consensus",
        choices=[
            "unified_consensus",
            "live_consensus",
            "session_breakout",
            "trend_pullback",
            "vwap_fader",
            "m30_vwap_pullback",
            "h4_breakout_pullback",
            "live_m30_vwap",
            "live_h4_breakout",
            "session_liquidity_sweep",
            "institutional_order_flow",
            "gold_session_breakout_v4_1",
            "gold_vwap_volatility_fader",
            "gold_trend_pullback_harvest_v44",
            "gold_m30_vwap_pullback_v1",
            "gold_h4_breakout_pullback_v1",
            "gold_session_liquidity_sweep",
            "gold_institutional_order_flow_v1",
        ],
    )
    p_bt.add_argument(
        "--symbol",
        default=None,
        help="Target symbol for backtest (e.g. XAUUSDm, XAUUSDc, BTCUSDm, BTCUSDc)",
    )
    p_bt.add_argument("--cached", action="store_true", help="Use cached offline bars (.npz or .json)")
    p_bt.add_argument(
        "--offline",
        action="store_true",
        help="Force offline cached backtest without MT5 or DB writes",
    )
    p_bt.add_argument(
        "--cache-file",
        default=None,
        help="Cached bars filename (.npz or .json). Auto-selects BTC JSON vs Gold NPZ when omitted.",
    )
    p_bt.add_argument(
        "--equity",
        type=float,
        default=None,
        help="Initial account equity in account currency (USC for Cent, USD for Standard/Trial)",
    )
    p_bt.add_argument(
        "--risk-governor",
        action="store_true",
        help="Enable 10-stage GoldRiskGovernor parity in snapshot backtests",
    )
    p_bt.add_argument(
        "--guardian-parity",
        action="store_true",
        help="Enable 2-stage profit-lock / BE / partial-TP / time-exit guardian parity",
    )
    p_bt.add_argument(
        "--wfo-folds",
        type=int,
        default=0,
        help="If >= 2, run independent rolling multi-fold WFO and include summary",
    )
    p_bt.add_argument(
        "--update-gate",
        action="store_true",
        help="Write the backtest out-of-sample result to data/research_gate.json if passed",
    )

    p_tv = sub.add_parser("webhook-sim", help="Simulate a verified TradingView Pine v6 alert (in shadow mode)")
    p_tv.add_argument("--action", default="BUY", choices=["BUY", "SELL"])
    p_tv.add_argument("--no-ai", action="store_true")

    sub.add_parser(
        "gate-audit",
        help="Audit Gate 0 (walk-forward out-of-sample research gate) evidence on disk",
    )
    p_daemon_status = sub.add_parser(
        "daemon-status",
        help="Check the health and PID state of the running 24/7 autonomous daemon",
    )
    p_daemon_status.add_argument(
        "--pid-suffix",
        type=str,
        default=None,
        help="Suffix for heartbeat/pid files (e.g. account login like 184131385 or 434464878)",
    )

    # Order management subparsers (Market, Pending, Cancel, Modify, Close, Symbols)
    p_order = sub.add_parser(
        "order",
        help="Place a market order (BUY, SELL) or pending order (BUY_LIMIT, SELL_LIMIT, BUY_STOP, SELL_STOP)",
    )
    p_order.add_argument(
        "--action",
        required=True,
        choices=["BUY", "SELL", "BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"],
        help="Order action type",
    )
    p_order.add_argument("--symbol", default=None, help="Symbol to trade (defaults to configured symbol)")
    p_order.add_argument("--volume", type=float, default=None, help="Lot size (defaults to configured default lot)")
    p_order.add_argument("--price", type=float, default=0.0, help="Order trigger price (required for pending orders)")
    p_order.add_argument("--sl", type=float, default=0.0, help="Stop loss price")
    p_order.add_argument("--tp", type=float, default=0.0, help="Take profit price")
    p_order.add_argument("--comment", default="GTS:CLI", help="Order comment tag")
    p_order.add_argument("--live", action="store_true", help="Execute on live MT5 account if LIVE_UNLOCKED")

    p_cancel = sub.add_parser("cancel", help="Cancel an open pending order")
    p_cancel.add_argument("--ticket", type=int, required=True, help="Pending order ticket ID")
    p_cancel.add_argument("--symbol", default=None, help="Symbol of the pending order")

    p_modify = sub.add_parser("modify", help="Modify an open pending order or position SL/TP")
    p_modify.add_argument("--ticket", type=int, required=True, help="Order or position ticket ID")
    p_modify.add_argument("--price", type=float, default=0.0, help="New price (for pending orders)")
    p_modify.add_argument("--sl", type=float, default=0.0, help="New Stop Loss price")
    p_modify.add_argument("--tp", type=float, default=0.0, help="New Take Profit price")
    p_modify.add_argument("--symbol", default=None, help="Symbol of the order/position")
    p_modify.add_argument("--position", action="store_true", help="Modify position SL/TP instead of pending order")

    p_close = sub.add_parser("close", help="Close an open position by ticket")
    p_close.add_argument("--ticket", type=int, required=True, help="Position ticket ID")
    p_close.add_argument("--symbol", default=None, help="Position symbol")

    p_pending = sub.add_parser("pending", help="List all open pending orders")
    p_pending.add_argument("--symbol", default=None, help="Filter pending orders by symbol")

    sub.add_parser("symbols", help="List all tradable symbols supported by MT5 account")

    p_arena = sub.add_parser(
        "arena",
        help="Run an adversarial single-elimination tournament bracket to evolve quantitative strategies",
    )
    p_arena.add_argument(
        "--agents",
        "-n",
        type=int,
        default=16,
        help="Number of competing agents (default 16 for quick search, 32 or 100 for deep search)",
    )
    p_arena.add_argument(
        "--symbol",
        "-s",
        default="XAUUSDc",
        help="Target symbol (default: XAUUSDc)",
    )
    p_arena.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Deterministic random seed for card dealing and bracket pairings",
    )
    p_arena.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Print detailed match attacks, defenses, and judge rubrics",
    )
    p_arena.add_argument(
        "--json",
        action="store_true",
        help="Output raw JSON results for downstream integration",
    )

    p_qc = sub.add_parser(
        "quant-cycle",
        help="Trigger an autonomous self-improving cycle across all 5 quant pillars (discovery, audit, incubation, reflection, re-weight)",
    )
    p_qc.add_argument(
        "--no-scan-repos",
        action="store_true",
        help="Skip scanning external repositories in ~/repos (only audit built-in institutional alpha catalog)",
    )
    p_qc.add_argument(
        "--simulate-trades",
        action="store_true",
        help="Simulate bootstrap shadow trades to establish baseline forward performance metrics",
    )
    p_qc.add_argument(
        "--json",
        action="store_true",
        help="Output raw JSON results for automated consumption",
    )

    p_qt = sub.add_parser(
        "quant-telemetry",
        help="Display real-time telemetry of the autonomous self-improving subsystem",
    )
    p_qt.add_argument(
        "--json",
        action="store_true",
        help="Output raw JSON telemetry",
    )

    p_harvest = sub.add_parser(
        "harvest",
        help="Survey and harvest academic research papers (arXiv q-fin) and quant repos for alpha strategies",
    )
    p_harvest.add_argument(
        "--category",
        "-c",
        default="q-fin.TR",
        choices=["q-fin.TR", "q-fin.PM", "q-fin.ST", "q-fin.CP", "q-fin.RM"],
        help="arXiv quantitative finance category (default: q-fin.TR)",
    )
    p_harvest.add_argument(
        "--query",
        "-q",
        default=None,
        help="Search query for research papers (e.g. 'gold momentum')",
    )
    p_harvest.add_argument(
        "--max-papers",
        "-m",
        type=int,
        default=6,
        help="Maximum academic papers to fetch (default: 6)",
    )
    p_harvest.add_argument(
        "--scan-repos",
        action="store_true",
        help="Scan local repository registry (~/repos) for quant code",
    )
    p_harvest.add_argument(
        "--offline",
        action="store_true",
        help="Force offline mode using curated peer-reviewed paper library",
    )
    p_harvest.add_argument(
        "--output",
        "-o",
        default="data/harvested_alphas.json",
        help="Output path for harvested strategy candidates JSON",
    )
    p_harvest.add_argument(
        "--json",
        action="store_true",
        help="Output raw JSON results to stdout",
    )

    args = parser.parse_args(argv)

    cfg = SystemConfig.from_env_or_file(args.config)

    if args.cmd == "daemon":
        daemon = AutonomousGoldDaemon(
            config=cfg,
            scan_interval_sec=args.scan_interval,
            guardian_interval_sec=args.guardian_interval,
            enable_webhook_server=not args.no_webhook_server,
            port=args.port,
            pid_suffix=args.pid_suffix,
            ledger_db=args.ledger_db,
        )
        daemon.run_forever(max_cycles=args.max_cycles)
        return 0

    if args.cmd == "backtest":
        from gold_trading_system.backtest_engine import (
            GoldRealisticBacktester,
            load_offline_cached_bars,
        )

        target_sym = (
            args.symbol.strip()
            if getattr(args, "symbol", None)
            else (cfg.active_symbols[0] if cfg.active_symbols else cfg.symbol_spec.symbol)
        )
        cfg.active_symbols = [target_sym]
        cfg.symbol_spec = cfg.get_symbol_spec(target_sym)
        use_rg = bool(getattr(args, "risk_governor", False))
        use_gp = bool(getattr(args, "guardian_parity", False))
        wfo_folds = int(getattr(args, "wfo_folds", 0) or 0)

        if args.cached or getattr(args, "offline", False) or cfg.execution_mode == ExecutionMode.SIMULATION:
            cfg.execution_mode = ExecutionMode.SIMULATION
            is_crypto = any(c in target_sym.upper() for c in ("BTC", "ETH", "SOL", "XRP"))
            cache_name = args.cache_file or (
                "m1_btcusd_bars_cache.json" if is_crypto else "Exness-MT5Real25_2026.npz"
            )
            loaded = load_offline_cached_bars(
                cache_name,
                bars_count=args.bars,
                timeframe="M15",
                config=cfg,
                include_m5=True,
            )
            df_m15, df_m5 = loaded  # type: ignore[misc]
            eq = float(args.equity) if args.equity is not None else cfg.shadow_initial_equity_usc
            if args.equity is not None and eq > cfg.shadow_initial_equity_usc:
                cfg.risk.hard_max_risk_currency = max(cfg.risk.hard_max_risk_currency, eq * 0.02)
            bt = GoldRealisticBacktester(cfg)
            rep = bt.run_backtest(
                df_m15=df_m15,
                strategy_mode=args.strategy,
                initial_equity_usc=eq,
                df_m5=df_m5,
                use_risk_governor=use_rg,
                use_guardian_exit_parity=use_gp,
            )
            payload = rep.to_dict()
            if wfo_folds >= 2:
                payload["rolling_wfo"] = bt.run_rolling_wfo(
                    df_m15=df_m15,
                    strategy_mode=args.strategy,
                    n_folds=wfo_folds,
                    initial_equity_usc=eq,
                    df_m5=df_m5,
                    use_risk_governor=use_rg,
                    use_guardian_exit_parity=use_gp,
                )
            if getattr(args, "update_gate", False):
                from gold_trading_system.research_gate import write_research_gate

                gate_path = write_research_gate(Path(cfg.workspace_root), rep)
                print(f"[GATE_0_UPDATED] Research gate recorded to {gate_path}")
            print(json.dumps(payload, indent=2, default=str))
            return 0

        system = GoldTradingSystem(cfg)
        if getattr(args, "symbol", None):
            df_m15 = system.bridge.fetch_bars("M15", count=args.bars, prefer_live=True, symbol=target_sym)
            eq = float(args.equity) if args.equity is not None else cfg.shadow_initial_equity_usc
            bt = GoldRealisticBacktester(cfg)
            rep = bt.run_backtest(
                df_m15=df_m15,
                strategy_mode=args.strategy,
                initial_equity_usc=eq,
                use_risk_governor=use_rg,
                use_guardian_exit_parity=use_gp,
            )
        else:
            rep = system.run_validation_backtest(
                bars_count=args.bars,
                strategy_mode=args.strategy,
                prefer_live_mt5_bars=True,
                initial_equity_usc=args.equity,
                cache_filename=args.cache_file or "Exness-MT5Real25_2026.npz",
            )
        if getattr(args, "update_gate", False):
            from gold_trading_system.research_gate import write_research_gate

            gate_path = write_research_gate(Path(system.config.workspace_root), rep)
            print(f"[GATE_0_UPDATED] Research gate recorded to {gate_path}")
        print(json.dumps(rep.to_dict(), indent=2, default=str))
        return 0

    system = GoldTradingSystem(cfg)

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
            original_stops=system.ledger.original_stops_by_ticket(),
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

    if args.cmd == "universe" or (args.cmd == "scan" and (getattr(args, "universe", False) or getattr(args, "symbols", None))):
        strict_sym = getattr(system.config, "strict_symbol_lock", None)
        allowed_cfg = None if strict_sym else getattr(system.config, "allowed_symbols", None)
        symbols = getattr(args, "symbols", None) or (
            list(allowed_cfg) if allowed_cfg else ["XAUUSDc", "EURUSDc", "GBPUSDc", "BTCUSDc", "USDJPYc"]
        )
        opps = system.scan_universe_opportunities(symbols=symbols, prefer_live=True)
        print(json.dumps({
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "strict_symbol_lock": strict_sym,
            "scanned_symbols_count": len(symbols),
            "opportunities_found": len(opps),
            "opportunities": opps,
        }, indent=2, default=str))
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

    if args.cmd == "gate-audit":
        from gold_trading_system.research_gate import live_entry_blocked, research_gate_path

        gate_file = research_gate_path(Path(system.config.workspace_root))
        blocked, reason = live_entry_blocked(gate_file)
        payload = {}
        if gate_file.is_file():
            try:
                payload = json.loads(gate_file.read_text(encoding="utf-8"))
            except Exception as e:
                payload = {"error": str(e)}
        res = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "gate_file": str(gate_file),
            "exists": gate_file.is_file(),
            "live_entry_permitted": not blocked,
            "blocked_reason": reason if blocked else "NONE (GATE_PASS)",
            "details": payload,
        }
        print(json.dumps(res, indent=2, default=str))
        return 0

    if args.cmd == "daemon-status":
        pid_suffix = (
            str(args.pid_suffix).strip()
            if getattr(args, "pid_suffix", None)
            else (str(system.config.expected_account_login) if system.config.expected_account_login else "")
        )
        suffix_str = f"_{pid_suffix}" if pid_suffix else ""
        hb_file = Path(system.config.workspace_root) / "data" / f"autonomous_daemon_heartbeat{suffix_str}.json"
        pid_file = Path(system.config.workspace_root) / "data" / f"autonomous_daemon{suffix_str}.pid"
        if not hb_file.is_file() and suffix_str:
            legacy_hb = Path(system.config.workspace_root) / "data" / "autonomous_daemon_heartbeat.json"
            if legacy_hb.is_file():
                hb_file = legacy_hb
                pid_file = Path(system.config.workspace_root) / "data" / "autonomous_daemon.pid"
        if not hb_file.is_file():
            print(json.dumps({"running": False, "status": "NO_HEARTBEAT_FILE"}, indent=2))
            return 1
        pid = None
        is_alive = False
        if pid_file.is_file():
            try:
                pid = int(pid_file.read_text(encoding="utf-8").strip())
            except Exception:
                pid = None
        if pid:
            try:
                import psutil

                is_alive = psutil.pid_exists(pid)
            except Exception:
                try:
                    os.kill(pid, 0)
                    is_alive = True
                except Exception:
                    is_alive = False
        try:
            raw_hb = hb_file.read_text(encoding="utf-8", errors="replace")
            if not raw_hb.strip() or "\x00" in raw_hb:
                raise json.JSONDecodeError("Heartbeat file contains null bytes or is empty", raw_hb[:32], 0)
            hb = json.loads(raw_hb)
            if not isinstance(hb, dict):
                raise ValueError(f"Expected JSON object in heartbeat file, got {type(hb).__name__}")
            hb["process_alive"] = is_alive
            print(json.dumps(hb, indent=2, default=str))
            return 0
        except json.JSONDecodeError as exc:
            print(
                json.dumps(
                    {
                        "running": is_alive,
                        "process_alive": is_alive,
                        "pid": pid,
                        "status": "CORRUPT_HEARTBEAT_FILE",
                        "heartbeat_file": str(hb_file),
                        "error": str(exc),
                    },
                    indent=2,
                )
            )
            return 1
        except Exception as exc:
            print(json.dumps({"running": is_alive, "process_alive": is_alive, "pid": pid, "error": str(exc)}, indent=2))
            return 1

    if args.cmd == "order":
        strict_sym = getattr(system.config, "strict_symbol_lock", None)
        if strict_sym and args.symbol and args.symbol.strip() != strict_sym:
            print(json.dumps({
                "success": False,
                "venue": "SYMBOL_LOCK_BLOCKED",
                "comment": f"strict_symbol_lock={strict_sym} forbids order symbol {args.symbol}.",
            }, indent=2))
            return 2
        if not args.live:
            system.config.execution_mode = ExecutionMode.READ_ONLY_LIVE
        res = system.place_order(
            action=args.action,
            symbol=args.symbol,
            volume=args.volume,
            price=args.price,
            stop_loss=args.sl,
            take_profit=args.tp,
            comment=args.comment,
        )
        print(json.dumps(res.to_dict(), indent=2, default=str))
        return 0

    if args.cmd == "cancel":
        success, code, comment = system.cancel_pending_order(
            ticket=args.ticket,
            symbol=args.symbol,
        )
        print(json.dumps({"success": success, "retcode": code, "comment": comment}, indent=2))
        return 0 if success else 1

    if args.cmd == "modify":
        if args.position:
            success, code, comment = system.modify_position(
                ticket=args.ticket,
                new_sl=args.sl,
                new_tp=args.tp,
                symbol=args.symbol,
            )
        else:
            success, code, comment = system.modify_pending_order(
                ticket=args.ticket,
                new_price=args.price,
                new_sl=args.sl,
                new_tp=args.tp,
                symbol=args.symbol,
            )
        print(json.dumps({"success": success, "retcode": code, "comment": comment}, indent=2))
        return 0 if success else 1

    if args.cmd == "close":
        success, code, comment = system.close_position(
            ticket=args.ticket,
            symbol=args.symbol,
        )
        print(json.dumps({"success": success, "retcode": code, "comment": comment}, indent=2))
        return 0 if success else 1

    if args.cmd == "pending":
        orders = system.get_pending_orders(symbol=args.symbol)
        print(json.dumps({
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "count": len(orders),
            "orders": orders,
        }, indent=2, default=str))
        return 0

    if args.cmd == "symbols":
        syms = system.get_tradable_symbols()
        print(json.dumps({
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "count": len(syms),
            "symbols": syms,
        }, indent=2))
        return 0

    if args.cmd == "arena":
        from gold_trading_system.quant_arena import QuantArenaTournament, calculate_bracket_progression

        if args.agents < 2:
            print("Error: Minimum 2 agents required for a tournament bracket.", file=sys.stderr)
            return 1

        tournament = QuantArenaTournament(
            seed=args.seed,
            output_dir=Path(system.config.workspace_root) / ".arena",
        )
        progression = calculate_bracket_progression(args.agents)

        if not args.json:
            print("=" * 74)
            print(f"  QUANT ARENA: ADVERSARIAL STRATEGY TOURNAMENT ({args.symbol})")
            print("=" * 74)
            print(f"Run ID      : {tournament.run_id}")
            print(f"Seed        : {tournament.seed}")
            print(f"Competitors : {args.agents}")
            print(f"Progression : {' -> '.join(str(x) for x in progression)}")
            print("-" * 74)

        result = tournament.run_tournament(agents_count=args.agents, symbol=args.symbol)

        if args.json:
            print(json.dumps(result.to_dict(), indent=2))
            return 0

        # Human-readable round breakdown
        rounds_map = {}
        for m in result.match_history:
            r_num = m.get("round", 1)
            rounds_map.setdefault(r_num, []).append(m)

        for r_num, matches in sorted(rounds_map.items()):
            print(f"\n[ROUND {r_num}] (Survivors: {len(matches)} matches)")
            for m in matches:
                if m.get("match") == "BYE":
                    print(f"  - Match BYE: {m.get('candidate')} advances by bye")
                else:
                    w = m.get("winner")
                    reason = m.get("reason")
                    cand_a = m.get("candidate_a")
                    cand_b = m.get("candidate_b")
                    print(f"  - Match {m.get('match')}: {cand_a} vs {cand_b}")
                    print(f"    Winner: {w} ({reason})")
                    if args.verbose:
                        print(f"    Score A: {m.get('score_a', {}).get('weighted_total')} | Score B: {m.get('score_b', {}).get('weighted_total')}")

        champ = result.champion
        print("\n" + "=" * 74)
        print(f"  CROWNED CHAMPION: {champ.name}")
        print("=" * 74)
        print(f"Strategy Card     : {champ.card.name}")
        print(f"Target Regime     : {champ.target_regime}")
        print(f"Expected R:R      : {champ.expected_rr_ratio:.2f}")
        print(f"Attacks Survived  : {len(champ.attacks_received)}")
        print(f"Revisions Made    : {len(champ.revisions)}")
        print(f"\nEntry Rules:")
        for rule in champ.entry_rules:
            print(f"  * {rule}")
        print(f"\nStop Loss Logic:")
        print(f"  * {champ.stop_loss_logic}")
        print(f"\nTake Profit Logic:")
        print(f"  * {champ.take_profit_logic}")
        print(f"\nRisk Governance Rules:")
        for rule in champ.risk_governance_rules:
            print(f"  * {rule}")

        receipt_path = tournament.output_dir / "arena_result.json"
        latest_path = tournament.base_dir / "latest_arena_result.json"
        print("-" * 74)
        print(f"Receipt saved to: {receipt_path}")
        print(f"Latest receipt  : {latest_path}")
        print("=" * 74)
        return 0

    if args.cmd == "quant-cycle":
        if system.self_improving is None:
            print(json.dumps({"error": "Self-improving coordinator not initialized"}, indent=2), file=sys.stderr)
            return 1
        report = system.self_improving.run_improvement_cycle(
            scan_repos=not args.no_scan_repos,
            simulate_sample_trades=args.simulate_trades,
        )
        if args.json:
            print(json.dumps(report.to_dict(), indent=2, default=str))
            return 0

        print("=" * 74)
        print("  QUANT SELF-IMPROVING CYCLE REPORT")
        print("=" * 74)
        print(f"Timestamp   : {report.cycle_timestamp}")
        print(f"Discovered  : {report.discovered_count} strategies")
        print(f"Audited     : {report.audited_count} candidates")
        print(f"Passed Gate : {report.passed_count} candidates")
        print(f"Rejected    : {report.rejected_count} candidates (curve-fit / non-stationary)")
        print(f"Incubating  : {len(report.incubating_strategy_ids)} active shadow strategies")
        if report.graduated_strategy_ids:
            print(f"Graduated   : {', '.join(report.graduated_strategy_ids)}")
        print("-" * 74)
        print("Incubating Strategies:")
        for sid in report.incubating_strategy_ids:
            res = report.audit_results.get(sid, {})
            print(f"  * {sid}: verdict={res.get('verdict')} (OOS PF={res.get('out_sample_pf')}, p-val={res.get('p_value')})")
        print("=" * 74)
        return 0

    if args.cmd == "quant-telemetry":
        if system.self_improving is None:
            print(json.dumps({"error": "Self-improving coordinator not initialized"}, indent=2), file=sys.stderr)
            return 1
        telem = system.self_improving.get_telemetry()
        if args.json:
            print(json.dumps(telem, indent=2, default=str))
            return 0

        print("=" * 74)
        print("  QUANT SELF-IMPROVING SUBSYSTEM TELEMETRY")
        print("=" * 74)
        print(f"Discovered Total    : {telem.get('discovered_count', 0)}")
        print(f"Incubating Shadows  : {telem.get('incubating_count', 0)}")
        print(f"Graduated Alphas    : {telem.get('graduated_count', 0)}")
        print(f"Active Constraints  : {telem.get('active_constraints_count', 0)}")
        print("-" * 74)
        if telem.get("active_constraints"):
            print("Active Market Constraints:")
            for c in telem.get("active_constraints", []):
                print(f"  * {c}")
        if telem.get("sample_incubating_strategies"):
            print("\nSample Active Incubating Alphas:")
            for s in telem.get("sample_incubating_strategies", []):
                print(f"  - [{s.get('id')}] {s.get('name')} (Regimes: {', '.join(s.get('preferred_regimes', []))})")
        print("=" * 74)
        return 0

    if args.cmd == "harvest":
        from gold_trading_system.github_quant_harvester import GlobalQuantHarvester

        harvester = GlobalQuantHarvester(
            workspace_root=system.config.workspace_root,
        )
        candidates = harvester.harvest_all(
            offline=args.offline,
            arxiv_category=args.category,
            arxiv_query=args.query,
            max_papers=args.max_papers,
            scan_local_repos=args.scan_repos,
        )
        out_file = harvester.save_harvest(candidates, args.output)

        if args.json:
            print(json.dumps([c.to_dict() for c in candidates], indent=2))
            return 0

        print("=" * 74)
        print("  GLOBAL QUANT ALPHA HARVESTER REPORT (arXiv & GitHub Repos)")
        print("=" * 74)
        print(f"Timestamp        : {datetime.now(timezone.utc).isoformat()}")
        print(f"Category         : {args.category}")
        print(f"Search Query     : {args.query or 'ALL'}")
        print(f"Mode             : {'OFFLINE (Curated)' if args.offline else 'LIVE/HYBRID'}")
        print(f"Total Harvested  : {len(candidates)} strategy candidates")
        print(f"Saved To         : {out_file}")
        print("-" * 74)
        print("Harvested Strategy Candidates:")
        for c in candidates:
            regimes_str = ", ".join(c.preferred_regimes) if c.preferred_regimes else "all"
            print(f"  * [{c.id}] {c.name}")
            print(f"    Source   : {c.source_repo}")
            print(f"    Author   : {c.author}")
            print(f"    Regimes  : {regimes_str}")
            print(f"    Logic    : {c.parameters.get('entry_logic', 'N/A')}")
        print("=" * 74)
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
