"""Tests for Strategy Incubator (`gold_trading_system/strategy_incubator.py`)."""
from datetime import datetime, timezone
from pathlib import Path
import pytest

from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.strategy_incubator import (
    StrategyIncubator,
    IncubatedTrade,
    IncubationMetrics,
    PaperPosition,
)


def test_incubator_registration_and_shadow_execution(tmp_path):
    db_file = tmp_path / "incubator.sqlite"
    incubator = StrategyIncubator(db_path=db_file)
    cand = StrategyCandidate(
        id="cand_test",
        name="Candidate Test",
        source_repo="quant-research",
        author="quant",
        hypothesis="test",
        preferred_regimes=["ranging"],
        parameters={},
        status="DISCOVERED",
    )
    incubator.register_candidate(cand)
    assert incubator.is_registered("cand_test")
    assert not incubator.is_registered("non_existent")

    # Record shadow trade
    trade = IncubatedTrade(
        trade_id="ST_001",
        strategy_id="cand_test",
        direction="BUY",
        entry_price=2700.0,
        exit_price=2708.5,
        pnl_usd=8.5,
        regime="ranging",
        timestamp=datetime.now(timezone.utc).isoformat(),
    )
    incubator.record_trade(trade)

    metrics = incubator.get_candidate_metrics("cand_test")
    assert isinstance(metrics, IncubationMetrics)
    assert metrics.trade_count == 1
    assert metrics.win_rate == 1.0
    assert metrics.total_pnl == 8.5
    assert metrics.profit_factor == float("inf") or metrics.profit_factor >= 100.0


def test_incubator_multiple_trades_metrics_and_graduation(tmp_path):
    db_file = tmp_path / "incubator.sqlite"
    incubator = StrategyIncubator(
        db_path=db_file,
        graduation_min_trades=5,
        graduation_min_pf=1.15,
        graduation_max_dd_pct=15.0,
    )
    cand = StrategyCandidate(
        id="alpha_scalper_01",
        name="Alpha Scalper 01",
        source_repo="TradingAgents",
        author="quant",
        hypothesis="scalper test",
        preferred_regimes=["trending_up"],
        status="INCUBATING",
    )
    incubator.register_candidate(cand)

    # Record 5 winning trades and 1 losing trade
    pnls = [10.0, 15.0, -8.0, 12.0, 20.0, -5.0]
    for i, pnl in enumerate(pnls):
        trade = IncubatedTrade(
            trade_id=f"T_{i:03d}",
            strategy_id="alpha_scalper_01",
            direction="BUY" if pnl > 0 else "SELL",
            entry_price=2700.0,
            exit_price=2700.0 + pnl,
            pnl_usd=pnl,
            regime="trending_up",
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        incubator.record_trade(trade)

    metrics = incubator.get_candidate_metrics("alpha_scalper_01")
    assert metrics.trade_count == 6
    assert metrics.winning_trades == 4
    assert metrics.losing_trades == 2
    assert round(metrics.win_rate, 2) == 0.67
    assert metrics.total_pnl == 44.0
    assert metrics.gross_profit == 57.0
    assert metrics.gross_loss == 13.0
    assert round(metrics.profit_factor, 2) == round(57.0 / 13.0, 2)

    status = incubator.evaluate_graduation("alpha_scalper_01")
    assert status == "GRADUATED"


def test_incubator_decommission_on_severe_drawdown(tmp_path):
    db_file = tmp_path / "incubator.sqlite"
    incubator = StrategyIncubator(
        db_path=db_file,
        graduation_min_trades=5,
        max_allowable_loss_usd=-50.0,
    )
    cand = StrategyCandidate(
        id="bad_strategy",
        name="Bad Strategy",
        source_repo="unknown",
        author="quant",
        hypothesis="failing",
        preferred_regimes=["ranging"],
        status="INCUBATING",
    )
    incubator.register_candidate(cand)

    # Severe continuous losses
    for i in range(4):
        incubator.record_trade(
            IncubatedTrade(
                trade_id=f"BAD_{i}",
                strategy_id="bad_strategy",
                direction="BUY",
                entry_price=2700.0,
                exit_price=2680.0,
                pnl_usd=-20.0,
                regime="ranging",
            )
        )

    metrics = incubator.get_candidate_metrics("bad_strategy")
    assert metrics.total_pnl == -80.0
    status = incubator.evaluate_graduation("bad_strategy")
    assert status == "DECOMMISSIONED"


def test_incubator_paper_position_lifecycle_and_process_bar(tmp_path):
    db_file = tmp_path / "incubator.sqlite"
    incubator = StrategyIncubator(db_path=db_file)

    cand = StrategyCandidate(
        id="vwap_fader_m15",
        name="M15 Dynamic VWAP Mean Reversion Fader",
        source_repo="internal-quant",
        author="quant",
        hypothesis="test fader",
        preferred_regimes=["ranging", "choppy"],
        parameters={"rsi_oversold": 25.0, "rsi_overbought": 75.0},
        status="INCUBATING",
    )
    incubator.register_candidate(cand)

    # 1. Test manual open_position & get_open_positions
    pos = PaperPosition(
        position_id="POS_001",
        strategy_id="vwap_fader_m15",
        direction="BUY",
        entry_price=2700.0,
        entry_time="2026-11-09T10:00:00Z",
        stop_loss=2690.0,
        take_profit=2715.0,
        volume=0.01,
        regime="ranging",
    )
    incubator.open_position(pos)
    open_positions = incubator.get_open_positions()
    assert len(open_positions) == 1
    assert open_positions[0].position_id == "POS_001"
    assert open_positions[0].entry_price == 2700.0

    # 2. Bar that doesn't trigger SL or TP
    neutral_bar = {
        "time": "2026-11-09T10:15:00Z",
        "open": 2702.0,
        "high": 2705.0,
        "low": 2695.0,
        "close": 2703.0,
    }
    res1 = incubator.process_bar(neutral_bar)
    assert res1["processed"] is True
    assert res1["closed_trades_count"] == 0
    assert len(incubator.get_open_positions()) == 1

    # 3. Bar that hits Take Profit (high >= 2715.0)
    tp_bar = {
        "time": "2026-11-09T10:30:00Z",
        "open": 2703.0,
        "high": 2716.5,
        "low": 2701.0,
        "close": 2715.5,
    }
    res2 = incubator.process_bar(tp_bar)
    assert res2["closed_trades_count"] == 1
    assert len(incubator.get_open_positions()) == 0

    trades = incubator.get_candidate_trades("vwap_fader_m15")
    assert len(trades) == 1
    assert trades[0].trade_id == "POS_001"
    assert trades[0].exit_price == 2715.0
    assert trades[0].pnl_usd == 15.0  # 2715 - 2700

    # 4. Bar that generates a new BUY signal for vwap_fader_m15 (RSI oversold)
    signal_bar = {
        "time": "2026-11-09T10:45:00Z",
        "open": 2685.0,
        "high": 2686.0,
        "low": 2678.0,
        "close": 2680.0,
    }
    indicators = {"rsi": 22.0, "vwap": 2690.0, "vwap_stdev": 2.0}
    res3 = incubator.process_bar(signal_bar, indicators=indicators, regime="ranging")
    assert res3["opened_positions_count"] == 1
    open_positions_after = incubator.get_open_positions("vwap_fader_m15")
    assert len(open_positions_after) == 1
    new_pos = open_positions_after[0]
    assert new_pos.direction == "BUY"
    assert new_pos.entry_price == 2680.0
    assert new_pos.stop_loss < 2680.0
    assert new_pos.take_profit > 2680.0

