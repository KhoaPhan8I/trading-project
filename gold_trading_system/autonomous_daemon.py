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
import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from gold_trading_system.config import ExecutionMode, SystemConfig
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
    ) -> None:
        self.config = config or SystemConfig.from_env_or_file()
        self.config.execution_mode = ExecutionMode.LIVE_UNLOCKED
        self.system = GoldTradingSystem(self.config)
        self.scan_interval_sec = max(5.0, float(scan_interval_sec))
        self.guardian_interval_sec = max(2.0, float(guardian_interval_sec))
        self.enable_webhook_server = enable_webhook_server

        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._http_server: Optional[ThreadingHTTPServer] = None

        self.started_at_utc = datetime.now(timezone.utc).isoformat()
        self.cycles_completed = 0
        self.guardian_checks_completed = 0
        self.live_orders_placed = 0
        self.live_positions_modified = 0
        self.last_error: str = ""
        self.last_cycle_summary: Dict[str, Any] = {}
        self.last_guardian_actions: list = []

        self.workspace_root = Path(self.config.workspace_root)
        self.heartbeat_path = self.workspace_root / "data" / "autonomous_daemon_heartbeat.json"
        self.pid_path = self.workspace_root / "data" / "autonomous_daemon.pid"
        self.log_path = self.workspace_root / "logs" / "autonomous_daemon.log"
        self.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def _setup_logging(self) -> None:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        fh = logging.FileHandler(self.log_path, encoding="utf-8")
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

            def do_GET(self) -> None:
                if self.path in ("/", "/health", "/status"):
                    self._send_json(200, daemon_ref.build_heartbeat_payload())
                else:
                    self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:
                if self.path != "/webhook":
                    self._send_json(404, {"error": "Use POST /webhook"})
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
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(400, {"accepted_by_bridge": False, "error": str(exc)})

        host = self.config.tradingview.host
        port = int(self.config.tradingview.port)
        try:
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
        return {
            "status": "RUNNING_AUTONOMOUS_LIVE_100PCT",
            "pid": os.getpid(),
            "execution_mode": self.config.execution_mode.value,
            "magic_number": self.config.magic_number,
            "started_at_utc": self.started_at_utc,
            "last_heartbeat_utc": datetime.now(timezone.utc).isoformat(),
            "webhook_endpoint": f"http://{self.config.tradingview.host}:{self.config.tradingview.port}/webhook",
            "status_endpoint": f"http://{self.config.tradingview.host}:{self.config.tradingview.port}/status",
            "metrics": {
                "cycles_completed": self.cycles_completed,
                "guardian_checks_completed": self.guardian_checks_completed,
                "live_orders_placed": self.live_orders_placed,
                "live_positions_modified": self.live_positions_modified,
                "last_error": self.last_error,
            },
            "mt5_account": {
                "connected": account.connected,
                "login": account.login,
                "server": account.server,
                "currency": account.currency,
                "broker_balance": account.broker_balance,
                "broker_equity": account.broker_equity,
                "broker_margin_free": account.broker_margin_free,
                "open_positions_count": account.open_positions_count,
                "total_open_volume": account.total_open_volume,
                "open_directions": account.open_directions,
                "open_positions": account.open_positions,
            },
            "live_gold_quote": {
                "symbol": quote.symbol if quote else "XAUUSDc",
                "bid": quote.bid if quote else 0.0,
                "ask": quote.ask if quote else 0.0,
                "spread_points": quote.spread_points if quote else 0,
            },
            "last_guardian_actions": self.last_guardian_actions,
            "last_cycle_summary": self.last_cycle_summary,
        }

    def _write_heartbeat(self) -> None:
        try:
            payload = self.build_heartbeat_payload()
            self.heartbeat_path.write_text(
                json.dumps(payload, indent=2, default=str), encoding="utf-8"
            )
            self.pid_path.write_text(str(os.getpid()), encoding="utf-8")
        except Exception as exc:
            log.debug("Heartbeat write error: %s", exc)

    def run_once_guardian_and_scan(self, run_full_scan: bool = True) -> Dict[str, Any]:
        """Run one guardian pass and optionally a full multi-timeframe strategy + AI scan."""
        with self._lock:
            snap = self.system.data_engine.build_snapshot(prefer_live=True)
            # Full scans already run the guardian inside run_trading_cycle.
            # A second call here would send duplicate SL/TP modifications.
            mod_actions: list = []
            if not run_full_scan:
                mod_actions = self.system.bridge.manage_live_positions(
                    m15_atr_usd=snap.m15_atr14,
                    h1_atr_usd=snap.h1_atr14,
                    symbol=snap.symbol,
                )
                self.guardian_checks_completed += 1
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
                cycle_res = self.system.run_trading_cycle(
                    prefer_live_data=True,
                    run_ai_review=True,
                    ai_lane="fast",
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
                self.last_cycle_summary = {
                    "timestamp_utc": cycle_res.get("timestamp_utc"),
                    "symbol": cycle_res.get("symbol"),
                    "bid": snap.bid,
                    "ask": snap.ask,
                    "spread_points": snap.spread_points,
                    "detected_regime": snap.detected_regime,
                    "m15_rsi14": snap.m15_rsi14,
                    "m15_atr14": snap.m15_atr14,
                    "candidate_strategy": cand.get("strategy_id"),
                    "candidate_action": cand.get("action"),
                    "candidate_confidence": cand.get("confidence"),
                    "risk_approved": risk.get("approved"),
                    "risk_venue": risk.get("target_execution_venue"),
                    "risk_passed_gates": risk.get("passed_gates"),
                    "risk_rejected_reasons": risk.get("rejected_reasons"),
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
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.exception("Autonomous loop error (auto-recovering): %s", exc)
                self._write_heartbeat()

            if max_cycles is not None and self.cycles_completed >= max_cycles:
                break
            self._stop_event.wait(timeout=self.guardian_interval_sec)

        if self._http_server is not None:
            self._http_server.shutdown()
        log.info("AutonomousGoldDaemon stopped cleanly.")
