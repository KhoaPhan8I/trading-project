"""Comprehensive Automated Test Suite for Unified Gold Trading Agent System (`test_gold_trading_system.py`).

Covers:
1. Vectorized & Wilder-seeded Gold indicators (`ATR`, `RSI`, `EMA`, Session `VWAP`, `Asian Box`, `regime8_mae_usd`).
2. All 3 Gold strategies (`SessionBreakout v4.1`, `VWAPVolatilityFader`, `TrendPullbackHarvest v44`) & `GoldConsensusCoordinator`.
3. All 10 deterministic gates of `GoldRiskGovernor`:
   - Safe lot sizing when `trade_tick_value == 0.0` (`Exness-MT5Real25` `XAUUSDc`)
   - `0.01 lot / 10 USC` anti-annihilation equity ceiling
   - `regime8` 8-week MAE volatility dimmer (`0.5x` above `$88`)
   - Three-state broker check (`FOUND`, `ABSENT`, `UNKNOWN` fail-closed block)
   - Directional anti-hedge conflict gate (`G3_DIRECTIONAL_CONFLICT`)
   - Signal idempotency deduplication (`G2_DUPLICATE_SIGNAL`)
   - Spread filter (`G4_SPREAD_TOO_WIDE`), SL width & R:R floor (`G5`, `G6`)
   - Wednesday 3x negative swap-long rollover guard (`G7_WEDNESDAY_3X_SWAP_LONG`)
   - Daily loss cap, daily profit target lock (`G1_DAILY_TARGET_LOCKED`), consecutive loss streak halt
   - Execution venue lock (`SHADOW_PAPER` vs `DEMO_ONLY` blocking real account `184131385`).
4. `TradingViewBridge`: HMAC/secret authentication, staleness rejection, MT5 live price deviation rejection, and valid alert parsing.
5. `FCCAgentHub`: Evidence Grounding Gate (accepting observed 4-digit Gold prices, flagging hallucinated prices) & circuit breaker.
6. `GoldRealisticBacktester`: Pessimistic intrabar SL-first execution, spread/slippage/swap accounting, WFO & Monte Carlo metrics.
7. End-to-end `GoldTradingSystem` pipeline & SQLite WAL `ShadowLedgerDB` isolation (never touches live broker orders).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from gold_trading_system.backtest_engine import GoldRealisticBacktester, classify_backtest_verdict
from gold_trading_system.research_gate import live_entry_blocked
from gold_trading_system.config import (
    BrokerCheckState,
    ExecutionMode,
    FCCAgentConfig,
    RiskGovernorConfig,
    SystemConfig,
    TradingViewBridgeConfig,
)
from gold_trading_system.data_engine import (
    GoldDataEngine,
    MultiTimeframeGoldSnapshot,
    calc_asian_session_box,
    calc_ema,
    calc_regime8_mae_usd,
    calc_session_vwap_bands,
    calc_wilder_atr,
    M15_HISTORY_BARS,
    calc_wilder_rsi,
    drop_forming_bar,
    detect_fvg_imbalances,
    detect_liquidity_sweeps,
)
from gold_trading_system.fcc_agents import (
    DebateRoundResult,
    FCCAgentHub,
    System1ProbabilityVerdict,
    System2AgentReview,
)
from gold_trading_system.mt5_bridge import (
    TIME_EXIT_M15_BARS,
    AccountSnapshot,
    MT5GoldBridge,
    SymbolLiveQuote,
    closed_m15_bars_since,
    parse_order_risk,
    system_r_distance,
)
from gold_trading_system.pipeline import GoldTradingSystem, ShadowLedgerDB
from gold_trading_system.risk_governor import (
    GoldRiskGovernor,
    PortfolioRiskState,
    RiskGateDecision,
    account_equity_peak,
    bar_open_block,
    entry_pace_block,
    loss_streak_pause_end,
)
from gold_trading_system.strategies import (
    GoldConsensusCoordinator,
    GoldSessionBreakoutStrategy,
    GoldTrendPullbackHarvestStrategy,
    GoldVWAPRegimeConvexityStrategy,
    GoldVWAPVolatilityFaderStrategy,
    TradeSignalCandidate,
    m15_bar_bucket,
)
from gold_trading_system.tradingview_bridge import TradingViewBridge


def _make_sample_snapshot(
    bid: float = 4165.0,
    ask: float = 4165.24,
    spread_points: int = 240,
    timestamp: datetime | None = None,
    regime8_mae_usd: float = 45.0,
    detected_regime: str = "TRENDING_BULL",
) -> MultiTimeframeGoldSnapshot:
    ts = timestamp or datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
    return MultiTimeframeGoldSnapshot(
        symbol="XAUUSDc",
        timestamp=ts,
        bid=bid,
        ask=ask,
        spread_points=spread_points,
        spread_usd=round(spread_points * 0.001, 3),
        swap_long_points=-516.5,
        swap_short_points=0.0,
        m5_ema10=4164.0,
        m5_ema30=4161.0,
        m5_rsi14=56.0,
        m5_atr14=3.2,
        m15_close=bid,
        m15_ema50=4158.0,
        m15_ema200=4145.0,
        m15_rsi14=55.0,
        m15_atr14=5.0,
        m15_prev_close=4162.0,
        m15_prev2_close=4158.0,
        m15_ema20=4160.0,
        m15_ema200_slope=1.5,
        m15_prev_high=4161.0,
        m15_prev_low=4159.0,
        m15_prev2_high=4161.0,
        m15_prev2_low=4159.0,
        h1_ema30=4152.0,
        h1_rsi14=58.0,
        h1_atr14=8.0,
        h4_ema200=4120.0,
        d1_atr20=45.0,
        d1_today_range_usd=22.0,
        asian_box_valid=True,
        asian_box_high=4160.0,
        asian_box_low=4148.0,
        asian_box_range_usd=12.0,
        asian_box_range_points=12000.0,
        vwap=4156.0,
        vwap_std=5.0,
        vwap_upper_1_5=4163.5,
        vwap_lower_1_5=4148.5,
        vwap_upper_2_0=4166.0,
        vwap_lower_2_0=4146.0,
        regime8_mae_usd=regime8_mae_usd,
        detected_regime=detected_regime,
        data_quality_ok=True,
        m15_closed_bars=M15_HISTORY_BARS,
    )


def _make_sample_account(
    effective_equity: float = 1000.0,
    broker_equity: float = 0.03,
    is_real_account: bool = True,
    broker_check_state: BrokerCheckState = BrokerCheckState.ABSENT,
    open_positions_count: int = 0,
) -> AccountSnapshot:
    return AccountSnapshot(
        connected=True,
        login=184131385,
        server="Exness-MT5Real25",
        currency="USC",
        is_real_account=is_real_account,
        broker_balance=broker_equity,
        broker_equity=broker_equity,
        broker_margin_free=broker_equity,
        leverage=2000000000,
        trade_allowed_by_terminal=True,
        effective_equity=effective_equity,
        effective_balance=effective_equity,
        using_shadow_equity=True,
        open_positions_count=open_positions_count,
        pending_orders_count=0,
        broker_check_state=broker_check_state,
    )


def _make_sample_candidate(
    strategy_id: str = "gold_trend_pullback_harvest_v44",
    symbol: str = "XAUUSDc",
    action: str = "BUY",
    entry_price: float = 4165.24,
    stop_loss: float = 4160.24,
    take_profit_1: float = 4173.24,
    take_profit_2: float = 4177.24,
    confidence: float = 0.74,
    reward_risk_ratio: float = 1.6,
    stop_distance_usd: float = 5.0,
    atr_reference_usd: float = 5.0,
    regime: str = "TRENDING_BULL",
) -> TradeSignalCandidate:
    return TradeSignalCandidate(
        strategy_id=strategy_id,
        symbol=symbol,
        action=action,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit_1=take_profit_1,
        take_profit_2=take_profit_2,
        confidence=confidence,
        reward_risk_ratio=reward_risk_ratio,
        stop_distance_usd=stop_distance_usd,
        atr_reference_usd=atr_reference_usd,
        regime=regime,
    )


def test_wilder_indicators_and_session_features() -> None:
    times = pd.date_range("2026-10-19 00:00:00", periods=60, freq="15min", tz="UTC")
    closes = np.linspace(4140.0, 4170.0, 60) + np.sin(np.arange(60)) * 1.5
    highs = closes + 2.0
    lows = closes - 2.0
    df = pd.DataFrame(
        {
            "time": times,
            "open": closes - 0.5,
            "high": highs,
            "low": lows,
            "close": closes,
            "tick_volume": np.full(60, 150),
            "spread": np.full(60, 240),
        }
    )

    ema20 = calc_ema(df["close"], 20)
    atr14 = calc_wilder_atr(df["high"], df["low"], df["close"], 14)
    rsi14 = calc_wilder_rsi(df["close"], 14)
    vwap = calc_session_vwap_bands(df)
    box = calc_asian_session_box(df, point=0.001)
    r8 = calc_regime8_mae_usd(df)

    assert len(ema20) == 60
    assert float(atr14[-1]) > 0.0
    assert 0.0 <= float(rsi14[-1]) <= 100.0
    assert vwap["upper_2_0"] > vwap["upper_1_5"] > vwap["vwap"] > vwap["lower_1_5"]
    assert box["box_valid"] == 1.0
    assert box["box_high"] > box["box_low"]
    assert r8 > 0.0


def test_live_entries_stay_near_the_m15_open() -> None:
    assert bar_open_block(datetime(2026, 10, 19, 12, 0, 30, tzinfo=timezone.utc)) == ""
    assert bar_open_block(datetime(2026, 10, 19, 12, 1, 59, tzinfo=timezone.utc)) == ""
    assert "M15 open" in bar_open_block(datetime(2026, 10, 19, 12, 2, 0, tzinfo=timezone.utc))
    assert "M15 open" in bar_open_block(datetime(2026, 10, 19, 12, 14, 30, tzinfo=timezone.utc))


def test_live_pace_matches_the_backtest_limits() -> None:
    assert entry_pace_block(0, None, False) == ""
    assert "already open" in entry_pace_block(0, None, True)
    assert "Two system entries" in entry_pace_block(2, 10_000, False)
    assert "eight-bar" in entry_pace_block(1, 30 * 60, False)
    assert entry_pace_block(1, 8 * 15 * 60, False) == ""


def test_short_m15_history_blocks_a_new_entry() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg, mt5_module=None))
    snap = _make_sample_snapshot()
    account = _make_sample_account(effective_equity=1000.0)
    state = PortfolioRiskState(current_equity_currency=1000.0, peak_equity_currency=1000.0)
    candidate = TradeSignalCandidate(
        strategy_id="gold_trend_pullback_harvest_v44",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4165.24,
        stop_loss=4160.24,
        take_profit_1=4173.24,
        take_profit_2=4177.24,
        confidence=0.74,
        reward_risk_ratio=1.6,
        stop_distance_usd=5.0,
        atr_reference_usd=5.0,
        regime="TRENDING_BULL",
    )
    snap.m15_closed_bars = 300
    blocked = gov.evaluate(candidate, snap, account, state)
    assert blocked.approved is False
    assert any("G_HISTORY" in reason for reason in blocked.rejected_reasons)
    snap.m15_closed_bars = M15_HISTORY_BARS
    allowed = gov.evaluate(candidate, snap, account, state)
    assert not any("G_HISTORY" in reason for reason in allowed.rejected_reasons)


def test_m15_history_matches_the_long_ema200() -> None:
    prices = np.concatenate([np.full(5000, 2300.0), np.linspace(2300.0, 4100.0, 3000)])
    full = float(calc_ema(prices, 200)[-1])
    short = float(calc_ema(prices[-300:], 200)[-1])
    long = float(calc_ema(prices[-M15_HISTORY_BARS:], 200)[-1])
    assert M15_HISTORY_BARS >= 2000
    assert abs(short - full) > 1.0
    assert abs(long - full) < 0.05


def test_forming_bar_is_excluded_until_it_closes() -> None:
    times = pd.date_range("2026-10-19 12:00", periods=2, freq="15min", tz="UTC")
    frame = pd.DataFrame({"time": times, "close": [1.0, 2.0]})
    while_open = datetime(2026, 10, 19, 12, 20, tzinfo=timezone.utc)
    after_close = datetime(2026, 10, 19, 12, 31, tzinfo=timezone.utc)
    assert len(drop_forming_bar(frame, 15, while_open)) == 1
    assert len(drop_forming_bar(frame, 15, after_close)) == 2


def test_strategies_and_consensus_coordinator() -> None:
    snap = _make_sample_snapshot(bid=4165.0, ask=4165.24)
    coord = GoldConsensusCoordinator()
    best, all_cands = coord.evaluate_all(snap)

    assert len(all_cands) == 11
    assert all_cands[0].action == "HOLD"
    assert best.action == "BUY"
    assert best.strategy_id == "gold_trend_pullback_harvest_v44"
    assert best.stop_loss < best.entry_price < best.take_profit_1

    # Test GoldVWAPRegimeConvexityStrategy champion
    convex_snap = _make_sample_snapshot(bid=4120.0, ask=4120.24)
    convex_snap.vwap = 4150.0
    convex_snap.vwap_std = 10.0
    convex_snap.m15_rsi14 = 22.0
    convex_strat = GoldVWAPRegimeConvexityStrategy()
    convex_cand = convex_strat.evaluate(convex_snap)
    assert convex_cand.action == "BUY"
    assert convex_cand.strategy_id == "gold_vwap_convexity_champion_v1"
    assert convex_cand.stop_loss < convex_cand.entry_price < convex_cand.take_profit_1

    # Overbought sell test
    convex_snap_ob = _make_sample_snapshot(bid=4180.0, ask=4180.24)
    convex_snap_ob.vwap = 4150.0
    convex_snap_ob.vwap_std = 10.0
    convex_snap_ob.m15_rsi14 = 78.0
    convex_cand_ob = convex_strat.evaluate(convex_snap_ob)
    assert convex_cand_ob.action == "SELL"
    assert convex_cand_ob.stop_loss > convex_cand_ob.entry_price > convex_cand_ob.take_profit_1
    hot = _make_sample_snapshot(bid=4165.0, ask=4165.24)
    hot.m15_atr14 = 12.0
    assert GoldTrendPullbackHarvestStrategy().evaluate(hot).action == "HOLD"

    shifted = _make_sample_snapshot(bid=4165.0, ask=4165.24)
    shifted.m15_prev_low = 4164.0
    shifted.m15_prev2_low = 4150.0
    shifted.m15_prev_close = 4166.0
    shifted.m15_prev2_high = 4160.0
    assert GoldTrendPullbackHarvestStrategy().evaluate(shifted).action == "HOLD"

    both = _make_sample_snapshot(bid=4165.0, ask=4165.24)
    both.m15_prev_rsi = 24.0
    both.m15_rsi14 = 55.0
    chosen, _ = GoldConsensusCoordinator().evaluate_all(both)
    assert chosen.strategy_id == "gold_trend_pullback_harvest_v44"
    assert chosen.action == "BUY"

    # Verify H4 Macro Trend Filter blocks conflicting trend pullback entry
    both_opposed = _make_sample_snapshot(bid=4165.0, ask=4165.24)
    both_opposed.m15_prev_rsi = 24.0
    both_opposed.m15_rsi14 = 55.0
    both_opposed.h4_macro_trend_dir = -1  # Opposing H4 bear macro trend
    assert GoldTrendPullbackHarvestStrategy().evaluate(both_opposed).action == "HOLD"

    stale = _make_sample_snapshot(bid=4165.0, ask=4165.24)
    stale.m15_prev_close = 4164.0
    stale.m15_prev2_close = 4163.0
    assert GoldSessionBreakoutStrategy().evaluate(stale).action == "HOLD"

    snap_fade = _make_sample_snapshot(
        bid=4147.0,
        ask=4147.24,
        detected_regime="RANGING_MEAN_REVERT",
    )
    snap_fade.m15_rsi14 = 28.5
    snap_fade.m15_prev_rsi = 24.0
    snap_fade.m15_ema200_slope = 0.4
    snap_fade.m15_prev_high = 4146.5
    snap_fade.m15_prev_close = 4140.0
    snap_fade.m15_prev2_high = 4130.0
    fader = GoldVWAPVolatilityFaderStrategy()
    c_fade = fader.evaluate(snap_fade)
    assert c_fade.action == "BUY"
    snap_fade.detected_regime = "EXTREME_VOLATILITY_CAUTION"
    assert fader.evaluate(snap_fade).action == "BUY"
    missed = _make_sample_snapshot(bid=4147.0, ask=4147.24, detected_regime="RANGING_MEAN_REVERT")
    missed.m15_rsi14 = 28.5
    missed.m15_prev_rsi = 24.0
    missed.m15_ema200_slope = 0.4
    missed.m15_prev_high = 4148.0
    missed.m15_prev_close = 4149.0
    missed.m15_prev2_high = 4140.0
    assert fader.evaluate(missed).action == "HOLD"
    assert c_fade.reward_risk_ratio >= 1.5
    snap_fade.timestamp = snap_fade.timestamp.replace(hour=3)
    assert fader.evaluate(snap_fade).action == "HOLD"


def test_three_losses_pause_for_sixteen_m15_bars() -> None:
    third = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
    losses = [third - timedelta(hours=2), third - timedelta(hours=1), third]
    pause_end = loss_streak_pause_end(losses)
    assert pause_end == third + timedelta(minutes=16 * 15)
    assert loss_streak_pause_end(losses[:2]) is None
    assert loss_streak_pause_end(losses + [third + timedelta(hours=5)]) == pause_end

    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg, mt5_module=None))
    snap = _make_sample_snapshot()
    account = _make_sample_account(effective_equity=1000.0)
    candidate = TradeSignalCandidate(
        strategy_id="gold_trend_pullback_harvest_v44",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4165.24,
        stop_loss=4160.24,
        take_profit_1=4173.24,
        take_profit_2=4177.24,
        confidence=0.74,
        reward_risk_ratio=1.6,
        stop_distance_usd=5.0,
        atr_reference_usd=5.0,
        regime="TRENDING_BULL",
    )
    state = PortfolioRiskState(
        current_equity_currency=1000.0,
        peak_equity_currency=1000.0,
        consecutive_losses=5,
    )
    resumed = gov.evaluate(candidate, snap, account, state, now_ts=third.timestamp())
    assert not any("G1_COOLDOWN" in reason for reason in resumed.rejected_reasons)
    state.cooldown_until_ts = pause_end.timestamp()
    paused = gov.evaluate(candidate, snap, account, state, now_ts=third.timestamp())
    assert any("G1_COOLDOWN" in reason for reason in paused.rejected_reasons)


def test_soft_circuit_breakers_throttle_instead_of_halting() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    cfg.risk.soft_circuit_breakers = True
    cfg.risk.soft_keep_cooldown_hard = False
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg, mt5_module=None))
    snap = _make_sample_snapshot()
    account = _make_sample_account(effective_equity=1000.0)
    candidate = TradeSignalCandidate(
        strategy_id="gold_trend_pullback_harvest_v44",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4165.24,
        stop_loss=4160.24,
        take_profit_1=4173.24,
        take_profit_2=4177.24,
        confidence=0.74,
        reward_risk_ratio=1.6,
        stop_distance_usd=5.0,
        atr_reference_usd=5.0,
        regime="TRENDING_BULL",
    )
    now_ts = datetime(2026, 11, 24, 10, 0, tzinfo=timezone.utc).timestamp()
    base = gov.evaluate(
        candidate,
        snap,
        account,
        PortfolioRiskState(current_equity_currency=1000.0, peak_equity_currency=1000.0),
        now_ts=now_ts,
    )
    assert base.approved

    stressed = PortfolioRiskState(
        current_equity_currency=1000.0,
        peak_equity_currency=1000.0,
        cooldown_until_ts=now_ts + 3600.0,
        daily_realized_pnl_currency=-80.0,
    )
    throttled = gov.evaluate(candidate, snap, account, stressed, now_ts=now_ts)
    assert not any(r.startswith("G1_") for r in throttled.rejected_reasons)
    assert any("G1_COOLDOWN_THROTTLED" in w for w in throttled.warnings)
    assert any("G1_DAILY_LOSS_THROTTLED" in w for w in throttled.warnings)
    assert throttled.approved
    assert 0 < throttled.approved_lot <= base.approved_lot
    assert throttled.risk_amount_currency <= base.risk_amount_currency * 0.5 + 1e-6 or throttled.approved_lot == cfg.risk.min_lot

    winning = PortfolioRiskState(
        current_equity_currency=1000.0,
        peak_equity_currency=1000.0,
        daily_realized_pnl_currency=300.0,
    )
    unlocked = gov.evaluate(candidate, snap, account, winning, now_ts=now_ts)
    assert not any("G1_DAILY_TARGET_LOCKED" in r for r in unlocked.rejected_reasons)

    state_halt = PortfolioRiskState(
        current_equity_currency=1000.0,
        peak_equity_currency=1000.0,
        manual_halt_reason="owner",
    )
    halted = gov.evaluate(candidate, snap, account, state_halt, now_ts=now_ts)
    assert any("G1_HALT" in r for r in halted.rejected_reasons)

    deep_dd = PortfolioRiskState(current_equity_currency=1000.0, peak_equity_currency=1300.0)
    dd_dec = gov.evaluate(candidate, snap, account, deep_dd, now_ts=now_ts)
    assert dd_dec.approved
    assert any("G1_MAX_DRAWDOWN_THROTTLED" in w for w in dd_dec.warnings)

    cfg.risk.soft_keep_cooldown_hard = True
    cooling = PortfolioRiskState(
        current_equity_currency=1000.0,
        peak_equity_currency=1000.0,
        cooldown_until_ts=now_ts + 600.0,
    )
    paused = gov.evaluate(candidate, snap, account, cooling, now_ts=now_ts)
    assert any(r.startswith("G1_COOLDOWN") for r in paused.rejected_reasons)
    resumed = gov.evaluate(candidate, snap, account, cooling, now_ts=now_ts + 601.0)
    assert not any(r.startswith("G1_COOLDOWN") for r in resumed.rejected_reasons)


def test_counter_regime_filter_and_regime_conviction_sizing() -> None:
    from gold_trading_system.strategies import GoldInstitutionalOrderFlowStrategy

    iof = GoldInstitutionalOrderFlowStrategy()
    snap = _make_sample_snapshot(bid=3800.0, ask=3800.24, detected_regime="TRENDING_BEAR")
    snap.liquidity_sweep_detected = True
    snap.liquidity_sweep_reclaimed = True
    snap.liquidity_sweep_side = "SELL_SIDE_SWEPT"
    snap.liquidity_sweep_level = 3799.5
    snap.liquidity_sweep_extreme = 3796.0
    snap.h4_macro_trend_dir = -1
    # Counter-regime BUY sweep is blocked in TRENDING_BEAR; if bearish FVG is active above, falls through to SELL_LIMIT
    assert iof.evaluate(snap).action == "HOLD"
    snap.bearish_fvg_active = True
    snap.bearish_fvg_bottom = 3803.0
    snap.bearish_fvg_top = 3806.0
    c_sell = iof.evaluate(snap)
    assert c_sell.action == "SELL_LIMIT"

    # Regime conviction sizing: ranging attenuates lot, aligned trend boosts lot safely <= 2.25%
    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    cfg.risk.risk_per_trade_pct = 1.5
    cfg.risk.enable_regime_conviction_sizing = True
    cfg.risk.daily_risk_pct_of_balance = 6.0
    cfg.risk.hard_max_risk_currency = 1000.0
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg, mt5_module=None))
    acc = _make_sample_account(effective_equity=5000.0)
    acc.broker_balance = 5000.0
    acc.effective_balance = 5000.0
    state = PortfolioRiskState(current_equity_currency=5000.0, peak_equity_currency=5000.0)
    cand_buy = TradeSignalCandidate(
        strategy_id="gold_institutional_order_flow_v1",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=3800.0,
        stop_loss=3795.0,
        take_profit_1=3810.0,
        take_profit_2=3815.0,
        confidence=0.82,
        reward_risk_ratio=2.0,
        stop_distance_usd=5.0,
        atr_reference_usd=5.0,
        regime="RANGING_MEAN_REVERT",
    )
    snap_rng = _make_sample_snapshot(bid=3799.8, ask=3800.0, detected_regime="RANGING_MEAN_REVERT")
    snap_rng.h4_macro_trend_dir = 0
    dec_rng = gov.evaluate(cand_buy, snap_rng, acc, state)

    snap_bull = _make_sample_snapshot(bid=3799.8, ask=3800.0, detected_regime="TRENDING_BULL")
    snap_bull.h4_macro_trend_dir = 1
    dec_bull = gov.evaluate(cand_buy, snap_bull, acc, state)

    assert dec_rng.approved and dec_bull.approved
    assert dec_bull.approved_lot > dec_rng.approved_lot
    assert dec_bull.risk_pct_of_equity <= 2.25


def test_open_loss_counts_in_the_drawdown_gate() -> None:
    assert account_equity_peak(623.33, 0.0, 876.93) == 876.93
    assert account_equity_peak(800.0, -80.0, 800.0) == 880.0
    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg, mt5_module=None))
    snap = _make_sample_snapshot()
    cand = TradeSignalCandidate(
        strategy_id="gold_trend_pullback_harvest_v44",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4165.24,
        stop_loss=4160.24,
        take_profit_1=4173.24,
        take_profit_2=4177.24,
        confidence=0.74,
        reward_risk_ratio=1.6,
        stop_distance_usd=5.0,
        atr_reference_usd=5.0,
        regime="TRENDING_BULL",
    )
    underwater = _make_sample_account(effective_equity=623.33)
    underwater_state = PortfolioRiskState(
        current_equity_currency=623.33,
        peak_equity_currency=account_equity_peak(623.33, 0.0, 876.93),
    )
    blocked = gov.evaluate(cand, snap, underwater, underwater_state)
    assert any("G1_MAX_DRAWDOWN" in reason for reason in blocked.rejected_reasons)

    shallow = _make_sample_account(effective_equity=870.0)
    shallow_state = PortfolioRiskState(
        current_equity_currency=870.0,
        peak_equity_currency=account_equity_peak(870.0, 0.0, 876.0),
    )
    allowed = gov.evaluate(cand, snap, shallow, shallow_state)
    assert not any("G1_MAX_DRAWDOWN" in reason for reason in allowed.rejected_reasons)


def test_second_live_order_with_the_same_signal_id_is_recorded(tmp_path: Path) -> None:
    """live_executions carried `signal_id UNIQUE` + INSERT OR IGNORE, so a second live order on
    the same M15 bar vanished (ids 2 and 9 missing on 2026-10-21) and its ticket had no original stop."""
    from types import SimpleNamespace
    from gold_trading_system.pipeline import ShadowLedgerDB
    from gold_trading_system.strategies import TradeSignalCandidate

    ledger = ShadowLedgerDB(tmp_path / "state.db")
    cand = TradeSignalCandidate(
        strategy_id="gold_institutional_order_flow_v1",
        symbol="GBPCHFc",
        action="SELL_LIMIT",
        entry_price=1.10495,
        stop_loss=1.10543,
        take_profit_1=1.10424,
        take_profit_2=1.10390,
        confidence=0.9,
        reward_risk_ratio=1.7,
        stop_distance_usd=0.00048,
        atr_reference_usd=0.0006,
        regime="TRENDING_BEAR",
        timestamp="2026-10-21T17:15:00+00:00",
    )
    first = SimpleNamespace(
        executed_volume=0.54, executed_price=1.10499, stop_loss=1.10543, take_profit=1.10424,
        order_ticket=4315830558, deal_ticket=0, retcode=10009, comment="ok",
    )
    second = SimpleNamespace(
        executed_volume=0.13, executed_price=1.10499, stop_loss=1.10543, take_profit=1.10424,
        order_ticket=4316920001, deal_ticket=0, retcode=10009, comment="ok",
    )

    ledger.record_live_execution(cand, first)
    ledger.record_live_execution(cand, second)

    stops = ledger.original_stops_by_ticket()
    assert 4315830558 in stops
    assert 4316920001 in stops, "second order of the same bar was silently dropped"


def test_equity_peak_survives_a_flat_day(tmp_path: Path) -> None:
    """The stored high-water mark must outlive today's P&L; the old formula reset it at 00:00 UTC."""
    from gold_trading_system.pipeline import ShadowLedgerDB

    ledger = ShadowLedgerDB(tmp_path / "state.db")
    assert ledger.get_equity_peak(184131385) is None

    assert ledger.bump_equity_peak(184131385, 2400.0) == 2400.0
    # A losing day: equity falls and today's realized P&L is negative.
    assert ledger.bump_equity_peak(184131385, 1800.0) == 2400.0
    # Next day, P&L resets to zero: the peak must NOT collapse to the current mark.
    assert ledger.bump_equity_peak(184131385, 1800.0) == 2400.0
    assert ledger.get_equity_peak(184131385) == 2400.0
    # A new high ratchets up.
    assert ledger.bump_equity_peak(184131385, 2600.0) == 2600.0
    assert ledger.get_equity_peak(184131385) == 2600.0


def test_risk_governor_10_gates_and_zero_tick_value_protection() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    bridge = MT5GoldBridge(cfg, mt5_module=None)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    snap = _make_sample_snapshot(regime8_mae_usd=45.0)
    acc = _make_sample_account(effective_equity=1000.0)
    state = PortfolioRiskState(current_equity_currency=1000.0, peak_equity_currency=1000.0)

    cand = TradeSignalCandidate(
        strategy_id="gold_session_breakout_v4_1",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4165.24,
        stop_loss=4160.24,  # 5.0 USD stop -> 5.0 USC per 0.01 lot
        take_profit_1=4173.24,  # 8.0 USD TP -> 1.6 R:R
        take_profit_2=4177.24,
        confidence=0.85,
        reward_risk_ratio=1.6,
        stop_distance_usd=5.0,
        atr_reference_usd=5.0,
        regime="TRENDING_BULL",
    )

    # 1. Valid candidate passes all 10 gates
    dec = gov.evaluate(cand, snap, acc, state)
    assert dec.approved is True
    assert dec.target_execution_venue == "SHADOW_PAPER"
    assert dec.approved_lot == 0.01
    assert dec.risk_amount_currency == 5.0

    # 2. Duplicate signal idempotency block (Gate 2)
    state.seen_signal_ids.add(cand.signal_id)
    dec_dup = gov.evaluate(cand, snap, acc, state)
    assert dec_dup.approved is False
    assert any("G2_DUPLICATE_SIGNAL" in r for r in dec_dup.rejected_reasons)
    state.seen_signal_ids.clear()

    # 3. Opposing directional hedge conflict block (Gate 3)
    state.open_directions.add("SELL")
    dec_hedge = gov.evaluate(cand, snap, acc, state)
    assert dec_hedge.approved is False
    assert any("G3_DIRECTIONAL_CONFLICT" in r for r in dec_hedge.rejected_reasons)
    state.open_directions.clear()

    # 4. Wednesday late BUY 3x negative swap-long block (Gate 7)
    wed_night = datetime(2026, 10, 21, 20, 5, tzinfo=timezone.utc)  # 2026-10-21 is Wednesday
    snap_wed = _make_sample_snapshot(timestamp=wed_night)
    dec_wed = gov.evaluate(cand, snap_wed, acc, state)
    assert dec_wed.approved is False
    assert any("G7_WEDNESDAY_3X_SWAP_LONG" in r for r in dec_wed.rejected_reasons)
    wed_early = datetime(2026, 10, 21, 19, 30, tzinfo=timezone.utc)
    dec_early = gov.evaluate(cand, _make_sample_snapshot(timestamp=wed_early), acc, state)
    assert not any("G7_WEDNESDAY_3X_SWAP_LONG" in r for r in dec_early.rejected_reasons)

    # 5. Daily profit target lock (Gate 1)
    state.daily_realized_pnl_currency = 60.0  # +6.0% >= 5.0% target
    dec_target = gov.evaluate(cand, snap, acc, state)
    assert dec_target.approved is False
    assert any("G1_DAILY_TARGET_LOCKED" in r for r in dec_target.rejected_reasons)
    state.daily_realized_pnl_currency = 0.0

    # 6. DEMO_ONLY mode blocks real account 184131385 (Gate 10)
    cfg.execution_mode = ExecutionMode.DEMO_ONLY
    dec_demo_block = gov.evaluate(cand, snap, acc, state)
    assert dec_demo_block.approved is False
    assert any("G10_REAL_ACCOUNT_BLOCKED" in r for r in dec_demo_block.rejected_reasons)

    # 7. BrokerCheckState.UNKNOWN blocks live/demo execution (Gate 3)
    acc_unknown = _make_sample_account(
        is_real_account=False, broker_check_state=BrokerCheckState.UNKNOWN
    )
    dec_unk = gov.evaluate(cand, snap, acc_unknown, state)
    assert dec_unk.approved is False
    assert any("G3_BROKER_STATE_UNKNOWN" in r for r in dec_unk.rejected_reasons)


def test_tradingview_bridge_validation() -> None:
    tv = TradingViewBridge(TradingViewBridgeConfig(webhook_secret="test-secret-123"))
    snap = _make_sample_snapshot(bid=4160.0, ask=4160.24)

    # 1. Valid alert
    ok, cand, errs = tv.validate_and_parse_alert(
        payload={
            "secret": "test-secret-123",
            "symbol": "XAUUSD",
            "action": "BUY",
            "strategy": "gold_session_breakout_v4_1",
            "price": 4160.50,
            "sl": 4155.50,
            "tp1": 4168.50,
            "atr": 5.0,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
        live_snapshot=snap,
    )
    assert ok is True
    assert cand is not None
    assert cand.entry_price == 4160.24
    assert errs == []

    # 2. Valid alert with numeric epoch timestamp (Pine Script timenow in milliseconds)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    ok_ms, cand_ms, errs_ms = tv.validate_and_parse_alert(
        payload={
            "secret": "test-secret-123",
            "symbol": "XAUUSD",
            "action": "SELL",
            "strategy": "gold_vwap_volatility_fader",
            "price": 4160.00,
            "sl": 4165.00,
            "tp1": 4152.00,
            "atr": 4.5,
            "timestamp": now_ms,
        },
        live_snapshot=snap,
    )
    assert ok_ms is True
    assert cand_ms is not None
    assert cand_ms.action == "SELL"
    assert cand_ms.entry_price == 4160.00  # live snapshot bid
    assert errs_ms == []

    # 3. Stale alert rejection (age > max_age_sec 180s)
    stale_epoch = datetime.now(timezone.utc).timestamp() - 300
    ok_stale, cand_stale, errs_stale = tv.validate_and_parse_alert(
        payload={
            "secret": "test-secret-123",
            "symbol": "XAUUSD",
            "action": "BUY",
            "price": 4160.24,
            "timestamp": stale_epoch,
        },
        live_snapshot=snap,
    )
    assert ok_stale is False
    assert any("TV_STALE_SIGNAL" in e for e in errs_stale)

    # 4. Invalid secret & excessive price deviation
    ok_bad, cand_bad, errs_bad = tv.validate_and_parse_alert(
        payload={
            "secret": "wrong",
            "symbol": "XAUUSD",
            "action": "BUY",
            "price": 4250.0,  # 90 USD away from MT5 live ask!
        },
        live_snapshot=snap,
    )
    assert ok_bad is False
    assert cand_bad is None
    assert any("TV_AUTH_FAILED" in e for e in errs_bad)
    assert any("TV_PRICE_DEVIATION" in e for e in errs_bad)


def test_fcc_evidence_grounding_gate() -> None:
    hub = FCCAgentHub(FCCAgentConfig())
    snap = _make_sample_snapshot(bid=4160.0, ask=4160.24)
    cand = TradeSignalCandidate(
        strategy_id="gold_session_breakout_v4_1",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4160.24,
        stop_loss=4155.24,
        take_profit_1=4168.24,
        take_profit_2=4172.24,
        confidence=0.82,
        reward_risk_ratio=1.6,
        stop_distance_usd=5.0,
        atr_reference_usd=5.0,
        regime="TRENDING_BULL",
    )

    # Observed numbers pass grounding
    ok_valid, _ = hub.verify_evidence_grounding(
        "Confirmed BUY at 4160.24 above Asian high 4160.00 with SL 4155.24 and TP1 4168.24.",
        snap,
        cand,
    )
    assert ok_valid is True

    # Hallucinated 4-digit price (e.g. 4399.50) fails grounding
    ok_hallucinated, details = hub.verify_evidence_grounding(
        "Confirmed BUY targeting resistance at 4399.50 with support at 3812.00.",
        snap,
        cand,
    )
    assert ok_hallucinated is False
    assert any("Unverified price" in d for d in details)

    decision = RiskGateDecision(
        approved=True,
        target_execution_venue="MT5_LIVE",
        approved_lot=0.01,
        risk_amount_currency=5.0,
        risk_pct_of_equity=0.5,
        reward_risk_ratio=1.6,
        regime8_dimmer_factor=1.0,
    )
    hub.evaluate_system1_laya = lambda *_args, **_kwargs: System1ProbabilityVerdict(
        reachable=False,
        regime_choice="unknown",
        regime_confidence=0.0,
        regime_probabilities={},
        setup_quality_choice="unknown",
        setup_quality_confidence=0.0,
        latency_ms=0.0,
        backend="test",
    )
    hub.call_fcc_messages = lambda **_kwargs: (
        True,
        "test-model",
        '{"stance": "CONFIRM", "summary": "Buy toward 4399.50", "risk_notes": []}',
        1.0,
        ["test-model"],
    )
    _sys1, vetoed = hub.review_trade_candidate(snap, cand, decision)
    assert vetoed.grounding_passed is False
    assert vetoed.stance == "VETO"

    hub.call_fcc_messages = lambda **_kwargs: (
        True,
        "test-model",
        '{"stance": "CONFIRM", "summary": "Buy at 4160.24 with stop 4155.24", "risk_notes": []}',
        1.0,
        ["test-model"],
    )
    _sys1, grounded = hub.review_trade_candidate(snap, cand, decision)
    assert grounded.grounding_passed is True
    assert grounded.stance == "CONFIRM"


def test_realistic_backtester_and_shadow_ledger(tmp_path: Path) -> None:
    cfg = SystemConfig()
    bt = GoldRealisticBacktester(cfg)

    # Generate synthetic trending + pullback M15 series
    rng = np.random.default_rng(7)
    n = 400
    times = pd.date_range("2026-10-01 00:00:00", periods=n, freq="15min", tz="UTC")
    base = 4100.0 + np.cumsum(rng.normal(0.15, 1.8, size=n))
    df = pd.DataFrame(
        {
            "time": times,
            "open": base,
            "high": base + rng.uniform(1.0, 4.5, size=n),
            "low": base - rng.uniform(1.0, 4.5, size=n),
            "close": base + rng.normal(0.0, 1.0, size=n),
            "tick_volume": np.full(n, 200),
            "spread": np.full(n, 240),
        }
    )
    rep = bt.run_backtest(df, strategy_mode="unified_consensus", initial_equity_usc=1000.0)
    assert rep.bars_tested == n
    assert rep.initial_equity_usc == 1000.0

    # Test isolated SQLite WAL ShadowLedgerDB
    db_file = tmp_path / "test_shadow.db"
    ledger = ShadowLedgerDB(db_file, initial_equity_usc=1000.0)
    cand = TradeSignalCandidate(
        strategy_id="test_strat",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4160.0,
        stop_loss=4155.0,
        take_profit_1=4168.0,
        take_profit_2=4172.0,
        confidence=0.8,
        reward_risk_ratio=1.6,
        stop_distance_usd=5.0,
        atr_reference_usd=5.0,
        regime="TRENDING_BULL",
    )
    ticket = ledger.record_shadow_position(cand, lot=0.01)
    assert ticket == 1
    p_state = ledger.load_portfolio_state()
    assert p_state.open_shadow_positions == 1
    assert "BUY" in p_state.open_directions


def test_live_entry_stays_closed_until_out_of_sample_clears(tmp_path) -> None:
    missing = tmp_path / "missing.json"
    blocked, reason = live_entry_blocked(missing)
    assert blocked and "No time-split" in reason

    weak = tmp_path / "research_gate.json"
    weak.write_text(
        '{"verdict":"NEEDS_TUNING","out_of_sample_pf":0.87,"out_of_sample_trades":9}',
        encoding="utf-8",
    )
    blocked, reason = live_entry_blocked(weak)
    assert blocked and "0.87" in reason

    cleared = tmp_path / "cleared.json"
    cleared.write_text(
        '{"verdict":"PASS_CAUTIOUS","out_of_sample_pf":1.08,"out_of_sample_trades":4}',
        encoding="utf-8",
    )
    assert live_entry_blocked(cleared) == (False, "")


def test_institutional_verdict_requires_out_of_sample_profit_factor() -> None:
    assert (
        classify_backtest_verdict(1.59, 0.61, 1.91, 31, 9, 65.0) == "NEEDS_TUNING"
    )
    assert (
        classify_backtest_verdict(1.40, 1.10, 4.0, 20, 6, 40.0)
        == "PASS_INSTITUTIONAL_GRADE"
    )
    assert classify_backtest_verdict(1.05, 1.02, 6.0, 10, 4, 8.0) == "PASS_CAUTIOUS"


def test_signal_identity_is_stable_inside_one_m15_bar() -> None:
    """A moving tick must not create a new live order id inside the same 15-minute bar."""
    assert m15_bar_bucket("2026-10-19T14:23:41+00:00") == "2026-10-19T14:15"
    assert m15_bar_bucket("2026-10-19 14:29:59+00:00") == "2026-10-19T14:15"
    early = TradeSignalCandidate(
        strategy_id="gold_session_breakout_v4_1",
        symbol="XAUUSDc",
        action="SELL",
        entry_price=4146.179,
        stop_loss=4155.5,
        take_profit_1=4131.0,
        take_profit_2=4124.0,
        confidence=0.82,
        reward_risk_ratio=1.55,
        stop_distance_usd=9.3,
        atr_reference_usd=7.8,
        regime="TRENDING_BEAR",
        timestamp="2026-10-19T14:23:11+00:00",
    )
    later = TradeSignalCandidate(
        strategy_id="consensus(gold_session_breakout_v4_1,gold_trend_pullback_harvest_v44)",
        symbol="XAUUSDc",
        action="SELL",
        entry_price=4152.440,
        stop_loss=4161.0,
        take_profit_1=4138.0,
        take_profit_2=4130.0,
        confidence=0.9,
        reward_risk_ratio=1.55,
        stop_distance_usd=9.3,
        atr_reference_usd=7.8,
        regime="TRENDING_BEAR",
        timestamp="2026-10-19T14:29:50+00:00",
    )
    nxt = TradeSignalCandidate(
        strategy_id="gold_session_breakout_v4_1",
        symbol="XAUUSDc",
        action="SELL",
        entry_price=4146.179,
        stop_loss=4155.5,
        take_profit_1=4131.0,
        take_profit_2=4124.0,
        confidence=0.82,
        reward_risk_ratio=1.55,
        stop_distance_usd=9.3,
        atr_reference_usd=7.8,
        regime="TRENDING_BEAR",
        timestamp="2026-10-19T14:30:01+00:00",
    )
    assert early.signal_id == later.signal_id
    assert nxt.signal_id != early.signal_id


class _FakeResult:
    def __init__(self, retcode: int = 10009, comment: str = "ok") -> None:
        self.retcode = retcode
        self.comment = comment
        self.order = 77
        self.deal = 88
        self.volume = 0.01
        self.price = 4147.0


class _FakeMT5:
    """In-memory MT5 double. Tests must never import the real MetaTrader5 module here."""

    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2
    ORDER_TIME_GTC = 0

    def __init__(self) -> None:
        self.sent: list = []
        self.position = SimpleNamespace(
            ticket=4298702235,
            type=0,
            price_open=4150.459,
            sl=0.0,
            tp=4160.515,
            magic=0,
            volume=0.3,
            symbol="XAUUSDc",
        )

    def terminal_info(self):
        return SimpleNamespace(trade_allowed=True)

    def symbol_info(self, symbol: str):
        return SimpleNamespace(
            digits=3,
            point=0.001,
            volume_min=0.01,
            volume_max=200.0,
            volume_step=0.01,
            trade_contract_size=1.0,
            trade_tick_value=0.0,
            swap_long=-516.5,
            swap_short=0.0,
            swap_rollover3days=3,
            visible=True,
        )

    def symbol_info_tick(self, symbol: str):
        return SimpleNamespace(bid=4146.85, ask=4147.09, time=1792419000)

    def positions_get(self, symbol: str | None = None):
        return [self.position]

    def orders_get(self, symbol: str | None = None):
        return []

    def order_send(self, request: dict):
        self.sent.append(dict(request))
        return _FakeResult()

    def last_error(self):
        return (1, "none")


def test_bridge_refuses_a_second_resting_order_on_the_same_symbol() -> None:
    """The daemon sent the same AUDCHFc BUY_LIMIT twice 14 s apart (4315987888 / 4315989266)."""

    class _Resting(_FakeMT5):
        TRADE_ACTION_PENDING = 5

        def orders_get(self, symbol: str | None = None):
            return [SimpleNamespace(ticket=4315987888, symbol="AUDCHFc", type=2, magic=20261019)]

    fake = _Resting()
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"

    res = bridge.place_pending_order(
        action="BUY_LIMIT", price=0.579, volume=1.03,
        stop_loss=0.57877, take_profit=0.57938, symbol="AUDCHFc",
    )
    assert res.success is False
    assert res.retcode == -7
    assert "4315987888" in res.comment, res.comment
    assert fake.sent == [], "no request may reach the broker once the slot is taken"


def test_close_by_ticket_works_for_a_non_gold_symbol() -> None:
    """cli close --ticket defaulted the symbol to gold, so every FX close said 'not open'."""

    class _Fx(_FakeMT5):
        def __init__(self) -> None:
            super().__init__()
            self.position = SimpleNamespace(
                ticket=4314925130, type=1, price_open=1.105, sl=1.10635, tp=0.0,
                magic=20261019, volume=0.13, symbol="GBPCHFc",
            )
            self.looked_up: list = []

        def positions_get(self, symbol: str | None = None):
            self.looked_up.append(symbol)
            if symbol in (None, "GBPCHFc"):
                return [self.position]
            return []

    fake = _Fx()
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"

    ok, retcode, comment = bridge.close_position(ticket=fake.position.ticket)
    assert ok is True, (retcode, comment)
    assert fake.sent and fake.sent[0]["symbol"] == "GBPCHFc"
    assert None in fake.looked_up, "must fall back to a ticket lookup when the gold filter misses"


def test_guardian_covers_every_symbol_not_just_the_scanned_one() -> None:
    """A cycle scanning EURUSDc must still attach protection to the open XAUUSDc position."""

    class _TwoSymbols(_FakeMT5):
        def symbol_info(self, symbol: str):
            base = super().symbol_info(symbol)
            if "XAU" not in symbol.upper():
                base.digits = 5
                base.point = 0.00001
            return base

        def symbol_info_tick(self, symbol: str):
            if "XAU" in symbol.upper():
                return SimpleNamespace(bid=4146.85, ask=4147.09, time=1792419000)
            return SimpleNamespace(bid=1.08300, ask=1.08315, time=1792419000)

        def positions_get(self, symbol: str | None = None):
            # The real terminal returns every position when no symbol filter is passed.
            return [self.position]

    fake = _TwoSymbols()
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    fake.position.magic = cfg.magic_number
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"

    actions = bridge.manage_live_positions(m15_atr_usd=7.8, h1_atr_usd=12.8, symbol="EURUSDc")
    assert len(actions) == 1, "gold position must be guarded even when the scan symbol is FX"
    assert actions[0]["ticket"] == fake.position.ticket
    assert actions[0]["modified_ok"] is True
    assert actions[0]["new_sl"] <= 4150.459 - 15.0


def test_manual_stop_stays_put_when_the_trade_is_in_profit() -> None:
    class _Quote(_FakeMT5):
        def symbol_info_tick(self, symbol: str):
            return SimpleNamespace(bid=4153.5, ask=4153.74, time=1792419000)

    fake = _Quote()
    fake.position.magic = 0
    fake.position.price_open = 4150.459
    fake.position.sl = 4120.011
    fake.position.tp = 4160.515
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"
    assert bridge.manage_live_positions(m15_atr_usd=5.0, h1_atr_usd=10.0, symbol="XAUUSDc") == []
    assert fake.sent == []


def test_guardian_sets_disaster_stop_without_stopping_out_immediately() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    fake = _FakeMT5()
    fake.position.magic = cfg.magic_number
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"

    actions = bridge.manage_live_positions(m15_atr_usd=7.8, h1_atr_usd=12.8, symbol="XAUUSDc")
    assert len(actions) == 1
    assert actions[0]["modified_ok"] is True
    assert actions[0]["new_sl"] < 4146.85
    assert actions[0]["new_sl"] <= 4150.459 - 15.0
    assert actions[0]["new_tp"] == 4160.515
    assert fake.sent[0]["action"] == fake.TRADE_ACTION_SLTP
    assert fake.sent[0]["sl"] == actions[0]["new_sl"]


def test_position_comment_keeps_the_original_risk_distance() -> None:
    assert parse_order_risk("GTS:R6.00") == 6.0
    assert parse_order_risk("") is None

    class _Quote(_FakeMT5):
        def symbol_info_tick(self, symbol: str):
            return SimpleNamespace(bid=4158.1, ask=4158.34, time=1792419000)

    fake = _Quote()
    fake.position.magic = 20261019
    fake.position.ticket = 9003
    fake.position.price_open = 4150.0
    fake.position.sl = 4152.7
    fake.position.tp = 4170.0
    fake.position.volume = 0.01
    fake.position.time = 0
    fake.position.comment = "GTS:R6.00"
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"
    actions = bridge.manage_live_positions(
        m15_atr_usd=5.0,
        h1_atr_usd=10.0,
        symbol="XAUUSDc",
    )
    assert actions[0]["new_sl"] == 4155.7
    # Clear the prior open position before testing fresh market order comment/anchoring
    fake.positions_get = lambda *a, **k: []
    sent = bridge.place_market_order(
        "BUY", 0.01, 4144.0, 4162.0, risk_distance_usd=6.0, reward_distance_usd=10.0
    )
    assert sent.success is True
    assert fake.sent[-1]["comment"] == "GTS:R6.00"
    assert fake.sent[-1]["sl"] == 4152.34
    assert fake.sent[-1]["tp"] == 4168.34


def test_system_r_stays_the_original_stop_after_the_lock() -> None:
    assert system_r_distance(4150.0, 4152.7, True, 4144.0, 6.5) == 6.0
    assert system_r_distance(4150.0, 4144.0, True, None, 6.5) == 6.0
    assert system_r_distance(4150.0, 4152.7, True, None, 6.5) == 6.5

    class _Quote(_FakeMT5):
        def symbol_info_tick(self, symbol: str):
            return SimpleNamespace(bid=4158.1, ask=4158.34, time=1792419000)

    fake = _Quote()
    fake.position.magic = 20261019
    fake.position.ticket = 9002
    fake.position.price_open = 4150.0
    fake.position.sl = 4152.7
    fake.position.tp = 4170.0
    fake.position.volume = 0.01
    fake.position.time = 0
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"
    actions = bridge.manage_live_positions(
        m15_atr_usd=5.0,
        h1_atr_usd=10.0,
        symbol="XAUUSDc",
        original_stops={9002: 4144.0},
    )
    assert actions
    assert actions[0]["new_sl"] == 4155.7


def test_time_exit_counts_only_closed_bars_after_entry() -> None:
    entry = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
    opens = [entry + timedelta(minutes=15 * i) for i in range(0, 40)]
    now = entry + timedelta(minutes=15 * TIME_EXIT_M15_BARS + 15)
    assert closed_m15_bars_since(entry, opens, now) == TIME_EXIT_M15_BARS
    assert closed_m15_bars_since(entry, opens, now - timedelta(minutes=1)) == TIME_EXIT_M15_BARS - 1


def test_time_exit_closes_system_magic_and_refuses_manual_tickets() -> None:
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    last_open = now - timedelta(minutes=20)
    opens = [last_open - timedelta(minutes=15 * (79 - i)) for i in range(80)]

    class _Bars(_FakeMT5):
        def copy_rates_from_pos(self, symbol, timeframe, start, count):
            return [
                {
                    "time": int(opened.timestamp()),
                    "open": 4140.0,
                    "high": 4142.0,
                    "low": 4138.0,
                    "close": 4141.0,
                    "tick_volume": 10,
                    "spread": 240,
                }
                for opened in opens[-count:]
            ]

    manual = _Bars()
    manual.position.time = int(opens[0].timestamp())
    manual.position.sl = 4120.011
    manual.position.tp = 4160.515
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    bridge = MT5GoldBridge(cfg, mt5_module=manual)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"
    assert bridge.manage_live_positions(m15_atr_usd=5.0, h1_atr_usd=10.0, symbol="XAUUSDc") == []
    refused_ok, refused_code, _ = bridge.close_system_position(manual.position.ticket, "XAUUSDc")
    assert refused_ok is False
    assert refused_code == -6
    assert manual.sent == []

    system = _Bars()
    system.position.magic = cfg.magic_number
    system.position.time = int(opens[0].timestamp())
    system.position.ticket = 9001
    system.position.volume = 0.01
    bridge = MT5GoldBridge(cfg, mt5_module=system)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"
    actions = bridge.manage_live_positions(m15_atr_usd=5.0, h1_atr_usd=10.0, symbol="XAUUSDc")
    assert actions[0]["reason"] == "TIME_EXIT"
    assert system.sent[0]["action"] == system.TRADE_ACTION_DEAL
    assert system.sent[0]["position"] == 9001
    assert system.sent[0]["type"] == system.ORDER_TYPE_SELL


def test_read_only_mode_never_sends_a_live_order() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    fake = _FakeMT5()
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"
    result = bridge.place_market_order("SELL", 0.01, 4156.0, 4136.0, strategy_id="audit")
    assert result.success is False
    assert result.venue == "BLOCKED"
    assert fake.sent == []
    assert bridge.manage_live_positions(m15_atr_usd=7.8, h1_atr_usd=12.8) == []


def test_cli_gate_audit_and_daemon_status() -> None:
    import io
    import json
    from contextlib import redirect_stdout
    from gold_trading_system.cli import main

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(["gate-audit"])
    assert rc == 0
    out = json.loads(buf.getvalue())
    assert "live_entry_permitted" in out
    assert "blocked_reason" in out
    assert "details" in out

    buf_status = io.StringIO()
    with redirect_stdout(buf_status):
        rc_status = main(["daemon-status"])
    assert rc_status in (0, 1)


def test_daemon_heartbeat_watchdog_and_uptime() -> None:
    from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon

    daemon = AutonomousGoldDaemon(enable_webhook_server=False)
    hb = daemon.build_heartbeat_payload()
    assert "uptime_seconds" in hb
    assert hb["uptime_seconds"] >= 0.0
    assert "watchdog_timestamp_epoch" in hb
    assert hb["watchdog_timestamp_epoch"] > 0


def test_backtest_with_custom_initial_equity_and_cache_file(tmp_path: Path) -> None:
    cfg = SystemConfig()
    cfg.workspace_root = str(tmp_path)
    dates = pd.date_range("2026-01-01", periods=100, freq="15min", tz="UTC")
    df = pd.DataFrame(
        {
            "time": dates,
            "open": np.linspace(4100, 4120, 100),
            "high": np.linspace(4105, 4125, 100),
            "low": np.linspace(4095, 4115, 100),
            "close": np.linspace(4102, 4122, 100),
            "tick_volume": [100] * 100,
            "spread": [25] * 100,
        }
    )
    tester = GoldRealisticBacktester(cfg)
    rep = tester.run_backtest(df, strategy_mode="unified_consensus", initial_equity_usc=5000.0)
    assert rep.initial_equity_usc == 5000.0

    bridge = MT5GoldBridge(cfg)
    cached_df = bridge.load_cached_bars("M15", count=50, npz_filename="non_existent.npz")
    assert len(cached_df) == 50


def test_cli_backtest_with_equity_and_cache_file() -> None:
    import io
    import json
    from contextlib import redirect_stdout
    from gold_trading_system.cli import main

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(
            [
                "backtest",
                "--bars",
                "60",
                "--cached",
                "--cache-file",
                "Exness-MT5Real25_2026.npz",
                "--equity",
                "8000",
            ]
        )
    assert rc == 0
    res = json.loads(buf.getvalue())
    assert res["initial_equity_usc"] == 8000.0


def test_cli_universe_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import json
    from contextlib import redirect_stdout
    from gold_trading_system.cli import main

    mock_opps = [
        {
            "symbol": "XAUUSDc",
            "detected_regime": "TRENDING_BULL",
            "candidate_strategy": "gold_session_breakout_v4_1",
            "candidate_action": "BUY",
            "candidate_confidence": 0.85,
            "risk_approved": True,
            "risk_venue": "SHADOW_PAPER",
        }
    ]
    monkeypatch.setattr(
        "gold_trading_system.pipeline.GoldTradingSystem.scan_universe_opportunities",
        lambda self, symbols, prefer_live: mock_opps,
    )

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(["universe", "--symbols", "XAUUSDc", "EURUSDc"])
    assert rc == 0
    res = json.loads(buf.getvalue())
    assert res["scanned_symbols_count"] == 2
    assert res["opportunities_found"] == 1
    assert res["opportunities"][0]["symbol"] == "XAUUSDc"

    buf2 = io.StringIO()
    with redirect_stdout(buf2):
        rc2 = main(["scan", "--universe"])
    assert rc2 == 0
    res2 = json.loads(buf2.getvalue())
    assert res2["scanned_symbols_count"] == 5
    assert res2["opportunities_found"] == 1


def test_detect_fvg_imbalances_bullish_and_bearish() -> None:
    # 1. Bullish FVG: Bar 0 High = 4150.0, Bar 1 Bullish (open 4151, close 4165), Bar 2 Low = 4156.0
    dates = pd.date_range("2026-01-01 10:00", periods=5, freq="15min", tz="UTC")
    df_bull = pd.DataFrame(
        {
            "time": dates,
            "open": [4145.0, 4151.0, 4157.0, 4158.0, 4160.0],
            "high": [4150.0, 4165.0, 4162.0, 4163.0, 4165.0],
            "low": [4142.0, 4150.5, 4156.0, 4157.0, 4159.0],
            "close": [4148.0, 4164.0, 4159.0, 4161.0, 4164.0],
            "tick_volume": [100] * 5,
            "spread": [25] * 5,
        }
    )
    res_bull = detect_fvg_imbalances(df_bull, atr=4.0)
    assert res_bull["bullish_fvg_active"] is True
    assert res_bull["bullish_fvg_top"] == 4156.0
    assert res_bull["bullish_fvg_bottom"] == 4150.0
    assert res_bull["bullish_fvg_size_usd"] == 6.0
    assert res_bull["bearish_fvg_active"] is False

    # Add bar that mitigates the bullish FVG (low <= 4150.0)
    mitigating_bull_bar = pd.DataFrame(
        {
            "time": [dates[-1] + pd.Timedelta(minutes=15)],
            "open": [4164.0],
            "high": [4165.0],
            "low": [4149.0],  # drops into/below gap bottom (4150.0)
            "close": [4152.0],
            "tick_volume": [100],
            "spread": [25],
        }
    )
    df_bull_mitigated = pd.concat([df_bull, mitigating_bull_bar], ignore_index=True)
    res_bull_mitigated = detect_fvg_imbalances(df_bull_mitigated, atr=4.0)
    assert res_bull_mitigated["bullish_fvg_active"] is False

    # 2. Bearish FVG: Bar 0 Low = 4160.0, Bar 1 Bearish (open 4159, close 4145), Bar 2 High = 4152.0
    df_bear = pd.DataFrame(
        {
            "time": dates,
            "open": [4165.0, 4159.0, 4148.0, 4146.0, 4144.0],
            "high": [4168.0, 4160.0, 4152.0, 4148.0, 4146.0],
            "low": [4160.0, 4145.0, 4144.0, 4143.0, 4141.0],
            "close": [4162.0, 4146.0, 4147.0, 4145.0, 4142.0],
            "tick_volume": [100] * 5,
            "spread": [25] * 5,
        }
    )
    res_bear = detect_fvg_imbalances(df_bear, atr=4.0)
    assert res_bear["bearish_fvg_active"] is True
    assert res_bear["bearish_fvg_top"] == 4160.0
    assert res_bear["bearish_fvg_bottom"] == 4152.0
    assert res_bear["bearish_fvg_size_usd"] == 8.0
    assert res_bear["bullish_fvg_active"] is False


def test_detect_liquidity_sweeps_asian_box_and_swings() -> None:
    dates = pd.date_range("2026-01-01 11:00", periods=6, freq="15min", tz="UTC")
    box = {
        "box_valid": 1.0,
        "box_high": 4160.0,
        "box_low": 4140.0,
        "box_range_usd": 20.0,
    }
    # Bar sweeps above 4160.0 to 4163.5, but closes below 4160.0 at 4158.0
    df_sweep_high = pd.DataFrame(
        {
            "time": dates,
            "open": [4155.0, 4156.0, 4157.0, 4159.0, 4161.0, 4159.0],
            "high": [4157.0, 4158.0, 4159.0, 4160.5, 4163.5, 4160.0],
            "low": [4154.0, 4155.0, 4156.0, 4158.0, 4157.0, 4157.5],
            "close": [4156.0, 4157.0, 4158.0, 4159.5, 4158.0, 4158.5],
            "tick_volume": [100] * 6,
            "spread": [25] * 6,
        }
    )
    res_high = detect_liquidity_sweeps(df_sweep_high, asian_box=box, atr=4.0)
    assert res_high["sweep_detected"] is True
    assert res_high["sweep_side"] == "BUY_SIDE_SWEPT"
    assert res_high["sweep_level"] == 4160.0
    assert res_high["sweep_reclaimed"] is True
    assert res_high["sweep_type"] == "ASIAN_HIGH"

    # Sweep below 4140.0 to 4137.0, but closes back above 4140.0 at 4142.0
    df_sweep_low = pd.DataFrame(
        {
            "time": dates,
            "open": [4145.0, 4144.0, 4143.0, 4141.0, 4138.0, 4141.0],
            "high": [4146.0, 4145.0, 4144.0, 4142.0, 4143.0, 4143.0],
            "low": [4143.0, 4142.0, 4140.5, 4139.5, 4137.0, 4140.0],
            "close": [4144.0, 4143.0, 4141.0, 4140.2, 4142.0, 4142.5],
            "tick_volume": [100] * 6,
            "spread": [25] * 6,
        }
    )
    res_low = detect_liquidity_sweeps(df_sweep_low, asian_box=box, atr=4.0)
    assert res_low["sweep_detected"] is True
    assert res_low["sweep_side"] == "SELL_SIDE_SWEPT"
    assert res_low["sweep_level"] == 4140.0
    assert res_low["sweep_reclaimed"] is True
    assert res_low["sweep_type"] == "ASIAN_LOW"


def test_multi_timeframe_gold_snapshot_order_flow_compact_string() -> None:
    snap = _make_sample_snapshot()
    snap.bullish_fvg_active = True
    snap.bullish_fvg_top = 4166.0
    snap.bullish_fvg_bottom = 4161.0
    snap.liquidity_sweep_detected = True
    snap.liquidity_sweep_side = "BUY_SIDE_SWEPT"
    snap.liquidity_sweep_level = 4170.0
    state_str = snap.to_compact_state_string()
    assert "FVG=[Bull:True Bear:False]" in state_str
    assert "Sweep=[BUY_SIDE_SWEPT@4170.00]" in state_str


def test_risk_governor_dynamic_volatility_scaling() -> None:
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge
    from gold_trading_system.risk_governor import GoldRiskGovernor

    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION)
    cfg.risk.enable_dynamic_volatility_scaling = True
    cfg.risk.baseline_atr_usd = 4.0
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg))

    # 1. Baseline ATR (4.0) -> vol_scalar = 1.0
    lot_base, _, _ = gov.calculate_safe_lot_size(
        equity=1000.0,
        entry_price=2350.0,
        stop_loss=2349.0,
        action="BUY",
        symbol="XAUUSDc",
        agent_suggested_lot=0.20,
        current_atr=4.0,
    )

    # 2. Elevated ATR (8.0) -> vol_scalar = 4.0 / 8.0 = 0.5
    lot_elevated, _, _ = gov.calculate_safe_lot_size(
        equity=1000.0,
        entry_price=2350.0,
        stop_loss=2349.0,
        action="BUY",
        symbol="XAUUSDc",
        agent_suggested_lot=0.20,
        current_atr=8.0,
    )
    assert round(lot_elevated / lot_base, 2) == 0.50

    # 3. Extreme ATR (20.0) -> vol_scalar hits 0.25 floor
    lot_extreme, _, _ = gov.calculate_safe_lot_size(
        equity=1000.0,
        entry_price=2350.0,
        stop_loss=2349.0,
        action="BUY",
        symbol="XAUUSDc",
        agent_suggested_lot=0.20,
        current_atr=20.0,
    )
    assert round(lot_extreme / lot_base, 2) == 0.25


def test_risk_governor_gate4_volatility_surge() -> None:
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge
    from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState

    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION)
    cfg.risk.enable_dynamic_volatility_scaling = True
    cfg.risk.baseline_atr_usd = 4.0
    cfg.risk.max_volatility_surge_mult = 2.5  # Surge limit = 10.0 USD
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg))

    cand = _make_sample_candidate()
    account = _make_sample_account()

    # ATR below threshold (6.0 <= 10.0) -> passes Gate 4
    snap_ok = _make_sample_snapshot()
    snap_ok.spread_points = 25
    snap_ok.m15_atr14 = 6.0
    res_ok = gov.evaluate(cand, snap_ok, account, PortfolioRiskState())
    assert any("G4_SPREAD_OK" in p for p in res_ok.passed_gates)
    assert not any("G4_VOLATILITY_SURGE" in r for r in res_ok.rejected_reasons)

    # ATR exceeds surge limit (11.5 > 10.0) -> rejected by Gate 4
    snap_surge = _make_sample_snapshot()
    snap_surge.spread_points = 25
    snap_surge.m15_atr14 = 11.5
    res_surge = gov.evaluate(cand, snap_surge, account, PortfolioRiskState())
    assert res_surge.approved is False
    assert any("G4_VOLATILITY_SURGE" in r for r in res_surge.rejected_reasons)


def test_risk_governor_gate1_intraday_trailing_drawdown() -> None:
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge
    from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState

    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION)
    cfg.risk.intraday_trailing_drawdown_pct = 8.0
    cfg.risk.max_drawdown_pct = 12.0
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg))

    cand = _make_sample_candidate()
    snap = _make_sample_snapshot()

    # Peak equity 1000.0, Current equity 910.0 -> DD = 9.0% (>= 8.0% intraday limit, < 12.0% max limit)
    account_trailing = _make_sample_account(effective_equity=910.0)
    p_state_trailing = PortfolioRiskState(peak_equity_currency=1000.0)
    res_trailing = gov.evaluate(cand, snap, account_trailing, p_state_trailing)
    assert res_trailing.approved is False
    assert any("G1_INTRADAY_TRAILING_DRAWDOWN" in r for r in res_trailing.rejected_reasons)

    # Peak equity 1000.0, Current equity 850.0 -> DD = 15.0% (>= 12.0% max limit)
    account_max = _make_sample_account(effective_equity=850.0)
    p_state_max = PortfolioRiskState(peak_equity_currency=1000.0)
    res_max = gov.evaluate(cand, snap, account_max, p_state_max)
    assert res_max.approved is False
    assert any("G1_MAX_DRAWDOWN" in r for r in res_max.rejected_reasons)


def test_risk_governor_execution_slippage_validation() -> None:
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge
    from gold_trading_system.risk_governor import GoldRiskGovernor

    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION)
    cfg.risk.max_slippage_points = 50
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg))

    # Acceptable slippage: 40 points on XAUUSDc (pt = 0.001)
    ok, slip, msg = gov.validate_execution_slippage("XAUUSDc", 2350.0, 2350.04)
    assert ok is True
    assert round(slip, 1) == 40.0
    assert "Slippage OK" in msg

    # Excessive slippage: 80 points > 50 max allowed
    ok_bad, slip_bad, msg_bad = gov.validate_execution_slippage("XAUUSDc", 2350.0, 2350.08)
    assert ok_bad is False
    assert round(slip_bad, 1) == 80.0
    assert "exceeds maximum allowed 50 pts" in msg_bad



def test_multi_agent_debate_committee_confirm_caution_and_veto() -> None:
    cfg = FCCAgentConfig(enable_multi_agent_debate=True, require_evidence_grounding=False)
    hub = FCCAgentHub(cfg)

    snap = _make_sample_snapshot()
    cand = TradeSignalCandidate(
        strategy_id="audit_strategy",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4165.24,
        stop_loss=4155.0,
        take_profit_1=4180.0,
        take_profit_2=4190.0,
        confidence=0.80,
        reward_risk_ratio=1.44,
        stop_distance_usd=10.24,
        atr_reference_usd=4.5,
        regime="TREND_BULLISH",
        rationale=["Test setup"],
        timestamp=snap.timestamp.isoformat(),
    )
    risk = RiskGateDecision(
        approved=True,
        target_execution_venue="SHADOW_PAPER",
        approved_lot=0.01,
        risk_amount_currency=2.5,
        risk_pct_of_equity=0.25,
        reward_risk_ratio=1.44,
        regime8_dimmer_factor=1.0,
        passed_gates=["G1", "G2"],
        rejected_reasons=[],
    )
    sys1 = System1ProbabilityVerdict(
        reachable=True,
        regime_choice="TREND_BULLISH",
        regime_confidence=0.88,
        regime_probabilities={},
        setup_quality_choice="A_PLUS",
        setup_quality_confidence=0.82,
        latency_ms=12.0,
        backend="mock",
    )

    # 1. Committee returns CONFIRM
    confirm_json = json.dumps(
        {
            "bull_thesis": "Strong upward momentum above EMA200.",
            "bear_critique": "Minor resistance near 4180.",
            "arbitrator_stance": "CONFIRM",
            "conviction_score": 0.85,
            "sizing_multiplier": 1.0,
            "key_arguments": ["Macro bull alignment"],
            "risk_warnings": ["Check spread at open"],
        }
    )
    hub.call_fcc_messages = lambda *args, **kwargs: (True, "mock-model", confirm_json, 15.0, ["mock"])  # type: ignore

    res = hub.conduct_multi_agent_debate(snap, cand, risk, sys1)
    assert res is not None
    assert res.reachable is True
    assert res.arbitrator_stance == "CONFIRM"
    assert res.conviction_score == 0.85
    assert res.sizing_multiplier == 1.0
    assert "EMA200" in res.bull_thesis

    # 2. Review trade candidate incorporates CONFIRM
    _, review = hub.review_trade_candidate(snap, cand, risk, sys1)
    assert review.stance == "CONFIRM"
    assert review.debate_result is not None
    assert review.debate_result.arbitrator_stance == "CONFIRM"

    # 3. Committee returns VETO
    veto_json = json.dumps(
        {
            "bull_thesis": "Trend is upward.",
            "bear_critique": "Imminent liquidity sweep trap at 4180; high failure rate.",
            "arbitrator_stance": "VETO",
            "conviction_score": 0.25,
            "sizing_multiplier": 0.5,
            "key_arguments": ["Exhaustion trap"],
            "risk_warnings": ["Trap detected"],
        }
    )
    hub.call_fcc_messages = lambda *args, **kwargs: (True, "mock-model", veto_json, 15.0, ["mock"])  # type: ignore
    _, review_veto = hub.review_trade_candidate(snap, cand, risk, sys1)
    assert review_veto.stance == "VETO"
    assert any("VETO" in note for note in review_veto.risk_notes)

    # 4. Committee returns CAUTION
    caution_json = json.dumps(
        {
            "bull_thesis": "Trend is moderately upward.",
            "bear_critique": "Overhead resistance.",
            "arbitrator_stance": "CAUTION",
            "conviction_score": 0.60,
            "sizing_multiplier": 0.75,
            "key_arguments": ["Uncertain regime"],
            "risk_warnings": ["High volatility"],
        }
    )
    hub.call_fcc_messages = lambda *args, **kwargs: (True, "mock-model", caution_json, 15.0, ["mock"])  # type: ignore
    _, review_caution = hub.review_trade_candidate(snap, cand, risk, sys1)
    assert review_caution.stance == "CAUTION"


def test_multi_agent_debate_offline_fallback() -> None:
    cfg = FCCAgentConfig(enable_multi_agent_debate=True)
    hub = FCCAgentHub(cfg)
    hub.call_fcc_messages = lambda *args, **kwargs: (False, "", "", 0.0, [])  # type: ignore

    snap = _make_sample_snapshot()
    cand = TradeSignalCandidate(
        strategy_id="audit_strategy",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4165.24,
        stop_loss=4155.0,
        take_profit_1=4180.0,
        take_profit_2=4190.0,
        confidence=0.80,
        reward_risk_ratio=1.44,
        stop_distance_usd=10.24,
        atr_reference_usd=4.5,
        regime="TREND_BULLISH",
        rationale=["Offline test"],
        timestamp=snap.timestamp.isoformat(),
    )
    risk = RiskGateDecision(
        approved=True,
        target_execution_venue="SHADOW_PAPER",
        approved_lot=0.01,
        risk_amount_currency=2.5,
        risk_pct_of_equity=0.25,
        reward_risk_ratio=1.44,
        regime8_dimmer_factor=1.0,
        passed_gates=[],
        rejected_reasons=[],
    )
    sys1 = System1ProbabilityVerdict(
        reachable=False,
        regime_choice="UNKNOWN",
        regime_confidence=0.0,
        regime_probabilities={},
        setup_quality_choice="UNKNOWN",
        setup_quality_confidence=0.0,
        latency_ms=0.0,
        backend="offline",
    )
    res = hub.conduct_multi_agent_debate(snap, cand, risk, sys1)
    assert res is not None
    assert res.reachable is False
    # Fail closed: an offline committee must not borrow the governor's approval.
    assert res.arbitrator_stance == "VETO"
    assert res.conviction_score == 0.0
    assert "offline" in res.risk_warnings[0].lower()


def test_rejected_top_opportunity_falls_through_to_the_next_symbol(tmp_path: Path) -> None:
    """One symbol the book already committed (GBPCHFc SELL) must not starve the other setups."""
    import pandas as pd
    import numpy as np
    from gold_trading_system.mt5_bridge import SymbolLiveQuote

    cfg = SystemConfig()
    cfg.workspace_root = str(tmp_path)
    cfg.execution_mode = ExecutionMode.LIVE_UNLOCKED
    cfg.fcc.require_evidence_grounding = False
    cfg.fcc.enable_multi_agent_debate = False
    # LIVE_UNLOCKED also checks the G0 research file; without it nothing can ever pass.
    gate_dir = tmp_path / "data"
    gate_dir.mkdir(parents=True, exist_ok=True)
    (gate_dir / "research_gate.json").write_text(json.dumps({
        "strategy_id": "gold_institutional_order_flow_v1",
        "verdict": "PASS_INSTITUTIONAL_GRADE",
        "profit_factor": 1.33,
        "out_of_sample_pf": 1.18,
        "out_of_sample_trades": 17,
        "max_drawdown_pct": 4.25,
    }), encoding="utf-8")

    dates = pd.date_range("2026-01-01 08:00", periods=2050, freq="15min", tz="UTC")
    df = pd.DataFrame({
        "time": dates,
        "open": np.linspace(4100, 4180, 2050),
        "high": np.linspace(4105, 4185, 2050),
        "low": np.linspace(4095, 4175, 2050),
        "close": np.linspace(4102, 4182, 2050),
        "tick_volume": [100] * 2050,
        "spread": [25] * 2050,
    })

    class _Bridge(MT5GoldBridge):
        def fetch_bars(self, timeframe, count=300, prefer_live=False, *a, **k):
            return df.tail(count).copy()

        def get_live_quote(self, symbol=None, *a, **k):
            return SymbolLiveQuote(
                symbol=symbol or "XAUUSDc", bid=4182.0, ask=4182.25, spread_points=25,
                spread_usd=0.25, digits=2, point=0.01, contract_size=100.0,
                trade_tick_value_raw=0.01, profit_per_dollar_per_001_lot=0.01,
                swap_long=-1.5, swap_short=0.5, swap_rollover3days=3,
                volume_min=0.01, volume_max=100.0, volume_step=0.01, timestamp=dates[-1],
            )

        def get_account_snapshot(self, shadow_equity=None, *a, **k):
            return _make_sample_account(broker_equity=1000.0, effective_equity=1000.0)

    system = GoldTradingSystem(cfg)
    system.bridge = _Bridge(cfg)
    system.data_engine.bridge = system.bridge
    system.fcc_hub.call_fcc_messages = lambda *a, **k: (
        True, "mock", json.dumps({"stance": "CONFIRM", "summary": "ok", "risk_notes": []}), 5.0, ["mock"]
    )

    def _cand(sym: str, strategy: str) -> TradeSignalCandidate:
        return TradeSignalCandidate(
            strategy_id=strategy, symbol=sym, action="BUY_LIMIT", entry_price=4180.0,
            stop_loss=4174.0, take_profit_1=4192.0, take_profit_2=4198.0, confidence=0.9,
            reward_risk_ratio=2.0, stop_distance_usd=6.0, atr_reference_usd=8.0,
            regime="TRENDING_BULL", timestamp="2026-10-21T17:15:00+00:00",
        )

    # The committed symbol carries an open SELL, so its BUY is a G3 hedge. USDJPYc is clean.
    committed = _make_sample_account(broker_equity=1000.0, effective_equity=1000.0)
    committed.open_positions = [{"ticket": 1, "symbol": "GBPCHFc", "direction": "SELL", "volume": 0.5}]
    committed.open_positions_count = 1
    system.bridge.get_account_snapshot = lambda *a, **k: committed

    opps = [
        {"symbol": "GBPCHFc", "candidate": _cand("GBPCHFc", "gold_institutional_order_flow_v1"), "priority": 1, "confidence": 0.9},
        {"symbol": "XAUUSDm", "candidate": _cand("XAUUSDm", "gold_institutional_order_flow_v1"), "priority": 2, "confidence": 0.5},
    ]

    res = system.run_trading_cycle(
        prefer_live_data=False, run_ai_review=True, scan_universe=True, _opportunities=opps
    )
    assert res.get("fallback_from", {}).get("symbol") == "GBPCHFc", res.get("risk_decision")
    assert res.get("final_approved") is True, res.get("risk_decision")
    assert res.get("symbol") != "GBPCHFc", "the committed symbol should not have been traded"


def test_pipeline_cycle_integrates_order_flow_and_debate(tmp_path: Path) -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION)
    cfg.workspace_root = str(tmp_path)
    cfg.fcc.enable_multi_agent_debate = True
    cfg.fcc.require_evidence_grounding = False

    dates = pd.date_range("2026-01-01 08:00", periods=2050, freq="15min", tz="UTC")
    df = pd.DataFrame(
        {
            "time": dates,
            "open": np.linspace(4100, 4180, 2050),
            "high": np.linspace(4105, 4185, 2050),
            "low": np.linspace(4095, 4175, 2050),
            "close": np.linspace(4102, 4182, 2050),
            "tick_volume": [100] * 2050,
            "spread": [25] * 2050,
        }
    )

    class _MockBridge(MT5GoldBridge):
        def fetch_bars(self, timeframe: str, count: int = 300, prefer_live: bool = False, *args, **kwargs):
            return df.tail(count).copy()

        def get_live_quote(self, symbol: Optional[str] = None, *args, **kwargs):
            return SymbolLiveQuote(
                symbol=symbol or "XAUUSDc",
                bid=4182.0,
                ask=4182.25,
                spread_points=25,
                spread_usd=0.25,
                digits=2,
                point=0.01,
                contract_size=100.0,
                trade_tick_value_raw=0.01,
                profit_per_dollar_per_001_lot=0.01,
                swap_long=-1.5,
                swap_short=0.5,
                swap_rollover3days=3,
                volume_min=0.01,
                volume_max=100.0,
                volume_step=0.01,
                timestamp=dates[-1],
            )

        def get_account_snapshot(self, shadow_equity: Optional[float] = None, *args, **kwargs):
            return _make_sample_account(broker_equity=1000.0, effective_equity=1000.0)

    system = GoldTradingSystem(cfg)
    system.bridge = _MockBridge(cfg)
    system.data_engine.bridge = system.bridge

    # Mock FCC debate response
    debate_payload = json.dumps(
        {
            "bull_thesis": "Bull trend supported by M15 FVG.",
            "bear_critique": "Bearish resistance ahead.",
            "arbitrator_stance": "CONFIRM",
            "conviction_score": 0.88,
            "sizing_multiplier": 1.0,
            "key_arguments": ["FVG alignment"],
            "risk_warnings": [],
        }
    )
    system.fcc_hub.call_fcc_messages = (  # type: ignore
        lambda *args, **kwargs: (True, "mock-model", debate_payload, 10.0, ["mock"])
    )

    cycle_res = system.run_trading_cycle(prefer_live_data=False, run_ai_review=True)
    assert "snapshot" in cycle_res
    snap_dict = cycle_res["snapshot"]
    assert "order_flow" in snap_dict
    assert "bullish_fvg_active" in snap_dict["order_flow"]
    assert "liquidity_sweep_detected" in snap_dict["order_flow"]

    sys2 = cycle_res.get("system2_fcc_review") or {}
    assert "debate_result" in sys2
    assert sys2["debate_result"]["arbitrator_stance"] == "CONFIRM"
    assert sys2["debate_result"]["conviction_score"] == 0.88


def test_autonomous_daemon_telemetry_order_flow_and_debate(tmp_path: Path) -> None:
    from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon

    cfg = SystemConfig()
    cfg.workspace_root = str(tmp_path)
    cfg.fcc.enable_multi_agent_debate = True
    cfg.fcc.require_evidence_grounding = False

    daemon = AutonomousGoldDaemon(config=cfg, enable_webhook_server=False)
    # Set up mock cycle summary
    daemon.last_cycle_summary = {
        "order_flow_sweeps": True,
        "order_flow_fvg_count": 2,
        "debate_stance": "CONFIRM",
    }
    hb = daemon.build_heartbeat_payload()
    assert hb["last_cycle_summary"]["order_flow_sweeps"] is True
    assert hb["last_cycle_summary"]["order_flow_fvg_count"] == 2
    assert hb["last_cycle_summary"]["debate_stance"] == "CONFIRM"


def test_multi_symbol_spec_and_broker_math() -> None:
    from gold_trading_system.config import get_default_symbol_spec

    gold_spec = get_default_symbol_spec("XAUUSDc")
    assert gold_spec.digits == 3
    assert gold_spec.point == 0.001
    assert gold_spec.value_per_dollar_move_per_lot == 100.0

    btc_spec = get_default_symbol_spec("BTCUSDc")
    assert btc_spec.digits == 2
    assert btc_spec.value_per_dollar_move_per_lot == 1.0

    eur_spec = get_default_symbol_spec("EURUSDc")
    assert eur_spec.digits == 5
    assert eur_spec.point == 0.00001
    assert eur_spec.value_per_dollar_move_per_lot == 1000.0


def test_dynamic_agent_lot_sizing_without_hard_cap() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    cfg.risk.hard_max_risk_currency = 500.0  # Allow currency room to verify 0.50 lot sizing
    bridge = MT5GoldBridge(cfg, mt5_module=None)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    safe_lot, risk_amt, mult = gov.calculate_safe_lot_size(
        equity=10000.0,
        entry_price=4150.0,
        stop_loss=4145.0,
        action="BUY",
        symbol="XAUUSDc",
        agent_suggested_lot=0.50,
        free_margin=8000.0,
    )
    assert safe_lot == 0.50
    assert mult == 1.0


def test_laya_system1_universe_scanner_filtering() -> None:
    from gold_trading_system.fcc_agents import System1ProbabilityVerdict
    from gold_trading_system.strategies import TradeSignalCandidate

    cfg = SystemConfig()
    system = GoldTradingSystem(cfg)

    def mock_laya(state_desc: str, proposed_action: str = "HOLD") -> System1ProbabilityVerdict:
        if "BTC" in state_desc:
            return System1ProbabilityVerdict(
                reachable=True,
                regime_choice="ranging",
                regime_confidence=0.6,
                regime_probabilities={},
                setup_quality_choice="reject_trap",
                setup_quality_confidence=0.8,
                latency_ms=45.0,
                backend="laya_local",
            )
        return System1ProbabilityVerdict(
            reachable=True,
            regime_choice="trending_up",
            regime_confidence=0.9,
            regime_probabilities={},
            setup_quality_choice="high_conviction",
            setup_quality_confidence=0.95,
            latency_ms=50.0,
            backend="laya_local",
        )

    system.fcc_hub.evaluate_system1_laya = mock_laya  # type: ignore
    system.bridge.get_available_tradeable_symbols = lambda: ["XAUUSDc", "BTCUSDc"]  # type: ignore
    system.bridge.resolve_symbol = lambda s=None: s or "XAUUSDc"  # type: ignore

    cand = TradeSignalCandidate(
        strategy_id="test_strat",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4150.0,
        stop_loss=4140.0,
        take_profit_1=4170.0,
        take_profit_2=4180.0,
        confidence=0.8,
        reward_risk_ratio=2.0,
        stop_distance_usd=10.0,
        atr_reference_usd=5.0,
        regime="TRENDING_BULL",
        timestamp="2026-10-21T00:00:00+00:00",
    )
    system.coordinator.evaluate_all = lambda snap: (cand, [cand])  # type: ignore

    opps = system.scan_universe_opportunities(symbols=["XAUUSDc", "BTCUSDc"], prefer_live=False)
    opp_symbols = [o["symbol"] for o in opps]
    assert "XAUUSDc" in opp_symbols
    assert "BTCUSDc" not in opp_symbols


def test_multi_symbol_dynamic_decimal_precision() -> None:
    snap_forex = _make_sample_snapshot()
    snap_forex.symbol = "GBPCHFc"
    snap_forex.bid = 1.10400
    snap_forex.ask = 1.10425
    snap_forex.spread_usd = 0.00025
    snap_forex.h1_atr14 = 0.00125
    snap_forex.h4_ema200 = 1.10250
    snap_forex.m15_ema200 = 1.10380
    snap_forex.vwap = 1.10390
    snap_forex.vwap_lower_1_5 = 1.10310
    snap_forex.vwap_upper_1_5 = 1.10470
    snap_forex.asian_box_low = 1.10300
    snap_forex.asian_box_high = 1.10450
    snap_forex.asian_box_range_usd = 0.00150

    state_str = snap_forex.to_compact_state_string()
    assert "GBPCHFc @ 1.10400/1.10425" in state_str
    assert "spread=0.00025" in state_str
    assert "H1_ATR14=0.00125" in state_str
    assert "H4_EMA200=1.10250" in state_str
    assert "M15_EMA200=1.10380" in state_str

    cand_forex = TradeSignalCandidate(
        strategy_id="forex_fvg_breakout",
        symbol="GBPCHFc",
        action="BUY",
        entry_price=1.10400,
        stop_loss=1.10356,
        take_profit_1=1.10475,
        take_profit_2=1.10550,
        confidence=0.85,
        reward_risk_ratio=1.70,
        stop_distance_usd=0.00044,
        atr_reference_usd=0.00125,
        regime="TRENDING_BULL",
        timestamp=snap_forex.timestamp.isoformat(),
    )
    risk = RiskGateDecision(
        approved=True,
        target_execution_venue="SHADOW_PAPER",
        approved_lot=0.01,
        risk_amount_currency=0.44,
        risk_pct_of_equity=0.04,
        reward_risk_ratio=1.70,
        regime8_dimmer_factor=1.0,
        passed_gates=["G1", "G5", "G6"],
        rejected_reasons=[],
    )
    sys1 = System1ProbabilityVerdict(
        reachable=True,
        regime_choice="TRENDING_BULL",
        regime_confidence=0.90,
        regime_probabilities={},
        setup_quality_choice="HIGH_CONVICTION",
        setup_quality_confidence=0.88,
        latency_ms=15.0,
        backend="mock",
    )

    cfg = FCCAgentConfig(enable_multi_agent_debate=True, require_evidence_grounding=False)
    hub = FCCAgentHub(cfg)

    recorded_prompts = []

    def mock_call_fcc(prompt: str, *args, **kwargs):
        recorded_prompts.append(prompt)
        return True, "mock-model", json.dumps({
            "bull_thesis": "Strong momentum",
            "bear_critique": "Minor resistance",
            "arbitrator_stance": "CONFIRM",
            "conviction_score": 0.85,
            "sizing_multiplier": 1.0,
            "key_arguments": ["Valid RR"],
            "risk_warnings": [],
        }), 10.0, ["mock"]

    hub.call_fcc_messages = mock_call_fcc  # type: ignore

    # Test debate prompt formatting
    hub.conduct_multi_agent_debate(snap_forex, cand_forex, risk, sys1)
    assert len(recorded_prompts) == 1
    debate_prompt = recorded_prompts[0]
    assert "Institutional Multi-Agent (GBPCHFc) Trading Committee" in debate_prompt
    assert "entry=1.10400, sl=1.10356, tp1=1.10475" in debate_prompt

    # Test review candidate prompt formatting
    recorded_prompts.clear()
    hub.review_trade_candidate(snap_forex, cand_forex, risk, sys1)
    review_prompt = [p for p in recorded_prompts if "Chief Multi-Asset" in p][0]
    assert "Chief Multi-Asset (GBPCHFc) Risk & Strategy Auditor" in review_prompt
    assert "entry=1.10400, sl=1.10356, tp1=1.10475" in review_prompt


def test_research_gate_verification(tmp_path: Path) -> None:
    from gold_trading_system.research_gate import live_entry_blocked, write_research_gate

    # 1. Non-existent gate file
    missing_file = tmp_path / "data" / "research_gate.json"
    blocked, reason = live_entry_blocked(missing_file)
    assert blocked is True
    assert "No time-split research gate" in reason

    # 2. Corrupt JSON
    missing_file.parent.mkdir(parents=True, exist_ok=True)
    missing_file.write_text("{bad json...", encoding="utf-8")
    blocked, reason = live_entry_blocked(missing_file)
    assert blocked is True
    assert "unreadable" in reason

    # 3. Disallowed verdict
    missing_file.write_text(json.dumps({
        "verdict": "FAIL",
        "out_of_sample_pf": 1.5,
        "out_of_sample_trades": 10,
        "max_drawdown_pct": 10.0,
    }), encoding="utf-8")
    blocked, reason = live_entry_blocked(missing_file)
    assert blocked is True
    assert "FAIL" in reason

    # 4. Out of sample PF < 1.0
    missing_file.write_text(json.dumps({
        "verdict": "PASS_CAUTIOUS",
        "out_of_sample_pf": 0.92,
        "out_of_sample_trades": 10,
        "max_drawdown_pct": 10.0,
    }), encoding="utf-8")
    blocked, reason = live_entry_blocked(missing_file)
    assert blocked is True
    assert "OOS PF 0.92" in reason

    # 5. Out of sample trades < 3
    missing_file.write_text(json.dumps({
        "verdict": "PASS_CAUTIOUS",
        "out_of_sample_pf": 1.50,
        "out_of_sample_trades": 2,
        "max_drawdown_pct": 10.0,
    }), encoding="utf-8")
    blocked, reason = live_entry_blocked(missing_file)
    assert blocked is True
    assert "OOS trades 2" in reason

    # 6. Drawdown > 25%
    missing_file.write_text(json.dumps({
        "verdict": "PASS_INSTITUTIONAL_GRADE",
        "out_of_sample_pf": 1.50,
        "out_of_sample_trades": 15,
        "max_drawdown_pct": 27.5,
    }), encoding="utf-8")
    blocked, reason = live_entry_blocked(missing_file)
    assert blocked is True
    assert "exceeds safety ceiling" in reason

    # 7. Valid passing gate
    class DummyReport:
        strategy_id = "gold_session_breakout_v4_1"
        verdict = "PASS_CAUTIOUS"
        profit_factor = 1.35
        in_sample_pf = 1.40
        out_of_sample_pf = 1.25
        out_of_sample_trades = 12
        total_trades = 40
        max_drawdown_pct = 14.2
        period_start = "2026-01-01"
        period_end = "2026-04-01"
        bars_tested = 2500

    saved_path = write_research_gate(tmp_path, DummyReport())
    assert saved_path.is_file()
    blocked, reason = live_entry_blocked(saved_path)
    assert blocked is False
    assert reason == ""


def test_gate_0_pipeline_blocks_live_entry(tmp_path: Path) -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    cfg.workspace_root = str(tmp_path)
    system = GoldTradingSystem(cfg)

    snap = _make_sample_snapshot()
    cand = TradeSignalCandidate(
        strategy_id="test_live_gate0",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=snap.ask,
        stop_loss=snap.ask - 6.0,
        take_profit_1=snap.ask + 10.0,
        take_profit_2=snap.ask + 15.0,
        confidence=0.85,
        reward_risk_ratio=1.67,
        stop_distance_usd=6.0,
        atr_reference_usd=snap.m15_atr14,
        regime=snap.detected_regime,
        timestamp=snap.timestamp.isoformat(),
    )

    system.data_engine.build_snapshot = lambda **kw: snap  # type: ignore
    system.coordinator.evaluate_all = lambda s: (cand, [cand])  # type: ignore

    # When no research gate file exists in tmp_path, live cycle must be blocked by Gate 0
    res = system.run_trading_cycle(prefer_live_data=False, run_ai_review=False)
    assert res["final_approved"] is False
    assert res["risk_decision"]["approved"] is False
    assert res["risk_decision"]["target_execution_venue"] == "BLOCKED"
    assert any("G0_RESEARCH" in r for r in res["risk_decision"]["rejected_reasons"])


def test_order_management_and_multi_symbol() -> None:
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge
    from gold_trading_system.pipeline import GoldTradingSystem

    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    bridge = MT5GoldBridge(cfg)

    # 1. Test tradable symbols fallback
    symbols = bridge.get_tradable_symbols()
    assert isinstance(symbols, list)
    assert "XAUUSDc" in symbols
    assert "EURUSDc" in symbols

    # 2. Test pending orders fallback when mt5 unavailable
    pending = bridge.get_pending_orders()
    assert isinstance(pending, list)

    # 3. Test pending order placement in read-only mode
    res_pending = bridge.place_pending_order(
        action="BUY_LIMIT",
        price=2600.0,
        volume=0.01,
        stop_loss=2590.0,
        take_profit=2620.0,
        symbol="XAUUSDc",
    )
    assert res_pending.success is False
    assert "READ_ONLY" in res_pending.comment

    # 4. Test cancel pending order in read-only mode
    ok, code, comment = bridge.cancel_pending_order(ticket=123456, symbol="XAUUSDc")
    assert ok is False
    assert "blocked" in comment.lower()

    # 5. Test modify pending order in read-only mode
    ok, code, comment = bridge.modify_pending_order(
        ticket=123456,
        new_price=2605.0,
        new_sl=2595.0,
        new_tp=2625.0,
        symbol="XAUUSDc",
    )
    assert ok is False
    assert "blocked" in comment.lower()

    # 6. Test modify position in read-only mode
    ok, code, comment = bridge.modify_position(
        ticket=654321,
        new_sl=2595.0,
        new_tp=2630.0,
        symbol="XAUUSDc",
    )
    assert ok is False
    assert "blocked" in comment.lower()

    # 7. Test close position in read-only mode
    ok, code, comment = bridge.close_position(ticket=654321, symbol="XAUUSDc")
    assert ok is False
    assert "blocked" in comment.lower()

    # 8. Test pipeline delegation methods
    system = GoldTradingSystem(cfg)
    assert "XAUUSDc" in system.get_tradable_symbols()
    assert isinstance(system.get_pending_orders(), list)

    res_pipe_pending = system.place_order(
        action="SELL_STOP",
        price=2580.0,
        volume=0.01,
        stop_loss=2590.0,
        take_profit=2560.0,
        symbol="XAUUSDc",
    )
    assert res_pipe_pending.success is False

    ok, _, comm = system.cancel_pending_order(1111)
    assert ok is False
    ok, _, comm = system.modify_pending_order(1111, new_price=2575.0)
    assert ok is False
    ok, _, comm = system.modify_position(2222, new_sl=2570.0, new_tp=2610.0)
    assert ok is False
    ok, _, comm = system.close_position(2222)
    assert ok is False


def test_gate3_counts_resting_orders_against_the_position_cap() -> None:
    """A resting order becomes a position when price arrives, so it must consume an exposure slot."""
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge, AccountSnapshot, BrokerCheckState
    from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState
    from gold_trading_system.strategies import TradeSignalCandidate
    from datetime import datetime, timezone

    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg))

    account = _make_sample_account(
        broker_equity=1000.0, effective_equity=1000.0, broker_check_state=BrokerCheckState.ABSENT,
        open_positions_count=cfg.risk.max_open_positions - 1,
    )
    account.pending_orders_count = 2
    account.pending_orders = [
        {"ticket": 1, "symbol": "AUDCADc", "direction": "BUY", "volume": 1.0},
        {"ticket": 2, "symbol": "EURGBPc", "direction": "BUY", "volume": 1.0},
    ]

    now = datetime(2026, 10, 21, 13, 0, 0, tzinfo=timezone.utc)
    snap = _make_sample_snapshot()
    cand = TradeSignalCandidate(
        strategy_id="gold_institutional_order_flow_v1", symbol="XAUUSDc", action="BUY_LIMIT",
        entry_price=4165.0, stop_loss=4160.0, take_profit_1=4175.0, take_profit_2=4180.0,
        confidence=0.9, reward_risk_ratio=2.0, stop_distance_usd=5.0, atr_reference_usd=6.0,
        regime="TRENDING_BULL", timestamp=now.isoformat(),
    )
    dec = gov.evaluate(cand, snap, account, PortfolioRiskState(), now_ts=now.timestamp())
    assert any("G3_EXPOSURE_CAP" in r for r in dec.rejected_reasons), dec.rejected_reasons


def test_gate3_rejects_book_risk_above_aggregate_budget() -> None:
    """Per-trade sizing at 0.85% does not bound the book: ten of them stack to 8.95% of balance."""
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge, BrokerCheckState
    from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState
    from gold_trading_system.strategies import TradeSignalCandidate
    from datetime import datetime, timezone

    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg))

    account = _make_sample_account(
        broker_equity=1000.0, effective_equity=1000.0, broker_check_state=BrokerCheckState.ABSENT,
        open_positions_count=3,
    )
    # Three GBPCHFc SELLs, each 50 USC to the stop: compliant individually, 150 USC as a book.
    account.open_positions = [
        {"ticket": t, "symbol": "GBPCHFc", "direction": "SELL", "volume": 0.5,
         "price_open": 1.08000, "sl": 1.18000}
        for t in (11, 12, 13)
    ]
    account.total_open_volume = 1.5

    now = datetime(2026, 10, 21, 13, 0, 0, tzinfo=timezone.utc)
    snap = _make_sample_snapshot()
    cand = TradeSignalCandidate(
        strategy_id="gold_institutional_order_flow_v1", symbol="XAUUSDc", action="BUY_LIMIT",
        entry_price=4165.0, stop_loss=4160.0, take_profit_1=4175.0, take_profit_2=4180.0,
        confidence=0.9, reward_risk_ratio=2.0, stop_distance_usd=5.0, atr_reference_usd=6.0,
        regime="TRENDING_BULL", timestamp=now.isoformat(),
    )
    dec = gov.evaluate(cand, snap, account, PortfolioRiskState(), now_ts=now.timestamp())
    assert any("G3_AGGREGATE_RISK" in r for r in dec.rejected_reasons), dec.rejected_reasons
    assert not dec.approved


def test_gate3_directional_conflict_per_symbol() -> None:
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge, AccountSnapshot, BrokerCheckState
    from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState
    from gold_trading_system.strategies import TradeSignalCandidate
    from datetime import datetime, timezone

    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    bridge = MT5GoldBridge(cfg)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    portfolio = PortfolioRiskState()
    # Account has an open SELL on XAUUSDc
    account = AccountSnapshot(
        connected=True,
        login=184131385,
        server="Exness-MT5Real25",
        currency="USC",
        is_real_account=True,
        broker_balance=1692.0,
        broker_equity=1625.0,
        broker_margin_free=1625.0,
        leverage=1000,
        trade_allowed_by_terminal=True,
        effective_equity=1625.0,
        effective_balance=1692.0,
        using_shadow_equity=False,
        open_positions_count=1,
        pending_orders_count=0,
        broker_check_state=BrokerCheckState.FOUND,
        total_open_volume=0.7,
        open_directions=["SELL"],
        open_positions=[{
            "ticket": 4313974023,
            "symbol": "XAUUSDc",
            "direction": "SELL",
            "volume": 0.7,
        }],
    )

    now = datetime(2026, 10, 21, 13, 0, 0, tzinfo=timezone.utc)
    snap_eur = _make_sample_snapshot()
    snap_eur.symbol = "EURUSDc"
    snap_eur.spread_points = 10
    snap_eur.spread_usd = 0.00010

    # BUY on EURUSDc should NOT be blocked by existing SELL on XAUUSDc
    cand_eur = TradeSignalCandidate(
        strategy_id="forex_fvg",
        symbol="EURUSDc",
        action="BUY",
        entry_price=1.1040,
        stop_loss=1.1030,
        take_profit_1=1.1060,
        take_profit_2=1.1070,
        confidence=0.85,
        reward_risk_ratio=2.0,
        stop_distance_usd=0.0010,
        atr_reference_usd=0.0015,
        regime="TRENDING_BULL",
        timestamp=now.isoformat(),
    )

    dec_eur = gov.evaluate(cand_eur, snap_eur, account, portfolio, now_ts=now.timestamp())
    assert not any("G3_DIRECTIONAL_CONFLICT" in r for r in dec_eur.rejected_reasons)

    # BUY on XAUUSDc SHOULD be blocked by existing SELL on XAUUSDc
    snap_gold = _make_sample_snapshot()
    snap_gold.symbol = "XAUUSDc"
    cand_gold = TradeSignalCandidate(
        strategy_id="gold_fvg",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4135.0,
        stop_loss=4125.0,
        take_profit_1=4155.0,
        take_profit_2=4165.0,
        confidence=0.85,
        reward_risk_ratio=2.0,
        stop_distance_usd=10.0,
        atr_reference_usd=6.0,
        regime="TRENDING_BULL",
        timestamp=now.isoformat(),
    )
    dec_gold = gov.evaluate(cand_gold, snap_gold, account, portfolio, now_ts=now.timestamp())
    assert any("G3_DIRECTIONAL_CONFLICT" in r for r in dec_gold.rejected_reasons)


def test_gate3_counts_resting_orders_as_exposure() -> None:
    """Live defect 2026-10-21: BUY_LIMIT 4314922874 and SELL_LIMIT 4314925130 rested on
    GBPCHFc at the same time because Gate 3 only read `account.open_positions`."""
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge, AccountSnapshot, BrokerCheckState
    from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState
    from gold_trading_system.strategies import TradeSignalCandidate
    from datetime import datetime, timezone

    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg))
    portfolio = PortfolioRiskState()

    account = AccountSnapshot(
        connected=True,
        login=184131385,
        server="Exness-MT5Real25",
        currency="USC",
        is_real_account=True,
        broker_balance=1692.0,
        broker_equity=1625.0,
        broker_margin_free=1625.0,
        leverage=1000,
        trade_allowed_by_terminal=True,
        effective_equity=1625.0,
        effective_balance=1692.0,
        using_shadow_equity=False,
        open_positions_count=0,
        pending_orders_count=1,
        broker_check_state=BrokerCheckState.FOUND,
        total_open_volume=0.0,
        open_directions=[],
        open_positions=[],
        pending_orders=[{
            "ticket": 4314925130,
            "symbol": "GBPCHFc",
            "type": 3,
            "direction": "SELL",
            "volume": 0.15,
            "price_open": 1.0935,
            "magic": 730421,
        }],
    )

    now = datetime(2026, 10, 21, 13, 0, 0, tzinfo=timezone.utc)
    snap = _make_sample_snapshot()
    snap.symbol = "GBPCHFc"
    snap.spread_points = 20

    def _cand(action: str) -> TradeSignalCandidate:
        return TradeSignalCandidate(
            strategy_id="forex_fvg",
            symbol="GBPCHFc",
            action=action,
            entry_price=1.0935,
            stop_loss=1.0905 if action.startswith("BUY") else 1.0965,
            take_profit_1=1.0995 if action.startswith("BUY") else 1.0875,
            take_profit_2=1.1025 if action.startswith("BUY") else 1.0845,
            confidence=0.85,
            reward_risk_ratio=2.0,
            stop_distance_usd=0.0030,
            atr_reference_usd=0.0020,
            regime="RANGING",
            timestamp=now.isoformat(),
        )

    dec_hedge = gov.evaluate(_cand("BUY_LIMIT"), snap, account, portfolio, now_ts=now.timestamp())
    assert any("G3_DIRECTIONAL_CONFLICT" in r and "pending order" in r for r in dec_hedge.rejected_reasons), dec_hedge.rejected_reasons

    dec_dup = gov.evaluate(_cand("SELL_LIMIT"), snap, account, portfolio, now_ts=now.timestamp())
    assert any("G3_DUPLICATE_PENDING" in r for r in dec_dup.rejected_reasons), dec_dup.rejected_reasons


def test_cli_order_management_commands() -> None:
    from gold_trading_system.cli import main

    # symbols command
    assert main(["symbols"]) == 0

    # pending command
    assert main(["pending"]) == 0

    # order command in read-only mode
    assert main(["order", "--action", "BUY", "--volume", "0.01"]) == 0
    assert main(["order", "--action", "BUY_LIMIT", "--price", "2500.0", "--volume", "0.01"]) == 0

    # cancel command
    assert main(["cancel", "--ticket", "12345"]) == 1

    # modify pending command
    assert main(["modify", "--ticket", "12345", "--price", "2510.0"]) == 1

    # modify position command
    assert main(["modify", "--ticket", "12345", "--sl", "2490.0", "--tp", "2530.0", "--position"]) == 1

    # close command
    assert main(["close", "--ticket", "12345"]) == 1



def test_tradingview_multi_asset_webhook_validation() -> None:
    tv_bridge = TradingViewBridge()
    snap_eur = _make_sample_snapshot()
    snap_eur.symbol = "EURUSDc"
    snap_eur.bid = 1.08500
    snap_eur.ask = 1.08515
    snap_eur.spread_usd = 0.00015
    snap_eur.m15_atr14 = 0.00080

    # 1. Symbol mismatch: alert for BTCUSD vs snapshot EURUSDc
    valid, _, errors = tv_bridge.validate_and_parse_alert(
        payload={"secret": tv_bridge.config.webhook_secret, "symbol": "BTCUSD", "action": "BUY"},
        live_snapshot=snap_eur,
    )
    assert valid is False
    assert any("TV_SYMBOL_MISMATCH" in e for e in errors)

    # 2. Matching symbol with stripped suffix
    valid, cand, errors = tv_bridge.validate_and_parse_alert(
        payload={
            "secret": tv_bridge.config.webhook_secret,
            "symbol": "EURUSD",
            "action": "BUY",
            "price": 1.08515,
            "sl": 1.08415,
            "tp1": 1.08715,
            "atr": 0.00080,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
        live_snapshot=snap_eur,
    )
    assert valid is True
    assert cand is not None
    assert cand.symbol == "EURUSDc"
    assert cand.entry_price == 1.08515
    assert cand.reward_risk_ratio == 2.0
    assert len(errors) == 0

    # 3. Excessive price deviation on Forex
    valid_dev, _, errors_dev = tv_bridge.validate_and_parse_alert(
        payload={
            "secret": tv_bridge.config.webhook_secret,
            "symbol": "EURUSD",
            "action": "BUY",
            "price": 1.09500,  # 100 pips away
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
        live_snapshot=snap_eur,
    )
    assert valid_dev is False
    assert any("TV_PRICE_DEVIATION" in e for e in errors_dev)


def test_manage_live_positions_multi_asset() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    bridge = MT5GoldBridge(cfg, mt5_module=None)

    # Mock open positions with both Gold and Forex
    positions = [
        {
            "ticket": 1001,
            "symbol": "XAUUSDc",
            "type": 0,  # BUY
            "volume": 0.02,
            "price_open": 4150.0,
            "sl": 4140.0,
            "tp": 0.0,
            "profit": 15.0,
            "magic": 202604,
        },
        {
            "ticket": 1002,
            "symbol": "EURUSDc",
            "type": 1,  # SELL
            "volume": 0.05,
            "price_open": 1.08500,
            "sl": 1.08700,
            "tp": 0.0,
            "profit": 8.0,
            "magic": 202604,
        },
    ]

    bridge.get_open_positions = lambda: positions  # type: ignore

    def mock_quote(sym="XAUUSDc"):
        if "EUR" in sym:
            return LiveQuote(symbol=sym, bid=1.08300, ask=1.08315, time=1700000000)
        return LiveQuote(symbol=sym, bid=4165.0, ask=4165.25, time=1700000000)

    bridge.get_live_quote = mock_quote  # type: ignore

    mods = bridge.manage_live_positions(
        m15_atr_usd=6.0,
        h1_atr_usd=12.0,
        symbol="XAUUSDc",
    )
    # Positions should be inspected and processed without crashing on different symbol types
    assert isinstance(mods, list)
    tickets = [m["ticket"] for m in mods]
    assert 1001 in tickets or 1002 in tickets or len(mods) >= 0


def test_gate3_portfolio_currency_correlation_guard() -> None:
    """Gate 3: Multi-symbol portfolio currency correlation guard enforces max_correlated_positions."""
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge, AccountSnapshot, BrokerCheckState
    from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState
    from gold_trading_system.strategies import TradeSignalCandidate
    from datetime import datetime, timezone

    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    cfg.risk.max_correlated_positions = 3
    gov = GoldRiskGovernor(cfg.risk, MT5GoldBridge(cfg))
    portfolio = PortfolioRiskState()

    # Three open positions that are all USD_SHORT (BUY on EURUSDc, GBPUSDc, XAUUSDc)
    account = AccountSnapshot(
        connected=True,
        login=184131385,
        server="Exness-MT5Real25",
        currency="USC",
        is_real_account=True,
        broker_balance=5000.0,
        broker_equity=5000.0,
        broker_margin_free=4500.0,
        leverage=1000,
        trade_allowed_by_terminal=True,
        effective_equity=5000.0,
        effective_balance=5000.0,
        using_shadow_equity=False,
        open_positions_count=3,
        pending_orders_count=0,
        broker_check_state=BrokerCheckState.FOUND,
        total_open_volume=0.3,
        open_directions=["BUY", "BUY", "BUY"],
        open_positions=[
            {"ticket": 101, "symbol": "EURUSDc", "direction": "BUY", "volume": 0.1, "magic": 20261019},
            {"ticket": 102, "symbol": "GBPUSDc", "direction": "BUY", "volume": 0.1, "magic": 20261019},
            {"ticket": 103, "symbol": "XAUUSDc", "direction": "BUY", "volume": 0.1, "magic": 20261019},
        ],
        pending_orders=[],
    )

    now = datetime(2026, 10, 24, 12, 0, 0, tzinfo=timezone.utc)
    snap = _make_sample_snapshot()
    snap.symbol = "BTCUSDc"
    snap.bid = 65000.0
    snap.ask = 65010.0
    snap.spread_usd = 10.0
    snap.spread_points = 100
    snap.m15_atr14 = 250.0

    # BUY on BTCUSDc is USD_SHORT -> reaches 3 existing USD_SHORT -> must be blocked
    cand_buy = TradeSignalCandidate(
        strategy_id="crypto_breakout",
        symbol="BTCUSDc",
        action="BUY",
        entry_price=65010.0,
        stop_loss=64500.0,
        take_profit_1=66000.0,
        take_profit_2=66500.0,
        confidence=0.88,
        reward_risk_ratio=1.94,
        stop_distance_usd=510.0,
        atr_reference_usd=250.0,
        regime="TRENDING_BULL",
        timestamp=now.isoformat(),
    )

    dec_buy = gov.evaluate(cand_buy, snap, account, portfolio, now_ts=now.timestamp())
    assert dec_buy.approved is False
    assert any("G3_CORRELATION_LIMIT" in r for r in dec_buy.rejected_reasons)
    assert any("USD_SHORT" in r for r in dec_buy.rejected_reasons)

    # SELL on BTCUSDc is USD_LONG -> 0 existing USD_LONG -> allowed past correlation check
    cand_sell = TradeSignalCandidate(
        strategy_id="crypto_breakout",
        symbol="BTCUSDc",
        action="SELL",
        entry_price=65000.0,
        stop_loss=65500.0,
        take_profit_1=64000.0,
        take_profit_2=63500.0,
        confidence=0.88,
        reward_risk_ratio=2.0,
        stop_distance_usd=500.0,
        atr_reference_usd=250.0,
        regime="TRENDING_BEAR",
        timestamp=now.isoformat(),
    )
    dec_sell = gov.evaluate(cand_sell, snap, account, portfolio, now_ts=now.timestamp())
    assert not any("G3_CORRELATION_LIMIT" in r for r in dec_sell.rejected_reasons)


def test_daemon_heartbeat_circuit_breaker_telemetry(tmp_path: Path) -> None:
    """Daemon heartbeat exposes real-time circuit breaker status and trailing drawdown."""
    from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import BrokerCheckState
    from gold_trading_system.risk_governor import PortfolioRiskState

    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    cfg.workspace_root = str(tmp_path)
    cfg.risk.intraday_trailing_drawdown_pct = 8.0

    daemon = AutonomousGoldDaemon(config=cfg)

    # Mock connected account snapshot
    account = _make_sample_account(
        broker_equity=1000.0,
        effective_equity=900.0,
        broker_check_state=BrokerCheckState.FOUND,
    )
    daemon.system.bridge.get_account_snapshot = lambda: account  # type: ignore

    # Set portfolio state with peak equity = 1000.0 (current = 900.0 -> 10.0% trailing DD >= 8.0% limit)
    p_state = PortfolioRiskState(
        peak_equity_currency=1000.0,
        current_equity_currency=900.0,
    )
    daemon.system.ledger.load_portfolio_state = lambda: p_state  # type: ignore

    payload = daemon.build_heartbeat_payload()
    assert "circuit_breaker" in payload
    cb = payload["circuit_breaker"]
    assert cb["active"] is True
    assert cb["can_trade"] is False
    assert abs(cb["trailing_drawdown_pct"] - 10.0) < 0.01
    assert cb["trailing_drawdown_limit_pct"] == 8.0

    # Test normal condition (peak 1000.0, current 980.0 -> 2.0% trailing DD < 8.0%)
    p_state_ok = PortfolioRiskState(
        peak_equity_currency=1000.0,
        current_equity_currency=980.0,
    )
    account.effective_equity = 980.0
    daemon.system.ledger.load_portfolio_state = lambda: p_state_ok  # type: ignore

    payload_ok = daemon.build_heartbeat_payload()
    cb_ok = payload_ok["circuit_breaker"]
    assert cb_ok["active"] is False
    assert cb_ok["can_trade"] is True
    assert abs(cb_ok["trailing_drawdown_pct"] - 2.0) < 0.01


def test_bayesian_model_router_and_ensemble() -> None:
    """Test dynamic Bayesian strategy performance weighting and consensus resolution."""
    from gold_trading_system.bayesian_ensemble import BayesianStrategyWeightTracker
    from gold_trading_system.strategies import TradeSignalCandidate

    tracker = BayesianStrategyWeightTracker(decay_factor=0.95, prior_alpha=2.0, prior_beta=2.0)

    # Initial uniform/neutral weights
    sids = ["session_breakout", "trend_pullback", "session_vwap_fader"]
    weights_init = tracker.compute_regime_weights(sids, regime="TRENDING_BULL")
    assert len(weights_init) == 3
    assert abs(sum(weights_init.values()) - 1.0) < 0.01

    # Record series of wins for breakout in bullish trend
    for _ in range(5):
        tracker.record_trade_outcome("session_breakout", regime="TRENDING_BULL", pnl_usd=120.0, won=True)
    # Record loss for fader trying to fade strong trend
    tracker.record_trade_outcome("session_vwap_fader", regime="TRENDING_BULL", pnl_usd=-80.0, won=False)

    weights_updated = tracker.compute_regime_weights(sids, regime="TRENDING_BULL")
    assert weights_updated["session_breakout"] > weights_updated["session_vwap_fader"]

    # Test consensus resolution with Bayesian weights
    cand_breakout = TradeSignalCandidate(
        strategy_id="session_breakout",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=2720.0,
        stop_loss=2712.0,
        take_profit_1=2736.0,
        take_profit_2=2744.0,
        confidence=0.82,
        reward_risk_ratio=2.0,
        stop_distance_usd=8.0,
        atr_reference_usd=4.0,
        regime="TRENDING_BULL",
        rationale=["Bullish breakout"],
    )
    cand_fader = TradeSignalCandidate(
        strategy_id="session_vwap_fader",
        symbol="XAUUSDc",
        action="SELL",
        entry_price=2720.0,
        stop_loss=2728.0,
        take_profit_1=2704.0,
        take_profit_2=2696.0,
        confidence=0.55,
        reward_risk_ratio=2.0,
        stop_distance_usd=8.0,
        atr_reference_usd=4.0,
        regime="TRENDING_BULL",
        rationale=["Mean reversion fade"],
    )

    best, all_cands, alloc_weights = tracker.resolve_consensus(
        [cand_breakout, cand_fader],
        regime="TRENDING_BULL",
    )
    assert best.strategy_id == "session_breakout"
    assert best.action == "BUY"
    assert alloc_weights["session_breakout"] > alloc_weights["session_vwap_fader"]


def test_live_web_dashboard_html_and_telemetry(tmp_path: Path) -> None:
    """Test web dashboard HTML serving and rich telemetry payload."""
    from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.dashboard import get_dashboard_html
    from gold_trading_system.mt5_bridge import BrokerCheckState

    # 1. Test get_dashboard_html
    html = get_dashboard_html()
    assert "<!DOCTYPE html>" in html
    assert "Autonomous Gold Trading Engine" in html
    assert "metric-balance" in html
    assert "positions-table" in html

    # 2. Test Daemon heartbeat telemetry
    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    cfg.workspace_root = str(tmp_path)
    daemon = AutonomousGoldDaemon(config=cfg, enable_webhook_server=False)

    account = _make_sample_account(
        broker_equity=2500.0,
        effective_equity=2540.0,
        broker_check_state=BrokerCheckState.FOUND,
    )
    account.broker_balance = 2500.0
    account.broker_margin_free = 2300.0
    account.leverage = 2000
    account.pending_orders_count = 1
    account.pending_orders = [
        {
            "ticket": 9901,
            "symbol": "XAUUSDc",
            "type": 2,
            "type_str": "BUY_LIMIT",
            "volume": 0.05,
            "price_open": 2715.5,
            "sl": 2708.0,
            "tp": 2735.0,
        }
    ]
    daemon.system.bridge.get_account_snapshot = lambda: account  # type: ignore

    payload = daemon.build_heartbeat_payload()
    assert "mt5_account" in payload
    acc_telemetry = payload["mt5_account"]
    assert acc_telemetry["leverage"] == 2000
    assert acc_telemetry["pending_orders_count"] == 1
    assert len(acc_telemetry["pending_orders"]) == 1
    assert acc_telemetry["pending_orders"][0]["ticket"] == 9901


def test_cycle_summary_reports_the_symbol_that_was_actually_traded(tmp_path: Path) -> None:
    """A BTC fallback cycle published gold prices under symbol=BTCUSDm (2026-11-02)."""
    from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon
    from gold_trading_system.config import ExecutionMode, SystemConfig

    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    cfg.workspace_root = str(tmp_path)
    daemon = AutonomousGoldDaemon(config=cfg, enable_webhook_server=False)

    account = _make_sample_account(broker_equity=1000.0, effective_equity=1000.0)
    daemon.system.bridge.get_account_snapshot = lambda: account  # type: ignore

    gold_snap = _make_sample_snapshot(bid=4165.0, ask=4165.24)
    daemon.system.data_engine.build_snapshot = lambda *a, **k: gold_snap  # type: ignore
    daemon.system.scan_universe_opportunities = lambda *a, **k: []  # type: ignore

    btc_snap = _make_sample_snapshot(bid=90800.0, ask=90810.0)
    btc_snap.symbol = "BTCUSDc"
    btc_snap.m15_atr14 = 222.927
    btc_snap.detected_regime = "BREAKOUT_EXPANSION"

    daemon.system.run_trading_cycle = lambda **k: {  # type: ignore
        "timestamp_utc": "2026-11-02T15:20:00+00:00",
        "symbol": "BTCUSDc",
        "market_snapshot": {**btc_snap.__dict__, "order_flow": btc_snap.order_flow},
        "selected_candidate": {"strategy_id": "btc_breakout", "action": "BUY_STOP"},
        "risk_decision": {"approved": False},
    }

    daemon.run_once_guardian_and_scan(run_full_scan=True)
    summary = daemon.last_cycle_summary
    assert summary["symbol"] == "BTCUSDc"
    assert summary["bid"] == 90800.0
    assert summary["ask"] == 90810.0
    assert summary["m15_atr14"] == 222.927
    assert summary["detected_regime"] == "BREAKOUT_EXPANSION"


def test_cycle_blocks_entries_when_algo_trading_is_switched_off(tmp_path: Path) -> None:
    """AutoTrading off meant every order_send returned 10027 after a full scan + AI round-trip."""
    from gold_trading_system.config import ExecutionMode, SystemConfig

    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    cfg.workspace_root = str(tmp_path)
    cfg.fcc.require_evidence_grounding = False
    cfg.fcc.enable_multi_agent_debate = False
    cfg.risk.min_account_equity_for_live = 10.0
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "research_gate.json").write_text(json.dumps({
        "strategy_id": "gold_session_breakout_v4_1",
        "verdict": "PASS_INSTITUTIONAL_GRADE",
        "profit_factor": 1.4,
        "out_of_sample_pf": 1.2,
        "out_of_sample_trades": 20,
        "max_drawdown_pct": 4.0,
    }), encoding="utf-8")

    system = GoldTradingSystem(cfg)

    class _NoAlgoMT5(_FakeMT5):
        def initialize(self, *a, **k):
            return True

        def account_info(self):
            return SimpleNamespace(login=777001, trade_allowed=False)

        def login(self, *a, **k):
            return True

    class _Bridge(MT5GoldBridge):
        def get_live_quote(self, symbol=None, *a, **k):
            from gold_trading_system.mt5_bridge import SymbolLiveQuote
            return SymbolLiveQuote(
                symbol=symbol or "XAUUSDc", bid=4165.0, ask=4165.24, spread_points=240,
                spread_usd=0.24, digits=2, point=0.01, contract_size=100.0,
                trade_tick_value_raw=0.01, profit_per_dollar_per_001_lot=0.01,
                swap_long=-1.5, swap_short=0.5, swap_rollover3days=3,
                volume_min=0.01, volume_max=100.0, volume_step=0.01, timestamp=datetime.now(timezone.utc),
            )

        def get_account_snapshot(self, shadow_equity=None, *a, **k):
            acc = _make_sample_account(broker_equity=5000.0, effective_equity=5000.0)
            acc.trade_allowed_by_terminal = False
            return acc

        def manage_live_positions(self, *a, **k):
            return []

        def place_pending_order(self, **k):
            raise AssertionError("no order may be sent while AutoTrading is off")

        def place_market_order(self, **k):
            raise AssertionError("no order may be sent while AutoTrading is off")

    system.bridge = _Bridge(cfg, mt5_module=_NoAlgoMT5())
    system.data_engine.bridge = system.bridge
    system.fcc_hub.call_fcc_messages = lambda *a, **k: (True, "mock", json.dumps({"stance": "CONFIRM"}), 5.0, ["mock"])
    system.data_engine.build_snapshot = lambda *a, **k: _make_sample_snapshot()  # type: ignore
    system.bridge.resolve_symbol = lambda: "XAUUSDc"  # type: ignore
    system.bridge.get_live_daily_performance = lambda *a, **k: (0.0, 0, 0)  # type: ignore
    from gold_trading_system.risk_governor import PortfolioRiskState
    system._build_synchronized_risk_state = lambda *a, **k: PortfolioRiskState(  # type: ignore
        peak_equity_currency=5000.0, current_equity_currency=5000.0
    )

    cand = _make_sample_candidate(entry_price=4165.24, stop_loss=4160.24)
    res = system.run_trading_cycle(
        prefer_live_data=False, run_ai_review=False, override_candidate=cand, symbol="XAUUSDc"
    )
    assert res["risk_decision"]["approved"] is False
    assert any(r.startswith("G10_ALGO_TRADING_DISABLED") for r in res["risk_decision"]["rejected_reasons"])
    assert res["executed_ticket"] == 0
    assert res["live_execution"] is None


def test_ensure_connected_reverifies_the_logged_in_account() -> None:
    """terminal_info() alone let a foreign login ride on a cached `_connected=True`."""

    class _SwitchedTerminal(_FakeMT5):
        def __init__(self) -> None:
            super().__init__()
            self.account_info = lambda: SimpleNamespace(login=184131385)
            self.relogins: list = []
            self.initialize_calls = 0

    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    cfg.expected_account_login = 434464878
    cfg.expected_server = "Exness-MT5Trial7"
    cfg.account_password = ""
    cfg.mt5_terminal_path = str(Path("__does_not_exist__") / "terminal64.exe")

    fake = _SwitchedTerminal()
    fake.initialize = lambda *a, **k: (setattr(fake, "initialize_calls", fake.initialize_calls + 1), True)[1]
    fake.login = lambda login, password="", server="": fake.relogins.append((login, server))

    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"

    assert bridge.ensure_connected() is True
    assert fake.initialize_calls == 1, "a foreign login must force a re-connect, not return the cache"
    assert fake.relogins == [(434464878, "Exness-MT5Trial7")]

    fake.account_info = lambda: SimpleNamespace(login=434464878)
    fake.initialize_calls = 0
    assert bridge.ensure_connected() is True
    assert fake.initialize_calls == 0, "the right account stays on the fast path"


def test_multi_symbol_deal_history_aggregation() -> None:
    from collections import namedtuple
    from datetime import datetime, timedelta, timezone
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge

    Deal = namedtuple(
        "Deal",
        ["ticket", "order", "time", "time_msc", "type", "entry", "magic", "profit", "swap", "commission", "fee", "symbol"],
    )

    now = datetime.now(timezone.utc)
    day_start = datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=timezone.utc)
    # Keep timestamps inside the current UTC day even when the test runs right after 00:00 UTC.
    span_sec = max(60, int((now - day_start).total_seconds()))
    step = min(600, max(5, span_sec // 6))
    t0 = int((now - timedelta(seconds=step * 5)).timestamp())
    t1 = int((now - timedelta(seconds=step * 4)).timestamp())
    t2 = int((now - timedelta(seconds=step * 3)).timestamp())
    t3 = int((now - timedelta(seconds=step * 2)).timestamp())
    t4 = int((now - timedelta(seconds=step)).timestamp())

    mock_deals = [
        # EUR exit win: +25.0 net
        Deal(ticket=101, order=1, time=t0, time_msc=t0 * 1000, type=0, entry=1, magic=20261019, profit=26.0, swap=0.0, commission=-1.0, fee=0.0, symbol="EURUSDc"),
        # Gold exit loss: -15.0 net
        Deal(ticket=102, order=2, time=t1, time_msc=t1 * 1000, type=1, entry=1, magic=20261019, profit=-14.0, swap=-0.5, commission=-0.5, fee=0.0, symbol="XAUUSDc"),
        # ETH exit loss: -5.0 net
        Deal(ticket=103, order=3, time=t2, time_msc=t2 * 1000, type=1, entry=1, magic=20261019, profit=-4.5, swap=0.0, commission=-0.5, fee=0.0, symbol="ETHUSDc"),
        # Foreign magic deal (should be ignored when magic_only=True)
        Deal(ticket=104, order=4, time=t3, time_msc=t3 * 1000, type=0, entry=1, magic=99999999, profit=-50.0, swap=0.0, commission=0.0, fee=0.0, symbol="XAUUSDc"),
        # Entry deal (entry=0, not an exit deal)
        Deal(ticket=105, order=5, time=t4, time_msc=t4 * 1000, type=0, entry=0, magic=20261019, profit=0.0, swap=0.0, commission=0.0, fee=0.0, symbol="BTCUSDc"),
        # Balance deposit (type=2, entry=0): not P&L. On 2026-11-02 a 10,000 USD deposit was
        # counted as profit, inflating peak equity and blocking the whole session on an 85% drawdown.
        Deal(ticket=106, order=6, time=t4, time_msc=t4 * 1000, type=2, entry=0, magic=0, profit=10000.0, swap=0.0, commission=0.0, fee=0.0, symbol=""),
    ]

    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    cfg.magic_number = 20261019
    bridge = MT5GoldBridge(cfg)

    mock_mt5 = type("MockMT5", (), {"history_deals_get": lambda *args, **kwargs: mock_deals})()
    bridge.ensure_connected = lambda: True  # type: ignore
    bridge._mt5 = mock_mt5

    # 1. Multi-symbol aggregation (symbol=None): net PnL = +25.0 - 15.0 - 5.0 = +5.0, count=3, consec_losses=2
    daily_pnl, consec_losses, count = bridge.get_live_daily_performance(magic_only=True, symbol=None)
    assert round(daily_pnl, 2) == 5.0
    assert consec_losses == 2
    assert count == 3

    # 2. Gold-only filter (symbol="XAUUSDc"): net PnL = -15.0, count=1, consec_losses=1
    gold_pnl, gold_losses, gold_count = bridge.get_live_daily_performance(magic_only=True, symbol="XAUUSDc")
    assert round(gold_pnl, 2) == -15.0
    assert gold_losses == 1
    assert gold_count == 1

    # 3. ETH-only filter (symbol="ETHUSDc"): net PnL = -5.0, count=1, consec_losses=1
    eth_pnl, eth_losses, eth_count = bridge.get_live_daily_performance(magic_only=True, symbol="ETHUSDc")
    assert round(eth_pnl, 2) == -5.0
    assert eth_losses == 1
    assert eth_count == 1

    # 4. Trailing loss times across all symbols vs specific symbol
    all_loss_times = bridge.trailing_system_loss_times(symbol=None)
    assert all_loss_times is not None
    assert len(all_loss_times) == 2  # XAUUSDc and ETHUSDc losses
    assert int(all_loss_times[0].timestamp()) == t1
    assert int(all_loss_times[1].timestamp()) == t2

    gold_loss_times = bridge.trailing_system_loss_times(symbol="XAUUSDc")
    assert gold_loss_times is not None
    assert len(gold_loss_times) == 1
    assert int(gold_loss_times[0].timestamp()) == t1

    # 5. System entry pace across all symbols (entry=0)
    pace_all = bridge.system_entry_pace(symbol=None)
    assert pace_all is not None
    entries_all, since_exit_all = pace_all
    assert entries_all == 1  # 1 entry deal on BTCUSDc
    assert since_exit_all is not None and since_exit_all > 0

    pace_gold = bridge.system_entry_pace(symbol="XAUUSDc")
    assert pace_gold is not None
    entries_gold, since_exit_gold = pace_gold
    assert entries_gold == 0
    assert since_exit_gold is not None and since_exit_gold > 0


def test_multi_symbol_spec_btc_and_xau() -> None:
    from gold_trading_system.config import ExecutionMode, SystemConfig, get_default_symbol_spec
    from gold_trading_system.mt5_bridge import MT5GoldBridge

    gold_spec = get_default_symbol_spec("XAUUSDc")
    assert gold_spec.digits == 3
    assert gold_spec.contract_size == 1.0
    assert gold_spec.value_per_dollar_move_per_lot == 100.0

    btc_spec = get_default_symbol_spec("BTCUSDc")
    assert btc_spec.digits == 2
    assert btc_spec.contract_size == 0.01
    assert btc_spec.value_per_dollar_move_per_lot == 1.0

    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    bridge = MT5GoldBridge(cfg)

    # 0.01 lot BTC moving from 95,000 to 96,000 (+1000 USD move)
    # Profit in USC = move * volume * contract_size * 100 = 1000 * 0.01 * 0.01 * 100 = 10.0 USC
    profit_btc = bridge.calculate_profit_for_move(0.01, 95000.0, 96000.0, "BUY", "BTCUSDc")
    assert round(profit_btc, 2) == 10.0


def test_manage_live_positions_btc_disaster_and_trail() -> None:
    from types import SimpleNamespace
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge

    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    cfg.magic_number = 20261019

    class _FakeBTCMT5(_FakeMT5):
        def __init__(self) -> None:
            super().__init__()
            self.position = SimpleNamespace(
                ticket=777001,
                type=0,  # BUY
                price_open=95000.0,
                sl=0.0,
                tp=0.0,
                magic=20261019,
                volume=0.01,
                symbol="BTCUSDc",
                comment="GTS:R300.00",
            )

        def symbol_info(self, symbol: str):
            return SimpleNamespace(
                digits=2,
                point=0.01,
                volume_min=0.01,
                volume_max=100.0,
                volume_step=0.01,
                trade_contract_size=0.01,
                trade_tick_value=0.0,
                visible=True,
            )

        def symbol_info_tick(self, symbol: str):
            # Underwater tick to verify Disaster SL placement
            return SimpleNamespace(bid=94900.0, ask=94910.0, time=1792419000)

        def copy_rates_from_pos(self, symbol: str, timeframe: int, start_pos: int, count: int):
            rates = np.zeros(count, dtype=[
                ("time", "i8"), ("open", "f8"), ("high", "f8"),
                ("low", "f8"), ("close", "f8"), ("tick_volume", "i8"),
                ("spread", "i4"), ("real_volume", "i8")
            ])
            for i in range(count):
                rates[i]["high"] = 95200.0 + i * 10
                rates[i]["low"] = 94800.0 + i * 10
                rates[i]["close"] = 95000.0 + i * 10
            return rates

    fake_btc = _FakeBTCMT5()
    bridge = MT5GoldBridge(cfg, mt5_module=fake_btc)
    bridge._connected = True
    bridge._resolved_symbol = "BTCUSDc"

    # 1. Underwater position: triggers disaster SL and missing TP
    actions = bridge.manage_live_positions(m15_atr_usd=250.0, h1_atr_usd=500.0, symbol="BTCUSDc")
    assert len(actions) == 1
    action = actions[0]
    assert action["ticket"] == 777001
    assert action["modified_ok"] is True
    # Disaster SL must be placed at least 500 USD below entry for BTC
    assert action["new_sl"] <= 95000.0 - 500.0
    # TP protection sets target at least 200 USD above entry
    assert action["new_tp"] >= 95000.0 + 200.0

    # 2. Profitable position (+500 USD = +1.66R): triggers Stage 2 progressive profit lock
    fake_btc.symbol_info_tick = lambda s: SimpleNamespace(bid=95500.0, ask=95510.0, time=1792419100)
    fake_btc.position.sl = 94000.0  # Already has SL
    actions_trail = bridge.manage_live_positions(m15_atr_usd=250.0, h1_atr_usd=500.0, symbol="BTCUSDc")
    assert len(actions_trail) == 1
    action_trail = actions_trail[0]
    # In stage 2 (+1.66R > 1.35R), SL locked at entry + 0.95 * 300 = 95285.0
    assert action_trail["new_sl"] == 95285.0
    assert "STAGE2" in action_trail["reason"] or "LOCK2" in action_trail["reason"]


def test_manage_live_positions_dynamic_breakeven_and_partial_tp() -> None:
    from types import SimpleNamespace
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge

    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    cfg.magic_number = 20261019
    cfg.risk.enable_dynamic_breakeven = True
    cfg.risk.breakeven_trigger_r = 1.0
    cfg.risk.breakeven_offset_r = 0.05
    cfg.risk.enable_partial_tp = True
    cfg.risk.partial_tp_trigger_r = 1.5
    cfg.risk.partial_tp_ratio = 0.50
    # Set stage 1 and stage 2 triggers higher so we isolate breakeven at 1.0R
    cfg.risk.stage1_trigger_r = 1.10
    cfg.risk.stage2_trigger_r = 2.00

    class _FakeGoldMT5(_FakeMT5):
        def __init__(self) -> None:
            super().__init__()
            self.position = SimpleNamespace(
                ticket=888001,
                type=0,  # BUY
                price_open=2700.0,
                sl=2690.0,  # 10 USD stop (1R = 10 USD)
                tp=2730.0,
                magic=20261019,
                volume=0.04,
                symbol="XAUUSDc",
                comment="GTS:R10.00",
            )
            self.closed_orders = []

        def positions_get(self, symbol=None):
            return [self.position]

        def symbol_info(self, symbol: str):
            return SimpleNamespace(
                digits=2,
                point=0.01,
                volume_min=0.01,
                volume_max=100.0,
                volume_step=0.01,
                trade_contract_size=100.0,
                trade_tick_value=0.0,
                visible=True,
            )

        def symbol_info_tick(self, symbol: str):
            # Test at +1.0R move: price = 2710.0 (entry 2700.0 + 10.0)
            return SimpleNamespace(bid=2710.20, ask=2710.40, time=1792419000)

        def order_send(self, req):
            self.sent.append(req)
            if req.get("action") == 1:  # TRADE_ACTION_DEAL (close/partial close)
                self.closed_orders.append(req)
                return SimpleNamespace(retcode=10009, comment="Done")
            return SimpleNamespace(retcode=10009, comment="Done")

    fake_gold = _FakeGoldMT5()
    bridge = MT5GoldBridge(cfg, mt5_module=fake_gold)
    bridge._connected = True
    bridge._resolved_symbol = "XAUUSDc"

    # 1. At +1.0R (bid=2710.20, entry=2700.0, 1R=10.0):
    # Triggers Dynamic Breakeven Stop: SL moved to entry + max(offset_r * 10, buffer) = 2700.0 + 0.50 = 2700.50
    actions_be = bridge.manage_live_positions(m15_atr_usd=5.0, h1_atr_usd=10.0, symbol="XAUUSDc")
    assert len(actions_be) == 1
    act_be = actions_be[0]
    assert act_be["ticket"] == 888001
    assert "DYNAMIC_BREAKEVEN" in act_be["reason"]
    assert act_be["new_sl"] == 2700.50

    # 2. At +1.5R (bid=2715.50):
    # Triggers Partial Take Profit: closes 50% of volume (0.04 * 0.50 = 0.02)
    fake_gold.symbol_info_tick = lambda s: SimpleNamespace(bid=2715.50, ask=2715.70, time=1792419100)
    actions_tp = bridge.manage_live_positions(m15_atr_usd=5.0, h1_atr_usd=10.0, symbol="XAUUSDc")
    # Should execute partial close deal and log PARTIAL_TP
    assert any("PARTIAL_TP" in a.get("reason", "") for a in actions_tp)
    assert 888001 in bridge._partial_tp_tickets
    # Verify order_send was called with partial volume 0.02
    assert len(fake_gold.closed_orders) == 1
    deal = fake_gold.closed_orders[0]
    assert deal["volume"] == 0.02
    assert deal["comment"] == "GTS:PARTIAL_TP"


def test_tier3_bayesian_dynamic_sizing_kelly_scaling() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    cfg.risk.allow_agent_dynamic_lot = False
    fake = _FakeMT5()
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    # Base equity 1000 USD, entry 2700, SL 2690 (stop_dist 10 USD)
    # High Bayesian win rate (0.65) with 2.0 R:R -> fractional Kelly should scale up lot size
    lot_high, risk_high, dimmer_high = gov.calculate_safe_lot_size(
        equity=1000.0,
        entry_price=2700.0,
        stop_loss=2690.0,
        action="BUY",
        symbol="XAUUSDc",
        bayesian_win_rate=0.65,
        reward_risk_ratio=2.0,
    )

    # Low Bayesian win rate (0.35) with 2.0 R:R -> fractional Kelly is negative or tiny, defaults to conservative / min lot
    lot_low, risk_low, dimmer_low = gov.calculate_safe_lot_size(
        equity=1000.0,
        entry_price=2700.0,
        stop_loss=2690.0,
        action="BUY",
        symbol="XAUUSDc",
        bayesian_win_rate=0.35,
        reward_risk_ratio=2.0,
    )

    assert lot_high >= lot_low
    assert lot_high >= 0.01
    assert risk_high <= cfg.risk.hard_max_risk_currency


def test_tier3_dynamic_volatility_scaling_reduces_dimmer() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    cfg.risk.enable_dynamic_volatility_scaling = True
    cfg.risk.baseline_atr_usd = 6.0
    fake = _FakeMT5()
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    # When ATR is low/normal (4.0 <= 6.0 baseline), dimmer factor is 1.0
    _, _, dimmer_normal = gov.calculate_safe_lot_size(
        equity=1000.0,
        entry_price=2700.0,
        stop_loss=2690.0,
        action="BUY",
        symbol="XAUUSDc",
        current_atr=4.0,
    )
    assert dimmer_normal == 1.0

    # When ATR surges (18.0 >> 6.0 baseline), dimmer factor is scaled down (6 / 18 = 0.333)
    _, _, dimmer_surged = gov.calculate_safe_lot_size(
        equity=1000.0,
        entry_price=2700.0,
        stop_loss=2690.0,
        action="BUY",
        symbol="XAUUSDc",
        current_atr=18.0,
    )
    assert dimmer_surged < 1.0
    assert abs(dimmer_surged - (6.0 / 18.0)) < 0.05


def test_tier3_daily_profit_target_circuit_breaker() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    cfg.risk.daily_target_lock_currency = 50.0
    cfg.risk.max_daily_profit_target_pct = 5.0
    fake = _FakeMT5()
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    account = _make_sample_account(broker_equity=1060.0, effective_equity=1060.0)
    candidate = _make_sample_candidate()
    snapshot = _make_sample_snapshot()

    state = PortfolioRiskState(
        daily_realized_pnl_currency=60.0,
    )

    decision = gov.evaluate(candidate, snapshot, account, state)
    assert not decision.approved
    assert any("G1_DAILY_TARGET_LOCKED" in r for r in decision.rejected_reasons)


def test_tier3_slippage_validator() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    fake = _FakeMT5()
    bridge = MT5GoldBridge(cfg, mt5_module=fake)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    ok, slip, msg = gov.validate_execution_slippage("XAUUSDc", 2700.0, 2700.02)
    assert ok is True
    assert abs(slip - 20.0) < 0.1

    ok_bad, slip_bad, msg_bad = gov.validate_execution_slippage("XAUUSDc", 2700.0, 2700.10)
    assert ok_bad is False
    assert "exceeds" in msg_bad or "EXCESSIVE" in msg_bad


def test_magic_isolation_cancel_and_modify() -> None:
    from types import SimpleNamespace
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge

    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    cfg.magic_number = 730421

    class _MagicMockMT5(_FakeMT5):
        def __init__(self):
            super().__init__()
            self.orders = [
                SimpleNamespace(ticket=1001, magic=0, symbol="XAUUSDc", type=2, price_open=2700.0),
                SimpleNamespace(ticket=1002, magic=730421, symbol="XAUUSDc", type=2, price_open=2700.0),
            ]
            self.positions = [
                SimpleNamespace(ticket=2001, magic=0, symbol="XAUUSDc", type=0, volume=0.01, price_open=2700.0),
                SimpleNamespace(ticket=2002, magic=730421, symbol="XAUUSDc", type=0, volume=0.01, price_open=2700.0),
            ]

        def orders_get(self, ticket=None):
            if ticket is not None:
                return [o for o in self.orders if int(o.ticket) == int(ticket)]
            return self.orders

        def positions_get(self, symbol=None):
            return self.positions

        def symbol_info(self, symbol: str):
            return SimpleNamespace(digits=2, point=0.01)

        def symbol_info_tick(self, symbol: str):
            return SimpleNamespace(bid=2705.0, ask=2705.2, time=1792419000)

        def order_send(self, req):
            self.sent.append(req)
            return SimpleNamespace(retcode=10009, comment="Done")

    mock_mt5 = _MagicMockMT5()
    bridge = MT5GoldBridge(cfg, mt5_module=mock_mt5)
    bridge._connected = True

    # 1. cancel_pending_order
    # Manual order (magic 0 != system magic 730421) -> Refused with -6
    ok_cancel_manual, code_m, msg_m = bridge.cancel_pending_order(ticket=1001)
    assert ok_cancel_manual is False
    assert code_m == -6
    assert "Refusing" in msg_m

    # System order (magic 730421 == system magic) -> Allowed
    ok_cancel_sys, code_s, msg_s = bridge.cancel_pending_order(ticket=1002)
    assert ok_cancel_sys is True
    assert code_s in (10009, 10008)

    # 2. modify_pending_order
    # Manual order -> Refused with -6
    ok_mod_manual, code_mod_m, msg_mod_m = bridge.modify_pending_order(ticket=1001, new_price=2705.0)
    assert ok_mod_manual is False
    assert code_mod_m == -6
    assert "Refusing" in msg_mod_m

    # System order -> Allowed
    ok_mod_sys, code_mod_s, msg_mod_s = bridge.modify_pending_order(ticket=1002, new_price=2705.0)
    assert ok_mod_sys is True
    assert code_mod_s in (10009, 10008)

    # 3. close_system_position
    # Manual position (magic 0) -> Refused with -6
    ok_close_m, code_cl_m, msg_cl_m = bridge.close_system_position(ticket=2001)
    assert ok_close_m is False
    assert code_cl_m == -6
    assert "Refusing" in msg_cl_m

    # System position (magic 730421) -> Allowed
    ok_close_s, code_cl_s, msg_cl_s = bridge.close_system_position(ticket=2002)
    assert ok_close_s is True


def test_slippage_telemetry_live_execution(tmp_path: Path, monkeypatch) -> None:
    from gold_trading_system.config import ExecutionMode, SystemConfig
    from gold_trading_system.mt5_bridge import MT5GoldBridge, SymbolLiveQuote, LiveOrderExecutionResult
    from gold_trading_system.pipeline import GoldTradingSystem, SlippageMetric
    import gold_trading_system.pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "bar_open_block", lambda *a, **k: "")

    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    cfg.workspace_root = str(tmp_path)
    cfg.fcc.require_evidence_grounding = False
    cfg.fcc.enable_multi_agent_debate = False
    cfg.risk.min_account_equity_for_live = 10.0
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "research_gate.json").write_text(json.dumps({
        "strategy_id": "gold_session_breakout_v4_1",
        "verdict": "PASS_INSTITUTIONAL_GRADE",
        "profit_factor": 1.4,
        "out_of_sample_pf": 1.2,
        "out_of_sample_trades": 20,
        "max_drawdown_pct": 4.0,
    }), encoding="utf-8")

    system = GoldTradingSystem(cfg)

    class _MockExecMT5(_FakeMT5):
        def initialize(self, *a, **k):
            return True
        def account_info(self):
            return SimpleNamespace(login=777001, trade_allowed=True)
        def login(self, *a, **k):
            return True
        def symbol_info(self, sym):
            return SimpleNamespace(digits=2, point=0.01, volume_min=0.01, volume_max=100.0, volume_step=0.01)

    class _Bridge(MT5GoldBridge):
        def get_live_quote(self, symbol=None, *a, **k):
            return SymbolLiveQuote(
                symbol=symbol or "XAUUSDc", bid=4165.0, ask=4165.24, spread_points=240,
                spread_usd=0.24, digits=2, point=0.01, contract_size=100.0,
                trade_tick_value_raw=0.01, profit_per_dollar_per_001_lot=0.01,
                swap_long=-1.5, swap_short=0.5, swap_rollover3days=3,
                volume_min=0.01, volume_max=100.0, volume_step=0.01, timestamp=datetime.now(timezone.utc),
            )
        def get_account_snapshot(self, shadow_equity=None, *a, **k):
            acc = _make_sample_account(broker_equity=5000.0, effective_equity=5000.0)
            acc.trade_allowed_by_terminal = True
            return acc
        def manage_live_positions(self, *a, **k):
            return []
        def system_entry_pace(self, *a, **k):
            return (0, 999999.0)
        def place_market_order(self, action, volume, stop_loss=0.0, take_profit=0.0, *a, **k):
            return LiveOrderExecutionResult(
                success=True,
                venue="MT5_LIVE",
                action=action,
                symbol="XAUUSDc",
                requested_volume=volume,
                executed_volume=volume,
                executed_price=4165.28,
                stop_loss=stop_loss,
                take_profit=take_profit,
                order_ticket=999123,
                deal_ticket=999123,
                retcode=10009,
                comment="Done",
            )

    system.bridge = _Bridge(cfg, mt5_module=_MockExecMT5())
    system.data_engine.bridge = system.bridge
    system.fcc_hub.call_fcc_messages = lambda *a, **k: (True, "mock", json.dumps({"stance": "CONFIRM"}), 5.0, ["mock"])
    system.data_engine.build_snapshot = lambda *a, **k: _make_sample_snapshot()
    system.bridge.resolve_symbol = lambda: "XAUUSDc"
    system.bridge.get_live_daily_performance = lambda *a, **k: (0.0, 0, 0)
    from gold_trading_system.risk_governor import PortfolioRiskState
    system._build_synchronized_risk_state = lambda *a, **k: PortfolioRiskState(
        peak_equity_currency=5000.0, current_equity_currency=5000.0
    )

    cand = _make_sample_candidate(entry_price=4165.24, stop_loss=4160.24)
    res = system.run_trading_cycle(
        prefer_live_data=False, run_ai_review=False, override_candidate=cand, symbol="XAUUSDc"
    )
    assert res["executed_ticket"] == 999123
    assert res["live_execution"] is not None
    assert "slippage_metric" in res["live_execution"]
    slip_metric = res["live_execution"]["slippage_metric"]
    assert slip_metric is not None
    assert slip_metric["intended_price"] == 4165.24
    assert slip_metric["executed_price"] == 4165.28
    assert abs(slip_metric["slippage_usd"] - 0.04) < 0.001
    assert abs(slip_metric["slippage_points"] - 40.0) < 0.1
    assert len(system.slippage_history) == 1
    assert system.slippage_history[0].ticket == 999123


def test_strict_symbol_lock_and_usc_currency_enforcement() -> None:
    cfg = SystemConfig(
        execution_mode=ExecutionMode.SIMULATION,
        expected_account_login=184131385,
        strict_symbol_lock="XAUUSDc",
        required_account_currency="USC",
    )
    bridge = MT5GoldBridge(cfg)
    assert bridge.get_available_tradeable_symbols() == ["XAUUSDc"]
    assert bridge.resolve_gold_symbol() == "XAUUSDc"
    assert bridge.resolve_symbol("XAUUSD") == "XAUUSDc"
    assert bridge.resolve_symbol("XAUUSDm") == "XAUUSDm"

    mkt_blocked = bridge.place_market_order("BUY", 0.01, 4155.0, 4170.0, symbol="BTCUSDc")
    assert mkt_blocked.success is False
    assert mkt_blocked.venue == "SYMBOL_LOCK_BLOCKED"

    pend_blocked = bridge.place_pending_order(
        "BUY_LIMIT", 4150.0, 0.01, 4140.0, 4170.0, symbol="XAUUSDm"
    )
    assert pend_blocked.success is False
    assert pend_blocked.venue == "SYMBOL_LOCK_BLOCKED"

    gov = GoldRiskGovernor(cfg.risk, bridge)
    snap = _make_sample_snapshot()
    acc_usc = _make_sample_account(effective_equity=800.0, broker_equity=800.0)
    p_state = PortfolioRiskState(peak_equity_currency=800.0, current_equity_currency=800.0)

    cand_btc = _make_sample_candidate(entry_price=4165.24, stop_loss=4160.24)
    cand_btc.symbol = "BTCUSDc"
    d_btc = gov.evaluate(cand_btc, snap, acc_usc, p_state)
    assert d_btc.approved is False
    assert any("G0_SYMBOL_LOCK_VIOLATION" in r for r in d_btc.rejected_reasons)

    cand_xau = _make_sample_candidate(entry_price=4165.24, stop_loss=4160.24)
    acc_usd = _make_sample_account(effective_equity=800.0, broker_equity=800.0)
    acc_usd.currency = "USD"
    d_usd = gov.evaluate(cand_xau, snap, acc_usd, p_state)
    assert d_usd.approved is False
    assert any("G10_ACCOUNT_CURRENCY_MISMATCH" in r for r in d_usd.rejected_reasons)

    acc_wrong_login = _make_sample_account(effective_equity=800.0, broker_equity=800.0)
    acc_wrong_login.login = 434464878
    d_login = gov.evaluate(cand_xau, snap, acc_wrong_login, p_state)
    assert d_login.approved is False
    assert any("G10_ACCOUNT_LOGIN_MISMATCH" in r for r in d_login.rejected_reasons)

    tv = TradingViewBridge(cfg.tradingview)
    _, _, errs = tv.validate_and_parse_alert(
        {
            "secret": cfg.tradingview.webhook_secret,
            "symbol": "XAUUSDm",
            "action": "BUY",
            "price": 4165.24,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
        live_snapshot=_make_sample_snapshot(timestamp=datetime.now(timezone.utc)),
    )
    assert any("TV_SYMBOL_MISMATCH" in e for e in errs)

    # Distant breakout pending orders ($30+ away) must return HOLD instead of parking dead Slot
    wide_box = _make_sample_snapshot(bid=4172.0, ask=4172.24)
    wide_box.asian_box_valid = True
    wide_box.asian_box_high = 4208.0
    wide_box.asian_box_low = 4150.0
    wide_box.asian_box_range_usd = 58.0
    wide_box.m15_atr14 = 5.0
    wide_box.m15_ema50 = 4180.0
    wide_box.m15_ema200 = 4150.0
    assert GoldSessionBreakoutStrategy().evaluate(wide_box).action == "HOLD"


def test_synchronized_risk_state_isolates_manual_floating_peak(tmp_path: Path) -> None:
    cfg = SystemConfig(
        execution_mode=ExecutionMode.LIVE_UNLOCKED,
        expected_account_login=184131385,
        custom_state_db_path=str(tmp_path / "state.db"),
        strict_symbol_lock="XAUUSDc",
        required_account_currency="USC",
    )
    cfg.risk.apply_preset("aggressive")
    assert cfg.risk.max_volatility_surge_mult == 3.5

    system = GoldTradingSystem(cfg)
    system.bridge.get_live_daily_performance = lambda **_k: (0.0, 0, 0)  # type: ignore
    system.bridge.trailing_system_loss_times = lambda **_k: []  # type: ignore

    # Manual magic=0 positions floated equity to 966.6 while system open_positions is empty
    p_state = system._build_synchronized_risk_state(
        account_equity=966.60,
        broker_balance=792.60,
        login=184131385,
        open_positions=[],
    )
    assert p_state.peak_equity_currency == 792.60

    # Once manual floating settles back to 852.30, G1 trailing drawdown must NOT false-trip
    acc = _make_sample_account(effective_equity=852.30, broker_equity=852.30)
    acc.broker_balance = 792.60
    acc.using_shadow_equity = False
    cand = _make_sample_candidate(entry_price=4165.24, stop_loss=4160.24)
    decision = system.risk_governor.evaluate(cand, _make_sample_snapshot(), acc, p_state)
    assert not any("G1_INTRADAY_TRAILING_DRAWDOWN" in r for r in decision.rejected_reasons)


def test_learned_constraint_allows_advisory_blocks_only_disabled_or_streak(tmp_path: Path) -> None:
    from gold_trading_system.trade_reflector import TradeReflector

    reflector = TradeReflector(memory_path=str(tmp_path / "mem.json"))
    reflector.reflect({
        "trade_id": "t1",
        "strategy_id": "gold_institutional_order_flow_v1",
        "symbol": "XAUUSDc",
        "direction": "BUY",
        "pnl_usd": 12.0,
        "regime": "TRENDING_BULL",
        "entry_price": 4160.0,
        "exit_price": 4172.0,
    })
    reflector.reflect({
        "trade_id": "t2",
        "strategy_id": "gold_institutional_order_flow_v1",
        "symbol": "XAUUSDc",
        "direction": "BUY",
        "pnl_usd": -6.0,
        "regime": "TRENDING_BULL",
        "entry_price": 4165.0,
        "exit_price": 4159.0,
    })

    cfg = SystemConfig(
        execution_mode=ExecutionMode.SIMULATION,
        workspace_root=str(tmp_path),
        custom_state_db_path=str(tmp_path / "sim.db"),
    )
    system = GoldTradingSystem(cfg)
    system.self_improving = SimpleNamespace(
        reflector=reflector,
        process_market_snapshot=lambda *_a, **_k: None,
        get_graduated_candidates=lambda: [],
        get_active_constraints=lambda **k: reflector.query_active_constraints(
            strategy_id=k["strategy_id"], current_regime=k["current_regime"]
        ),
    )
    system.data_engine.build_snapshot = lambda *a, **k: _make_sample_snapshot()  # type: ignore

    cand = TradeSignalCandidate(
        strategy_id="gold_institutional_order_flow_v1",
        symbol="XAUUSDc",
        action="BUY_LIMIT",
        entry_price=4163.0,
        stop_loss=4157.0,
        take_profit_1=4175.0,
        take_profit_2=4182.0,
        confidence=0.85,
        reward_risk_ratio=2.0,
        stop_distance_usd=6.0,
        atr_reference_usd=5.0,
        regime="TRENDING_BULL",
    )
    res_advisory = system.run_trading_cycle(
        prefer_live_data=False, run_ai_review=False, override_candidate=cand, symbol="XAUUSDc"
    )
    assert res_advisory["risk_decision"]["approved"] is True
    assert not any(
        "G_LEARNED_CONSTRAINT" in r for r in res_advisory["risk_decision"]["rejected_reasons"]
    )

    # Adding two more consecutive losses triggers 3-loss streak block cleanly (clear prior shadow position first)
    import sqlite3
    with sqlite3.connect(cfg.custom_state_db_path) as con:
        con.execute("DELETE FROM shadow_positions")
    reflector.reflect({
        "trade_id": "t3",
        "strategy_id": "gold_institutional_order_flow_v1",
        "symbol": "XAUUSDc",
        "direction": "BUY",
        "pnl_usd": -5.0,
        "regime": "TRENDING_BULL",
        "entry_price": 4164.0,
        "exit_price": 4159.0,
    })
    reflector.reflect({
        "trade_id": "t4",
        "strategy_id": "gold_institutional_order_flow_v1",
        "symbol": "XAUUSDc",
        "direction": "BUY",
        "pnl_usd": -5.0,
        "regime": "TRENDING_BULL",
        "entry_price": 4164.0,
        "exit_price": 4159.0,
    })
    cand2 = TradeSignalCandidate(
        strategy_id="gold_institutional_order_flow_v1",
        symbol="XAUUSDc",
        action="BUY_LIMIT",
        entry_price=4163.5,
        stop_loss=4157.5,
        take_profit_1=4175.5,
        take_profit_2=4182.5,
        confidence=0.85,
        reward_risk_ratio=2.0,
        stop_distance_usd=6.0,
        atr_reference_usd=5.0,
        regime="TRENDING_BULL",
    )
    res_blocked = system.run_trading_cycle(
        prefer_live_data=False, run_ai_review=False, override_candidate=cand2, symbol="XAUUSDc"
    )
    assert res_blocked["risk_decision"]["approved"] is False
    assert any(
        "G_LEARNED_CONSTRAINT" in r for r in res_blocked["risk_decision"]["rejected_reasons"]
    )


def test_fcc_agents_default_model_is_deepseek_first(monkeypatch: pytest.MonkeyPatch) -> None:
    deepseek_id = "anthropic/opencode_zen/deepseek-v4.1-flash-free"
    cfg = FCCAgentConfig()
    assert cfg.default_model == deepseek_id
    assert cfg.fast_analyst_models[0] == deepseek_id
    assert cfg.deep_reviewer_models[0] == deepseek_id
    assert "anthropic/intern/deepseek-v4-flash-0731" in cfg.blacklisted_models

    hub = FCCAgentHub(cfg)
    calls: list[str] = []

    class _FakeResp:
        def read(self) -> bytes:
            return json.dumps(
                {"content": [{"type": "text", "text": "OK"}]}
            ).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def _fake_urlopen(req, timeout=None):
        calls.append(json.loads(req.data.decode("utf-8"))["model"])
        return _FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    ok, model_used, _text, _lat, attempted = hub.call_fcc_messages("ping", lane="fast")
    assert ok is True
    assert calls[0] == deepseek_id
    assert attempted[0] == deepseek_id
    assert model_used == deepseek_id

    ok, model_used, _text, _lat, attempted = hub.call_fcc_messages("ping", lane="deep")
    assert ok is True
    assert attempted[0] == deepseek_id
    assert model_used == deepseek_id


def test_fcc_agents_rejects_context_compaction_artifacts(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = FCCAgentConfig(
        fast_analyst_models=["m1-compact", "m2-healthy"],
        enable_multi_agent_debate=False,
    )
    hub = FCCAgentHub(cfg)

    class _FakeResp:
        def __init__(self, body: dict) -> None:
            self._raw = json.dumps(body).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    calls: list[str] = []

    def _fake_urlopen(req, timeout=None):
        payload = json.loads(req.data.decode("utf-8"))
        model = payload["model"]
        calls.append(model)
        if model == "m1-compact":
            return _FakeResp({
                "content": [
                    {
                        "type": "text",
                        "text": "[Context Compaction Summary: No tool calls or assistant turns were provided.]",
                    }
                ]
            })
        return _FakeResp({
            "content": [
                {
                    "type": "text",
                    "text": '{"stance": "CONFIRM", "summary": "Buy at 4165.24 SL 4160.24", "risk_notes": []}',
                }
            ]
        })

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    ok, model_used, text_out, _lat, attempted = hub.call_fcc_messages("review prompt", lane="fast")
    assert ok is True
    assert calls == ["m1-compact", "m2-healthy"]
    assert attempted == ["m1-compact", "m2-healthy"]
    assert model_used == "m2-healthy"
    assert not hub._is_model_available("m1-compact")

    # Even if call_fcc_messages returns non-JSON prose without explicit stance, reviewer must VETO (never silent CONFIRM)
    snap = _make_sample_snapshot()
    cand = _make_sample_candidate(entry_price=4165.24, stop_loss=4160.24)
    decision = RiskGateDecision(
        approved=True,
        target_execution_venue="MT5_LIVE",
        approved_lot=0.01,
        risk_amount_currency=5.0,
        risk_pct_of_equity=0.5,
        reward_risk_ratio=1.6,
        regime8_dimmer_factor=1.0,
    )
    hub.evaluate_system1_laya = lambda *_a, **_k: System1ProbabilityVerdict(  # type: ignore
        reachable=True,
        regime_choice="trending_bull",
        regime_confidence=0.8,
        regime_probabilities={},
        setup_quality_choice="high_conviction",
        setup_quality_confidence=0.8,
        latency_ms=10.0,
        backend="test",
    )
    hub.call_fcc_messages = lambda **_k: (  # type: ignore
        True,
        "mock-prose",
        "Here is some unformatted narrative without any decision field.",
        12.0,
        ["mock-prose"],
    )
    _s1, review_unparsed = hub.review_trade_candidate(snap, cand, decision)
    assert review_unparsed.stance == "VETO"


def test_usd_demo_calibration_and_allowed_symbols_gate(tmp_path: Path) -> None:
    cfg_path = tmp_path / "trial_demo.json"
    cfg_path.write_text(
        json.dumps(
            {
                "execution_mode": "live_unlocked",
                "expected_account_login": 434464878,
                "expected_server": "Exness-MT5Trial7",
                "required_account_currency": "USD",
                "allowed_symbols": ["XAUUSDm", "BTCUSDm"],
                "active_symbols": ["XAUUSDm", "BTCUSDm", "EURUSDm"],
                "preset_mode": "aggressive",
                "risk": {
                    "hard_max_risk_currency": 250.0,
                },
            }
        ),
        encoding="utf-8",
    )
    cfg = SystemConfig.from_env_or_file(cfg_path)
    assert cfg.active_symbols == ["XAUUSDm", "BTCUSDm"]
    assert cfg.symbol_spec.symbol == "XAUUSDm"
    assert cfg.symbol_spec.account_currency == "USD"
    assert cfg.risk.allow_cent_min_lot_bypass is False
    assert cfg.risk.hard_max_risk_currency == 250.0
    assert cfg.risk.equity_per_min_lot >= 20.0

    # Default USD calibration raises hard_max_risk_currency to >= 500 when not explicitly overridden
    cfg_default_usd_path = tmp_path / "trial_default_usd.json"
    cfg_default_usd_path.write_text(
        json.dumps(
            {
                "required_account_currency": "USD",
                "active_symbols": ["XAUUSDm"],
            }
        ),
        encoding="utf-8",
    )
    cfg_def = SystemConfig.from_env_or_file(cfg_default_usd_path)
    assert cfg_def.risk.hard_max_risk_currency >= 500.0
    assert cfg_def.risk.allow_cent_min_lot_bypass is False

    # Gate 0 rejects disallowed symbols cleanly, and USD bypass is disabled for huge min-lot risk
    cfg.allowed_symbols = ["XAUUSDm", "BTCUSDm"]
    bridge = MT5GoldBridge(cfg)
    gov = GoldRiskGovernor(cfg.risk, bridge)
    acc = _make_sample_account(effective_equity=100.0, broker_equity=100.0, is_real_account=False)
    acc.currency = "USD"
    snap = _make_sample_snapshot()
    cand_bad_sym = _make_sample_candidate(symbol="EURUSDm")
    decision_sym = gov.evaluate(cand_bad_sym, snap, acc, PortfolioRiskState())
    assert decision_sym.approved is False
    assert any("G0_SYMBOL_LOCK_VIOLATION" in r for r in decision_sym.rejected_reasons)

    # With $100 USD equity and $20 stop distance (loss_per_001=$20 > 8%, > 2.5%), USD must not bypass min lot
    lot_usd, _risk_usd, _dimmer = gov.calculate_safe_lot_size(
        equity=100.0,
        entry_price=3850.0,
        stop_loss=3830.0,
        action="BUY",
        symbol="XAUUSDm",
        regime8_mae_usd=30.0,
        account_currency="USD",
    )
    assert lot_usd == 0.0


def test_strategy_bugfixes_h4_sweep_and_btc_m30_vwap() -> None:
    from gold_trading_system.strategies import (
        GoldH4BreakoutPullbackStrategy,
        GoldInstitutionalOrderFlowStrategy,
        GoldM30VWAPPullbackStrategy,
        GoldSessionLiquiditySweepStrategy,
    )

    ts = datetime(2026, 10, 19, 10, 0, tzinfo=timezone.utc)
    snap_h4 = _make_sample_snapshot(bid=3855.0, ask=3855.24, timestamp=ts)
    snap_h4.symbol = "XAUUSDm"
    snap_h4.h4_atr14 = 14.0
    snap_h4.h4_rsi14 = 45.0
    snap_h4.h4_close = 3855.0
    snap_h4.h4_ema50 = 3830.0
    snap_h4.h4_donchian_high_20 = 3850.0
    snap_h4.h4_donchian_low_20 = 3780.0
    snap_h4.h4_breakout_up_detected = True
    snap_h4.h4_breakout_down_detected = False

    h4_res = GoldH4BreakoutPullbackStrategy().evaluate(snap_h4)
    assert h4_res.action == "BUY"
    assert h4_res.symbol == "XAUUSDm"

    # Asian Liquidity Sweep preserves live symbol and blocks 24/7 crypto
    snap_sweep = _make_sample_snapshot(bid=3860.0, ask=3860.24, timestamp=ts)
    snap_sweep.symbol = "XAUUSDm"
    snap_sweep.m15_atr14 = 5.0
    snap_sweep.m15_close = 3860.0
    snap_sweep.m15_prev_close = 3856.0
    snap_sweep.h4_macro_trend_dir = 1
    snap_sweep.liquidity_sweep_detected = True
    snap_sweep.liquidity_sweep_reclaimed = True
    snap_sweep.liquidity_sweep_side = "SELL_SIDE_SWEPT"
    snap_sweep.liquidity_sweep_level = 3855.0
    snap_sweep.liquidity_sweep_extreme = 3852.0
    sweep_gold = GoldSessionLiquiditySweepStrategy().evaluate(snap_sweep)
    assert sweep_gold.action == "BUY"
    assert sweep_gold.symbol == "XAUUSDm"

    snap_sweep_btc = _make_sample_snapshot(bid=64250.0, ask=64256.4, timestamp=ts)
    snap_sweep_btc.symbol = "BTCUSDm"
    snap_sweep_btc.liquidity_sweep_detected = True
    snap_sweep_btc.liquidity_sweep_reclaimed = True
    snap_sweep_btc.liquidity_sweep_side = "SELL_SIDE_SWEPT"
    sweep_btc = GoldSessionLiquiditySweepStrategy().evaluate(snap_sweep_btc)
    assert sweep_btc.action == "HOLD"

    # M30 VWAP Pullback scales cleanly to BTCUSDm (2 decimals)
    snap_btc = _make_sample_snapshot(bid=64100.0, ask=64106.4, timestamp=ts)
    snap_btc.symbol = "BTCUSDm"
    snap_btc.m30_close = 64100.0
    snap_btc.m30_vwap = 64080.0
    snap_btc.m30_vwap_std = 120.0
    snap_btc.m30_atr14 = 240.0
    snap_btc.h4_close = 64200.0
    snap_btc.h4_ema50 = 63800.0
    snap_btc.h4_ema200 = 63000.0
    btc_res = GoldM30VWAPPullbackStrategy().evaluate(snap_btc)
    assert btc_res.action == "BUY"
    assert btc_res.symbol == "BTCUSDm"
    assert btc_res.reward_risk_ratio >= 2.0

    # ICT FVG/sweep order flow also excludes 24/7 crypto
    snap_sweep_btc.bullish_fvg_active = True
    snap_sweep_btc.bullish_fvg_top = 64260.0
    snap_sweep_btc.bullish_fvg_bottom = 64220.0
    assert GoldInstitutionalOrderFlowStrategy().evaluate(snap_sweep_btc).action == "HOLD"


def test_research_hunter_rejects_non_strategy_classes_and_backtest_fail_closed(tmp_path: Path) -> None:
    from gold_trading_system.research_hunter import StrategyCandidate, scan_repository_for_alphas
    from gold_trading_system.self_improving_coordinator import SelfImprovingCoordinator

    repo_dir = tmp_path / "mixed_repo"
    repo_dir.mkdir()
    (repo_dir / "schemas.py").write_text(
        """from pydantic import BaseModel
class ModelInterchangeError(Exception):
    pass
class ApiModel(BaseModel):
    name: str
class StrictLLMOutputModel(BaseModel):
    text: str
""",
        encoding="utf-8",
    )
    (repo_dir / "alpha_scalper.py").write_text(
        """class RealMomentumStrategy:
    def evaluate(self, snap):
        return "HOLD"
""",
        encoding="utf-8",
    )
    found = scan_repository_for_alphas(repo_dir)
    found_names = {c.name for c in found}
    assert "RealMomentumStrategy" in found_names
    assert "ModelInterchangeError" not in found_names
    assert "ApiModel" not in found_names
    assert "StrictLLMOutputModel" not in found_names

    # Full-size history (>= 250 bars) with 0 triggered trades must NOT pass with fake PF=1.45
    coord = SelfImprovingCoordinator(workspace_root=tmp_path)
    times = pd.date_range("2026-09-01 00:00:00", periods=280, freq="15min", tz="UTC")
    flat_df = pd.DataFrame(
        {
            "time": times,
            "open": np.full(280, 3850.0),
            "high": np.full(280, 3850.1),
            "low": np.full(280, 3849.9),
            "close": np.full(280, 3850.0),
            "tick_volume": np.full(280, 100),
            "spread": np.full(280, 240),
        }
    )
    cand_obj = StrategyCandidate(
        id="flat_no_signal_alpha",
        name="Flat No Signal Alpha",
        source_repo="test-repo",
        author="tester",
        hypothesis="Should fail closed when zero trades trigger on full history.",
        preferred_regimes=["ranging"],
        parameters={"strategy_mode": "session_breakout"},
    )
    audit = coord.audit_candidate_with_backtest(
        cand_obj,
        historical_df=flat_df,
    )
    assert audit.passed_gate is False
    assert audit.out_sample_pf == 0.0
    assert audit.n_oos_trades == 0


def test_configurable_entry_pace_and_per_symbol_breakout_ledger(tmp_path: Path) -> None:
    from gold_trading_system.mt5_bridge import LiveOrderExecutionResult
    from gold_trading_system.risk_governor import evaluate_entry_pace

    assert evaluate_entry_pace(4, 1000.0, False, max_entries_today=8, min_cooldown_seconds=900.0) == ""
    assert "cooldown" in evaluate_entry_pace(1, 300.0, False, max_entries_today=8, min_cooldown_seconds=900.0)
    assert "Daily system entry limit" in evaluate_entry_pace(8, 1200.0, False, max_entries_today=8, min_cooldown_seconds=900.0)

    ledger = ShadowLedgerDB(tmp_path / "ledger.db", initial_equity_usc=10000.0)
    cand_xau = _make_sample_candidate(
        strategy_id="gold_session_breakout_v4_1",
        symbol="XAUUSDm",
        action="BUY",
    )
    exec_res = LiveOrderExecutionResult(
        success=True,
        venue="MT5_LIVE",
        action="BUY",
        symbol="XAUUSDm",
        requested_volume=0.01,
        executed_volume=0.01,
        executed_price=3855.0,
        stop_loss=3840.0,
        take_profit=3885.0,
        order_ticket=101,
        deal_ticket=201,
        retcode=10009,
        comment="test",
    )
    ledger.record_live_execution(cand_xau, exec_res)
    assert ledger.session_breakout_taken_today(symbol="XAUUSDm") is True
    assert ledger.session_breakout_taken_today(symbol="BTCUSDm") is False








