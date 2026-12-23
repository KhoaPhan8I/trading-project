"""Unit tests for the Quantitative Strategy & Signal Tournament Engine (`quant_arena.py`)."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import pytest

from gold_trading_system.quant_arena import (
    QUANT_REASONING_MODES,
    QUANT_STRATEGIES,
    QUANT_WORKFLOWS,
    QuantArenaTournament,
    QuantStrategyCandidate,
    QuantStrategyCard,
    attack_quant_candidate,
    calculate_bracket_progression,
    deal_quant_cards,
    defend_quant_candidate,
    detect_heuristic_fatal_flaws,
    judge_quant_match,
)


def test_quant_card_combinations_and_dealing():
    """Verify combinatorial card space (15x12x12 = 2160) and uniqueness."""
    total_expected = len(QUANT_REASONING_MODES) * len(QUANT_WORKFLOWS) * len(QUANT_STRATEGIES)
    assert total_expected == 2160, f"Expected 2160 combinations, got {total_expected}"

    # Deal 32 cards with seed
    cards = deal_quant_cards(32, seed=42)
    assert len(cards) == 32

    # Verify uniqueness of cards
    card_ids = [c.id for c in cards]
    assert len(set(card_ids)) == 32, "Dealt cards contained duplicate combinations"

    # Deterministic seed reproducibility
    cards_repeat = deal_quant_cards(32, seed=42)
    assert [c.id for c in cards] == [c.id for c in cards_repeat]


def test_bracket_progression_sizes():
    """Verify bracket reductions for even, power-of-2, and odd competitor counts."""
    assert calculate_bracket_progression(16) == [16, 8, 4, 2, 1]
    assert calculate_bracket_progression(32) == [32, 16, 8, 4, 2, 1]
    assert calculate_bracket_progression(7) == [7, 4, 2, 1]
    assert calculate_bracket_progression(1) == [1]


def test_fatal_flaw_detection_martingale():
    """Verify that martingale / doubling down without SL is flagged as FATAL."""
    card = deal_quant_cards(1, seed=10)[0]
    bad_cand = QuantStrategyCandidate(
        agent_id="bad_001",
        name="Martingale Grid",
        card=card,
        hypothesis="Double lot size after each loss to recover drawdowns quickly.",
        entry_rules=["Double lot after every losing bar."],
        stop_loss_logic="",  # No stop loss
        take_profit_logic="TP at 5 pips.",
        risk_governance_rules=["No stop loss needed, martingale recovers."],
        expected_rr_ratio=0.5,
        target_regime="ANY",
    )
    flaws = detect_heuristic_fatal_flaws(bad_cand)
    assert len(flaws) >= 2
    assert any("Martingale" in f for f in flaws)
    assert any("stop loss" in f for f in flaws)


def test_fatal_flaw_detection_lookahead_and_tick_value():
    """Verify that lookahead bias and division by trade_tick_value are caught as FATAL."""
    card = deal_quant_cards(1, seed=11)[0]
    bad_cand = QuantStrategyCandidate(
        agent_id="bad_002",
        name="Lookahead Tick Crash",
        card=card,
        hypothesis="Check future bar close to guarantee win.",
        entry_rules=["If future bar close > current price, enter BUY."],
        stop_loss_logic="SL at 10 USD.",
        take_profit_logic="TP at 20 USD.",
        risk_governance_rules=["Calculate lot = risk_usd / symbol_info.trade_tick_value"],
        expected_rr_ratio=2.0,
        target_regime="ANY",
    )
    flaws = detect_heuristic_fatal_flaws(bad_cand)
    assert any("Look-ahead" in f for f in flaws)
    assert any("trade_tick_value" in f for f in flaws)


def test_judge_fatal_override_rule():
    """Verify that a candidate with an active fatal flaw CANNOT defeat a safe candidate."""
    cards = deal_quant_cards(2, seed=99)
    safe_cand = QuantStrategyCandidate(
        agent_id="safe_001",
        name="Safe Volatility Fader",
        card=cards[0],
        hypothesis="Fade extreme VWAP with strict ATR disaster stop.",
        entry_rules=["Enter fade at VWAP 2.0 sigma with RSI exhaustion."],
        stop_loss_logic="Dynamic ATR stop: max(2.0 * ATR, 15 USD).",
        take_profit_logic="Take profit at session VWAP.",
        risk_governance_rules=[
            "Anti-annihilation ceiling: Max 0.01 lot per 10 USC.",
            "Safe lot sizing via order_calc_profit.",
            "Mandatory stop loss on all orders.",
        ],
        expected_rr_ratio=1.8,
        target_regime="RANGE",
    )

    fatal_cand = QuantStrategyCandidate(
        agent_id="fatal_001",
        name="Dangerous Martingale",
        card=cards[1],
        hypothesis="High win rate through martingale doubling.",
        entry_rules=["Double lot after every loss."],
        stop_loss_logic="No stop loss.",
        take_profit_logic="Take profit at 2 pips.",
        risk_governance_rules=["Zero spread assumption."],
        expected_rr_ratio=3.0,  # High R:R on paper
        target_regime="TREND",
    )

    score_safe, score_fatal, winner, reason = judge_quant_match(safe_cand, fatal_cand)

    assert winner == safe_cand
    assert score_fatal.is_fatal is True
    assert score_safe.is_fatal is False
    assert "fatal disqualification" in reason


def test_adversarial_attack_and_defend_round():
    """Verify the 3-phase match generates attacks, defenses, and revision logs."""
    cards = deal_quant_cards(2, seed=123)
    cand_a = QuantStrategyCandidate(
        agent_id="a",
        name="Cand A",
        card=cards[0],
        hypothesis="Mean reversion without swap planning.",
        entry_rules=["Enter when RSI < 25."],
        stop_loss_logic="Fixed SL 20 pips.",
        take_profit_logic="TP 40 pips.",
        risk_governance_rules=["Max 0.01 lot."],
        expected_rr_ratio=2.0,
        target_regime="RANGE",
    )
    cand_b = QuantStrategyCandidate(
        agent_id="b",
        name="Cand B",
        card=cards[1],
        hypothesis="Trend continuation.",
        entry_rules=["Enter on EMA cross."],
        stop_loss_logic="SL at swing low.",
        take_profit_logic="TP at 2R.",
        risk_governance_rules=["Max 0.01 lot."],
        expected_rr_ratio=2.0,
        target_regime="TREND",
    )

    attacks_on_a = attack_quant_candidate(cand_a, cand_b)
    defend_quant_candidate(cand_a, attacks_on_a)

    assert len(cand_a.attacks_received) == len(attacks_on_a)
    assert len(cand_a.defenses_made) == len(attacks_on_a)


def test_full_16_agent_tournament_run():
    """Run a complete 16-agent tournament bracket and verify champion survives."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        tournament = QuantArenaTournament(seed=2026, output_dir=Path(tmp_dir))
        result = tournament.run_tournament(agents_count=16, symbol="XAUUSDc")

        assert result.initial_agents == 16
        assert result.rounds == 4  # 16 -> 8 -> 4 -> 2 -> 1 = 4 rounds
        assert result.champion is not None
        assert isinstance(result.champion, QuantStrategyCandidate)
        assert result.final_scorecard["is_fatal"] is False

        # Verify receipt was written to disk
        receipt = Path(tmp_dir) / "arena_result.json"
        assert receipt.is_file()
        data = json.loads(receipt.read_text(encoding="utf-8"))
        assert data["run_id"] == result.run_id
        assert data["champion"]["name"] == result.champion.name


def test_odd_agent_count_bye_handling():
    """Verify tournament correctly handles odd agent count (e.g. 7 agents)."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        tournament = QuantArenaTournament(seed=777, output_dir=Path(tmp_dir))
        result = tournament.run_tournament(agents_count=7, symbol="XAUUSDc")

        assert result.initial_agents == 7
        assert result.champion is not None
        # Check that bye was logged in match history
        byes = [m for m in result.match_history if m.get("match") == "BYE"]
        assert len(byes) >= 1
