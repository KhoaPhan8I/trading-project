"""Tests for Self-Improving Coordinator (`gold_trading_system/self_improving_coordinator.py`)."""
import json
from pathlib import Path
import pytest

from gold_trading_system.self_improving_coordinator import (
    SelfImprovingCoordinator,
    SelfImprovingCycleReport,
)
from gold_trading_system.strategy_incubator import IncubatedTrade


def test_self_improving_cycle_execution(tmp_path):
    coordinator = SelfImprovingCoordinator(
        workspace_root=tmp_path,
        db_path=tmp_path / "data" / "incubator.sqlite",
        memory_path=tmp_path / "data" / "trade_memory.json",
    )

    # 1. Run full discovery & audit cycle
    report = coordinator.run_improvement_cycle(
        scan_repos=False,  # Use built-in catalog for deterministic testing
        simulate_sample_trades=True,
    )

    assert isinstance(report, SelfImprovingCycleReport)
    assert report.discovered_count >= 5
    assert report.audited_count >= 5
    assert len(report.incubating_strategy_ids) > 0
    assert report.cycle_timestamp is not None

    # Check persistence of candidates
    candidates_file = tmp_path / "data" / "discovered_strategies.json"
    assert candidates_file.is_file()

    # Check database creation
    assert (tmp_path / "data" / "incubator.sqlite").is_file()


def test_coordinator_reflection_and_filtering(tmp_path):
    coordinator = SelfImprovingCoordinator(
        workspace_root=tmp_path,
        db_path=tmp_path / "data" / "incubator.sqlite",
        memory_path=tmp_path / "data" / "trade_memory.json",
    )

    # Ingest a losing trade to generate a reflection lesson
    bad_trade = {
        "trade_id": "T_TEST_LOSS",
        "strategy_id": "asian_range_breakout",
        "symbol": "XAUUSDc",
        "direction": "BUY",
        "entry_price": 2720.0,
        "exit_price": 2715.0,
        "pnl_usd": -5.0,
        "regime": "choppy",
        "holding_seconds": 1200,
        "slippage_points": 11.5,
    }
    lesson = coordinator.record_and_reflect_trade(bad_trade)
    assert lesson.outcome == "LOSS"
    assert len(lesson.actionable_constraints) > 0

    # Query constraints for active trading
    constraints = coordinator.get_active_constraints(
        strategy_id="asian_range_breakout",
        current_regime="choppy",
    )
    assert len(constraints) > 0
    assert any("breakout" in c.lower() or "choppy" in c.lower() or "slippage" in c.lower() for c in constraints)


def test_coordinator_process_market_snapshot_and_shadow_execution(tmp_path):
    coordinator = SelfImprovingCoordinator(
        workspace_root=tmp_path,
        db_path=tmp_path / "data" / "incubator.sqlite",
        memory_path=tmp_path / "data" / "trade_memory.json",
    )
    # Register candidate
    from gold_trading_system.research_hunter import StrategyCandidate
    cand = StrategyCandidate(
        id="cand_test_rsi",
        name="Test RSI Reversion",
        source_repo="local_test",
        author="quant",
        hypothesis="Mean reversion on extreme RSI",
        preferred_regimes=["ranging"],
        parameters={
            "entry_logic": "RSI < 30 -> BUY, RSI > 70 -> SELL",
            "exit_logic": "SL: 5.0, TP: 10.0",
        },
        status="INCUBATING",
    )
    coordinator.incubator.register_candidate(cand)

    # Create mock snapshot class
    class MockSnapshot:
        timestamp = "2026-11-09T10:00:00Z"
        m15_close = 2700.0
        m15_prev_close = 2698.0
        m15_prev_high = 2702.0
        m15_prev_low = 2695.0
        m15_rsi14 = 25.0  # Oversold -> triggers BUY in incubator
        vwap = 2705.0
        vwap_std = 2.0
        m15_atr14 = 3.0
        detected_regime = "ranging"
        symbol = "XAUUSDc"

    snap = MockSnapshot()
    res1 = coordinator.process_market_snapshot(snap)
    assert res1["processed"] is True
    assert res1["opened_positions_count"] == 1
    assert res1["active_positions_count"] == 1

    # Next bar: price jumps to trigger TP (entry was 2700, TP is 2700 + 10 = 2710)
    class MockSnapshotTP:
        timestamp = "2026-11-09T10:15:00Z"
        m15_close = 2712.0
        m15_prev_close = 2700.0
        m15_prev_high = 2715.0
        m15_prev_low = 2699.0
        m15_rsi14 = 50.0  # Neutral RSI -> no new signal
        vwap = 2710.0
        vwap_std = 5.0
        m15_atr14 = 3.0
        detected_regime = "ranging"
        symbol = "XAUUSDc"

    snap2 = MockSnapshotTP()
    res2 = coordinator.process_market_snapshot(snap2)
    assert res2["processed"] is True
    assert res2["closed_trades_count"] == 1
    assert res2["new_lessons_count"] == 1
    assert res2["active_positions_count"] == 0

    # Verify telemetry has updated
    telemetry = coordinator.get_telemetry()
    assert telemetry["incubating_count"] >= 1
    assert len(telemetry["recent_lessons"]) >= 1


def test_graduated_candidate_bayesian_integration(tmp_path):
    from gold_trading_system.strategies import GoldConsensusCoordinator, MultiTimeframeGoldSnapshot
    from gold_trading_system.research_hunter import StrategyCandidate
    from datetime import datetime, timezone

    # 1. Initialize consensus coordinator with temporary bayesian weights file
    weights_path = tmp_path / "bayesian_weights.json"
    consensus = GoldConsensusCoordinator(bayesian_persistence_path=str(weights_path))

    # 2. Create a graduated candidate
    graduated_cand = StrategyCandidate(
        id="graduated_rsi_fader",
        name="Graduated Institutional RSI Fader",
        source_repo="quant-alpha-catalog",
        author="Institutional Quant",
        hypothesis="Mean reversion fader on oversold RSI in ranging regime",
        preferred_regimes=["ranging"],
        parameters={
            "entry_logic": "RSI < 30 -> BUY, RSI > 70 -> SELL",
            "exit_logic": "SL: 5.0, TP: 10.0",
        },
        status="GRADUATED",
    )

    # 3. Register into consensus
    consensus.register_graduated_candidate(graduated_cand)
    registered_ids = [getattr(s, "strategy_id", None) for s in consensus.dynamic_strategies]
    assert "graduated_rsi_fader" in registered_ids

    # 4. Create snapshot that triggers this graduated strategy
    from tests.test_gold_trading_system import _make_sample_snapshot
    snap = _make_sample_snapshot(
        bid=2700.0,
        ask=2700.2,
        detected_regime="ranging",
    )
    snap.m15_close = 2700.0
    snap.m15_rsi14 = 24.0  # Triggers BUY signal
    snap.m15_prev_close = 2702.0
    snap.vwap = 2702.0

    # 5. Evaluate all strategies in consensus
    best, all_candidates = consensus.evaluate_all(snap)
    cand_ids = [c.strategy_id for c in all_candidates]
    assert "graduated_rsi_fader" in cand_ids

    # Check signal details
    grad_signal = next(c for c in all_candidates if c.strategy_id == "graduated_rsi_fader")
    assert grad_signal.action == "BUY"
    assert grad_signal.entry_price == 2700.0
    assert grad_signal.stop_loss == 2695.0
    assert grad_signal.take_profit_1 == 2710.0

    # 6. Verify Bayesian tracker can track and update state for this strategy
    assert consensus.bayesian_tracker is not None
    state_before = consensus.bayesian_tracker.get_state("graduated_rsi_fader", "ranging")
    assert state_before.alpha == 2.0
    assert state_before.beta == 2.0

    # Simulate a win outcome update in Bayesian tracker
    consensus.bayesian_tracker.update_outcome("graduated_rsi_fader", "ranging", won=True)
    state_after = consensus.bayesian_tracker.get_state("graduated_rsi_fader", "ranging")
    assert state_after.alpha > 2.0
    assert state_after.expected_win_rate() > 0.50
    assert state_after.edge_multiplier() >= 1.0


def test_coordinator_backtester_integration(tmp_path):
    import pandas as pd
    import numpy as np

    coordinator = SelfImprovingCoordinator(
        workspace_root=tmp_path,
        db_path=tmp_path / "data" / "incubator.sqlite",
        memory_path=tmp_path / "data" / "trade_memory.json",
    )

    # 1. Verify backtester is instantiated
    assert coordinator.backtester is not None

    # 2. Create minimal synthetic historical M15 bars
    dates = pd.date_range("2026-11-01 00:00:00", periods=50, freq="15min", tz="UTC")
    df_m15 = pd.DataFrame({
        "time": dates,
        "open": 2700.0 + np.sin(np.linspace(0, 10, 50)) * 5.0,
        "high": 2705.0 + np.sin(np.linspace(0, 10, 50)) * 5.0,
        "low": 2695.0 + np.sin(np.linspace(0, 10, 50)) * 5.0,
        "close": 2701.0 + np.sin(np.linspace(0, 10, 50)) * 5.0,
        "volume": 100.0,
        "spread": 240.0,
    })

    from gold_trading_system.research_hunter import StrategyCandidate
    cand = StrategyCandidate(
        id="asian_range_breakout",
        name="Asian Range Breakout",
        source_repo="quant-catalog",
        author="quant",
        hypothesis="Breakout of Asian range",
        preferred_regimes=["trending_bull", "trending_bear"],
        parameters={"entry_logic": "breakout"},
        status="DISCOVERED",
    )

    # Audit candidate with short historical bars (<250) must fail closed
    audit = coordinator.audit_candidate_with_backtest(cand, historical_df=df_m15)
    assert audit.candidate_id == "asian_range_breakout"
    assert audit.passed_gate is False
    assert audit.dsr >= 0.0
    assert audit.observed_sharpe >= 0.0

    # Run improvement cycle with short historical_df -> fails closed (no synthetic inflation)
    report_short = coordinator.run_improvement_cycle(
        scan_repos=False,
        simulate_sample_trades=False,
        historical_df=df_m15,
    )
    assert report_short.audited_count >= 5
    assert report_short.passed_count == 0
    assert report_short.rejected_count == report_short.audited_count

    # Run with sufficient historical bars (>=300) to exercise genuine backtest engine path
    dates_long = pd.date_range("2026-10-01 00:00:00", periods=320, freq="15min", tz="UTC")
    base = 2700.0 + np.linspace(0.0, 25.0, 320) + np.sin(np.linspace(0, 24, 320)) * 4.0
    df_m15_long = pd.DataFrame({
        "time": dates_long,
        "open": base,
        "high": base + 3.0,
        "low": base - 3.0,
        "close": base + 0.5,
        "volume": 120.0,
        "spread": 240.0,
    })
    report_long = coordinator.run_improvement_cycle(
        scan_repos=False,
        simulate_sample_trades=False,
        historical_df=df_m15_long,
    )
    assert report_long.audited_count >= 5
    assert report_long.passed_count + report_long.rejected_count == report_long.audited_count


