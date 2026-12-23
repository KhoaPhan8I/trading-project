"""Read-only MT5 MCP connector for AI agents (`mcp_server.py`).

Exposes the existing `MT5GoldBridge` read surface (account, quotes, bars,
positions, pending orders, closed deals) as MCP tools so agents can query
broker state without ever obtaining order-placement capability.

Safety invariant enforced in code, not just tool naming:
- only read-only tools are registered; no place_order/close_position/cancel_*
  surface exists here;
- every call goes through a lazily-created, cached bridge that never executes
  trades.
"""
from __future__ import annotations

import json
import threading
from typing import Any, Dict, List, Optional

from gold_trading_system.config import SystemConfig
from gold_trading_system.mt5_bridge import MT5GoldBridge

READ_ONLY_TOOL_NAMES = (
    "get_account_info",
    "get_live_quote",
    "get_positions",
    "get_pending_orders",
    "get_closed_deals_today",
    "get_candles",
)

_READ_ONLY_PREFIXES = ("get_", "list_", "fetch_", "query_")
_FORBIDDEN_TOKENS = ("place_order", "close_position", "close_all", "order_send", "cancel_order", "modify_", "withdraw", "transfer")
_FORBIDDEN_PREFIXES = ("place", "close_position", "close_all", "cancel", "modify", "withdraw", "transfer", "order_send", "send_order")


class MT5ReadOnlyMcpServer:
    """Thin read-only adapter around MT5GoldBridge with a testable tool registry."""

    def __init__(
        self,
        config: Optional[SystemConfig] = None,
        bridge: Optional[MT5GoldBridge] = None,
        symbol: Optional[str] = None,
    ) -> None:
        self.config = config or SystemConfig()
        self._bridge_instance = bridge
        self._bridge_lock = threading.Lock()
        self.symbol = symbol or getattr(self.config.symbol_spec, "symbol", "XAUUSDc")
        self._tools: Dict[str, Any] = {
            "get_account_info": self.get_account_info,
            "get_live_quote": self.get_live_quote,
            "get_positions": self.get_positions,
            "get_pending_orders": self.get_pending_orders,
            "get_closed_deals_today": self.get_closed_deals_today,
            "get_candles": self.get_candles,
        }
        self._assert_read_only()

    # ------------------------------------------------------------------
    # Bridge lifecycle (lazy, cached, no-trade)
    # ------------------------------------------------------------------

    def _bridge(self) -> MT5GoldBridge:
        with self._bridge_lock:
            if self._bridge_instance is None:
                self._bridge_instance = MT5GoldBridge(self.config)
            return self._bridge_instance

    def _ensure_connected(self) -> bool:
        bridge = self._bridge()
        if bridge.connected:
            return True
        try:
            return bool(bridge.ensure_connected())
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Tool registry safety
    # ------------------------------------------------------------------

    def _assert_read_only(self) -> None:
        for name in self._tools:
            low = name.lower()
            if not low.startswith(_READ_ONLY_PREFIXES):
                raise RuntimeError(f"Non-read-only tool forbidden on MT5 MCP surface: {name}")
            if low.startswith(_FORBIDDEN_PREFIXES) or any(tok in low for tok in _FORBIDDEN_TOKENS):
                raise RuntimeError(f"Non-read-only tool forbidden on MT5 MCP surface: {name}")

    def list_tool_names(self) -> List[str]:
        return list(self._tools.keys())

    def call_tool(self, name: str, **kwargs: Any) -> Any:
        if name not in self._tools:
            raise KeyError(f"Unknown or forbidden MCP tool: {name}")
        return self._tools[name](**kwargs)

    # ------------------------------------------------------------------
    # Read-only tools
    # ------------------------------------------------------------------

    def get_account_info(self) -> Dict[str, Any]:
        bridge = self._bridge()
        self._ensure_connected()
        snap = bridge.get_account_snapshot()
        return {
            "connected": bool(snap.connected),
            "login": int(snap.login),
            "server": str(snap.server),
            "currency": str(snap.currency),
            "is_real_account": bool(snap.is_real_account),
            "broker_balance": float(snap.broker_balance),
            "broker_equity": float(snap.broker_equity),
            "broker_margin_free": float(snap.broker_margin_free),
            "leverage": int(snap.leverage),
            "trade_allowed_by_terminal": bool(snap.trade_allowed_by_terminal),
            "open_positions_count": int(snap.open_positions_count),
            "pending_orders_count": int(snap.pending_orders_count),
            "account_open_positions_count": int(snap.account_open_positions_count),
            "account_pending_orders_count": int(snap.account_pending_orders_count),
        }

    def get_live_quote(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        sym = symbol or self.symbol
        bridge = self._bridge()
        self._ensure_connected()
        quote = bridge.get_live_quote(sym)
        if quote is None:
            return {"symbol": sym, "available": False}
        return {
            "symbol": quote.symbol,
            "available": True,
            "source": "live" if getattr(bridge, "connected", False) else "cached_bar_fallback",
            "bid": float(quote.bid),
            "ask": float(quote.ask),
            "spread_points": int(quote.spread_points),
            "spread_usd": float(quote.spread_usd),
            "digits": int(quote.digits),
            "timestamp": quote.timestamp.isoformat() if quote.timestamp else None,
        }

    def get_positions(self, symbol: Optional[str] = None, magic: Optional[int] = None) -> List[Dict[str, Any]]:
        bridge = self._bridge()
        self._ensure_connected()
        _state, items = bridge.check_existing_exposure(symbol=symbol or self.symbol, magic=magic)
        return [dict(item) for item in (items or []) if str(item.get("kind", "position")) == "position"]

    def get_pending_orders(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        bridge = self._bridge()
        self._ensure_connected()
        return [dict(item) for item in (bridge.get_pending_orders(symbol=symbol or self.symbol) or [])]

    def get_closed_deals_today(
        self,
        symbol: Optional[str] = None,
        lookback_hours: int = 48,
        magic_only: bool = False,
    ) -> List[Dict[str, Any]]:
        bridge = self._bridge()
        self._ensure_connected()
        deals = bridge.get_closed_deals_today(
            magic_only=bool(magic_only),
            symbol=symbol or self.symbol,
            lookback_hours=int(lookback_hours),
        )
        return [dict(item) for item in (deals or [])]

    def get_candles(
        self,
        timeframe: str = "M15",
        count: int = 100,
        symbol: Optional[str] = None,
    ) -> Dict[str, Any]:
        bridge = self._bridge()
        self._ensure_connected()
        df = bridge.fetch_bars(timeframe=timeframe, count=int(count), symbol=symbol or self.symbol)
        if df is None or getattr(df, "empty", True):
            return {"symbol": symbol or self.symbol, "timeframe": timeframe, "bars": []}
        bars: List[Dict[str, Any]] = []
        for _, row in df.tail(int(count)).iterrows():
            t = row.get("time")
            bars.append(
                {
                    "time": t.isoformat() if hasattr(t, "isoformat") else str(t),
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                }
            )
        return {"symbol": symbol or self.symbol, "timeframe": timeframe, "bars": bars}


def build_fastmcp_server(
    config: Optional[SystemConfig] = None,
    bridge: Optional[MT5GoldBridge] = None,
    symbol: Optional[str] = None,
) -> Any:
    """Build a FastMCP server exposing only the read-only MT5 tools."""
    from mcp.server.fastmcp import FastMCP

    adapter = MT5ReadOnlyMcpServer(config=config, bridge=bridge, symbol=symbol)
    mcp = FastMCP(
        name="gold-trading-mt5-readonly",
        instructions=(
            "Read-only MT5 broker data for XAUUSD research and review. "
            "No order placement, modification, or cancellation tools are exposed."
        ),
    )

    @mcp.tool()
    def get_account_info() -> Dict[str, Any]:
        """Return the read-only MT5 account snapshot."""
        return adapter.get_account_info()

    @mcp.tool()
    def get_live_quote(symbol: Optional[str] = None) -> Dict[str, Any]:
        """Return the live Bid/Ask quote for a symbol (default XAUUSDc)."""
        return adapter.get_live_quote(symbol=symbol)

    @mcp.tool()
    def get_positions(symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return currently open positions (read-only)."""
        return adapter.get_positions(symbol=symbol)

    @mcp.tool()
    def get_pending_orders(symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return currently pending orders (read-only)."""
        return adapter.get_pending_orders(symbol=symbol)

    @mcp.tool()
    def get_closed_deals_today(symbol: Optional[str] = None, lookback_hours: int = 48) -> List[Dict[str, Any]]:
        """Return recent closed deals within the lookback window (read-only)."""
        return adapter.get_closed_deals_today(symbol=symbol, lookback_hours=lookback_hours)

    @mcp.tool()
    def get_candles(timeframe: str = "M15", count: int = 100, symbol: Optional[str] = None) -> Dict[str, Any]:
        """Return recent OHLC candles from the MT5 bridge (read-only)."""
        return adapter.get_candles(timeframe=timeframe, count=count, symbol=symbol)

    return mcp


def main() -> None:
    server = build_fastmcp_server()
    server.run()


if __name__ == "__main__":
    main()
