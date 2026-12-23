"""Unit tests for P1 additions: intermarket confluence, macro archive/replay,
Kalman/volume-profile features, and EA corpus adapter."""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from gold_trading_system.config import SystemConfig
from gold_trading_system.data_engine import (
    LocalTrendKalman,
    calc_kalman_trend,
    calc_volume_profile,
)
from gold_trading_system.intermarket_confluence import (
    MacroEventArchive,
    evaluate_smc_feed,
    is_news_blackout,
    score_intermarket_context,
)
from gold_trading_system.macro_calendar import MacroCalendarGuard, MacroEvent


def test_intermarket_confluence_bullish_bearish_neutral_are_deterministic() -> None:
    bull = score_intermarket_context(
        dxy_order_block_type="Bearish OB",
        us10y_order_block_type="Bearish OB",
        usoil_order_block_type="Bullish OB",
        xauusd_inside_order_block=True,
        xauusd_order_block_type="Bullish OB",
    )
    assert bull.score == 100.0
    assert bull.recommendation == "HIGH_CONFLUENCE_BUY"
    assert bull.trade_direction == "BUY"

    bear = score_intermarket_context(
        dxy_order_block_type="Bullish OB",
        us10y_order_block_type="Bullish OB",
        usoil_order_block_type="Bearish OB",
        xauusd_inside_order_block=True,
        xauusd_order_block_type="Bearish OB",
    )
    assert bear.score == -100.0
    assert bear.recommendation == "HIGH_CONFLUENCE_SELL"
    assert bear.trade_direction == "SELL"

    neutral = score_intermarket_context()
    assert neutral.score == 0.0
    assert neutral.recommendation == "HOLD_WAIT"
    assert neutral.trade_direction is None


def test_intermarket_conflict_is_filtered() -> None:
    # DXY bearish (+35) + gold sell zone (-20) => +15, below threshold and conflicting
    conflict = score_intermarket_context(
        dxy_order_block_type="Bearish OB",
        xauusd_inside_order_block=True,
        xauusd_order_block_type="Bearish OB",
    )
    assert conflict.score == 15.0
    assert conflict.recommendation == "INTERMARKET_CONFLICT_FILTERED"
    assert conflict.trade_direction is None


def test_evaluate_smc_feed_matches_source_weights() -> None:
    feed = {
        "TVC:DXY": {"nearest_order_block": {"type": "Bearish OB"}},
        "TVC:US10Y": {"nearest_order_block": {"type": "Bearish OB"}},
        "TVC:USOIL": {"nearest_order_block": {"type": "Bullish OB"}},
        "OANDA:XAUUSD": {
            "nearest_order_block": {"type": "Bullish OB"},
            "price_inside_ob": True,
        },
    }
    res = evaluate_smc_feed(feed)
    assert res.score == 100.0
    assert res.recommendation == "HIGH_CONFLUENCE_BUY"


def test_macro_event_archive_roundtrip_and_blackout_window(tmp_path: Path) -> None:
    archive_path = tmp_path / "events.csv"
    event_dt = datetime(2026, 6, 12, 12, 30, tzinfo=timezone.utc)
    with archive_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["time_utc", "title", "country", "impact"])
        writer.writeheader()
        writer.writerow(
            {
                "time_utc": event_dt.isoformat(),
                "title": "US CPI m/m",
                "country": "USD",
                "impact": "high",
            }
        )
        writer.writerow(
            {
                "time_utc": (event_dt + timedelta(hours=2)).isoformat(),
                "title": "EUR GDP",
                "country": "EUR",
                "impact": "high",
            }
        )

    archive = MacroEventArchive(archive_path)
    events = archive.load()
    assert len(events) == 2

    assert is_news_blackout(event_dt - timedelta(minutes=10), events, pre_minutes=20, post_minutes=15)
    assert is_news_blackout(event_dt + timedelta(minutes=10), events, pre_minutes=20, post_minutes=15)
    assert not is_news_blackout(event_dt + timedelta(minutes=25), events, pre_minutes=20, post_minutes=15)
    # Non-USD event must not trigger the USD blackout
    assert not is_news_blackout(event_dt + timedelta(hours=2), events, pre_minutes=20, post_minutes=15)

    guard = MacroCalendarGuard(cache_path=tmp_path / "cache.json", offline=True)
    loaded = archive.load_into_guard(guard)
    assert loaded == 2
    assess = guard.evaluate(now_utc=event_dt, auto_refresh=False)
    assert assess.blackout_active is True
    assert assess.allowed is False


def test_kalman_trend_tracks_ramp_and_is_causal() -> None:
    n = 120
    prices = np.linspace(4000.0, 4120.0, n)
    atr = np.full(n, 3.0)
    out = LocalTrendKalman().filter(prices, atr)
    assert out["level"][-1] > out["level"][0]
    assert out["velocity"][-1] > 0

    trend = calc_kalman_trend(prices, atr)
    assert trend["direction"] == 1
    assert trend["velocity"] > 0

    # Causal: filtering a prefix must equal the full-series output up to that prefix.
    prefix = LocalTrendKalman().filter(prices[:60], atr[:60])
    assert np.allclose(prefix["level"], out["level"][:60])


def test_volume_profile_poc_vah_val_on_synthetic_bars() -> None:
    # One tight bar cluster around 4000..4001 with a huge volume at 4000.5 row.
    high = np.array([4001.0, 4001.0, 4000.6])
    low = np.array([4000.0, 4000.0, 4000.4])
    vol = np.array([10.0, 10.0, 100.0])
    prof = calc_volume_profile(high, low, vol, row_size=0.10, value_area_pct=0.70)
    assert prof["rows"] > 0
    assert prof["val"] <= prof["poc"] <= prof["vah"]
    assert abs(prof["poc"] - 4000.45) < 0.11


def test_ea_corpus_adapter_dedups_and_benchmarks(tmp_path: Path) -> None:
    from gold_trading_system.ea_corpus import benchmark_candidates, load_ea_catalog

    catalog = {
        "total_unique_eas": 2,
        "families": {
            "scalper": {
                "name": "scalper",
                "member_count": 2,
                "members": [
                    {
                        "name": "Gold_HyperScalper_Pro_EA",
                        "filename": "Gold_HyperScalper_Pro_EA.mq5",
                        "sha256": "aaaa",
                        "source_path": "x",
                        "product_id": "1",
                    },
                    {
                        "name": "Gold_HyperScalper_Pro_EA",
                        "filename": "Gold_HyperScalper_Pro_EA.mq5",
                        "sha256": "aaaa",
                        "source_path": "y",
                        "product_id": "1",
                    },
                    {
                        "name": "Broken_QuestionExtraction",
                        "filename": "Broken_QuestionExtraction.mq5",
                        "sha256": "bbbb",
                        "source_path": "z",
                        "product_id": None,
                    },
                ],
            }
        },
    }
    cat_path = tmp_path / "catalog.json"
    cat_path.write_text(json.dumps(catalog), encoding="utf-8")

    cands = load_ea_catalog(cat_path)
    assert len(cands) == 1
    assert cands[0].name == "Gold_HyperScalper_Pro_EA"

    results = {
        "gold_hyperscalper_pro_ea": {
            "name": "Gold_HyperScalper_Pro_EA",
            "pf": 1.5,
            "dd": 0.2,
            "net": 12.0,
            "trades": 30,
            "recovery_factor": 1.1,
            "pass": True,
        }
    }
    ranked = benchmark_candidates(cands, results=results)
    assert len(ranked) == 1
    assert ranked[0]["pf"] == 1.5
    assert ranked[0]["pass"] is True
