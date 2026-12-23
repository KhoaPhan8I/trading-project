"""Unit tests for Bayesian Dynamic Multi-Alpha Allocation & Performance Tracking (`test_bayesian_ensemble.py`)."""
import os
import tempfile
from datetime import datetime, timezone
import pytest

from gold_trading_system.bayesian_ensemble import (
    BayesianDistributionState,
    BayesianStrategyWeightTracker,
    DEFAULT_DECAY_FACTOR,
    DEFAULT_PRIOR_ALPHA,
    DEFAULT_PRIOR_BETA,
)
from gold_trading_system.strategies import TradeSignalCandidate


def _make_candidate(
    strategy_id: str,
    action: str = "BUY",
    confidence: float = 0.70,
    regime: str = "TRENDING_BULL",
    rrr: float = 2.0,
) -> TradeSignalCandidate:
    now_iso = datetime.now(timezone.utc).isoformat()
    return TradeSignalCandidate(
        strategy_id=strategy_id,
        symbol="XAUUSDc",
        action=action,
        entry_price=2650.0,
        stop_loss=2640.0 if "BUY" in action else 2660.0,
        take_profit_1=2670.0 if "BUY" in action else 2630.0,
        take_profit_2=2685.0 if "BUY" in action else 2615.0,
        confidence=confidence,
        reward_risk_ratio=rrr,
        stop_distance_usd=10.0,
        atr_reference_usd=5.0,
        regime=regime,
        rationale=["Test signal"],
        metrics={},
        timestamp=now_iso,
    )


def test_bayesian_distribution_state_prior() -> None:
    state = BayesianDistributionState()
    assert state.alpha == DEFAULT_PRIOR_ALPHA
    assert state.beta == DEFAULT_PRIOR_BETA
    assert state.trade_count == 0
    assert state.expected_win_rate() == pytest.approx(0.50, abs=1e-4)
    assert state.variance() > 0.0
    assert state.standard_deviation() > 0.0
    # Prior state with trade_count < 2 returns neutral 1.0x edge multiplier
    assert state.edge_multiplier() == 1.0


def test_bayesian_distribution_state_edge_and_dimmer() -> None:
    # High performing state: 8 wins, 2 losses
    winning_state = BayesianDistributionState(
        alpha=10.0,
        beta=4.0,
        trade_count=10,
        win_count=8,
        loss_count=2,
        total_pnl_usd=250.0,
    )
    assert winning_state.expected_win_rate() == pytest.approx(10.0 / 14.0, abs=1e-3)
    assert winning_state.edge_multiplier() > 1.10

    # Underperforming state: 2 wins, 8 losses -> Dimmer should attenuate
    losing_state = BayesianDistributionState(
        alpha=3.0,
        beta=9.0,
        trade_count=10,
        win_count=2,
        loss_count=8,
        total_pnl_usd=-180.0,
    )
    assert losing_state.expected_win_rate() == pytest.approx(3.0 / 12.0, abs=1e-3)
    # Win rate 25% is below 30% -> dimmer cuts to 0.0
    assert losing_state.edge_multiplier() == 0.0

    # Mildly below benchmark (e.g. 33% win rate) -> dimmer cuts to 0.25
    marginal_state = BayesianDistributionState(
        alpha=3.5,
        beta=7.0,
        trade_count=8,
        win_count=3,
        loss_count=5,
    )
    assert marginal_state.expected_win_rate() == pytest.approx(3.5 / 10.5, abs=1e-3)
    assert marginal_state.edge_multiplier() == 0.25


def test_bayesian_online_update_with_exponential_decay() -> None:
    tracker = BayesianStrategyWeightTracker(decay_factor=0.94)
    sid = "gold_vwap_convexity_champion_v1"
    regime = "TRENDING_BULL"

    # Prior check
    prior_st = tracker.get_state(sid, regime)
    assert prior_st.alpha == 2.0
    assert prior_st.beta == 2.0

    # Record 1 win:
    # alpha_new = 0.94 * 2.0 + 1.0 = 2.88
    # beta_new = 0.94 * 2.0 + 0.0 = 1.88
    st1 = tracker.record_trade_outcome(sid, regime, pnl_usd=45.0, won=True)
    assert st1.trade_count == 1
    assert st1.win_count == 1
    assert st1.alpha == pytest.approx(2.88, abs=1e-3)
    assert st1.beta == pytest.approx(1.88, abs=1e-3)

    # Record 1 loss:
    # alpha_new = 0.94 * 2.88 + 0.0 = 2.7072
    # beta_new = 0.94 * 1.88 + 1.0 = 2.7672
    st2 = tracker.record_trade_outcome(sid, regime, pnl_usd=-30.0, won=False)
    assert st2.trade_count == 2
    assert st2.loss_count == 1
    assert st2.alpha == pytest.approx(2.7072, abs=1e-3)
    assert st2.beta == pytest.approx(2.7672, abs=1e-3)


def test_regime_weights_allocation() -> None:
    tracker = BayesianStrategyWeightTracker()
    s1 = "strat_winner"
    s2 = "strat_loser"
    regime = "RANGING"

    # Train s1 with 5 consecutive wins in RANGING
    for _ in range(5):
        tracker.record_trade_outcome(s1, regime, pnl_usd=50.0, won=True)

    # Train s2 with 5 consecutive losses in RANGING
    for _ in range(5):
        tracker.record_trade_outcome(s2, regime, pnl_usd=-40.0, won=False)

    weights = tracker.compute_regime_weights([s1, s2], regime=regime)
    assert weights[s1] > weights[s2]
    assert pytest.approx(sum(weights.values()), abs=1e-3) == 1.0


def test_bayesian_consensus_directional_resolution() -> None:
    tracker = BayesianStrategyWeightTracker()
    regime = "TRENDING_BULL"

    c_trend = _make_candidate("gold_trend_pullback_harvest_v44", action="BUY", confidence=0.75)
    c_fader = _make_candidate("gold_vwap_fader_v1", action="SELL", confidence=0.60)

    # Give trend pullback winning history in TRENDING_BULL
    for _ in range(4):
        tracker.record_trade_outcome(c_trend.strategy_id, regime, pnl_usd=30.0, won=True)

    winner, candidates, weights = tracker.resolve_consensus([c_trend, c_fader], regime=regime)

    assert winner.action == "BUY"
    assert "trend" in winner.strategy_id.lower()
    assert weights[c_trend.strategy_id] > weights[c_fader.strategy_id]


def test_bayesian_extreme_regime_convexity_precedence() -> None:
    tracker = BayesianStrategyWeightTracker()
    regime = "EXTREME_VWAP_OVERSOLD"

    c_convex = _make_candidate("gold_vwap_convexity_champion_v1", action="BUY", confidence=0.85)
    c_other = _make_candidate("gold_other_strat", action="SELL", confidence=0.80)

    winner, _, weights = tracker.resolve_consensus([c_convex, c_other], regime=regime)

    # Extreme exhaustion regime must preserve convexity champion structural priority
    assert winner.strategy_id == "gold_vwap_convexity_champion_v1"
    assert winner.action == "BUY"
    assert any("Bayesian Allocation" in r for r in winner.rationale)


def test_bayesian_atomic_persistence() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        state_file = os.path.join(tmpdir, "bayesian_weights.json")
        tracker1 = BayesianStrategyWeightTracker(persistence_path=state_file)

        # Record some trades
        tracker1.record_trade_outcome("strat_alpha", "TRENDING_BULL", pnl_usd=100.0, won=True)
        tracker1.record_trade_outcome("strat_alpha", "TRENDING_BULL", pnl_usd=50.0, won=True)
        tracker1.record_trade_outcome("strat_beta", "RANGING", pnl_usd=-40.0, won=False)

        assert os.path.exists(state_file)

        # Reload in a clean tracker instance
        tracker2 = BayesianStrategyWeightTracker(persistence_path=state_file)
        st_alpha = tracker2.get_state("strat_alpha", "TRENDING_BULL")
        assert st_alpha.trade_count == 2
        assert st_alpha.win_count == 2
        assert st_alpha.total_pnl_usd == 150.0

        st_beta = tracker2.get_state("strat_beta", "RANGING")
        assert st_beta.trade_count == 1
        assert st_beta.loss_count == 1
        assert st_beta.total_pnl_usd == -40.0
