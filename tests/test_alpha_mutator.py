"""Tests for Genetic Alpha Evolution Engine (`gold_trading_system/alpha_mutator.py`)."""
import pytest
from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.alpha_mutator import AlphaMutator, MutationType, EvolvedAlphaRecord


@pytest.fixture
def sample_candidate_a():
    return StrategyCandidate(
        id="vwap_fader_m15",
        name="M15 Dynamic VWAP Fader",
        source_repo="internal-quant",
        author="Statistical Arbitrage",
        hypothesis="Mean reversion fader on 2.0 sigma deviation",
        preferred_regimes=["ranging", "choppy"],
        parameters={
            "vwap_stdev": 2.0,
            "rsi_oversold": 25.0,
            "rsi_overbought": 75.0,
            "take_profit_rr": 1.5,
            "lookback_bars": 20,
        },
        status="INCUBATING",
    )


@pytest.fixture
def sample_candidate_b():
    return StrategyCandidate(
        id="volatility_squeeze_breakout",
        name="Bollinger Keltner Squeeze",
        source_repo="QuantDinger",
        author="Volatility Arbitrage",
        hypothesis="Breakout momentum expansion",
        preferred_regimes=["trending_up", "trending_down"],
        parameters={
            "bb_period": 20,
            "bb_mult": 2.0,
            "kc_mult": 1.5,
            "entry_buffer": 10.0,
        },
        status="INCUBATING",
    )


def test_parameter_mutation_generates_valid_variants(sample_candidate_a):
    mutator = AlphaMutator(random_seed=42)
    variants = mutator.mutate_parameters(sample_candidate_a, num_variants=3, mutation_rate=0.15)

    assert len(variants) == 3
    for v in variants:
        assert v.id.startswith(f"{sample_candidate_a.id}_mut_")
        assert v.status == "MUTATED"
        # Check that parameters are numerically modified but within logical bounds
        assert v.parameters["vwap_stdev"] != sample_candidate_a.parameters["vwap_stdev"]
        assert 1.0 <= v.parameters["vwap_stdev"] <= 3.5
        assert 10.0 <= v.parameters["rsi_oversold"] <= 40.0
        assert 60.0 <= v.parameters["rsi_overbought"] <= 90.0


def test_crossover_hybridization(sample_candidate_a, sample_candidate_b):
    mutator = AlphaMutator(random_seed=42)
    hybrid = mutator.crossover_hybrid(sample_candidate_a, sample_candidate_b)

    assert hybrid.id.startswith("hybrid_")
    assert "VWAP" in hybrid.name or "Squeeze" in hybrid.name
    assert hybrid.status == "MUTATED"
    # Should contain parameters from both parents
    combined_keys = set(hybrid.parameters.keys())
    assert any(k in combined_keys for k in sample_candidate_a.parameters)
    assert any(k in combined_keys for k in sample_candidate_b.parameters)
    # Regimes should union
    assert "ranging" in hybrid.preferred_regimes
    assert "trending_up" in hybrid.preferred_regimes


def test_regime_specialization_adaptation(sample_candidate_a):
    mutator = AlphaMutator(random_seed=42)
    volatile_variant = mutator.adapt_to_regime(sample_candidate_a, target_regime="volatile_crash")

    assert "volatile_crash" in volatile_variant.preferred_regimes
    assert volatile_variant.parameters["vwap_stdev"] > sample_candidate_a.parameters["vwap_stdev"]
    assert volatile_variant.parameters["take_profit_rr"] >= sample_candidate_a.parameters["take_profit_rr"]


def test_evolve_generation_batch(sample_candidate_a, sample_candidate_b):
    mutator = AlphaMutator(random_seed=42)
    population = [sample_candidate_a, sample_candidate_b]
    generation = mutator.evolve_generation(population, target_population_size=10)

    assert len(generation) == 10
    assert any(c.id == sample_candidate_a.id for c in generation)
    assert any(c.id == sample_candidate_b.id for c in generation)
    # The rest should be mutated or hybrid candidates
    mutants = [c for c in generation if "_mut_" in c.id or "hybrid_" in c.id]
    assert len(mutants) >= 6
