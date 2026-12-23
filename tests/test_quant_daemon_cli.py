"""Tests for Autonomous Daemon Self-Improving Endpoints and CLI Commands (`test_quant_daemon_cli.py`).

Covers:
1. Daemon HTTP Server endpoints:
   - GET /quant/telemetry
   - POST /quant/cycle
   - POST /quant/reflect
   - GET /quant/cycle/latest
2. Daemon internal cycle execution and trade reflection.
3. Closed deal reflection during pipeline execution cycle.
4. CLI commands:
   - quant-cycle (--no-scan-repos, --simulate-trades, --json)
   - quant-telemetry (--json)
"""
from __future__ import annotations

import json
from pathlib import Path
import socket
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import urllib.request
import pytest

from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon
from gold_trading_system.cli import main
from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.pipeline import GoldTradingSystem
from gold_trading_system.self_improving_coordinator import SelfImprovingCoordinator


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_daemon_self_improving_endpoints(tmp_path):
    """Verifies that the daemon exposes and handles telemetry, cycle, and reflect HTTP requests."""
    free_port = _get_free_port()
    config = SystemConfig(
        workspace_root=str(tmp_path),
        execution_mode=ExecutionMode.READ_ONLY_LIVE,
        custom_state_db_path=str(tmp_path / "state.db"),
    )
    config.tradingview.host = "127.0.0.1"
    config.tradingview.port = free_port

    daemon = AutonomousGoldDaemon(config=config, enable_webhook_server=True)

    # Initialize self_improving coordinator on system
    daemon.system.self_improving = SelfImprovingCoordinator(
        workspace_root=tmp_path,
        db_path=tmp_path / "data" / "incubator.sqlite",
        memory_path=tmp_path / "data" / "trade_memory.json",
    )

    daemon._start_webhook_server()
    time.sleep(0.3)

    try:
        base_url = f"http://127.0.0.1:{free_port}"

        # 1. Test GET /quant/telemetry
        req = urllib.request.Request(f"{base_url}/quant/telemetry", method="GET")
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            assert resp.status == 200
            telem = json.loads(resp.read().decode("utf-8"))
            assert "discovered_count" in telem
            assert "incubating_count" in telem

        # 2. Test POST /quant/cycle
        cycle_payload = json.dumps({"scan_repos": False, "simulate_sample_trades": True}).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/quant/cycle",
            data=cycle_payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            assert resp.status == 200
            cycle_rep = json.loads(resp.read().decode("utf-8"))
            assert cycle_rep.get("success") is True
            assert "discovered_count" in cycle_rep.get("report", {})
            assert cycle_rep["report"]["discovered_count"] >= 5

        # 3. Test GET /quant/cycle/latest
        req = urllib.request.Request(f"{base_url}/quant/cycle/latest", method="GET")
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            assert resp.status == 200
            latest_rep = json.loads(resp.read().decode("utf-8"))
            assert latest_rep["discovered_count"] >= 5

        # 4. Test POST /quant/reflect
        reflect_payload = json.dumps({
            "trade_id": "T_HTTP_001",
            "strategy_id": "asian_range_breakout",
            "symbol": "XAUUSDc",
            "direction": "SELL",
            "entry_price": 2715.0,
            "exit_price": 2720.0,
            "pnl_usd": -5.0,
            "regime": "ranging",
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/quant/reflect",
            data=reflect_payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            assert resp.status == 200
            ref_res = json.loads(resp.read().decode("utf-8"))
            assert ref_res.get("success") is True
            assert ref_res["lesson"]["outcome"] == "LOSS"

        # 5. Verify heartbeat payload includes telemetry and latest report
        heartbeat = daemon.build_heartbeat_payload()
        assert "self_improving_telemetry" in heartbeat
        assert "last_self_improving_report" in heartbeat
        assert heartbeat["last_self_improving_report"]["discovered_count"] >= 5

    finally:
        if daemon._http_server:
            daemon._http_server.shutdown()
            daemon._http_server.server_close()


def test_daemon_sync_closed_deals_reflects(tmp_path):
    """Verifies that closed broker deals trigger automated trade reflection in pipeline."""
    config = SystemConfig(
        workspace_root=str(tmp_path),
        execution_mode=ExecutionMode.DEMO_ONLY,
        custom_state_db_path=str(tmp_path / "state.db"),
    )
    pipeline = GoldTradingSystem(config=config)
    pipeline.self_improving = SelfImprovingCoordinator(
        workspace_root=tmp_path,
        db_path=tmp_path / "data" / "incubator.sqlite",
        memory_path=tmp_path / "data" / "trade_memory.json",
    )

    # Associate order ticket 12345 with a strategy in ledger via recorded execution
    pipeline.ledger.record_live_execution(
        candidate=SimpleNamespace(
            signal_id="sig_test_123",
            strategy_id="asian_range_breakout",
            symbol="XAUUSDc",
            action="SELL",
        ),
        exec_result=SimpleNamespace(
            executed_volume=0.01,
            executed_price=2705.5,
            stop_loss=2725.0,
            take_profit=2690.0,
            order_ticket=12345,
            deal_ticket=987654,
            retcode=10009,
            comment="strategy:asian_range_breakout",
        ),
    )

    mock_deal = {
        "deal_ticket": 987654,
        "order_ticket": 12345,
        "position_id": 11111,
        "time": 1700000000,
        "type": 1,  # SELL
        "entry": 1,  # DEAL_ENTRY_OUT
        "volume": 0.01,
        "price": 2705.5,
        "profit": -3.5,
        "symbol": "XAUUSDc",
        "comment": "strategy:asian_range_breakout",
    }

    pipeline.bridge.get_closed_deals_today = MagicMock(return_value=[mock_deal])
    pipeline.bridge.manage_live_positions = MagicMock(return_value=[])
    # Execute cycle without AI review and using offline synthetic data
    pipeline.run_trading_cycle(prefer_live_data=False, run_ai_review=False)

    # Verify reflection lesson was recorded
    lessons = pipeline.self_improving.reflector.lessons
    assert len(lessons) >= 1
    assert lessons[-1].strategy_id == "asian_range_breakout"
    assert lessons[-1].outcome == "LOSS"


def test_cli_quant_cycle_command(tmp_path, capsys):
    """Tests the 'quant-cycle' CLI command with JSON output."""
    with patch("sys.argv", ["cli.py", "quant-cycle", "--no-scan-repos", "--json"]):
        rc = main()
        assert rc == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["discovered_count"] >= 5
        assert data["audited_count"] >= 5
        assert "audit_results" in data


def test_cli_quant_telemetry_command(tmp_path, capsys):
    """Tests the 'quant-telemetry' CLI command with JSON output."""
    with patch("sys.argv", ["cli.py", "quant-telemetry", "--json"]):
        rc = main()
        assert rc == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert "discovered_count" in data
        assert "incubating_count" in data
