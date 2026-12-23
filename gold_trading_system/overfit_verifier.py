"""Quant Overfit Verifier (`overfit_verifier.py`).

Provides mathematical verification against curve-fitting and p-hacking:
1. Monte Carlo Bar Permutations: Establishes empirical null distributions to test if
   an alpha's performance is statistically distinguishable from random walk noise (p < 0.05).
2. Deflated Sharpe Ratio (DSR, Marcos López de Prado): Adjusts observed Sharpe ratio
   for non-normality (skewness, kurtosis) and multiple-testing selection bias (n_trials).
3. Walk-Forward In-Sample / Out-of-Sample Gate: Rigorous OOS Profit Factor, drawdown,
   and trade count threshold verification.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

import numpy as np

from gold_trading_system.research_hunter import StrategyCandidate


@dataclass
class MonteCarloPermutationResult:
    """Outcome of Monte Carlo permutation test."""

    observed_mean_return: float
    permuted_means: List[float]
    p_value: float
    is_significant: bool  # p_value < 0.05
    n_permutations: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "observed_mean_return": round(self.observed_mean_return, 6),
            "p_value": round(self.p_value, 4),
            "is_significant": self.is_significant,
            "n_permutations": self.n_permutations,
        }


def monte_carlo_bar_permutation(
    returns: Union[Sequence[float], np.ndarray],
    n_permutations: int = 500,
    random_seed: Optional[int] = 42,
) -> MonteCarloPermutationResult:
    """Tests whether observed returns possess statistically significant directional drift.

    Permutes bar returns to break serial correlation while maintaining the exact
    empirical volatility distribution.
    """
    arr = np.asarray(returns, dtype=np.float64)
    if len(arr) == 0:
        return MonteCarloPermutationResult(
            observed_mean_return=0.0,
            permuted_means=[],
            p_value=1.0,
            is_significant=False,
            n_permutations=n_permutations,
        )

    rng = np.random.default_rng(random_seed)
    observed_mean = float(np.mean(arr))

    # Generate permuted returns null distribution under H0: zero expected return (E[r] <= 0)
    # Rademacher sign permutation preserves the exact empirical return magnitudes while destroying directional drift
    permuted_means: List[float] = []
    # If observed return is non-positive, p-value against positive edge is automatically 1.0
    if observed_mean <= 0.0:
        return MonteCarloPermutationResult(
            observed_mean_return=observed_mean,
            permuted_means=[0.0] * min(10, n_permutations),
            p_value=0.9999,
            is_significant=False,
            n_permutations=n_permutations,
        )

    counts_greater_or_equal = 0
    abs_arr = np.abs(arr)
    for _ in range(n_permutations):
        # Random sign flip with equal probability {-1.0, 1.0}
        signs = rng.choice([-1.0, 1.0], size=len(arr))
        perm_mean = float(np.mean(signs * abs_arr))
        permuted_means.append(perm_mean)
        if perm_mean >= observed_mean:
            counts_greater_or_equal += 1

    # Exact Monte Carlo p-value with pseudo-count
    p_val = float((counts_greater_or_equal + 1) / (n_permutations + 1))
    is_sig = p_val < 0.05

    return MonteCarloPermutationResult(
        observed_mean_return=observed_mean,
        permuted_means=permuted_means[:50],  # Keep sample for telemetry
        p_value=p_val,
        is_significant=is_sig,
        n_permutations=n_permutations,
    )


def norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution function."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def calculate_deflated_sharpe_ratio(
    observed_sharpe: float,
    benchmark_sharpe: float = 0.0,
    n_trials: int = 1,
    n_observations: int = 252,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    trial_sharpe_std: Optional[float] = None,
) -> float:
    """Calculates the Deflated Sharpe Ratio (DSR) by Marcos López de Prado.

    Accounts for non-normality (skewness, kurtosis) and selection bias across
    multiple trials (p-hacking penalty).
    """
    if n_observations <= 2:
        return 0.0

    k = max(1, n_trials)
    n = float(n_observations)

    # Standard deviation of the estimated Sharpe Ratio under non-normality
    # Var(SR) = (1 - skew * SR + (kurt - 1)/4 * SR^2) / (N - 1)
    variance_sr = (
        1.0
        - (skewness * observed_sharpe)
        + (((kurtosis - 1.0) / 4.0) * (observed_sharpe ** 2))
    ) / (n - 1.0)

    if variance_sr <= 0.0:
        std_sr = 1.0 / math.sqrt(n - 1.0)
    else:
        std_sr = math.sqrt(variance_sr)

    # Cross-trial Sharpe standard deviation (default to 0.35 if not supplied)
    sigma_trials = (
        trial_sharpe_std
        if trial_sharpe_std is not None
        else max(0.35, math.sqrt(1.0 / (n - 1.0)))
    )

    # 1. Expected maximum Sharpe ratio under the null hypothesis of 0 true edge
    # across K independent trials using extreme value approximation
    euler_mascheroni = 0.5772156649
    if k > 1:
        log_k = math.log(k)
        sqrt_2log_k = math.sqrt(2.0 * log_k)
        standardized_max = sqrt_2log_k + (euler_mascheroni / sqrt_2log_k)
        expected_max_sharpe = sigma_trials * standardized_max
    else:
        expected_max_sharpe = 0.0

    benchmark_sr = max(benchmark_sharpe, expected_max_sharpe)

    # 2. Z-score and DSR (Probabilistic Sharpe Ratio against the deflated benchmark)
    z_score = (observed_sharpe - benchmark_sr) / std_sr
    dsr = norm_cdf(z_score)
    return round(max(0.0, min(1.0, dsr)), 4)


@dataclass
class WalkForwardAuditResult:
    """Audit report produced by the Overfit Verifier."""

    candidate_id: str
    in_sample_pf: float
    out_sample_pf: float
    n_oos_trades: int
    max_dd_pct: float
    observed_sharpe: float
    dsr: float
    verdict: str  # PASS_INSTITUTIONAL_GRADE, PASS_CAUTIOUS, REJECT_OVERFIT
    passed_gate: bool
    rejection_reasons: List[str] = field(default_factory=list)
    mc_p_value: Optional[float] = None
    pbo: Optional[float] = None
    haircut_sharpe: Optional[float] = None
    cpcv_mean_oos_sharpe: Optional[float] = None
    bootstrap_ci: Optional[List[float]] = None
    audit_timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class OverfitVerifier:
    """Orchestrates comprehensive quant validation to eliminate overfitted models."""

    def __init__(
        self,
        workspace_root: Optional[Path] = None,
        min_oos_pf: float = 1.05,
        min_oos_trades: int = 30,
        max_allowable_dd_pct: float = 20.0,
        min_dsr: float = 0.50,
        max_pbo: float = 0.50,
        min_haircut_sharpe: float = 0.30,
    ):
        self.workspace_root = Path(workspace_root or Path.cwd())
        self.min_oos_pf = min_oos_pf
        self.min_oos_trades = min_oos_trades
        self.max_allowable_dd_pct = max_allowable_dd_pct
        self.min_dsr = min_dsr
        self.max_pbo = max_pbo
        self.min_haircut_sharpe = min_haircut_sharpe

    def audit_candidate(
        self,
        candidate: StrategyCandidate,
        in_sample_pf: float,
        out_sample_pf: float,
        n_oos_trades: int,
        max_dd_pct: float,
        observed_sharpe: float = 1.5,
        n_trials: int = 20,
        n_observations: int = 250,
        skewness: float = -0.1,
        kurtosis: float = 3.2,
        trade_returns: Optional[Union[Sequence[float], np.ndarray]] = None,
        n_permutations: int = 300,
    ) -> WalkForwardAuditResult:
        """Evaluates an alpha candidate against institutional overfit gates."""
        rejection_reasons: List[str] = []

        # 1. Check Out-of-Sample Profit Factor
        if out_sample_pf < 1.0:
            rejection_reasons.append(
                f"OOS Profit Factor < 1.0 (got {out_sample_pf:.2f})"
            )
        elif out_sample_pf < self.min_oos_pf:
            rejection_reasons.append(
                f"OOS Profit Factor below threshold {self.min_oos_pf:.2f} (got {out_sample_pf:.2f})"
            )

        # 2. Check Maximum Drawdown
        if max_dd_pct > self.max_allowable_dd_pct:
            rejection_reasons.append(
                f"Excessive Drawdown: {max_dd_pct:.1f}% exceeds ceiling {self.max_allowable_dd_pct:.1f}%"
            )

        # 3. Check Minimum OOS Trade Depth
        if n_oos_trades < self.min_oos_trades:
            rejection_reasons.append(
                f"Insufficient OOS trade sample: {n_oos_trades} < {self.min_oos_trades}"
            )

        # 4. Deflated Sharpe Ratio
        dsr = calculate_deflated_sharpe_ratio(
            observed_sharpe=observed_sharpe,
            benchmark_sharpe=0.0,
            n_trials=n_trials,
            n_observations=n_observations,
            skewness=skewness,
            kurtosis=kurtosis,
        )
        if dsr < self.min_dsr:
            rejection_reasons.append(
                f"Deflated Sharpe Ratio {dsr:.2f} below gate {self.min_dsr:.2f} (p-hacking penalty)"
            )

        # 5. Monte Carlo Bar Permutation Significance Test (when trade returns are supplied)
        mc_p_value: Optional[float] = None
        pbo: Optional[float] = None
        haircut_sharpe: Optional[float] = None
        cpcv_mean_oos_sharpe: Optional[float] = None
        bootstrap_ci: Optional[List[float]] = None
        if trade_returns is not None and len(trade_returns) > 0:
            mc_res = monte_carlo_bar_permutation(
                trade_returns, n_permutations=n_permutations
            )
            mc_p_value = mc_res.p_value
            if not mc_res.is_significant:
                rejection_reasons.append(
                    f"Monte Carlo permutation failed significance (p={mc_res.p_value:.4f} >= 0.05)"
                )

            # 6. PBO / CPCV / Harvey-Liu haircut / bootstrap robustness gates
            from gold_trading_system.robustness_gates import evaluate_robustness

            rob = evaluate_robustness(
                trade_returns,
                observed_sharpe=observed_sharpe,
                n_trials=n_trials,
                n_observations=n_observations,
                pbo_max=self.max_pbo,
                haircut_min_sharpe=self.min_haircut_sharpe,
            )
            pbo = rob["pbo"]
            haircut_sharpe = rob["haircut_sharpe"]
            cpcv_mean_oos_sharpe = rob["cpcv"]["mean_oos_sharpe"]
            bootstrap_ci = [rob["bootstrap"]["ci_low"], rob["bootstrap"]["ci_high"]]
            for reason in rob["rejection_reasons"]:
                rejection_reasons.append(reason)

        # Determine Verdict
        passed = len(rejection_reasons) == 0
        if passed:
            if out_sample_pf >= 1.20 and dsr >= 0.70 and max_dd_pct <= 12.0:
                verdict = "PASS_INSTITUTIONAL_GRADE"
            else:
                verdict = "PASS_CAUTIOUS"
        else:
            verdict = "REJECT_OVERFIT"

        return WalkForwardAuditResult(
            candidate_id=candidate.id,
            in_sample_pf=in_sample_pf,
            out_sample_pf=out_sample_pf,
            n_oos_trades=n_oos_trades,
            max_dd_pct=max_dd_pct,
            observed_sharpe=observed_sharpe,
            dsr=dsr,
            verdict=verdict,
            passed_gate=passed,
            rejection_reasons=rejection_reasons,
            mc_p_value=mc_p_value,
            pbo=pbo,
            haircut_sharpe=haircut_sharpe,
            cpcv_mean_oos_sharpe=cpcv_mean_oos_sharpe,
            bootstrap_ci=bootstrap_ci,
        )
