"""Unit tests for the read-only MT5 MCP connector (`mcp_server.py`)."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from gold_trading_system.config import BrokerCheckState, SystemConfig
from gold_trading_system.mcp_server import (
    MT5ReadOnlyMcpServer,
    READ_ONLY_TOOL_NAMES,
    build_fastmcp_server,
)

FORBIDDEN_TOOL_NAMES = (
    "place_order",
    "close_position",
    "close_all_positions",
    "cancel_order",
    "cancel_all_orders",
    "modify_position",
    "order_send",
)


class _StubBridge:
    connected = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    def ensure_connected(self) -> bool:
        self.calls.append("ensure_connected")
        return True

    def get_account_snapshot(self):
        self.calls.append("get_account_snapshot")
        return SimpleNamespace(
            connected=True,
            login=184131385,
            server="Exness-MT5Real25",
            currency="USC",
            is_real_account=True,
            broker_balance=170.54,
            broker_equity=673.84,
            broker_margin_free=100.0,
            leverage=2000,
            trade_allowed_by_terminal=True,
            open_positions_count=0,
            pending_orders_count=0,
            account_open_positions_count=2,
            account_pending_orders_count=3,
        )

    def get_live_quote(self, symbol):
        self.calls.append(f"get_live_quote:{symbol}")
        return SimpleNamespace(
            symbol=symbol,
            bid=4146.85,
            ask=4147.09,
            spread_points=240,
            spread_usd=0.24,
            digits=3,
            timestamp=datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc),
        )

    def check_existing_exposure(self, symbol=None, magic=None):
        self.calls.append(f"check_existing_exposure:{symbol}")
        return BrokerCheckState.FOUND, [
            {"kind": "position", "ticket": 4619183510, "symbol": symbol, "direction": "BUY", "volume": 0.1, "magic": 0},
            {"kind": "order", "ticket": 4619000001, "symbol": symbol, "direction": "BUY", "volume": 0.3, "magic": 0},
        ]

    def get_pending_orders(self, symbol=None):
        self.calls.append(f"get_pending_orders:{symbol}")
        return [{"ticket": 4619000001, "symbol": symbol, "type": "BUY_LIMIT", "volume": 0.3}]

    def get_closed_deals_today(self, magic_only=True, symbol=None, lookback_hours=48):
        self.calls.append(f"get_closed_deals_today:{symbol}")
        return [{"ticket": 1, "symbol": symbol, "profit": 1.25}]

    def fetch_bars(self, timeframe="M15", count=100, symbol=None):
        self.calls.append(f"fetch_bars:{timeframe}:{count}:{symbol}")
        return pd.DataFrame(
            {
                "time": [datetime(2026, 12, 23, 9, 45, tzinfo=timezone.utc)],
                "open": [4147.0],
                "high": [4148.0],
                "low": [4146.0],
                "close": [4147.5],
                "tick_volume": [100],
                "spread": [10],
            }
        )


def test_mcp_exposes_only_read_only_tools() -> None:
    adapter = MT5ReadOnlyMcpServer(bridge=_StubBridge())
    names = set(adapter.list_tool_names())
    assert names == set(READ_ONLY_TOOL_NAMES)
    for forbidden in FORBIDDEN_TOOL_NAMES:
        assert forbidden not in names
    for name in names:
        assert not any(
            token in name.lower()
            for token in ("place", "close_position", "close_all", "cancel", "modify", "order_send", "withdraw", "transfer")
        ), name


def test_fastmcp_build_registers_same_read_only_tool_surface() -> None:
    server = build_fastmcp_server(bridge=_StubBridge())
    registered = {tool.name for tool in server._tool_manager.list_tools()}
    assert registered == set(READ_ONLY_TOOL_NAMES)
    for forbidden in FORBIDDEN_TOOL_NAMES:
        assert forbidden not in registered


def test_read_tools_map_bridge_state_and_filter_positions_from_orders() -> None:
    bridge = _StubBridge()
    adapter = MT5ReadOnlyMcpServer(bridge=bridge, symbol="XAUUSDc")

    account = adapter.get_account_info()
    assert account["login"] == 184131385
    assert account["account_open_positions_count"] == 2

    quote = adapter.get_live_quote()
    assert quote["available"] is True
    assert quote["bid"] == 4146.85 and quote["ask"] == 4147.09

    positions = adapter.get_positions()
    assert [p["ticket"] for p in positions] == [4619183510], "orders must not leak into positions"

    assert [o["ticket"] for o in adapter.get_pending_orders()] == [4619000001]
    assert adapter.get_closed_deals_today(symbol=None) == [{"ticket": 1, "symbol": "XAUUSDc", "profit": 1.25}]

    candles = adapter.get_candles(timeframe="M15", count=5)
    assert candles["bars"][0]["close"] == 4147.5


def test_forbidden_tool_cannot_be_called_even_by_name() -> None:
    adapter = MT5ReadOnlyMcpServer(bridge=_StubBridge())
    with pytest.raises(KeyError):
        adapter.call_tool("place_order", symbol="XAUUSDc", volume=1.0)
