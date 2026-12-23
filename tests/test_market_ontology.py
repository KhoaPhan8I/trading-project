"""Unit tests for Financial Market Semantic Ontology Layer & Gate 0 Grounding (`market_ontology.py`)."""
from __future__ import annotations

from datetime import datetime, timezone
import pytest

from gold_trading_system.config import ExecutionMode, RiskGovernorConfig, SystemConfig
from gold_trading_system.data_engine import MultiTimeframeGoldSnapshot
from gold_trading_system.market_ontology import (
    MarketEntityType,
    MarketOntologyRegistry,
    RelationshipType,
    market_ontology_registry,
)
from gold_trading_system.mt5_bridge import AccountSnapshot, MT5GoldBridge
from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState
from gold_trading_system.strategies import TradeSignalCandidate


def test_market_ontology_registry_bootstrap():
    """Verify core certified metrics, nodes, edges, and invariants exist in the ontology."""
    reg = MarketOntologyRegistry()

    # 1. Metrics
    assert "atr14" in reg.metrics
    assert reg.metrics["atr14"].min_bound == 0.5
    assert "rsi14" in reg.metrics
    assert "reward_risk_ratio" in reg.metrics
    assert "spread_points" in reg.metrics

    # 2. Entities
    assert "asset:xauusdc" in reg.nodes
    assert reg.nodes["asset:xauusdc"].entity_type == MarketEntityType.ASSET
    assert reg.nodes["asset:xauusdc"].attributes["contract_size"] == 100.0

    assert "boundary:zero_manual_interference" in reg.nodes
    assert reg.nodes["boundary:zero_manual_interference"].attributes["autonomous_magic"] == 20261019
    assert reg.nodes["boundary:zero_manual_interference"].attributes["manual_magic"] == 0

    assert "boundary:capital_preservation" in reg.nodes
    assert reg.nodes["boundary:capital_preservation"].attributes["max_risk_per_trade_pct"] == 1.0

    # 3. Export
    summary = reg.export_semantic_summary()
    assert summary["entity_count"] >= 5
    assert summary["metric_count"] >= 4


def test_signal_grounding_valid_buy():
    """Verify that a compliant BUY signal passes all certified ontology invariants."""
    res = market_ontology_registry.validate_signal_grounding(
        strategy_id="gold_session_breakout",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=2650.0,
        stop_loss=2640.0,
        take_profit=2665.0,  # 15.0 / 10.0 = 1.5 RR
        current_spread_pts=15.0,
        current_time_utc=datetime(2026, 11, 9, 8, 30, tzinfo=timezone.utc),
    )
    assert res.valid is True
    assert len(res.violated_invariants) == 0
    assert "boundary:capital_preservation" in res.grounded_entity_ids
    assert "boundary:zero_manual_interference" in res.grounded_entity_ids


def test_signal_grounding_valid_sell():
    """Verify that a compliant SELL signal passes all certified ontology invariants."""
    res = market_ontology_registry.validate_signal_grounding(
        strategy_id="gold_order_flow",
        symbol="XAUUSDc",
        action="SELL",
        entry_price=2650.0,
        stop_loss=2660.0,
        take_profit=2635.0,  # 15.0 / 10.0 = 1.5 RR
        current_spread_pts=20.0,
        current_time_utc=datetime(2026, 11, 9, 14, 0, tzinfo=timezone.utc),
    )
    assert res.valid is True
    assert len(res.violated_invariants) == 0


def test_signal_grounding_invariants_violations():
    """Verify ontology catches inverted stops, missing stops, and sub-par RR ratios."""
    # 1. Inverted stop loss for BUY
    res_inv_buy = market_ontology_registry.validate_signal_grounding(
        strategy_id="gold_session_breakout",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=2650.0,
        stop_loss=2655.0,  # Invalid: SL above entry on BUY
        take_profit=2670.0,
        current_spread_pts=15.0,
        current_time_utc=datetime(2026, 11, 9, 8, 30, tzinfo=timezone.utc),
    )
    assert res_inv_buy.valid is False
    assert any("BUY order stop_loss" in v for v in res_inv_buy.violated_invariants)

    # 2. Inverted stop loss for SELL
    res_inv_sell = market_ontology_registry.validate_signal_grounding(
        strategy_id="gold_session_breakout",
        symbol="XAUUSDc",
        action="SELL",
        entry_price=2650.0,
        stop_loss=2645.0,  # Invalid: SL below entry on SELL
        take_profit=2630.0,
        current_spread_pts=15.0,
        current_time_utc=datetime(2026, 11, 9, 8, 30, tzinfo=timezone.utc),
    )
    assert res_inv_sell.valid is False
    assert any("SELL order stop_loss" in v for v in res_inv_sell.violated_invariants)

    # 3. Missing stop loss
    res_no_sl = market_ontology_registry.validate_signal_grounding(
        strategy_id="gold_session_breakout",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=2650.0,
        stop_loss=0.0,  # Invalid: No hard SL
        take_profit=2670.0,
        current_spread_pts=15.0,
        current_time_utc=datetime(2026, 11, 9, 8, 30, tzinfo=timezone.utc),
    )
    assert res_no_sl.valid is False
    assert any("Mandatory Stop Loss is missing" in v for v in res_no_sl.violated_invariants)

    # 4. Inadequate Reward / Risk ratio (< 1.5 for breakout)
    res_bad_rr = market_ontology_registry.validate_signal_grounding(
        strategy_id="gold_session_breakout",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=2650.0,
        stop_loss=2640.0,
        take_profit=2655.0,  # 5.0 / 10.0 = 0.5 RR (< 1.5)
        current_spread_pts=15.0,
        current_time_utc=datetime(2026, 11, 9, 8, 30, tzinfo=timezone.utc),
    )
    assert res_bad_rr.valid is False
    assert any("Reward/Risk" in v for v in res_bad_rr.violated_invariants)

    # 5. Abnormal spread spike exceeding bounds
    res_spread = market_ontology_registry.validate_signal_grounding(
        strategy_id="gold_session_breakout",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=2650.0,
        stop_loss=2640.0,
        take_profit=2665.0,
        current_spread_pts=1500.0,  # Exceeds certified 1000.0 pts limit
        current_time_utc=datetime(2026, 11, 9, 8, 30, tzinfo=timezone.utc),
    )
    assert res_spread.valid is False
    assert any("spread" in v.lower() for v in res_spread.violated_invariants)


def test_risk_governor_gate0_evaluation():
    """Verify that RiskGovernor strictly executes Gate 0 and rejects non-grounded signals."""
    sys_config = SystemConfig()
    bridge = MT5GoldBridge(sys_config)
    governor = GoldRiskGovernor(sys_config.risk, bridge)

    from tests.test_gold_trading_system import _make_sample_account, _make_sample_snapshot

    snapshot = _make_sample_snapshot(
        bid=2650.0,
        ask=2650.2,
        spread_points=20,
        timestamp=datetime(2026, 11, 9, 9, 0, tzinfo=timezone.utc),
    )
    account = _make_sample_account(
        effective_equity=1000.0,
        broker_equity=1000.0,
        is_real_account=True,
    )
    state = PortfolioRiskState()

    # 1. Candidate with inverted stop loss
    invalid_candidate = TradeSignalCandidate(
        strategy_id="gold_session_breakout",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=2650.0,
        stop_loss=2660.0,  # INVERTED SL
        take_profit_1=2670.0,
        take_profit_2=2680.0,
        confidence=0.85,
        reward_risk_ratio=2.0,
        stop_distance_usd=10.0,
        atr_reference_usd=5.0,
        regime="TRENDING_EXPANSION",
        signal_id="TEST_SIG_001",
    )

    decision = governor.evaluate(invalid_candidate, snapshot, account, state)
    assert decision.approved is False
    assert any("G0_ONTOLOGY_INVARIANT" in r for r in decision.rejected_reasons)

    # 2. Valid candidate
    valid_candidate = TradeSignalCandidate(
        strategy_id="gold_session_breakout",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=2650.0,
        stop_loss=2640.0,
        take_profit_1=2665.0,  # 15.0 / 10.0 = 1.5 RR
        take_profit_2=2675.0,
        confidence=0.85,
        reward_risk_ratio=1.5,
        stop_distance_usd=10.0,
        atr_reference_usd=5.0,
        regime="TRENDING_EXPANSION",
        signal_id="TEST_SIG_002",
    )
    valid_decision = governor.evaluate(valid_candidate, snapshot, account, state)
    assert any("G0_ONTOLOGY_GROUNDED" in g for g in valid_decision.passed_gates)
