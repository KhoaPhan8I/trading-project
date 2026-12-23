"""Genetic Alpha Evolution Engine (`alpha_mutator.py`).

Provides evolutionary operators (parameter jitter, regime specialization,
and crossover hybridization) to evolve candidate alphas discovered from
global research repositories into resilient, regime-adaptive models.
"""
from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import random
from typing import Any, Dict, List, Optional, Set

from gold_trading_system.research_hunter import StrategyCandidate


class MutationType(str, Enum):
    """Classification of alpha evolutionary mutation."""

    PARAMETER_MUTATION = "PARAMETER_MUTATION"
    REGIME_ADAPTATION = "REGIME_ADAPTATION"
    CROSSOVER_HYBRID = "CROSSOVER_HYBRID"
    STRUCTURAL_PIVOT = "STRUCTURAL_PIVOT"


@dataclass
class EvolvedAlphaRecord:
    """Lineage and evolutionary tracking for mutated strategies."""

    candidate_id: str
    parent_ids: List[str]
    generation: int
    mutation_type: str
    lineage_notes: str
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AlphaMutator:
    """Applies genetic & evolutionary algorithms to quantitative alphas."""

    def __init__(self, random_seed: Optional[int] = None):
        self._rng = random.Random(random_seed)

    def mutate_parameters(
        self,
        candidate: StrategyCandidate,
        num_variants: int = 3,
        mutation_rate: float = 0.15,
        generation: int = 1,
    ) -> List[StrategyCandidate]:
        """Generates parameter-mutated variants using bounded Gaussian jitter."""
        variants: List[StrategyCandidate] = []

        for idx in range(num_variants):
            mutated_params: Dict[str, Any] = {}
            for k, val in candidate.parameters.items():
                if isinstance(val, bool):
                    mutated_params[k] = val if self._rng.random() > mutation_rate else not val
                elif isinstance(val, int) and k != "source_file":
                    jitter = round(self._rng.gauss(0, max(1.0, val * mutation_rate)))
                    new_int = max(2, val + jitter)
                    mutated_params[k] = new_int
                elif isinstance(val, float):
                    factor = 1.0 + self._rng.gauss(0, mutation_rate)
                    # Keep positive and avoid runaway drift
                    new_float = round(max(0.01, val * factor), 4)

                    # Clamp known bounded indicators
                    if "rsi_oversold" in k:
                        new_float = min(40.0, max(10.0, new_float))
                    elif "rsi_overbought" in k:
                        new_float = min(90.0, max(60.0, new_float))
                    elif "stdev" in k or "mult" in k:
                        new_float = min(4.0, max(0.8, new_float))

                    mutated_params[k] = new_float
                else:
                    mutated_params[k] = copy.deepcopy(val)

            # Ensure mutant has at least one distinct parameter
            if mutated_params == candidate.parameters and candidate.parameters:
                for k, v in mutated_params.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        mutated_params[k] = round(v * 1.1, 4)
                        break

            mutant_id = f"{candidate.id}_mut_{idx + 1}"
            mutant = StrategyCandidate(
                id=mutant_id,
                name=f"{candidate.name} (Gen {generation} Mut #{idx + 1})",
                source_repo=candidate.source_repo,
                author=f"AlphaMutator / {candidate.author}",
                hypothesis=f"{candidate.hypothesis} [Evolved Gen {generation}]",
                preferred_regimes=list(candidate.preferred_regimes),
                parameters=mutated_params,
                status="MUTATED",
            )
            variants.append(mutant)

        return variants

    def crossover_hybrid(
        self,
        parent_a: StrategyCandidate,
        parent_b: StrategyCandidate,
        generation: int = 1,
    ) -> StrategyCandidate:
        """Cross-breeds two strategies into an ensemble hybrid alpha."""
        hybrid_id = f"hybrid_{parent_a.id[:8]}_{parent_b.id[:8]}_{generation}"
        hybrid_name = f"Hybrid [{parent_a.name} x {parent_b.name}]"

        # Combine regimes
        all_regimes = sorted(list(set(parent_a.preferred_regimes + parent_b.preferred_regimes)))

        # Blend parameters
        hybrid_params: Dict[str, Any] = {}
        for k, v in parent_a.parameters.items():
            hybrid_params[k] = copy.deepcopy(v)
        for k, v in parent_b.parameters.items():
            if k not in hybrid_params or self._rng.random() > 0.5:
                hybrid_params[k] = copy.deepcopy(v)

        hypothesis = (
            f"Ensemble cross-breed synthesizing primary hypothesis: '{parent_a.hypothesis[:60]}...' "
            f"with secondary filter: '{parent_b.hypothesis[:60]}...'."
        )

        return StrategyCandidate(
            id=hybrid_id,
            name=hybrid_name,
            source_repo="AlphaMutator-Evolution",
            author=f"Evolutionary Hybrid ({parent_a.author} x {parent_b.author})",
            hypothesis=hypothesis,
            preferred_regimes=all_regimes,
            parameters=hybrid_params,
            status="MUTATED",
        )

    def adapt_to_regime(
        self,
        candidate: StrategyCandidate,
        target_regime: str,
    ) -> StrategyCandidate:
        """Specializes an alpha's parameters to exploit a specific target market regime."""
        adapted = copy.deepcopy(candidate)
        adapted.id = f"{candidate.id}_spec_{target_regime}"
        adapted.name = f"{candidate.name} [{target_regime.upper()} Specialized]"
        adapted.status = "MUTATED"

        if target_regime not in adapted.preferred_regimes:
            adapted.preferred_regimes.append(target_regime)

        params = adapted.parameters

        norm_regime = str(target_regime or "").strip().lower()
        if norm_regime in ("volatile_crash", "extreme_volatility_caution", "high_volatility") or "volatil" in norm_regime or "crash" in norm_regime:
            # Widen volatility bands and expand take profit for extreme moves
            for k in list(params.keys()):
                if "stdev" in k or "mult" in k:
                    params[k] = round(float(params[k]) * 1.25, 4)
                elif "take_profit" in k or "tp" in k:
                    params[k] = round(float(params[k]) * 1.35, 4)
                elif "rsi_oversold" in k:
                    params[k] = max(10.0, float(params[k]) - 5.0)
                elif "rsi_overbought" in k:
                    params[k] = min(90.0, float(params[k]) + 5.0)

        elif norm_regime in ("trending_up", "trending_down", "trending_bull", "trending_bear") or "trend" in norm_regime or "bull" in norm_regime or "bear" in norm_regime:
            # Favor trend following parameters
            for k in list(params.keys()):
                if "take_profit" in k or "tp" in k:
                    params[k] = round(float(params[k]) * 1.2, 4)

        elif norm_regime in ("ranging", "choppy", "ranging_mean_revert") or "rang" in norm_regime or "chop" in norm_regime:
            # Tighten targets for fast mean reversion
            for k in list(params.keys()):
                if "take_profit" in k or "tp" in k:
                    params[k] = round(max(0.5, float(params[k]) * 0.85), 4)

        return adapted

    def evolve_generation(
        self,
        population: List[StrategyCandidate],
        target_population_size: int = 20,
        generation: int = 1,
    ) -> List[StrategyCandidate]:
        """Evolves the population to the target size using elitism, mutations, and crossovers."""
        if not population:
            return []

        # Elitism: retain top parents
        next_gen: List[StrategyCandidate] = list(population)

        if len(next_gen) >= target_population_size:
            return next_gen[:target_population_size]

        # Generate mutations
        parent_idx = 0
        while len(next_gen) < target_population_size:
            parent = population[parent_idx % len(population)]
            # Decide operator
            op_roll = self._rng.random()
            if op_roll < 0.65 or len(population) < 2:
                # Parameter mutation
                mutants = self.mutate_parameters(parent, num_variants=1, generation=generation)
                next_gen.extend(mutants)
            else:
                # Crossover
                other_idx = (parent_idx + 1) % len(population)
                other_parent = population[other_idx]
                hybrid = self.crossover_hybrid(parent, other_parent, generation=generation)
                next_gen.append(hybrid)

            parent_idx += 1

        return next_gen[:target_population_size]

    def generate_structural_pivots(
        self,
        population: List[StrategyCandidate],
        generation: int = 1,
    ) -> List[StrategyCandidate]:
        """Generate structurally distinct strategy pivots when optimization stalls.

        Inspired by `strategy-pivot-designer`: breaks out of local optima by switching
        entry/exit geometry (wider structural ATR stops, FVG+OB confluence, or trend-only locks)
        rather than small numeric jitter.
        """
        pivots: List[StrategyCandidate] = []
        pivot_archetypes = [
            (
                "fvg_smc_wide_rr",
                "Pivot FVG+SMC Wide-RR",
                ["trending_bull", "trending_bear", "ranging_mean_revert"],
                {"stop_atr_mult": 1.65, "take_profit_rr": 2.10, "rsi_oversold": 34.0, "rsi_overbought": 66.0},
            ),
            (
                "bos_trend_pullback",
                "Pivot BOS Trend Pullback",
                ["trending_bull", "trending_bear"],
                {"stop_atr_mult": 1.45, "take_profit_rr": 1.95, "rsi_oversold": 42.0, "rsi_overbought": 58.0},
            ),
            (
                "ofi_volatility_shield",
                "Pivot OFI Volatility Shield",
                ["extreme_volatility_caution", "ranging_mean_revert"],
                {"stop_atr_mult": 1.85, "take_profit_rr": 1.75, "rsi_oversold": 30.0, "rsi_overbought": 70.0},
            ),
        ]
        seed = population[0] if population else None
        base_author = seed.author if seed is not None else "QuantResearch"
        for slug, title, regimes, overrides in pivot_archetypes:
            params = copy.deepcopy(seed.parameters) if seed is not None else {}
            params.update(overrides)
            params["pivot_generation"] = generation
            pivots.append(
                StrategyCandidate(
                    id=f"github_smc_{slug}_p{generation}",
                    name=f"{title} (Gen {generation})",
                    source_repo="AlphaMutator-StructuralPivot",
                    author=f"PivotDesigner / {base_author}",
                    hypothesis=f"Structural architecture pivot '{slug}' escaping local parameter stagnation.",
                    preferred_regimes=list(regimes),
                    parameters=params,
                    status="MUTATED",
                )
            )
        return pivots
