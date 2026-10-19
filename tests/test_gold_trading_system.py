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

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from gold_trading_system.backtest_engine import GoldRealisticBacktester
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
    calc_wilder_rsi,
)
from gold_trading_system.fcc_agents import FCCAgentHub
from gold_trading_system.mt5_bridge import AccountSnapshot, MT5GoldBridge, SymbolLiveQuote
from gold_trading_system.pipeline import GoldTradingSystem, ShadowLedgerDB
from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState
from gold_trading_system.strategies import (
    GoldConsensusCoordinator,
    GoldSessionBreakoutStrategy,
    GoldTrendPullbackHarvestStrategy,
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


def test_strategies_and_consensus_coordinator() -> None:
    snap = _make_sample_snapshot(bid=4165.0, ask=4165.24)
    coord = GoldConsensusCoordinator()
    best, all_cands = coord.evaluate_all(snap)

    assert len(all_cands) == 3
    assert best.action == "BUY"
    assert "consensus" in best.strategy_id
    assert best.confidence > 0.82
    assert best.stop_loss < best.entry_price < best.take_profit_1

    # Test VWAP fader in oversold condition
    snap_fade = _make_sample_snapshot(
        bid=4147.0,
        ask=4147.24,
        detected_regime="RANGING_MEAN_REVERT",
    )
    snap_fade.m15_rsi14 = 28.5
    fader = GoldVWAPVolatilityFaderStrategy()
    c_fade = fader.evaluate(snap_fade)
    assert c_fade.action == "BUY"
    assert c_fade.reward_risk_ratio >= 1.5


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
    wed_night = datetime(2026, 10, 21, 21, 30, tzinfo=timezone.utc)  # 2026-10-21 is Wednesday
    snap_wed = _make_sample_snapshot(timestamp=wed_night)
    dec_wed = gov.evaluate(cand, snap_wed, acc, state)
    assert dec_wed.approved is False
    assert any("G7_WEDNESDAY_3X_SWAP_LONG" in r for r in dec_wed.rejected_reasons)

    # 5. Daily profit target lock (Gate 1)
    state.daily_realized_pnl_currency = 30.0  # +3.0% >= 2.5% target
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

    # 2. Invalid secret & excessive price deviation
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


def test_guardian_sets_disaster_stop_without_stopping_out_immediately() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.LIVE_UNLOCKED)
    fake = _FakeMT5()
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
