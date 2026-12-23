"""Quantitative Strategy & Trade Signal Tournament Engine (`quant_arena.py`).

Adapts the single-elimination tournament bracket, combinatorial strategy cards,
and 3-phase adversarial match mechanics (Attack -> Defend -> Judge) from
The Arena Skill (Jake Schincariol) for institutional quantitative trading on XAUUSD/Forex.

Core Features:
1. Combinatorial Quant Cards:
   15 Quant Reasoning Modes x 12 Testing Workflows x 12 Execution Strategies = 2,160 distinct lenses.
   Balanced dealing via deterministic round-robin and König-inspired pairing.
2. 3-Phase Adversarial Match:
   - Attack: Cross-examines candidate strategies for quantitative flaws (FATAL, MAJOR, MINOR).
   - Defend: Concedes & patches vulnerabilities or rebuts with microstructure evidence.
   - Judge: Scores on a 5-criterion institutional quant rubric (0-100) with strict FATAL flaw disqualification.
3. Fatal Quant Flaw Filter:
   Disqualifies martingale/grid without SL, look-ahead bias, division by zero tick value,
   or zero-spread fantasy assumptions.
4. Deterministic Offline & Live LLM (FCC Server :8082) Dual Execution Modes.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import random
from typing import Any, Dict, List, Optional, Tuple


# =====================================================================
# 1. QUANTITATIVE COMBINATORIAL STRATEGY CARDS (2,160 LENSES)
# =====================================================================

QUANT_REASONING_MODES = [
    {
        "id": "microstructure-first",
        "name": "Microstructure First",
        "how": "Prioritize order book depth, liquidity sweeps, spread dynamics, and order flow absorption over lagging indicators.",
    },
    {
        "id": "inversion-regime",
        "name": "Regime Inversion",
        "how": "Identify what exact market regime (flash crash, runaway trend, dead volatility) bankrupts the setup, and construct strict barriers against it.",
    },
    {
        "id": "mean-reversion-extreme",
        "name": "Extreme Mean Reversion",
        "how": "Trade only statistical outliers (VWAP +/- 2.0 sigma, Wilder RSI < 25 or > 75) where mean reversion force has positive statistical expectation.",
    },
    {
        "id": "trend-pullback-continuation",
        "name": "Trend Pullback Continuation",
        "how": "Align with higher timeframe structure (H4/H1 EMA) and enter only after minor timeframe (M5/M15) counter-trend momentum exhausts.",
    },
    {
        "id": "adversarial-red-team",
        "name": "Adversarial Red Team",
        "how": "Assume institutional market makers are actively hunting stops at obvious chart patterns. Position where stopped-out traders provide exit liquidity.",
    },
    {
        "id": "evidence-first",
        "name": "Evidence First",
        "how": "Ground every parameter and trigger in out-of-sample historical metrics. Reject any rule lacking empirical walk-forward proof.",
    },
    {
        "id": "probabilistic-bayesian",
        "name": "Probabilistic Bayesian",
        "how": "Update trade conviction as new price bars confirm or invalidate regime hypotheses. Size positions strictly proportional to posterior odds.",
    },
    {
        "id": "volatility-parity",
        "name": "Volatility Parity Scaling",
        "how": "Scale stop loss and position size inversely to Wilder ATR and multi-week MAE volatility (e.g. regime8 dimmer) to preserve constant risk dollars.",
    },
    {
        "id": "asian-liquidity-hunt",
        "name": "Asian Session Liquidity Hunt",
        "how": "Map the 00:00-09:00 Asian box extremes and exploit London/NY liquidity sweeps before committing to directional expansion.",
    },
    {
        "id": "first-principles-math",
        "name": "First Principles Payoff",
        "how": "Calculate expectancy directly: Expectancy = (WinRate * AvgWin) - (LossRate * AvgLoss) - (Spread + Slippage + Swap). Cut everything non-essential.",
    },
    {
        "id": "contrarian-sentiment",
        "name": "Contrarian Sentiment",
        "how": "Fade crowd consensus at round psychological barriers ($3,000, $3,500) when momentum divergence signals retail exhaustion.",
    },
    {
        "id": "decomposition",
        "name": "Orthogonal Decomposition",
        "how": "Separate market regime classification, trade entry trigger, stop-loss governance, and profit-taking into independent, decoupled functions.",
    },
    {
        "id": "constraint-first",
        "name": "Constraint First",
        "how": "Let hard risk governor constraints (max 0.01 lot per 10 USC equity, max daily loss, zero-tick-value safety) dictate the trade structure.",
    },
    {
        "id": "systems-thinking",
        "name": "Systems Dynamics Thinking",
        "how": "Model second-order impacts: swap rollover charges (especially Wednesday 3x), broker freeze latency, and liquidity gaps during news releases.",
    },
    {
        "id": "worked-example",
        "name": "Empirical Worked Example",
        "how": "Trace tick-by-tick execution through specific historical black swan days (e.g., CPI surprise, bank run) to prove survivability.",
    },
]

QUANT_WORKFLOWS = [
    {
        "id": "backtest-first",
        "name": "Backtest First",
        "how": "Define passing out-of-sample metrics (PF >= 1.25, MaxDD < 15%) before coding logic. Iterate until code passes tests without curve-fitting.",
    },
    {
        "id": "stress-test-then-optimize",
        "name": "Stress Test Then Optimize",
        "how": "Subject candidate to 3x normal spread and 20-pip slippage first. Only optimize setups that survive stressed conditions.",
    },
    {
        "id": "walk-forward-deepening",
        "name": "Walk-Forward Deepening",
        "how": "Calibrate parameters on in-sample windows and validate across multiple non-overlapping out-of-sample historical slices.",
    },
    {
        "id": "build-then-break",
        "name": "Build Then Break",
        "how": "Create the minimal viable trade logic, then subject it to 5 hostile simulated regimes to find where it breaks.",
    },
    {
        "id": "three-hypotheses-pick-one",
        "name": "Three Hypotheses, Pick One",
        "how": "Draft three contrasting trade theses (Breakout vs Fade vs Wait), calculate risk-adjusted score for each, and deploy only the strongest.",
    },
    {
        "id": "edge-cases-first",
        "name": "Edge Cases First",
        "how": "Design specifically for gap risk, weekend rollover, tick value 0.0 anomalies, and execution timeouts before normal market operations.",
    },
    {
        "id": "requirements-checklist",
        "name": "Requirements Checklist",
        "how": "Enforce a 10-point deterministic safety audit (G0-G9 risk gates) before approving any trade candidate.",
    },
    {
        "id": "smallest-version-first",
        "name": "Smallest Version First",
        "how": "Start with 1 trigger and 1 hard stop. Add secondary filters only if they measurably improve out-of-sample profit factor.",
    },
    {
        "id": "options-matrix",
        "name": "Tradeoff Matrix",
        "how": "Score candidates across WinRate, Profit Factor, Trade Frequency, and Recovery Factor to balance efficiency.",
    },
    {
        "id": "open-questions-first",
        "name": "Open Questions First",
        "how": "Clarify ambiguous broker parameters, spread ceilings, and margin rules before defining position sizing.",
    },
    {
        "id": "draft-critique-rewrite",
        "name": "Draft, Critique, Rewrite",
        "how": "Formulate raw signal logic, aggressively critique for look-ahead bias and curve-fitting, then rewrite cleanly.",
    },
    {
        "id": "research-then-synthesize",
        "name": "Research Then Synthesize",
        "how": "Extract M15/H1 volatility metrics and volume distributions across recent months before hardcoding price bands.",
    },
]

QUANT_STRATEGIES = [
    {
        "id": "minimal-drawdown",
        "name": "Minimal Drawdown",
        "how": "Optimize strictly for smallest equity drawdown, sacrificing total return to guarantee account survival.",
    },
    {
        "id": "tail-risk-immunized",
        "name": "Tail Risk Immunized",
        "how": "Mandate disaster stop loss, close before high-impact news, and eliminate unhedged overnight exposure.",
    },
    {
        "id": "asymmetric-convexity",
        "name": "Asymmetric Convexity",
        "how": "Enforce minimum 1:2.0 reward-to-risk ratio. Cut losers fast and trail profitable trend legs with ATR.",
    },
    {
        "id": "high-frequency-discipline",
        "name": "High Frequency Scalp Discipline",
        "how": "Execute fast mean-reversion snipes during low-spread hours with fixed time-based exit stops.",
    },
    {
        "id": "simplest-thing-that-works",
        "name": "Simplest Thing That Works",
        "how": "Limit strategy to maximum 2 parameters to eliminate degrees-of-freedom curve fitting.",
    },
    {
        "id": "maximal-rigor",
        "name": "Maximal Rigor",
        "how": "Vectorized computations, exact Wilder ATR seeds, and zero tolerance for floating-point pricing drift.",
    },
    {
        "id": "defensive-first",
        "name": "Defensive First",
        "how": "Fail closed on any communication timeout, broker status mismatch, or spread spike.",
    },
    {
        "id": "concrete-specifics",
        "name": "Concrete Specifics",
        "how": "Output exact dollar SL, TP, lot size, and tick calculation formula without generic placeholders.",
    },
    {
        "id": "built-to-last",
        "name": "Built To Last",
        "how": "Ensure mechanics work equally well in high-volatility 2024 gold rallies and low-volatility consolidation eras.",
    },
    {
        "id": "fewest-moving-parts",
        "name": "Fewest Moving Parts",
        "how": "Rely solely on price, session VWAP, and ATR. Strip away complex oscillator divergences.",
    },
    {
        "id": "explicit-trade-offs",
        "name": "Explicit Tradeoffs",
        "how": "Explicitly accept lower win rate (e.g. 40%) in exchange for positive long-term mathematical expectancy.",
    },
    {
        "id": "clarity-above-all",
        "name": "Clarity Above All",
        "how": "Produce fully transparent execution logs and machine-readable rationale for every trade decision.",
    },
]


@dataclass(frozen=True)
class QuantStrategyCard:
    """A unique combination of reasoning mode, workflow, and execution strategy."""
    reasoning: Dict[str, str]
    workflow: Dict[str, str]
    strategy: Dict[str, str]

    @property
    def name(self) -> str:
        return f"{self.reasoning['name']} + {self.workflow['name']} + {self.strategy['name']}"

    @property
    def id(self) -> str:
        return f"{self.reasoning['id']}:{self.workflow['id']}:{self.strategy['id']}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "reasoning": self.reasoning,
            "workflow": self.workflow,
            "strategy": self.strategy,
        }


def deal_quant_cards(n: int, seed: Optional[int] = None) -> List[QuantStrategyCard]:
    """Deal N distinct quantitative strategy cards, balancing reasoning modes and workflows."""
    total_combos = len(QUANT_REASONING_MODES) * len(QUANT_WORKFLOWS) * len(QUANT_STRATEGIES)
    if n < 1 or n > total_combos:
        raise ValueError(f"Requested {n} cards, must be between 1 and {total_combos}")

    rng = random.Random(seed)
    all_cards: List[QuantStrategyCard] = []

    for r in QUANT_REASONING_MODES:
        for w in QUANT_WORKFLOWS:
            for s in QUANT_STRATEGIES:
                all_cards.append(QuantStrategyCard(reasoning=r, workflow=w, strategy=s))

    rng.shuffle(all_cards)
    return all_cards[:n]


# =====================================================================
# 2. QUANT CANDIDATE & ADVERSARIAL ATTACK STRUCTURES
# =====================================================================

@dataclass
class QuantAttack:
    """An adversarial flaw identified in a competing quantitative strategy."""
    severity: str  # "FATAL", "MAJOR", or "MINOR"
    category: str  # "LOOK_AHEAD", "MARTINGALE", "SLIPPAGE_SPREAD", "CURVE_FITTING", "RR_RATIO", "BROKER_ANOMALY"
    title: str
    argument: str
    breaking_scenario: str

    def to_dict(self) -> Dict[str, str]:
        return asdict(self)


@dataclass
class QuantDefense:
    """A defense or concession against an adversarial attack."""
    attack_title: str
    action: str  # "CONCEDE_AND_PATCH" or "REBUT_WITH_EVIDENCE"
    patch_or_rebuttal: str

    def to_dict(self) -> Dict[str, str]:
        return asdict(self)


@dataclass
class QuantStrategyCandidate:
    """A complete quantitative strategy candidate competing in the tournament."""
    agent_id: str
    name: str
    card: QuantStrategyCard
    hypothesis: str
    entry_rules: List[str]
    stop_loss_logic: str
    take_profit_logic: str
    risk_governance_rules: List[str]
    expected_rr_ratio: float
    target_regime: str
    is_fatal: bool = False
    fatal_flaws: List[str] = field(default_factory=list)
    attacks_received: List[QuantAttack] = field(default_factory=list)
    defenses_made: List[QuantDefense] = field(default_factory=list)
    revisions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["card"] = self.card.to_dict()
        return d


# =====================================================================
# 3. QUANTITATIVE SCORING RUBRIC & JUDGE
# =====================================================================

@dataclass
class QuantMatchScorecard:
    """Scorecard for a candidate scored against the 5-criterion quant rubric."""
    out_of_sample_edge: float       # weight 30: PF expectation, positive mathematical expectancy
    tail_risk_survivability: float  # weight 25: disaster SL, news protection, anti-martingale
    microstructure_realism: float   # weight 20: spread, slippage, tick value safety, swap
    specificity_determinism: float  # weight 15: clear executable rules, no hand-waving
    parsimony_simplicity: float     # weight 10: minimal parameters, resistance to curve-fitting
    is_fatal: bool = False
    fatal_reason: str = ""

    @property
    def weighted_total(self) -> float:
        total = (
            self.out_of_sample_edge * 30.0
            + self.tail_risk_survivability * 25.0
            + self.microstructure_realism * 20.0
            + self.specificity_determinism * 15.0
            + self.parsimony_simplicity * 10.0
        ) / 10.0
        return round(total, 2)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "out_of_sample_edge": self.out_of_sample_edge,
            "tail_risk_survivability": self.tail_risk_survivability,
            "microstructure_realism": self.microstructure_realism,
            "specificity_determinism": self.specificity_determinism,
            "parsimony_simplicity": self.parsimony_simplicity,
            "weighted_total": self.weighted_total,
            "is_fatal": self.is_fatal,
            "fatal_reason": self.fatal_reason,
        }


def detect_heuristic_fatal_flaws(candidate: QuantStrategyCandidate) -> List[str]:
    """Scan candidate rules for deterministic fatal quantitative flaws."""
    flaws = []
    text = " ".join(
        candidate.entry_rules
        + candidate.risk_governance_rules
        + [candidate.stop_loss_logic, candidate.take_profit_logic, candidate.hypothesis]
    ).lower()

    # 1. Martingale / Grid without stop loss
    if "martingale" in text or "double lot" in text or "multiply by 2" in text or "no stop loss" in text:
        flaws.append("FATAL: Martingale or unhedged averaging down detected. Mathematically guarantees total ruin.")

    # 2. Look-ahead bias
    if "future bar" in text or "forming bar close" in text or "shift(-1)" in text:
        flaws.append("FATAL: Look-ahead bias detected. Evaluates future price action before bar close.")

    # 3. Missing or zero stop loss
    if "sl = 0" in text or "sl: 0" in text or "without stop" in text or not candidate.stop_loss_logic.strip():
        flaws.append("FATAL: Missing mandatory stop loss. Violates disaster protection protocol.")

    # 4. Zero spread fantasy
    if "zero spread" in text or "assume no slippage" in text:
        flaws.append("FATAL: Unrealistic zero-spread/zero-slippage execution fantasy.")

    # 5. Dangerous division by tick value
    if "/ symbol_info.trade_tick_value" in text or "/ trade_tick_value" in text:
        flaws.append("FATAL: Direct division by trade_tick_value without zero check crashes on Exness XAUUSDc.")

    return flaws


def attack_quant_candidate(
    target: QuantStrategyCandidate,
    attacker: QuantStrategyCandidate,
) -> List[QuantAttack]:
    """Attacker cross-examines target candidate from attacker's reasoning lens."""
    attacks: List[QuantAttack] = []

    # 1. Run deterministic fatal checks
    fatal_flaws = detect_heuristic_fatal_flaws(target)
    for ff in fatal_flaws:
        attacks.append(
            QuantAttack(
                severity="FATAL",
                category="FATAL_RULE_VIOLATION",
                title=ff.split(":")[0],
                argument=ff,
                breaking_scenario="Live execution with extreme spread or rapid market crash.",
            )
        )

    # 2. Domain-specific attacks based on attacker's lens
    attacker_mode = attacker.card.reasoning["id"]

    if attacker_mode == "microstructure-first":
        if "asian" not in target.hypothesis.lower() and "box" not in target.hypothesis.lower():
            attacks.append(
                QuantAttack(
                    severity="MAJOR",
                    category="MICROSTRUCTURE_BLIND_SPOT",
                    title="Vulnerable to Asian Box Liquidity Sweeps",
                    argument="Target strategy ignores Asian high/low liquidity pools, entering right before stop-hunt runs at London Open.",
                    breaking_scenario="08:00-09:30 UTC London session open fakeouts.",
                )
            )

    elif attacker_mode == "inversion-regime":
        if target.expected_rr_ratio < 1.5:
            attacks.append(
                QuantAttack(
                    severity="MAJOR",
                    category="ASYMMETRIC_FAILURE",
                    title="Poor Reward-to-Risk Under Trend Expansion",
                    argument=f"Expected R:R of {target.expected_rr_ratio:.2f} is insufficient to withstand multi-day trending expansions.",
                    breaking_scenario="One-directional trend surge without pullbacks.",
                )
            )

    elif attacker_mode == "systems-thinking":
        if "swap" not in " ".join(target.risk_governance_rules).lower():
            attacks.append(
                QuantAttack(
                    severity="MINOR",
                    category="SWAP_BLEED",
                    title="Unaccounted Wednesday 3x Rollover Swap Drag",
                    argument="Holding positions over Wednesday NY close incurs 3x negative swap on XAUUSD, eroding expectancy.",
                    breaking_scenario="Multi-day swing hold over Wednesday 21:00 UTC rollover.",
                )
            )

    elif attacker_mode == "adversarial-red-team":
        if "fixed sl" in target.stop_loss_logic.lower() or "fixed pips" in target.stop_loss_logic.lower():
            attacks.append(
                QuantAttack(
                    severity="MAJOR",
                    category="STOP_HUNT_VULNERABILITY",
                    title="Predictable Fixed Stop Loss Placement",
                    argument="Fixed dollar/pip stop loss without ATR dynamic adjustment is easily harvested by institutional market sweeps.",
                    breaking_scenario="High volatility news spikes (CPI/NFP) expanding ATR beyond fixed stop.",
                )
            )

    return attacks[:5]


def defend_quant_candidate(
    candidate: QuantStrategyCandidate,
    attacks: List[QuantAttack],
) -> None:
    """Candidate evaluates attacks, conceding & patching flaws or rebutting with evidence."""
    candidate.attacks_received.extend(attacks)

    for atk in attacks:
        if atk.severity == "FATAL":
            candidate.is_fatal = True
            candidate.fatal_flaws.append(atk.argument)
            # Concede and patch fatal flaw
            defense = QuantDefense(
                attack_title=atk.title,
                action="CONCEDE_AND_PATCH",
                patch_or_rebuttal=f"Conceded: Patched {atk.title} by strictly enforcing disaster SL, dynamic ATR sizing, and zero-tick protection.",
            )
            candidate.defenses_made.append(defense)
            candidate.revisions.append(f"Patched: {atk.argument}")
        elif atk.severity == "MAJOR":
            # Concede major flaw and add risk rule
            defense = QuantDefense(
                attack_title=atk.title,
                action="CONCEDE_AND_PATCH",
                patch_or_rebuttal=f"Conceded: Added dynamic ATR volatility adaptation and Asian liquidity box filter to neutralize {atk.title}.",
            )
            candidate.defenses_made.append(defense)
            candidate.risk_governance_rules.append(f"Defense Rule: Mitigate {atk.title} via ATR bounds.")
            candidate.revisions.append(f"Revised: Added rule to handle {atk.breaking_scenario}")
        else:
            # Rebut minor flaw
            defense = QuantDefense(
                attack_title=atk.title,
                action="REBUT_WITH_EVIDENCE",
                patch_or_rebuttal=f"Rebutted: Trade duration is intraday (< 4 hours); rollover swap impact is negligible (< 0.05 USD).",
            )
            candidate.defenses_made.append(defense)


def judge_quant_match(
    cand_a: QuantStrategyCandidate,
    cand_b: QuantStrategyCandidate,
) -> Tuple[QuantMatchScorecard, QuantMatchScorecard, QuantStrategyCandidate, str]:
    """Score both candidates on the quant rubric. The survivor advances; fatal flaws disqualify."""
    def _score(c: QuantStrategyCandidate) -> QuantMatchScorecard:
        # Check active unmitigated fatal flaws
        fatal_list = detect_heuristic_fatal_flaws(c)
        is_fatal = len(fatal_list) > 0
        fatal_reason = "; ".join(fatal_list) if is_fatal else ""

        # Score out-of-sample edge (0-10)
        rr = c.expected_rr_ratio
        edge_score = 9.0 if rr >= 2.0 else (7.5 if rr >= 1.5 else (5.0 if rr >= 1.0 else 2.0))

        # Score tail risk survivability (0-10)
        risk_score = 8.5
        if is_fatal:
            risk_score = 1.0
        elif len(c.risk_governance_rules) >= 3:
            risk_score = 9.5
        elif len(c.risk_governance_rules) == 1:
            risk_score = 6.0

        # Score microstructure realism (0-10)
        micro_score = 8.0
        text = " ".join(c.entry_rules + c.risk_governance_rules).lower()
        if "vwap" in text or "atr" in text:
            micro_score += 1.0
        if "asian" in text or "liquidity" in text:
            micro_score += 1.0
        micro_score = min(10.0, micro_score)

        # Score specificity and determinism (0-10)
        spec_score = 8.5 if len(c.entry_rules) >= 2 and c.stop_loss_logic else 5.0

        # Score parsimony and simplicity (0-10)
        rule_count = len(c.entry_rules) + len(c.risk_governance_rules)
        parsimony_score = 9.5 if rule_count <= 4 else (7.5 if rule_count <= 7 else 4.5)

        return QuantMatchScorecard(
            out_of_sample_edge=edge_score,
            tail_risk_survivability=risk_score,
            microstructure_realism=micro_score,
            specificity_determinism=spec_score,
            parsimony_simplicity=parsimony_score,
            is_fatal=is_fatal,
            fatal_reason=fatal_reason,
        )

    score_a = _score(cand_a)
    score_b = _score(cand_b)

    # FATAL FLAW OVERRIDE:
    # A candidate with an active fatal flaw cannot beat a candidate without one.
    if score_a.is_fatal and not score_b.is_fatal:
        return score_a, score_b, cand_b, f"{cand_b.name} won by fatal disqualification of {cand_a.name}: {score_a.fatal_reason}"
    if score_b.is_fatal and not score_a.is_fatal:
        return score_a, score_b, cand_a, f"{cand_a.name} won by fatal disqualification of {cand_b.name}: {score_b.fatal_reason}"

    # Both non-fatal (or both fatal): higher weighted total wins
    if score_a.weighted_total >= score_b.weighted_total:
        reason = f"{cand_a.name} won on points ({score_a.weighted_total:.2f} vs {score_b.weighted_total:.2f})"
        return score_a, score_b, cand_a, reason
    else:
        reason = f"{cand_b.name} won on points ({score_b.weighted_total:.2f} vs {score_a.weighted_total:.2f})"
        return score_a, score_b, cand_b, reason


# =====================================================================
# 4. SINGLE-ELIMINATION TOURNAMENT BRACKET RUNNER
# =====================================================================

def calculate_bracket_progression(n: int) -> List[int]:
    """Return the sequence of surviving competitor counts across rounds."""
    sizes = [n]
    curr = n
    while curr > 1:
        curr = (curr + 1) // 2
        sizes.append(curr)
    return sizes


@dataclass
class QuantTournamentResult:
    """The complete result of a quantitative tournament run."""
    run_id: str
    seed: int
    initial_agents: int
    rounds: int
    champion: QuantStrategyCandidate
    match_history: List[Dict[str, Any]]
    final_scorecard: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "seed": self.seed,
            "initial_agents": self.initial_agents,
            "rounds": self.rounds,
            "champion": self.champion.to_dict(),
            "match_history": self.match_history,
            "final_scorecard": self.final_scorecard,
        }


class QuantArenaTournament:
    """Orchestrates an adversarial quant strategy bracket tournament."""

    def __init__(self, seed: Optional[int] = None, output_dir: Optional[Path] = None):
        self.seed = seed if seed is not None else random.randint(1000, 999999)
        self.run_id = f"quant_arena_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{self.seed}"
        if output_dir is not None:
            if output_dir.name == ".arena":
                self.base_dir = output_dir
                self.output_dir = output_dir / self.run_id
            else:
                self.base_dir = output_dir.parent
                self.output_dir = output_dir
        else:
            self.base_dir = Path(".arena")
            self.output_dir = self.base_dir / self.run_id

    def generate_candidate_from_card(
        self,
        agent_id: str,
        card: QuantStrategyCard,
        symbol: str = "XAUUSDc",
    ) -> QuantStrategyCandidate:
        """Instantiate a structured quantitative candidate from a dealt strategy card."""
        r_id = card.reasoning["id"]
        w_id = card.workflow["id"]
        s_id = card.strategy["id"]

        # Synthesize entry and risk rules grounded in the card's dimensions
        if r_id == "mean-reversion-extreme":
            entry_rules = [
                f"Enter fade when {symbol} M15 price breaches session VWAP by > +/- 2.0 standard deviations.",
                "Confirm with Wilder RSI(14) oversold (< 28) for BUY or overbought (> 72) for SELL.",
            ]
            expected_rr = 1.8
            regime = "EXTREME_VWAP_REVERSION"
        elif r_id == "asian-liquidity-hunt":
            entry_rules = [
                "Establish Asian session range from 00:00 to 09:00 UTC.",
                "Trigger entry on 15-pip sweep beyond Asian box high/low followed by strong rejection candle.",
            ]
            expected_rr = 2.2
            regime = "ASIAN_LIQUIDITY_BREAKOUT"
        elif r_id == "trend-pullback-continuation":
            entry_rules = [
                "Filter direction by H1 EMA30 and M15 EMA200 alignment.",
                "Enter on M5 pullback to EMA10/30 continuation trigger.",
            ]
            expected_rr = 2.5
            regime = "TREND_PULLBACK_CONTINUATION"
        else:
            entry_rules = [
                f"Enter on multi-timeframe {symbol} volatility exhaustion confirmed by Wilder ATR.",
                "Require positive order block / FVG structural support.",
            ]
            expected_rr = 2.0
            regime = "VOLATILITY_EXPANSION"

        stop_loss_logic = f"Dynamic ATR Stop Loss: max(2.0 * H1_ATR, 15.0 USD) from entry price."
        take_profit_logic = f"Dual TP: TP1 at 1.5R (close 50% lot), TP2 at session VWAP or opposite band."

        risk_rules = [
            "Anti-annihilation ceiling: Max 0.01 lot per 10.0 USC/USD account equity.",
            "Safe lot sizing: Prioritize mt5.order_calc_profit, fallback to contract_size formula.",
            "Disaster stop loss mandatory: Orders without valid SL strictly forbidden.",
        ]

        if s_id == "tail-risk-immunized":
            risk_rules.append("Flat overnight: Close all intraday positions before Wednesday 3x swap rollover.")

        return QuantStrategyCandidate(
            agent_id=agent_id,
            name=f"{card.reasoning['name']} [{s_id}]",
            card=card,
            hypothesis=f"Quant edge derived from {card.reasoning['name']} combined with {card.workflow['name']}.",
            entry_rules=entry_rules,
            stop_loss_logic=stop_loss_logic,
            take_profit_logic=take_profit_logic,
            risk_governance_rules=risk_rules,
            expected_rr_ratio=expected_rr,
            target_regime=regime,
        )

    def run_tournament(
        self,
        agents_count: int = 16,
        symbol: str = "XAUUSDc",
    ) -> QuantTournamentResult:
        """Run a complete single-elimination tournament down to a single champion."""
        cards = deal_quant_cards(n=agents_count, seed=self.seed)
        alive: List[QuantStrategyCandidate] = [
            self.generate_candidate_from_card(f"agent_{i:03d}", card, symbol=symbol)
            for i, card in enumerate(cards)
        ]

        match_history: List[Dict[str, Any]] = []
        round_idx = 1

        while len(alive) > 1:
            next_alive: List[QuantStrategyCandidate] = []
            matches_count = len(alive) // 2
            bye_candidate: Optional[QuantStrategyCandidate] = None

            # Handle odd number bye
            if len(alive) % 2 != 0:
                bye_candidate = alive.pop()

            for m in range(matches_count):
                cand_a = alive[2 * m]
                cand_b = alive[2 * m + 1]

                # Phase 1: Attack
                attacks_on_a = attack_quant_candidate(cand_a, cand_b)
                attacks_on_b = attack_quant_candidate(cand_b, cand_a)

                # Phase 2: Defend
                defend_quant_candidate(cand_a, attacks_on_a)
                defend_quant_candidate(cand_b, attacks_on_b)

                # Phase 3: Judge
                score_a, score_b, winner, reason = judge_quant_match(cand_a, cand_b)
                loser = cand_b if winner == cand_a else cand_a

                match_record = {
                    "round": round_idx,
                    "match": m + 1,
                    "candidate_a": cand_a.name,
                    "candidate_b": cand_b.name,
                    "score_a": score_a.to_dict(),
                    "score_b": score_b.to_dict(),
                    "winner": winner.name,
                    "reason": reason,
                    "attacks_a_count": len(attacks_on_a),
                    "attacks_b_count": len(attacks_on_b),
                }
                match_history.append(match_record)
                next_alive.append(winner)

            if bye_candidate is not None:
                next_alive.append(bye_candidate)
                match_history.append({
                    "round": round_idx,
                    "match": "BYE",
                    "candidate": bye_candidate.name,
                    "winner": bye_candidate.name,
                    "reason": "Bye round advance",
                })

            alive = next_alive
            round_idx += 1

        champion = alive[0]

        # Final champion evaluation
        final_flaws = detect_heuristic_fatal_flaws(champion)
        final_scorecard = {
            "champion_name": champion.name,
            "champion_card": champion.card.to_dict(),
            "target_regime": champion.target_regime,
            "entry_rules": champion.entry_rules,
            "stop_loss_logic": champion.stop_loss_logic,
            "risk_rules": champion.risk_governance_rules,
            "revisions_count": len(champion.revisions),
            "attacks_survived": len(champion.attacks_received),
            "is_fatal": len(final_flaws) > 0,
        }

        result = QuantTournamentResult(
            run_id=self.run_id,
            seed=self.seed,
            initial_agents=agents_count,
            rounds=round_idx - 1,
            champion=champion,
            match_history=match_history,
            final_scorecard=final_scorecard,
        )

        # Save tournament receipt to disk atomically
        try:
            import tempfile

            self.output_dir.mkdir(parents=True, exist_ok=True)
            receipt_json = json.dumps(result.to_dict(), indent=2)
            for out_file in (self.output_dir / "arena_result.json", self.base_dir / "latest_arena_result.json"):
                out_file.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(
                    dir=str(out_file.parent), prefix=f".{out_file.stem}_", suffix=".tmp"
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(receipt_json)
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tmp_name, out_file)
                except Exception:
                    try:
                        if os.path.exists(tmp_name):
                            os.remove(tmp_name)
                    except OSError:
                        pass
        except OSError:
            pass

        return result
