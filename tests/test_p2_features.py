"""Tests for P2: event models wiring, TradingView read-only adapter, Parquet/PIT data lake."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from gold_trading_system.data_lake import (
    ingest_dataframe,
    ingest_npz_cache,
    provenance_summary,
    read_bars,
)
from gold_trading_system.tradingview_bridge import (
    TradingViewCdpReadOnlyClient,
    TradingViewReadOnlyAdapter,
)


def _bars(n: int = 40) -> pd.DataFrame:
    t0 = datetime(2026, 1, 5, tzinfo=timezone.utc)
    return pd.DataFrame(
        {
            "time": [t0 + timedelta(minutes=i) for i in range(n)],
            "open": [2000.0 + i * 0.5 for i in range(n)],
            "high": [2001.0 + i * 0.5 for i in range(n)],
            "low": [1999.0 + i * 0.5 for i in range(n)],
            "close": [2000.5 + i * 0.5 for i in range(n)],
            "tick_volume": [10 + i for i in range(n)],
        }
    )


def test_tradingview_adapter_missing_feed_is_safe(tmp_path: Path) -> None:
    adapter = TradingViewReadOnlyAdapter(feed_path=str(tmp_path / "missing.json"))
    feed = adapter.read_feed()
    assert feed["available"] is False
    assert feed["reason"] == "feed_missing"
    ctx = adapter.get_smc_context()
    assert ctx["available"] is False
    assert ctx["nearest_ob_type"] is None
    assert ctx["structure_bias"] == "neutral"


def test_tradingview_adapter_reads_fresh_feed(tmp_path: Path) -> None:
    feed_path = tmp_path / "smc_live_feed.json"
    now = datetime.now(timezone.utc)
    feed_path.write_text(
        json.dumps(
            {
                "timestamp": (now - timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
                "symbol": "OANDA:XAUUSD",
                "timeframe": "15",
                "current_price": 2350.0,
                "nearest_order_block": {"high": 2352.0, "low": 2348.0, "type": "Bullish_OB_Support"},
                "price_inside_ob": True,
                "active_ob_zones_count": 3,
                "recent_structure_labels": [{"text": "HH", "price": 2351.0}],
            }
        ),
        encoding="utf-8",
    )
    adapter = TradingViewReadOnlyAdapter(feed_path=str(feed_path), max_age_sec=900)
    feed = adapter.read_feed(now=now)
    assert feed["available"] is True
    assert feed["symbol"] == "OANDA:XAUUSD"
    ctx = adapter.get_smc_context()
    assert ctx["nearest_ob_type"] == "Bullish_OB_Support"
    assert ctx["inside_ob"] is True
    assert ctx["structure_bias"] == "bullish"


def test_tradingview_adapter_stale_feed_is_unavailable(tmp_path: Path) -> None:
    feed_path = tmp_path / "stale.json"
    old = datetime.now(timezone.utc) - timedelta(hours=3)
    feed_path.write_text(
        json.dumps({"timestamp": old.isoformat().replace("+00:00", "Z"), "symbol": "XAUUSD"}),
        encoding="utf-8",
    )
    adapter = TradingViewReadOnlyAdapter(feed_path=str(feed_path), max_age_sec=60)
    feed = adapter.read_feed()
    assert feed["available"] is False
    assert feed["reason"] == "stale_feed"


def test_tradingview_cdp_client_mocked_targets_and_mutating_expression_rejected() -> None:
    fixture = [
        {
            "id": "1",
            "type": "page",
            "title": "TradingView",
            "url": "https://www.tradingview.com/chart/",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/1",
        },
    ]
    client = TradingViewCdpReadOnlyClient(opener=lambda url: fixture)
    targets = client.list_targets()
    assert targets["available"] is True
    assert targets["targets"][0]["title"] == "TradingView"
    bad = client.evaluate("document.querySelector('button').click()")
    assert bad["available"] is False
    assert bad["reason"] == "expression_rejected_mutating"
    # unreachable CDP is a safe fallback, not an exception
    dead = TradingViewCdpReadOnlyClient(opener=lambda url: (_ for _ in ()).throw(ConnectionError("refused")))
    res = dead.list_targets()
    assert res["available"] is False
    assert res["reason"].startswith("cdp_unreachable")


def test_tradingview_cdp_evaluate_returns_fixture_ohlcv_and_boxes() -> None:
    fixture = [
        {
            "id": "1",
            "type": "page",
            "title": "TradingView",
            "url": "https://www.tradingview.com/chart/",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/1",
        },
    ]
    calls: list[tuple[str, str, dict]] = []

    def _sender(ws_url: str, method: str, params: dict) -> dict:
        calls.append((ws_url, method, params))
        expr = params.get("expression", "")
        if "getBars" in expr:
            value = {"visibleRange": {"from": 1, "to": 2}, "bars": [{"time": 1767000000000, "close": 4147.5}]}
        else:
            value = {"studies": [{"id": "SMC", "title": "Smart Money Concepts"}]}
        return {"id": 1, "result": {"result": {"type": "object", "value": value}}}

    client = TradingViewCdpReadOnlyClient(opener=lambda url: fixture, sender=_sender)
    ohlcv = client.read_ohlcv()
    assert ohlcv["available"] is True
    assert ohlcv["value"]["bars"][0]["close"] == 4147.5
    boxes = client.read_pine_boxes()
    assert boxes["available"] is True
    assert boxes["value"]["studies"][0]["id"] == "SMC"
    assert all(c[1] == "Runtime.evaluate" for c in calls)
    assert all(c[0] == "ws://127.0.0.1:9222/devtools/page/1" for c in calls)
    # read-only expressions must not be rejected by the mutating-token guard
    assert "click(" not in client.OHLCV_EXPRESSION.lower()
    assert "fetch(" not in client.PINE_BOXES_EXPRESSION.lower()


def test_tradingview_cdp_evaluate_handles_js_exception_and_no_page_target() -> None:
    no_page = TradingViewCdpReadOnlyClient(opener=lambda url: [{"id": "1", "type": "other"}])
    res = no_page.evaluate("1 + 1")
    assert res["available"] is False
    assert res["reason"] == "no_page_target"

    fixture = [
        {
            "id": "1",
            "type": "page",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/1",
        },
    ]
    exc_client = TradingViewCdpReadOnlyClient(
        opener=lambda url: fixture,
        sender=lambda ws, m, p: {"id": 1, "result": {"exceptionDetails": {"text": "ReferenceError"}}},
    )
    res = exc_client.evaluate("window.TradingViewApi.activeChart()")
    assert res["available"] is False
    assert res["reason"] == "cdp_js_exception"


def test_data_lake_roundtrip_with_provenance(tmp_path: Path) -> None:
    lake = tmp_path / "lake"
    result = ingest_dataframe(_bars(10), symbol="XAUUSDc", timeframe="M1", source_file="unit-test", lake_root=lake)
    assert result["rows"] == 10
    assert result["files"]
    out = read_bars("XAUUSDc", "M1", lake_root=lake)
    assert len(out) == 10
    assert set(["source_file", "ingested_at_utc", "ingest_batch"]).issubset(out.columns)
    assert out["source_file"].iloc[0] == "unit-test"
    assert out["ingest_batch"].nunique() == 1

    assert read_bars("XAUUSDc", "M1", lake_root=lake, as_of_utc="2000-01-01T00:00:00Z").empty
    assert len(read_bars("XAUUSDc", "M1", lake_root=lake, as_of_utc="2100-01-01T00:00:00Z")) == 10
    summary = provenance_summary(lake)
    assert summary["batches"] >= 1
    assert summary["rows_by_symbol"]["XAUUSDc"] == 10


def test_data_lake_dedup_on_reingest(tmp_path: Path) -> None:
    lake = tmp_path / "lake"
    ingest_dataframe(_bars(10), symbol="XAUUSDc", timeframe="M1", lake_root=lake)
    ingest_dataframe(_bars(10), symbol="XAUUSDc", timeframe="M1", lake_root=lake)
    out = read_bars("XAUUSDc", "M1", lake_root=lake)
    assert len(out) == 10


def test_data_lake_missing_npz_is_safe(tmp_path: Path) -> None:
    res = ingest_npz_cache(tmp_path / "nope.npz", symbol="XAUUSDc", lake_root=tmp_path / "lake")
    assert res["rows"] == 0
    assert res["error"] == "npz_missing"
