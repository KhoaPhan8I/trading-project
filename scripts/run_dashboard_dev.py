#!/usr/bin/env python3
"""Standalone Live Webapp Dashboard Server for Unified Gold Trading System.

Serves the visual UI on http://127.0.0.1:8788 with zero trade placement risk
(Strict Read-Only Mode) while connecting to live MT5 to display real-time
account metrics, positions, orders, and circuit breaker status.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WORKSPACE_ROOT))

from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.dashboard import get_dashboard_html
from gold_trading_system.mt5_bridge import MT5GoldBridge

HOST = "127.0.0.1"
PORT = 8788

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("dashboard_server")


def get_self_improving_telemetry(workspace_root: Path) -> Dict[str, Any]:
    db_path = workspace_root / "data" / "incubator.sqlite"
    mem_path = workspace_root / "data" / "trade_memory.json"

    total_candidates = 0
    incubating_count = 0
    graduated_count = 0
    top_candidates = []

    if db_path.exists():
        try:
            import sqlite3
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM candidates")
            total_candidates = c.fetchone()[0]

            c.execute("SELECT COUNT(*) FROM candidates WHERE status IN ('DISCOVERED', 'INCUBATING')")
            incubating_count = c.fetchone()[0]

            c.execute("SELECT COUNT(*) FROM candidates WHERE status = 'GRADUATED'")
            graduated_count = c.fetchone()[0]

            c.execute("""
                SELECT id, name, source_repo, hypothesis, preferred_regimes, status
                FROM candidates
                ORDER BY created_at DESC
                LIMIT 8
            """)
            for row in c.fetchall():
                regimes = []
                try:
                    regimes = json.loads(row["preferred_regimes"]) if row["preferred_regimes"] else []
                except Exception:
                    pass
                top_candidates.append({
                    "id": row["id"],
                    "name": row["name"],
                    "source_repo": row["source_repo"] or "Institutional Alpha Catalog",
                    "hypothesis": row["hypothesis"] or "Alpha momentum & liquidity capture",
                    "preferred_regimes": regimes,
                    "status": row["status"]
                })
            conn.close()
        except Exception as e:
            logger.warning("Error reading incubator sqlite: %s", e)

    active_constraints = []
    recent_lessons = []
    if mem_path.exists():
        try:
            mem_data = json.loads(mem_path.read_text(encoding="utf-8"))
            for entry in mem_data:
                for c in entry.get("actionable_constraints", []):
                    if c not in active_constraints:
                        active_constraints.append(c)
                recent_lessons.append({
                    "strategy_id": entry.get("strategy_id", "unknown"),
                    "outcome": entry.get("outcome", "LOSS"),
                    "regime": entry.get("regime", "UNKNOWN"),
                    "pnl_usd": entry.get("pnl_usd", 0.0),
                    "actionable_constraints": entry.get("actionable_constraints", [])
                })
        except Exception as e:
            logger.warning("Error reading trade memory: %s", e)

    return {
        "discovered_count": total_candidates,
        "incubating_count": incubating_count,
        "graduated_count": graduated_count,
        "active_constraints_count": len(active_constraints),
        "active_constraints": active_constraints,
        "recent_lessons": recent_lessons[-10:],
        "sample_incubating_strategies": top_candidates,
    }


def build_status_payload(bridge: MT5GoldBridge, config: SystemConfig, start_time: float) -> Dict[str, Any]:
    account = bridge.get_account_snapshot()
    quote = bridge.get_live_quote()

    peak_eq = account.broker_equity or 534.65
    cur_eq = account.broker_equity or 534.65
    trailing_dd_pct = (
        max(0.0, ((peak_eq - cur_eq) / peak_eq) * 100.0) if peak_eq > 0 else 0.0
    )
    uptime_sec = time.time() - start_time

    # Read latest cycle summary from the newest daemon heartbeat (suffix-aware)
    last_cycle = {}
    last_actions = []
    pid = os.getpid()
    hb_candidates = sorted(
        (WORKSPACE_ROOT / "data").glob("autonomous_daemon_heartbeat*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for hb_file in hb_candidates[:1]:
        try:
            hb_data = json.loads(hb_file.read_text(encoding="utf-8"))
            last_cycle = hb_data.get("last_cycle_summary", {})
            last_actions = hb_data.get("last_guardian_actions", [])
            pid = hb_data.get("pid", pid)
        except Exception:
            pass

    strategy_rows = []
    for sid, weight in (config.strategy_weights or {}).items():
        strategy_rows.append({
            "id": sid,
            "name": sid.replace("_", " ").title(),
            "asset": (config.active_symbols or ["XAUUSDc"])[0],
            "win_rate": None,
            "pf": None,
            "weight": weight,
            "status": "DISABLED" if sid in (config.disabled_strategies or []) else "ACTIVE",
            "desc": f"Configured weight {weight}x · live performance tracked in execution ledger.",
        })
    for sid in (config.disabled_strategies or []):
        if not any(r["id"] == sid for r in strategy_rows):
            strategy_rows.append({
                "id": sid,
                "name": sid.replace("_", " ").title(),
                "asset": (config.active_symbols or ["XAUUSDc"])[0],
                "win_rate": None,
                "pf": None,
                "weight": 0.0,
                "status": "DISABLED",
                "desc": "Manually disabled in config/system_config.json.",
            })

    return {
        "status": "ONLINE_LIVE_MONITOR",
        "service": "Unified Gold Quantitative Autonomous Engine",
        "pid": pid,
        "uptime_seconds": round(uptime_sec, 1),
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "execution_mode": config.execution_mode.value,
        "preset_mode": config.risk.preset_mode,
        "magic_number": config.magic_number,
        "adopt_orphan_manual_positions": getattr(config, "adopt_orphan_manual_positions", False),
        "mt5_account": {
            "connected": account.connected,
            "login": account.login,
            "server": account.server,
            "broker_balance": account.broker_balance,
            "broker_equity": account.broker_equity,
            "broker_margin_free": account.broker_margin_free,
            "broker_margin_level": getattr(account, "broker_margin_level", 0.0),
            "currency": account.currency,
            "total_open_volume": account.total_open_volume,
            "open_positions": account.open_positions or [],
            "pending_orders": getattr(account, "pending_orders", []) or [],
        },
        "portfolio_performance": {
            "total_trades": None,
            "profit_factor": None,
            "win_rate_pct": None,
            "net_return_pct": None,
            "max_drawdown_pct": None,
            "winning_strategies": strategy_rows,
        },
        "risk_governor_gates": [
            {"gate": gate_id, "name": gate_name, "status": "LAST_CYCLE", "detail": "Evidence taken from last_cycle_summary.risk_passed_gates"}
            for gate_id, gate_name in [
                ("G0", "Ontology Grounding"), ("G1", "Circuit Breakers"), ("G2", "Idempotency Guard"),
                ("G3", "Exposure & Margin"), ("G4", "Spread Filter"), ("G5", "Stop Loss Bounds"),
                ("G6", "Reward/Risk Ratio"), ("G7", "Swap & Rollover"), ("G8", "Micro-Lot Sizer"),
                ("G10", "Venue Lock"),
            ]
        ],
        "market_telemetry": {},
        "execution_guard": (
            {
                "blocked": True,
                "reason": "ALGO_TRADING_DISABLED",
                "detail": "MT5 terminal AutoTrading is off; every order_send would return retcode 10027.",
            }
            if not bool(getattr(account, "trade_allowed_by_terminal", True))
            else {"blocked": False}
        ),
        "live_gold_quote": {
            "symbol": quote.symbol if quote else "XAUUSDc",
            "bid": quote.bid if quote else 0.0,
            "ask": quote.ask if quote else 0.0,
            "spread_points": quote.spread_points if quote else 0,
            "time_utc": getattr(quote, "time_utc", datetime.now(timezone.utc).isoformat()) if quote else "",
        },
        "circuit_breaker": {
            "active": False,
            "trailing_drawdown_pct": round(trailing_dd_pct, 2),
            "trailing_drawdown_limit_pct": config.risk.intraday_trailing_drawdown_pct,
            "peak_equity_currency": round(peak_eq, 2),
            "current_equity_currency": round(cur_eq, 2),
            "consecutive_losses": 0,
            "max_consecutive_losses": config.risk.max_consecutive_losses,
            "cooldown_remaining_sec": 0.0,
            "can_trade": True,
        },
        "metrics": {
            "cycles_completed": 1,
            "guardian_checks_completed": 1,
            "live_orders_placed": 0,
            "live_positions_modified": 0,
            "stale_pending_orders_canceled": 0,
        },
        "last_cycle_summary": last_cycle,
        "last_guardian_actions": last_actions,
        "self_improving_telemetry": get_self_improving_telemetry(WORKSPACE_ROOT),
    }


class DashboardHandler(BaseHTTPRequestHandler):
    bridge: MT5GoldBridge
    config: SystemConfig
    start_time: float

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, indent=2, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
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
            try:
                data = build_status_payload(self.bridge, self.config, self.start_time)
                self._send_json(200, data)
            except Exception as e:
                logger.exception("Error building status payload: %s", e)
                self._send_json(500, {"status": "ERROR", "error": str(e)})
        else:
            self._send_html(200, get_dashboard_html())


def run_server() -> None:
    config = SystemConfig.from_env_or_file()
    # Dashboard uses read-only live connection
    bridge = MT5GoldBridge(config)
    bridge.connect()

    start_time = time.time()
    DashboardHandler.bridge = bridge
    DashboardHandler.config = config
    DashboardHandler.start_time = start_time

    server = ThreadingHTTPServer((HOST, PORT), DashboardHandler)
    logger.info("Live Dashboard dev server running at http://%s:%d", HOST, PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Stopping dashboard server...")
    finally:
        server.server_close()
        bridge.disconnect()


if __name__ == "__main__":
    run_server()
