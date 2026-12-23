"""Unit tests for USD Macro Event Calendar Guard & Gate 7B integration."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from gold_trading_system.alpha_mutator import AlphaMutator
from gold_trading_system.config import BrokerCheckState, ExecutionMode, SystemConfig
from gold_trading_system.data_engine import MultiTimeframeGoldSnapshot
from gold_trading_system.macro_calendar import MacroCalendarGuard, MacroEvent
from gold_trading_system.mt5_bridge import AccountSnapshot, MT5GoldBridge
from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState
from gold_trading_system.strategies import TradeSignalCandidate


def _make_snapshot(ts: datetime) -> MultiTimeframeGoldSnapshot:
    return MultiTimeframeGoldSnapshot(
        symbol="XAUUSDc",
        timestamp=ts,
        bid=3550.0,
        ask=3550.24,
        spread_points=240,
        spread_usd=0.24,
        swap_long_points=-516.5,
        swap_short_points=0.0,
        m5_ema10=3549.0,
        m5_ema30=3547.0,
        m5_rsi14=56.0,
        m5_atr14=5.0,
        m15_close=3550.0,
        m15_ema50=3545.0,
        m15_ema200=3530.0,
        m15_rsi14=55.0,
        m15_atr14=10.0,
        h1_ema30=3542.0,
        h1_rsi14=54.0,
        h1_atr14=15.0,
        h4_ema200=3510.0,
        d1_atr20=35.0,
        d1_today_range_usd=25.0,
        asian_box_valid=True,
        asian_box_high=3560.0,
        asian_box_low=3540.0,
        asian_box_range_usd=20.0,
        asian_box_range_points=20000.0,
        vwap=3548.0,
        vwap_std=6.0,
        vwap_upper_1_5=3557.0,
        vwap_lower_1_5=3539.0,
        vwap_upper_2_0=3560.0,
        vwap_lower_2_0=3536.0,
        regime8_mae_usd=45.0,
        detected_regime="TRENDING_BULL",
        data_quality_ok=True,
        m15_closed_bars=2500,
    )


def _make_candidate(ts: datetime) -> TradeSignalCandidate:
    return TradeSignalCandidate(
        strategy_id="gold_institutional_order_flow_v1",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=3550.24,
        stop_loss=3538.0,
        take_profit_1=3575.0,
        take_profit_2=3588.0,
        confidence=0.85,
        reward_risk_ratio=2.02,
        stop_distance_usd=12.24,
        atr_reference_usd=10.0,
        regime="TRENDING_BULL",
        rationale=["Macro guard test candidate"],
        timestamp=ts.isoformat(),
    )


def _make_account() -> AccountSnapshot:
    return AccountSnapshot(
        connected=True,
        login=184131385,
        server="Exness-MT5Real25",
        currency="USC",
        is_real_account=True,
        broker_balance=5000.0,
        broker_equity=5000.0,
        broker_margin_free=5000.0,
        leverage=2000,
        trade_allowed_by_terminal=True,
        effective_equity=5000.0,
        effective_balance=5000.0,
        using_shadow_equity=False,
        open_positions_count=0,
        pending_orders_count=0,
        broker_check_state=BrokerCheckState.ABSENT,
        total_open_volume=0.0,
    )


def test_macro_calendar_parse_and_windows(tmp_path: Path) -> None:
    guard = MacroCalendarGuard(cache_path=tmp_path / "macro_cache.json", offline=True)
    raw = json.dumps(
        [
            {
                "title": "Non-Farm Employment Change",
                "country": "USD",
                "date": "2026-12-04T08:30:00-05:00",
                "impact": "High",
                "forecast": "92K",
                "previous": "165K",
            },
            {
                "title": "CPI m/m (EUR)",
                "country": "EUR",
                "date": "2026-12-04T05:00:00-05:00",
                "impact": "High",
            },
        ]
    ).encode("utf-8")
    events = guard._parse_feed_payload(raw)
    assert len(events) == 1
    assert events[0].country == "USD"
    guard.set_events(events, status="LIVE")

    # 13:30 UTC == 08:30 EST
    nfp_dt = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)

    # 10 min before -> blackout
    res_blackout = guard.evaluate(now_utc=nfp_dt - timedelta(minutes=10), auto_refresh=False)
    assert res_blackout.allowed is False
    assert res_blackout.blackout_active is True
    assert res_blackout.risk_multiplier == 0.0

    # 45 min before -> caution 0.5x
    res_caution = guard.evaluate(now_utc=nfp_dt - timedelta(minutes=45), auto_refresh=False)
    assert res_caution.allowed is True
    assert res_caution.caution_active is True
    assert res_caution.risk_multiplier == 0.50

    # 3 hours before -> clear
    res_clear = guard.evaluate(now_utc=nfp_dt - timedelta(hours=3), auto_refresh=False)
    assert res_clear.allowed is True
    assert res_clear.blackout_active is False
    assert res_clear.caution_active is False
    assert res_clear.risk_multiplier == 1.0


def test_risk_governor_gate7b_macro_blackout_and_caution(tmp_path: Path) -> None:
    cfg = SystemConfig(workspace_root=str(tmp_path), execution_mode=ExecutionMode.SIMULATION)
    cfg.risk.enable_macro_event_guard = True
    cfg.risk.macro_pre_event_blackout_minutes = 20
    cfg.risk.macro_post_event_blackout_minutes = 15
    cfg.risk.macro_caution_window_minutes = 60
    cfg.risk.macro_caution_risk_mult = 0.50
    cfg.risk.risk_per_trade_pct = 2.0

    bridge = MT5GoldBridge(cfg)
    guard = MacroCalendarGuard(cache_path=tmp_path / "macro.json", offline=True)
    cpi_dt = datetime(2026, 12, 10, 13, 30, tzinfo=timezone.utc)
    guard.set_events(
        [
            MacroEvent(
                title="CPI m/m",
                country="USD",
                impact="High",
                timestamp_utc=cpi_dt.isoformat(),
            )
        ],
        status="CACHED",
    )

    gov = GoldRiskGovernor(cfg.risk, bridge, macro_calendar=guard)
    state = PortfolioRiskState(peak_equity_currency=5000.0, current_equity_currency=5000.0)
    acct = _make_account()

    # Blackout inside [-20m, +15m]
    t_blackout = cpi_dt - timedelta(minutes=5)
    d_block = gov.evaluate(_make_candidate(t_blackout), _make_snapshot(t_blackout), acct, state, now_ts=t_blackout.timestamp())
    assert d_block.approved is False
    assert any(r.startswith("G7_MACRO_EVENT_BLACKOUT") for r in d_block.rejected_reasons)

    # Caution at -40m cuts lot roughly in half vs clear -3h
    t_clear = cpi_dt - timedelta(hours=3)
    d_clear = gov.evaluate(_make_candidate(t_clear), _make_snapshot(t_clear), acct, state, now_ts=t_clear.timestamp())
    assert d_clear.approved is True

    t_caution = cpi_dt - timedelta(minutes=40)
    d_caution = gov.evaluate(_make_candidate(t_caution), _make_snapshot(t_caution), acct, state, now_ts=t_caution.timestamp())
    assert d_caution.approved is True
    assert d_caution.approved_lot <= d_clear.approved_lot
    assert any("G7_MACRO_CAUTION" in g for g in d_caution.passed_gates)


def test_alpha_mutator_structural_pivots() -> None:
    mut = AlphaMutator(random_seed=42)
    seed = StrategyCandidate(
        id="gold_institutional_order_flow_v1",
        name="OrderFlow",
        source_repo="internal",
        author="Quant",
        hypothesis="FVG test",
        preferred_regimes=["trending_bull"],
        parameters={"stop_atr_mult": 1.25},
    )
    pivots = mut.generate_structural_pivots([seed], generation=2)
    assert len(pivots) == 3
    assert len({p.id for p in pivots}) == 3
    assert all(p.parameters.get("pivot_generation") == 2 for p in pivots)
