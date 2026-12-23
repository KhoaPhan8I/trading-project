"""24/7 Autonomous Live Gold Trading Daemon & Webhook Server (`autonomous_daemon.py`).

Operates 100% hands-free with three concurrent responsibilities:
1. High-Frequency Live Position Guardian (every `guardian_interval_sec = 5s`):
   - Protects any open `XAUUSDc` position on `Exness-MT5Real25` (`184131385`).
   - Attaches server-side Take-Profit to orphan/manual positions (`tp == 0.0`).
   - Locks Breakeven+ (`+$0.65`) once manual positions move `+$1.80` in profit.
   - Enforces 2-Stage Progressive Profit Lock (`+0.85R -> +0.45R`, `+1.35R -> +0.95R` + ATR trail).
2. Multi-Timeframe Strategy & AI Execution Loop (every `scan_interval_sec = 30s`):
   - Computes live `M5`/`M15`/`H1`/`H4`/`D1` indicators, Asian Box, Session VWAP, and `Regime8`.
   - Runs 3-strategy consensus + 10-Stage Risk Governor + Laya System-1 (`:8090`) + FCC System-2 (`:8082`).
   - Automatically sends approved live orders (`order_send`) to MT5 (`magic = 20261019`).
3. Embedded Local HTTP Webhook & Telemetry Server (`127.0.0.1:8788`):
   - `GET /status` -> Real-time JSON telemetry & heartbeat.
   - `POST /webhook` -> TradingView Pine Script v6 JSON alert receiver & live executor.
"""
from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
import os
import signal
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.dashboard import get_dashboard_html
from gold_trading_system.pipeline import GoldTradingSystem

log = logging.getLogger("gold_autonomous_daemon")


class AutonomousGoldDaemon:
    """Self-healing 24/7 autonomous trading engine for XAUUSDc on Exness-MT5Real25."""

    def __init__(
        self,
        config: Optional[SystemConfig] = None,
        scan_interval_sec: float = 30.0,
        guardian_interval_sec: float = 5.0,
        enable_webhook_server: bool = True,
        port: Optional[int] = None,
        pid_suffix: Optional[str] = None,
        ledger_db: Optional[str] = None,
        self_improving_interval_sec: float = 3600.0,
    ) -> None:
        if config is not None:
            self.config = config
        else:
            self.config = SystemConfig.from_env_or_file()
            self.config.execution_mode = ExecutionMode.LIVE_UNLOCKED
        if port is not None:
            self.config.tradingview.port = int(port)
        if ledger_db is not None:
            self.config.custom_state_db_path = str(ledger_db)
        self.system = GoldTradingSystem(self.config)
        self.scan_interval_sec = max(5.0, float(scan_interval_sec))
        self.guardian_interval_sec = max(2.0, float(guardian_interval_sec))
        self.self_improving_interval_sec = max(60.0, float(self_improving_interval_sec))
        self.enable_webhook_server = enable_webhook_server

        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._heartbeat_cache_lock = threading.Lock()
        self._cached_heartbeat: Optional[Dict[str, Any]] = None
        self._cached_heartbeat_ts: float = 0.0
        self._http_server: Optional[ThreadingHTTPServer] = None

        self.started_at_utc = datetime.now(timezone.utc).isoformat()
        self._start_time = time.time()
        self.cycles_completed = 0
        self.guardian_checks_completed = 0
        self.live_orders_placed = 0
        self.live_positions_modified = 0
        self.stale_pending_orders_canceled = 0
        self.last_error: str = ""
        self.last_cycle_summary: Dict[str, Any] = {}
        self.last_guardian_actions: list = []
        self.last_self_improving_report: Dict[str, Any] = {}
        # Initialize to current time so the first self-improving cycle is deferred
        # by self_improving_interval_sec (default 1 hour) rather than firing immediately.
        self.last_self_improving_ts: float = time.time()

        self.pid_suffix = (
            str(pid_suffix).strip()
            if pid_suffix
            else (str(self.config.expected_account_login) if self.config.expected_account_login else "")
        )
        suffix_str = f"_{self.pid_suffix}" if self.pid_suffix else ""
        self.workspace_root = Path(self.config.workspace_root)
        self.heartbeat_path = self.workspace_root / "data" / f"autonomous_daemon_heartbeat{suffix_str}.json"
        self.pid_path = self.workspace_root / "data" / f"autonomous_daemon{suffix_str}.pid"
        self.log_path = self.workspace_root / "logs" / f"autonomous_daemon{suffix_str}.log"
        self.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def _setup_logging(self) -> None:
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        fh = RotatingFileHandler(
            self.log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        if not root.handlers:
            root.addHandler(fh)
            if sys.stdout is not None and not sys.executable.lower().endswith("pythonw.exe"):
                sh = logging.StreamHandler(sys.stdout)
                sh.setFormatter(fmt)
                root.addHandler(sh)

    def _start_webhook_server(self) -> None:
        daemon_ref = self

        class WebhookHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
                body = json.dumps(payload, indent=2, default=str).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_html(self, code: int, html_str: str) -> None:
                body = html_str.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path in ("/", "/dashboard"):
                    self._send_html(200, get_dashboard_html())
                elif self.path in ("/status", "/health", "/api/status"):
                    self._send_json(200, daemon_ref.get_fast_status_payload())
                elif self.path in ("/quant/self-improving", "/quant/telemetry", "/api/quant/telemetry"):
                    if getattr(daemon_ref.system, "self_improving", None) is not None:
                        self._send_json(200, daemon_ref.system.self_improving.get_telemetry())
                    else:
                        self._send_json(404, {"error": "Self-improving coordinator not initialized."})
                elif self.path in ("/quant/cycle/latest", "/quant/self-improving/latest", "/api/quant/cycle/latest", "/api/quant/latest"):
                    if daemon_ref.last_self_improving_report:
                        self._send_json(200, daemon_ref.last_self_improving_report)
                    else:
                        self._send_json(404, {"error": "No self-improving cycle completed yet."})
                elif self.path in ("/arena", "/arena/latest"):
                    latest_arena = daemon_ref.workspace_root / ".arena" / "latest_arena_result.json"
                    if latest_arena.is_file():
                        try:
                            data = json.loads(latest_arena.read_text(encoding="utf-8"))
                            self._send_json(200, data)
                            return
                        except Exception as exc:
                            self._send_json(500, {"error": f"Failed reading arena receipt: {exc}"})
                            return
                    self._send_json(404, {"error": "No arena tournament run found yet on disk (.arena/latest_arena_result.json)."})
                else:
                    self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:
                if self.path in ("/quant/cycle", "/quant/self-improving/cycle", "/api/quant/cycle"):
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(length).decode("utf-8") if length > 0 else ""
                        payload = json.loads(raw) if raw else {}
                        scan_repos = bool(payload.get("scan_repos", True))
                        simulate_sample_trades = bool(payload.get("simulate_sample_trades", False))
                        with daemon_ref._lock:
                            report = daemon_ref.run_self_improving_cycle(
                                scan_repos=scan_repos,
                                simulate_sample_trades=simulate_sample_trades,
                            )
                        self._send_json(200, report)
                    except Exception as exc:
                        self._send_json(500, {"error": f"Failed running self-improving cycle: {exc}"})
                    return

                if self.path in ("/quant/reflect", "/api/quant/reflect"):
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(length).decode("utf-8") if length > 0 else ""
                        payload = json.loads(raw) if raw else {}
                        if getattr(daemon_ref.system, "self_improving", None) is not None:
                            lesson = daemon_ref.system.self_improving.record_and_reflect_trade(payload)
                            self._send_json(200, {"success": True, "lesson": lesson.to_dict()})
                        else:
                            self._send_json(500, {"error": "Self-improving coordinator not initialized."})
                    except Exception as exc:
                        self._send_json(500, {"error": f"Failed recording trade reflection: {exc}"})
                    return

                if self.path != "/webhook":
                    self._send_json(404, {"error": "Use POST /webhook, POST /quant/cycle, or POST /quant/reflect"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length).decode("utf-8")
                    payload = json.loads(raw) if raw else {}
                    hmac_sig = self.headers.get("X-TradingView-Signature")
                    with daemon_ref._lock:
                        res = daemon_ref.system.process_tradingview_webhook(
                            payload=payload,
                            provided_hmac=hmac_sig,
                            run_ai_review=True,
                        )
                        if res.get("live_execution") and res["live_execution"].get("success"):
                            daemon_ref.live_orders_placed += 1
                            log.info("WEBHOOK LIVE ORDER EXECUTED: %s", res["live_execution"])
                    status_code = 200 if res.get("accepted_by_bridge", False) else 400
                    self._send_json(status_code, res)
                except Exception as exc:
                    self._send_json(400, {"accepted_by_bridge": False, "error": str(exc)})

        host = self.config.tradingview.host
        port = int(self.config.tradingview.port)
        try:
            # Prime fast status cache before opening HTTP port so /status never stalls during an active scan
            try:
                self.build_heartbeat_payload()
            except Exception:
                pass
            self._http_server = ThreadingHTTPServer((host, port), WebhookHandler)
            t = threading.Thread(
                target=self._http_server.serve_forever,
                name="TradingViewWebhookServer",
                daemon=True,
            )
            t.start()
            log.info("TradingView Webhook & Status Server listening on http://%s:%d", host, port)
        except Exception as exc:
            log.warning("Could not bind port %d (%s); continuing autonomous loop.", port, exc)

    def build_heartbeat_payload(self) -> Dict[str, Any]:
        account = self.system.bridge.get_account_snapshot()
        quote = self.system.bridge.get_live_quote()
        portfolio_state = self.system.ledger.load_portfolio_state()
        if self.config.execution_mode in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY) and account.connected and account.login:
            stored_peak = self.system.ledger.get_equity_peak(account.login)
            cur_eq = account.effective_equity or account.broker_equity or account.broker_balance or 0.0
            peak_eq = stored_peak if (stored_peak and stored_peak > 0) else cur_eq
        else:
            peak_eq = portfolio_state.peak_equity_currency if portfolio_state and portfolio_state.peak_equity_currency > 0 else (account.effective_equity or account.broker_equity or 0.0)
            cur_eq = portfolio_state.current_equity_currency if portfolio_state and portfolio_state.current_equity_currency > 0 else (account.effective_equity or account.broker_equity or 0.0)

        if account and account.effective_equity > 0 and self.config.execution_mode != ExecutionMode.READ_ONLY_LIVE:
            cur_eq = account.effective_equity
        trailing_dd_pct = (
            max(0.0, ((peak_eq - cur_eq) / peak_eq) * 100.0) if peak_eq > 0 else 0.0
        )
        cooldown_sec = max(
            0.0,
            (getattr(portfolio_state, "cooldown_until_ts", 0.0) or 0.0)
            - datetime.now(timezone.utc).timestamp(),
        )
        manual_halt = bool(getattr(portfolio_state, "manual_halt_reason", ""))
        soft_breakers = bool(getattr(self.config.risk, "soft_circuit_breakers", False))
        breaker_state = (
            trailing_dd_pct >= self.config.risk.intraday_trailing_drawdown_pct
            or cooldown_sec > 0.0
        )
        cooldown_hard = cooldown_sec > 0.0 and bool(getattr(self.config.risk, "soft_keep_cooldown_hard", True))
        cb_tripped = manual_halt or (breaker_state and not soft_breakers) or (soft_breakers and cooldown_hard)
        perf = self._compute_portfolio_performance(trailing_dd_pct=trailing_dd_pct)
        compact_si = self._compact_self_improving_report(self.last_self_improving_report)
        sys_magic = int(self.config.magic_number)
        ext_positions = [
            p
            for p in (getattr(account, "account_open_positions", None) or [])
            if isinstance(p, dict) and p.get("magic") is not None and int(p["magic"]) != sys_magic
        ]
        ext_pending = [
            o
            for o in (getattr(account, "account_pending_orders", None) or [])
            if isinstance(o, dict) and o.get("magic") is not None and int(o["magic"]) != sys_magic
        ]
        ext_positions_summary = [
            {
                "ticket": int(p.get("ticket", 0) or 0),
                "symbol": str(p.get("symbol", "")),
                "direction": str(p.get("direction", "")),
                "volume": float(p.get("volume", 0.0) or 0.0),
                "magic": int(p.get("magic", 0) or 0),
                "comment": str(p.get("comment", "") or ""),
                "source": (
                    "MANUAL"
                    if int(p.get("magic", 0) or 0) == 0
                    else f"BOT_MAGIC_{int(p.get('magic', 0) or 0)}"
                ),
            }
            for p in ext_positions
        ]
        payload = {
            "status": "RUNNING_AUTONOMOUS_LIVE_100PCT",
            "pid": os.getpid(),
            "execution_mode": self.config.execution_mode.value,
            "magic_number": self.config.magic_number,
            "started_at_utc": self.started_at_utc,
            "uptime_seconds": round(time.time() - self._start_time, 1),
            "watchdog_timestamp_epoch": time.time(),
            "last_heartbeat_utc": datetime.now(timezone.utc).isoformat(),
            "webhook_endpoint": f"http://{self.config.tradingview.host}:{self.config.tradingview.port}/webhook",
            "status_endpoint": f"http://{self.config.tradingview.host}:{self.config.tradingview.port}/status",
            "circuit_breaker": {
                "active": cb_tripped,
                "trailing_drawdown_pct": round(trailing_dd_pct, 2),
                "trailing_drawdown_limit_pct": self.config.risk.intraday_trailing_drawdown_pct,
                "peak_equity_currency": round(peak_eq, 2),
                "current_equity_currency": round(cur_eq, 2),
                "consecutive_losses": getattr(portfolio_state, "consecutive_losses", 0),
                "max_consecutive_losses": self.config.risk.max_consecutive_losses,
                "cooldown_remaining_sec": round(cooldown_sec, 1),
                "manual_halt": manual_halt,
                "manual_halt_reason": getattr(portfolio_state, "manual_halt_reason", ""),
                "can_trade": not cb_tripped,
                "soft_breakers": soft_breakers,
                "throttled": bool(soft_breakers and breaker_state),
            },
            "metrics": {
                "cycles_completed": self.cycles_completed,
                "guardian_checks_completed": self.guardian_checks_completed,
                "live_orders_placed": self.live_orders_placed,
                "live_positions_modified": self.live_positions_modified,
                "stale_pending_orders_canceled": self.stale_pending_orders_canceled,
                "last_error": self.last_error,
            },
            "portfolio_performance": perf,
            "mt5_account": {
                "connected": account.connected,
                "login": account.login,
                "server": account.server,
                "currency": account.currency,
                "broker_balance": account.broker_balance,
                "broker_equity": account.broker_equity,
                "effective_equity": account.effective_equity,
                "broker_margin_free": account.broker_margin_free,
                "leverage": getattr(account, "leverage", 1),
                "open_positions_count": account.open_positions_count,
                "pending_orders_count": getattr(account, "pending_orders_count", 0),
                "total_open_volume": account.total_open_volume,
                "account_open_positions_count": getattr(account, "account_open_positions_count", account.open_positions_count),
                "account_pending_orders_count": getattr(account, "account_pending_orders_count", getattr(account, "pending_orders_count", 0)),
                "account_total_open_volume": getattr(account, "account_total_open_volume", account.total_open_volume),
                "external_open_positions_count": len(ext_positions),
                "external_pending_orders_count": len(ext_pending),
                "external_total_open_volume": round(sum(float(p.get("volume", 0.0) or 0.0) for p in ext_positions), 2),
                "external_open_positions": ext_positions_summary,
                "open_directions": account.open_directions,
                "open_positions": account.open_positions,
                "pending_orders": getattr(account, "pending_orders", []),
                "algo_trading_enabled": bool(getattr(account, "trade_allowed_by_terminal", True)),
            },
            "execution_guard": (
                {
                    "blocked": True,
                    "reason": "ALGO_TRADING_DISABLED",
                    "detail": "MT5 terminal AutoTrading is off; every order_send would return retcode 10027. Enable it to resume live entries.",
                }
                if not bool(getattr(account, "trade_allowed_by_terminal", True))
                else {"blocked": False}
            ),
            "macro_calendar": (
                self.system.macro_calendar.evaluate(
                    pre_blackout_minutes=int(getattr(self.config.risk, "macro_pre_event_blackout_minutes", 20)),
                    post_blackout_minutes=int(getattr(self.config.risk, "macro_post_event_blackout_minutes", 15)),
                    caution_window_minutes=int(getattr(self.config.risk, "macro_caution_window_minutes", 60)),
                    caution_risk_mult=float(getattr(self.config.risk, "macro_caution_risk_mult", 0.50)),
                    auto_refresh=False,
                ).to_dict()
                if getattr(self.system, "macro_calendar", None) is not None
                else {}
            ),
            "live_gold_quote": {
                "symbol": quote.symbol if quote else (self.config.active_symbols or ["XAUUSDc"])[0],
                "bid": quote.bid if quote else 0.0,
                "ask": quote.ask if quote else 0.0,
                "spread_points": quote.spread_points if quote else 0,
            },
            "last_guardian_actions": self.last_guardian_actions[-10:],
            "last_cycle_summary": self.last_cycle_summary,
            "last_self_improving_cycle": compact_si,
            "last_self_improving_report": compact_si,
            "self_improving_telemetry": (
                self.system.self_improving.get_telemetry()
                if getattr(self.system, "self_improving", None) is not None
                else {}
            ),
        }
        with self._heartbeat_cache_lock:
            self._cached_heartbeat = payload
            self._cached_heartbeat_ts = time.time()
        return payload

    def get_fast_status_payload(self) -> Dict[str, Any]:
        """Return status payload immediately without blocking on an in-flight slow LLM scan."""
        if self._lock.locked():
            with self._heartbeat_cache_lock:
                if self._cached_heartbeat is not None:
                    snap = dict(self._cached_heartbeat)
                    snap["uptime_seconds"] = round(time.time() - self._start_time, 1)
                    snap["last_heartbeat_utc"] = datetime.now(timezone.utc).isoformat()
                    snap["scan_in_progress"] = True
                    return snap
        return self.build_heartbeat_payload()

    def _compute_portfolio_performance(self, trailing_dd_pct: float = 0.0) -> Dict[str, Any]:
        """Compute live portfolio and per-strategy metrics from Bayesian tracker & execution ledger."""
        total_trades = 0
        total_wins = 0
        gross_profit = 0.0
        gross_loss = 0.0
        strat_stats: Dict[str, Dict[str, float]] = {}

        bayes = getattr(self.system, "bayesian_ensemble", None)
        if bayes is not None and getattr(bayes, "_states", None):
            for sid, reg_map in bayes._states.items():
                s_trades = 0
                s_wins = 0
                s_pnl = 0.0
                for key, st in reg_map.items():
                    # Avoid double-counting symbol-scoped + regime-level keys: count regime-level keys only
                    if "@" in str(key):
                        continue
                    tc = int(getattr(st, "trade_count", 0) or 0)
                    wc = int(getattr(st, "win_count", 0) or 0)
                    pnl = float(getattr(st, "total_pnl_usd", 0.0) or 0.0)
                    s_trades += tc
                    s_wins += wc
                    s_pnl += pnl
                if s_trades > 0:
                    total_trades += s_trades
                    total_wins += s_wins
                    if s_pnl >= 0:
                        gross_profit += s_pnl
                    else:
                        gross_loss += abs(s_pnl)
                    strat_stats[sid] = {
                        "trades": float(s_trades),
                        "win_rate": round((s_wins / s_trades) * 100.0, 2),
                        "pnl": round(s_pnl, 2),
                    }

        win_rate_pct = round((total_wins / total_trades) * 100.0, 2) if total_trades > 0 else None
        profit_factor = (
            round(gross_profit / gross_loss, 2)
            if gross_loss > 0
            else (round(gross_profit, 2) if gross_profit > 0 else None)
        )
        default_sym = (self.config.active_symbols or ["XAUUSDc"])[0]
        return {
            "total_trades": total_trades if total_trades > 0 else None,
            "profit_factor": profit_factor,
            "win_rate_pct": win_rate_pct,
            "net_return_pct": None,
            "max_drawdown_pct": round(trailing_dd_pct, 2),
            "winning_strategies": [
                {
                    "id": sid,
                    "name": sid.replace("_", " ").title(),
                    "asset": default_sym,
                    "win_rate": strat_stats.get(sid, {}).get("win_rate"),
                    "pf": None,
                    "weight": weight,
                    "status": "DISABLED" if sid in (self.config.disabled_strategies or []) else "ACTIVE",
                    "desc": f"Configured weight {weight}x · live performance tracked in execution ledger.",
                }
                for sid, weight in (self.config.strategy_weights or {}).items()
            ],
        }

    @staticmethod
    def _compact_self_improving_report(report: Dict[str, Any]) -> Dict[str, Any]:
        """Keep heartbeat compact by summarizing large `audit_results` maps."""
        if not report:
            return {}
        compact = {k: v for k, v in report.items() if k != "audit_results"}
        audits = report.get("audit_results")
        if isinstance(audits, dict):
            compact["audit_summary"] = {
                cid: {
                    "verdict": a.get("verdict"),
                    "passed_gate": a.get("passed_gate"),
                    "out_sample_pf": a.get("out_sample_pf"),
                    "dsr": a.get("dsr"),
                }
                for cid, a in list(audits.items())[:10]
                if isinstance(a, dict)
            }
            compact["audit_results_total"] = len(audits)
        return compact

    @staticmethod
    def _atomic_write_text(target: Path, content: str) -> None:
        """Atomically write text file with fsync + os.replace to prevent NTFS null-byte corruption."""
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=f".{target.stem}_", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                if os.path.exists(tmp_name):
                    os.remove(tmp_name)
            except OSError:
                pass
            raise

    def _write_heartbeat(self) -> None:
        try:
            payload = self.build_heartbeat_payload()
            self._atomic_write_text(
                self.heartbeat_path,
                json.dumps(payload, indent=2, default=str),
            )
            self._atomic_write_text(self.pid_path, str(os.getpid()))
        except Exception as exc:
            log.debug("Heartbeat write error: %s", exc)

    def run_self_improving_cycle(
        self,
        scan_repos: bool = True,
        simulate_sample_trades: bool = False,
    ) -> Dict[str, Any]:
        """Execute one autonomous self-improving cycle across all 5 pillars."""
        if getattr(self.system, "self_improving", None) is None:
            return {
                "error": "Self-improving coordinator not initialized on TradingSystem.",
                "success": False,
            }
        try:
            historical_df = None
            if not simulate_sample_trades and hasattr(self.system, "bridge") and self.system.bridge is not None:
                try:
                    historical_df = self.system.bridge.fetch_bars("M15", count=2500, prefer_live=True)
                except Exception as bar_exc:
                    log.debug("Failed fetching M15 bars for backtesting in self-improving cycle: %s", bar_exc)

            report = self.system.self_improving.run_improvement_cycle(
                scan_repos=scan_repos,
                simulate_sample_trades=simulate_sample_trades,
                historical_df=historical_df,
            )
            self.last_self_improving_report = report.to_dict()
            self.last_self_improving_ts = time.time()
            if hasattr(self.system, "coordinator") and self.system.coordinator is not None:
                for cand in self.system.self_improving.get_graduated_candidates():
                    self.system.coordinator.register_graduated_candidate(cand)
            self._write_heartbeat()
            log.info(
                "Self-improving cycle completed: %d discovered, %d audited, %d passed, %d incubating",
                report.discovered_count,
                report.audited_count,
                report.passed_count,
                len(report.incubating_strategy_ids),
            )
            return {
                "success": True,
                "report": self.last_self_improving_report,
                "telemetry": self.system.self_improving.get_telemetry(),
            }
        except Exception as exc:
            log.exception("Error running self-improving cycle: %s", exc)
            return {"success": False, "error": str(exc)}

    def run_once_guardian_and_scan(self, run_full_scan: bool = True) -> Dict[str, Any]:
        """Run one guardian pass and optionally a full multi-timeframe strategy + AI scan."""
        with self._lock:
            if getattr(self.config.risk, "auto_cancel_stale_pending_orders", True):
                try:
                    stale_cancels = self.system.bridge.clean_stale_pending_orders()
                    if stale_cancels:
                        self.stale_pending_orders_canceled += sum(1 for _, ok, _ in stale_cancels if ok)
                        for ticket, ok, reason in stale_cancels:
                            self.system.ledger.record_audit_event(
                                event_type="DAEMON_CANCEL_STALE_PENDING",
                                symbol="MULTI",
                                action="CANCEL_PENDING",
                                approved=ok,
                                venue="MT5_LIVE",
                                payload={"ticket": ticket, "reason": reason},
                            )
                        log.info(
                            "Auto-canceled %d stale pending order(s) exceeding TTL %.1fh: %s",
                            len(stale_cancels),
                            getattr(self.config.risk, "pending_order_ttl_hours", 8.0),
                            stale_cancels,
                        )
                except Exception as exc:
                    log.warning("Failed running clean_stale_pending_orders: %s", exc)

            snap = self.system.data_engine.build_snapshot(prefer_live=True)
            # Full scans already run the guardian inside run_trading_cycle.
            # A second call here would send duplicate SL/TP modifications.
            mod_actions: list = []
            if not run_full_scan:
                mod_actions = self.system.bridge.manage_live_positions(
                    m15_atr_usd=snap.m15_atr14,
                    h1_atr_usd=snap.h1_atr14,
                    symbol=snap.symbol,
                    original_stops=self.system.ledger.original_stops_by_ticket(),
                )
                self.guardian_checks_completed += 1
                if getattr(self.system, "self_improving", None) is not None:
                    try:
                        self.system.self_improving.process_market_snapshot(snap)
                    except Exception as inc_exc:
                        log.debug("Guardian self-improving snapshot pass error: %s", inc_exc)
                if mod_actions:
                    self.live_positions_modified += len(mod_actions)
                    self.last_guardian_actions = mod_actions
                    self.system.ledger.record_audit_event(
                        event_type="DAEMON_GUARDIAN_SLTP",
                        symbol=snap.symbol,
                        action="MODIFY_SLTP",
                        approved=True,
                        venue="MT5_LIVE",
                        payload={"modifications": mod_actions},
                    )
                    log.info(
                        "Live Position Guardian modified %d position(s): %s",
                        len(mod_actions),
                        mod_actions,
                    )

            if run_full_scan:
                # Scan once per cycle and hand the ranked list to the cycle, so a rejected top
                # symbol can fall through to the next opportunity without re-scanning 20 symbols.
                opportunities = self.system.scan_universe_opportunities(prefer_live=True)
                cycle_res = self.system.run_trading_cycle(
                    prefer_live_data=True,
                    run_ai_review=True,
                    ai_lane="fast",
                    scan_universe=True,
                    _opportunities=opportunities,
                )
                self.cycles_completed += 1
                cycle_mods = cycle_res.get("live_guardian_actions") or []
                self.guardian_checks_completed += 1
                if cycle_mods:
                    self.live_positions_modified += len(cycle_mods)
                    self.last_guardian_actions = cycle_mods
                if cycle_res.get("live_execution") and cycle_res["live_execution"].get("success"):
                    self.live_orders_placed += 1
                    log.info("LIVE ORDER EXECUTED: %s", cycle_res["live_execution"])

                cand = cycle_res.get("selected_candidate", {})
                risk = cycle_res.get("risk_decision", {})
                sys2 = cycle_res.get("system2_fcc_review") or {}
                debate = sys2.get("debate_result") or {}
                # The cycle may have fallen through to another symbol in the universe, so the
                # default gold snapshot above belongs to a different market. Reporting it under
                # cycle_res["symbol"] published BTC prices with gold ATR/regime on 2026-11-02.
                cycle_snap = cycle_res.get("market_snapshot") or cycle_res.get("snapshot") or {}
                order_flow = cycle_snap.get("order_flow") or {}
                self.last_cycle_summary = {
                    "timestamp_utc": cycle_res.get("timestamp_utc"),
                    "symbol": cycle_res.get("symbol"),
                    "bid": cycle_snap.get("bid"),
                    "ask": cycle_snap.get("ask"),
                    "spread_points": cycle_snap.get("spread_points"),
                    "detected_regime": cycle_snap.get("detected_regime"),
                    "m15_rsi14": cycle_snap.get("m15_rsi14"),
                    "m15_atr14": cycle_snap.get("m15_atr14"),
                    "vwap": cycle_snap.get("vwap"),
                    "asian_box_high": cycle_snap.get("asian_box_high"),
                    "asian_box_low": cycle_snap.get("asian_box_low"),
                    "order_flow_sweeps": (order_flow.get("liquidity_sweeps") or {}).get("detected", False),
                    "order_flow_fvg_count": len((order_flow.get("fvg_imbalances") or {}).get("unmitigated_fvgs", [])),
                    "candidate_strategy": cand.get("strategy_id"),
                    "candidate_action": cand.get("action"),
                    "candidate_confidence": cand.get("confidence"),
                    "candidate_entry": cand.get("entry_price"),
                    "candidate_stop_loss": cand.get("stop_loss"),
                    "candidate_take_profit_1": cand.get("take_profit_1"),
                    "candidate_take_profit_2": cand.get("take_profit_2"),
                    "candidate_reward_risk": cand.get("reward_risk_ratio"),
                    "candidate_stop_distance": cand.get("stop_distance_usd"),
                    "candidate_rationale": cand.get("rationale"),
                    "candidate_lot": cand.get("suggested_lot"),
                    "risk_approved": risk.get("approved"),
                    "risk_venue": risk.get("target_execution_venue"),
                    "risk_passed_gates": risk.get("passed_gates"),
                    "risk_rejected_reasons": risk.get("rejected_reasons"),
                    "ai_stance": sys2.get("stance", "SKIPPED"),
                    "debate_stance": debate.get("arbitrator_stance", "NONE"),
                    "executed_ticket": cycle_res.get("executed_ticket"),
                }
            self._write_heartbeat()
            return self.build_heartbeat_payload()

    def run_forever(self, max_cycles: Optional[int] = None) -> None:
        """Start the 24/7 autonomous loop."""
        self._setup_logging()
        log.info(
            "Starting AutonomousGoldDaemon (PID=%d, mode=%s, login=%d, server=%s)",
            os.getpid(),
            self.config.execution_mode.value,
            self.config.expected_account_login,
            self.config.expected_server,
        )
        if self.enable_webhook_server:
            self._start_webhook_server()

        def _handle_sig(signum: int, frame: Any) -> None:
            log.info("Received signal %d; stopping daemon gracefully.", signum)
            self._stop_event.set()

        signal.signal(signal.SIGINT, _handle_sig)
        signal.signal(signal.SIGTERM, _handle_sig)

        try:
            last_scan_ts = 0.0
            while not self._stop_event.is_set():
                now = time.time()
                do_scan = (now - last_scan_ts) >= self.scan_interval_sec
                try:
                    self.run_once_guardian_and_scan(run_full_scan=do_scan)
                    if do_scan:
                        last_scan_ts = now
                        log.info(
                            "Cycle #%d complete | Bid=%.3f Ask=%.3f | Regime=%s | Action=%s | Approved=%s",
                            self.cycles_completed,
                            self.last_cycle_summary.get("bid", 0.0),
                            self.last_cycle_summary.get("ask", 0.0),
                            self.last_cycle_summary.get("detected_regime", ""),
                            self.last_cycle_summary.get("candidate_action", "HOLD"),
                            self.last_cycle_summary.get("risk_approved", False),
                        )
                    # Periodic autonomous self-improving cycle (discovery, audit, graduation)
                    if (now - self.last_self_improving_ts) >= self.self_improving_interval_sec:
                        self.run_self_improving_cycle(scan_repos=True)
                except Exception as exc:
                    self.last_error = f"{type(exc).__name__}: {exc}"
                    log.exception("Autonomous loop error (auto-recovering): %s", exc)
                    try:
                        if not self.system.bridge.connected:
                            log.info("Bridge connection lost; attempting auto-reconnect...")
                            self.system.bridge.ensure_connected()
                    except Exception as conn_exc:
                        log.warning("Bridge auto-reconnect failed: %s", conn_exc)
                    self._write_heartbeat()

                if max_cycles is not None and self.cycles_completed >= max_cycles:
                    break
                self._stop_event.wait(timeout=self.guardian_interval_sec)
        finally:
            if self._http_server is not None:
                self._http_server.shutdown()
            try:
                self.pid_path.unlink(missing_ok=True)
            except Exception:
                pass
            log.info("AutonomousGoldDaemon stopped cleanly.")
