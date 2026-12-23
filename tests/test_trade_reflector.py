"""Tests for Post-Mortem Reflection & Trade Memory (`gold_trading_system/trade_reflector.py`)."""
import json
from pathlib import Path
import pytest

from gold_trading_system.trade_reflector import TradeReflector, TradeLesson


def test_trade_reflector_generates_and_stores_lesson(tmp_path):
    memory_path = tmp_path / "trade_memory.json"
    reflector = TradeReflector(memory_path=memory_path)

    trade_data = {
        "trade_id": "T_1001",
        "strategy_id": "asian_breakout",
        "symbol": "XAUUSDc",
        "direction": "BUY",
        "entry_price": 2720.0,
        "exit_price": 2715.0,
        "pnl_usd": -5.0,
        "regime": "volatile_crash",
        "holding_seconds": 1800,
        "slippage_points": 12.0,
    }
    lesson = reflector.reflect(trade_data)
    assert isinstance(lesson, TradeLesson)
    assert lesson.strategy_id == "asian_breakout"
    assert lesson.outcome == "LOSS"
    assert len(lesson.summary) > 20
    assert "volatile_crash" in lesson.regime

    # Verify memory persistence
    active_lessons = reflector.get_lessons_for_regime("volatile_crash")
    assert len(active_lessons) >= 1
    assert active_lessons[0].strategy_id == "asian_breakout"

    # Verify atomic file format
    assert memory_path.is_file()
    data = json.loads(memory_path.read_text(encoding="utf-8"))
    assert len(data) >= 1
    assert data[0]["trade_id"] == "T_1001"


def test_trade_reflector_win_trade(tmp_path):
    memory_path = tmp_path / "trade_memory.json"
    reflector = TradeReflector(memory_path=memory_path)

    trade_data = {
        "trade_id": "T_1002",
        "strategy_id": "vwap_fader_m15",
        "symbol": "XAUUSDc",
        "direction": "SELL",
        "entry_price": 2740.0,
        "exit_price": 2732.0,
        "pnl_usd": 16.0,
        "regime": "ranging",
        "holding_seconds": 900,
        "slippage_points": 1.5,
    }
    lesson = reflector.reflect(trade_data)
    assert lesson.outcome == "WIN"
    assert "ranging" in lesson.regime
    assert "reversion" in lesson.summary.lower() or "profit" in lesson.summary.lower() or "win" in lesson.summary.lower()


def test_trade_reflector_slippage_and_constraints(tmp_path):
    memory_path = tmp_path / "trade_memory.json"
    reflector = TradeReflector(memory_path=memory_path)

    trade_data = {
        "trade_id": "T_1003",
        "strategy_id": "asian_breakout",
        "symbol": "XAUUSDc",
        "direction": "BUY",
        "entry_price": 2750.0,
        "exit_price": 2748.0,
        "pnl_usd": -2.0,
        "regime": "choppy",
        "holding_seconds": 300,
        "slippage_points": 15.0,  # Severe slippage
    }
    lesson = reflector.reflect(trade_data)
    assert lesson.slippage_points == 15.0
    assert any("slippage" in c.lower() for c in lesson.actionable_constraints)


def test_trade_reflector_evaluate_strategy_regime_risk(tmp_path):
    memory_path = tmp_path / "trade_memory.json"
    reflector = TradeReflector(memory_path=memory_path)

    # 1. No history -> not blocked, factor 1.0
    eval_empty = reflector.evaluate_strategy_regime_risk("strat_x", "ranging")
    assert eval_empty["blocked"] is False
    assert eval_empty["attenuation_factor"] == 1.0

    # 2. Add 2 losses in choppy regime for a breakout strategy -> triggers disable constraint
    reflector.reflect({
        "trade_id": "T_1",
        "strategy_id": "asian_breakout",
        "direction": "BUY",
        "pnl_usd": -10.0,
        "regime": "choppy",
    })
    reflector.reflect({
        "trade_id": "T_2",
        "strategy_id": "asian_breakout",
        "direction": "BUY",
        "pnl_usd": -12.0,
        "regime": "choppy",
    })
    eval_blocked = reflector.evaluate_strategy_regime_risk("asian_breakout", "choppy")
    assert eval_blocked["blocked"] is True
    assert eval_blocked["attenuation_factor"] == 0.0

    # 3. Add 1 win and 1 loss with caution -> attenuated to 0.5
    reflector.reflect({
        "trade_id": "T_3",
        "strategy_id": "scalper_v1",
        "direction": "BUY",
        "pnl_usd": 15.0,
        "regime": "trending_up",
    })
    reflector.reflect({
        "trade_id": "T_4",
        "strategy_id": "scalper_v1",
        "direction": "BUY",
        "pnl_usd": -8.0,
        "regime": "trending_up",
        "slippage_points": 12.0,  # Cautionary constraint
    })
    eval_attenuated = reflector.evaluate_strategy_regime_risk("scalper_v1", "trending_up")
    assert eval_attenuated["blocked"] is False
    assert eval_attenuated["attenuation_factor"] == 0.50


def test_risk_governor_gate1b_trade_reflector_blocking_and_attenuation(tmp_path):
    from gold_trading_system.config import SystemConfig, ExecutionMode
    from gold_trading_system.mt5_bridge import MT5GoldBridge
    from gold_trading_system.risk_governor import (
        GoldRiskGovernor,
        PortfolioRiskState,
        TradeSignalCandidate,
    )
    from tests.test_gold_trading_system import _make_sample_snapshot, _make_sample_account

    memory_path = tmp_path / "trade_memory.json"
    reflector = TradeReflector(memory_path=memory_path)

    cfg = SystemConfig(execution_mode=ExecutionMode.READ_ONLY_LIVE)
    bridge = MT5GoldBridge(cfg, mt5_module=None)
    gov = GoldRiskGovernor(cfg.risk, bridge, trade_reflector=reflector)

    snap = _make_sample_snapshot(regime8_mae_usd=45.0)
    snap.detected_regime = "choppy"
    acc = _make_sample_account(effective_equity=1000.0)
    state = PortfolioRiskState(current_equity_currency=1000.0, peak_equity_currency=1000.0)

    cand = TradeSignalCandidate(
        strategy_id="asian_breakout",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4165.24,
        stop_loss=4160.24,
        take_profit_1=4173.24,
        take_profit_2=4177.24,
        confidence=0.85,
        reward_risk_ratio=1.6,
        stop_distance_usd=5.0,
        atr_reference_usd=5.0,
        regime="choppy",
    )

    # Initially passes
    dec1 = gov.evaluate(cand, snap, acc, state)
    assert dec1.approved is True
    assert any("G1_MEMORY_AUDIT_OK" in p for p in dec1.passed_gates)

    # Now add recurring loss lessons to trigger block
    reflector.reflect({
        "trade_id": "T_BLOCK_1",
        "strategy_id": "asian_breakout",
        "direction": "BUY",
        "pnl_usd": -15.0,
        "regime": "choppy",
    })
    reflector.reflect({
        "trade_id": "T_BLOCK_2",
        "strategy_id": "asian_breakout",
        "direction": "BUY",
        "pnl_usd": -12.0,
        "regime": "choppy",
    })

    dec2 = gov.evaluate(cand, snap, acc, state)
    assert dec2.approved is False
    assert any("G1_MEMORY_BLOCKED" in r for r in dec2.rejected_reasons)

