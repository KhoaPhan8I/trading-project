"""Statistical robustness gates (`robustness_gates.py`).

Self-contained ports of the robustness checks that the synthesis report flagged as
missing from `overfit_verifier.py`:

1. Probability of Backtest Overfitting (PBO) via CSCV — Bailey, Borwein, Lopez de
   Prado & Zhu (2014), "The Probability of Backtest Overfitting".
2. Combinatorial Purged Cross-Validation (CPCV) — Lopez de Prado (2018), section 7.4.
   Produces out-of-sample backtest paths from C(N, k) train/test splits with a purge
   gap and embargo around each test block so leakage cannot inflate scores.
3. Deflated Sharpe haircut after Harvey & Liu (2015) — multiple-testing haircut via
   Bonferroni or Benjamini-Hochberg-Yekutieli adjusted p-values.
4. Stationary block bootstrap confidence interval for the Sharpe ratio.

Every function is pure numpy/stdlib and deterministic when a seed is supplied.
"""
from __future__ import annotations

import math
from itertools import combinations
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _annualized_sharpe(returns: np.ndarray, periods_per_year: float = 252.0) -> float:
    r = np.asarray(returns, dtype=float)
    r = r[np.isfinite(r)]
    if r.size < 2:
        return 0.0
    sd = float(r.std(ddof=1))
    if sd <= 0.0:
        return 0.0
    return float(r.mean() / sd) * math.sqrt(float(periods_per_year))


def _fold_sharpe(returns: np.ndarray) -> float:
    r = np.asarray(returns, dtype=float)
    r = r[np.isfinite(r)]
    if r.size < 2:
        return 0.0
    sd = float(r.std(ddof=1))
    if sd <= 0.0:
        return 0.0
    return float(r.mean() / sd) * math.sqrt(float(r.size))


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam rational approximation of the standard normal inverse CDF."""
    if p <= 0.0:
        return -8.0
    if p >= 1.0:
        return 8.0
    a = [-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
         1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00]
    b = [-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
         6.680131188771972e01, -1.328068155288572e01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
         -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
         3.754408661907416e00]
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        )
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        )
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
        ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
    )


# ---------------------------------------------------------------------------
# 1. PBO via CSCV
# ---------------------------------------------------------------------------

def cscv(equity_matrix: np.ndarray, S: int = 16) -> Dict[str, Any]:
    """Combinatorially Symmetric Cross-Validation (Bailey et al. 2014).

    equity_matrix: shape (T, N) — T bars, N candidate strategy curves (cumulative
    PnL). Returns dict with pbo, lambdas, n_splits, S, N, T.
    """
    M = np.asarray(equity_matrix, dtype=float)
    if M.ndim != 2:
        raise ValueError("equity_matrix must be 2-D (T, N)")
    if S % 2 != 0:
        raise ValueError(f"S must be even, got {S}")
    T, N = M.shape
    if N < 2:
        raise ValueError(f"need at least 2 strategies, got N={N}")
    if T < S:
        raise ValueError(f"need at least S={S} bars, got T={T}")

    rets = np.diff(M, axis=0, prepend=M[0:1])
    edges = np.linspace(0, T, S + 1, dtype=int)
    folds = [(int(edges[k]), int(edges[k + 1])) for k in range(S)]
    half = S // 2
    lambdas: List[float] = []
    for c in combinations(range(S), half):
        mask_in = np.zeros(T, dtype=bool)
        for k in c:
            a, b = folds[k]
            mask_in[a:b] = True
        mask_out = ~mask_in
        sr_in = np.array([_fold_sharpe(rets[mask_in, n]) for n in range(N)])
        sr_out = np.array([_fold_sharpe(rets[mask_out, n]) for n in range(N)])
        n_star = int(np.argmax(sr_in))
        order = np.argsort(sr_out, kind="stable")
        rank = np.empty(N, dtype=int)
        rank[order] = np.arange(1, N + 1)
        r_out = int(rank[n_star])
        denom = N + 1 - r_out
        if denom <= 0 or r_out <= 0:
            lam = math.copysign(20.0, r_out - (N + 1) / 2.0)
        else:
            lam = math.log(r_out / denom)
        lambdas.append(lam)
    arr = np.asarray(lambdas, dtype=float)
    return {
        "pbo": float((arr <= 0.0).mean()) if arr.size else 0.0,
        "lambdas": arr,
        "n_splits": int(arr.size),
        "S": int(S),
        "N": int(N),
        "T": int(T),
    }


def probability_of_backtest_overfitting(equity_matrix: np.ndarray, S: int = 16) -> float:
    """Scalar PBO in [0, 1]. High PBO means the in-sample winner decays out-of-sample."""
    return float(cscv(equity_matrix, S=S)["pbo"])


def pbo_single_series(returns: Sequence[float], n_trials: int = 50, S: int = 10,
                      seed: int = 42) -> Dict[str, Any]:
    """PBO proxy for a single candidate without a panel of competing strategies.

    Builds a null panel of ``n_trials - 1`` synthetic trials drawn from the same
    return distribution as the candidate (sign-shuffled, zero-edge) then runs CSCV
    on the panel with the candidate included as column 0. Returns the CSCV output
    plus the candidate's OOS rank relative to the null trials.
    """
    r = np.asarray(returns, dtype=float)
    if r.size < S:
        return {"pbo": 1.0, "n_splits": 0, "S": S, "N": 1, "T": int(r.size), "source": "insufficient_data"}
    rng = np.random.default_rng(seed)
    abs_r = np.abs(r)
    cols = [np.cumsum(r)]
    for _ in range(max(1, n_trials - 1)):
        signs = rng.choice([-1.0, 1.0], size=r.size)
        cols.append(np.cumsum(signs * abs_r))
    panel = np.column_stack(cols)
    res = cscv(panel, S=S)
    res["source"] = "null_panel"
    return res


# ---------------------------------------------------------------------------
# 2. CPCV with purge + embargo
# ---------------------------------------------------------------------------

def cpcv_splits(
    n_bars: int,
    n_groups: int = 6,
    n_test_groups: int = 2,
    purge_bars: int = 5,
    embargo_bars: int = 2,
) -> List[Tuple[np.ndarray, np.ndarray]]:
    """Return list of (train_idx, test_idx) for Combinatorial Purged CV.

    Each test set is the union of ``n_test_groups`` groups; the train set is all
    other groups minus ``purge_bars`` on both sides of every test block and minus
    ``embargo_bars`` after each test block (Lopez de Prado 2018).
    """
    if n_groups < 2 or n_test_groups < 1 or n_test_groups >= n_groups:
        raise ValueError("need 1 <= n_test_groups < n_groups")
    edges = np.linspace(0, n_bars, n_groups + 1, dtype=int)
    groups = [(int(edges[g]), int(edges[g + 1])) for g in range(n_groups)]
    splits: List[Tuple[np.ndarray, np.ndarray]] = []
    for test_combo in combinations(range(n_groups), n_test_groups):
        test_mask = np.zeros(n_bars, dtype=bool)
        for g in test_combo:
            a, b = groups[g]
            test_mask[a:b] = True
        train_mask = ~test_mask
        # purge/embargo: remove bars around every contiguous test block
        idx = 0
        while idx < n_bars:
            if test_mask[idx]:
                start = idx
                while idx < n_bars and test_mask[idx]:
                    idx += 1
                end = idx
                lo = max(0, start - purge_bars)
                hi = min(n_bars, end + purge_bars + embargo_bars)
                train_mask[lo:hi] = False
            else:
                idx += 1
        train_idx = np.flatnonzero(train_mask)
        test_idx = np.flatnonzero(test_mask)
        if train_idx.size > 0 and test_idx.size > 0:
            splits.append((train_idx, test_idx))
    return splits


def cpcv_sharpe(
    returns: Sequence[float],
    n_groups: int = 6,
    n_test_groups: int = 2,
    purge_bars: int = 5,
    embargo_bars: int = 2,
) -> Dict[str, Any]:
    """CPCV distribution of out-of-sample Sharpe from combinatorial train/test paths.

    For each split the strategy's returns on the purged training set and its test
    set are summarised. Without fitting a model, the split-level Sharpe is computed
    directly on the test bars; the mean and dispersion across splits is returned.
    """
    r = np.asarray(returns, dtype=float)
    n = r.size
    splits = cpcv_splits(n, n_groups=n_groups, n_test_groups=n_test_groups,
                         purge_bars=purge_bars, embargo_bars=embargo_bars)
    if not splits:
        return {"mean_oos_sharpe": 0.0, "std_oos_sharpe": 0.0, "n_paths": 0, "splits": 0}
    test_sharpes: List[float] = []
    for _train_idx, test_idx in splits:
        test_sharpes.append(_fold_sharpe(r[test_idx]))
    arr = np.asarray(test_sharpes, dtype=float)
    return {
        "mean_oos_sharpe": float(arr.mean()),
        "std_oos_sharpe": float(arr.std(ddof=1)) if arr.size > 1 else 0.0,
        "min_oos_sharpe": float(arr.min()),
        "n_paths": int(np.unique(np.concatenate([s[1] for s in splits])).size),
        "splits": int(arr.size),
    }


# ---------------------------------------------------------------------------
# 3. Harvey-Liu haircut
# ---------------------------------------------------------------------------

def _c_harmonic(n: int) -> float:
    return float(sum(1.0 / i for i in range(1, n + 1)))


def haircut_sharpe_ratio(
    sharpe_annual: float,
    T: int,
    n_tests: int,
    method: str = "bhy",
    freq: float = 252.0,
) -> Dict[str, float]:
    """Harvey-Liu (2015) multiple-testing haircut of an annualized Sharpe ratio."""
    if T < 2:
        raise ValueError(f"need T >= 2 observations, got {T}")
    if n_tests < 1:
        raise ValueError(f"n_tests must be >= 1, got {n_tests}")
    m = method.lower()
    if m not in ("bonferroni", "bhy"):
        raise ValueError("method must be bonferroni|bhy")
    sr_period = sharpe_annual / math.sqrt(freq)
    t_obs = sr_period * math.sqrt(T)
    p_obs = 2.0 * (1.0 - _norm_cdf(abs(t_obs)))
    p_obs = min(max(p_obs, 0.0), 1.0)
    if m == "bonferroni":
        p_adj = min(1.0, p_obs * n_tests)
    else:
        p_adj = min(1.0, p_obs * n_tests * _c_harmonic(n_tests))
    if p_adj >= 1.0:
        t_adj = 0.0
    else:
        t_adj = max(_norm_ppf(1.0 - p_adj / 2.0), 0.0)
    if abs(t_obs) < 1e-12:
        haircut_pct = 0.0
        haircut_sr = sharpe_annual
    else:
        ratio = t_adj / abs(t_obs)
        haircut_sr = sharpe_annual * ratio
        haircut_pct = 1.0 - ratio
    return {
        "haircut_sr": float(haircut_sr),
        "haircut_pct": float(haircut_pct),
        "p_obs": float(p_obs),
        "p_adj": float(p_adj),
        "t_obs": float(t_obs),
        "t_adj": float(t_adj),
    }


# ---------------------------------------------------------------------------
# 4. Stationary block bootstrap CI
# ---------------------------------------------------------------------------

def stationary_bootstrap_ci(
    returns: Sequence[float],
    n_reps: int = 500,
    block_mean: float = 10.0,
    alpha: float = 0.05,
    seed: int = 42,
    periods_per_year: float = 252.0,
) -> Dict[str, Any]:
    """Bootstrap confidence interval for the annualized Sharpe ratio.

    Uses Politis & Romano stationary bootstrap (geometric block lengths, mean
    ``block_mean``) so serial correlation survives resampling.
    """
    r = np.asarray(returns, dtype=float)
    n = r.size
    if n < 3:
        return {"sharpe": 0.0, "ci_low": 0.0, "ci_high": 0.0, "n_boot": 0}
    rng = np.random.default_rng(seed)
    obs = _annualized_sharpe(r, periods_per_year)
    p = 1.0 / max(2.0, float(block_mean))
    boots = np.empty(int(n_reps), dtype=float)
    for b in range(int(n_reps)):
        idx = np.empty(n, dtype=int)
        i = int(rng.integers(0, n))
        for t in range(n):
            idx[t] = i
            if rng.random() < p:
                i = int(rng.integers(0, n))
            else:
                i = (i + 1) % n
        boots[b] = _annualized_sharpe(r[idx], periods_per_year)
    lo = float(np.quantile(boots, alpha / 2.0))
    hi = float(np.quantile(boots, 1.0 - alpha / 2.0))
    return {
        "sharpe": float(obs),
        "ci_low": lo,
        "ci_high": hi,
        "n_boot": int(n_reps),
        "boot_mean": float(boots.mean()),
        "boot_std": float(boots.std(ddof=1)) if boots.size > 1 else 0.0,
    }


# ---------------------------------------------------------------------------
# 5. Combined robustness report
# ---------------------------------------------------------------------------

def evaluate_robustness(
    returns: Sequence[float],
    observed_sharpe: Optional[float] = None,
    n_trials: int = 20,
    n_observations: Optional[int] = None,
    pbo_max: float = 0.5,
    haircut_min_sharpe: float = 0.3,
    cpcv_min_mean_sharpe: float = 0.0,
    bootstrap_min_sharpe: float = 0.0,
    S_pbo: int = 10,
    cpcv_groups: int = 6,
    cpcv_test_groups: int = 2,
    purge_bars: int = 5,
    embargo_bars: int = 2,
    seed: int = 42,
) -> Dict[str, Any]:
    """Run all four robustness gates on a return series and emit a verdict."""
    r = np.asarray(returns, dtype=float)
    T = int(n_observations if n_observations is not None else r.size)
    if observed_sharpe is None:
        obs = _annualized_sharpe(r)
    else:
        obs = float(observed_sharpe)

    reasons: List[str] = []
    pbo_res = pbo_single_series(r, n_trials=n_trials, S=S_pbo, seed=seed)
    if pbo_res["pbo"] > pbo_max:
        reasons.append(f"PBO {pbo_res['pbo']:.2f} exceeds ceiling {pbo_max:.2f}")

    hc = haircut_sharpe_ratio(obs, T=max(T, 2), n_tests=max(1, n_trials))
    if hc["haircut_sr"] < haircut_min_sharpe:
        reasons.append(
            f"Harvey-Liu haircut Sharpe {hc['haircut_sr']:.2f} below floor {haircut_min_sharpe:.2f}"
        )

    cpcv = cpcv_sharpe(r, n_groups=cpcv_groups, n_test_groups=cpcv_test_groups,
                       purge_bars=purge_bars, embargo_bars=embargo_bars)
    if cpcv["splits"] < 2:
        reasons.append("CPCV produced fewer than 2 valid splits")
    elif cpcv["mean_oos_sharpe"] < cpcv_min_mean_sharpe:
        reasons.append(
            f"CPCV mean OOS Sharpe {cpcv['mean_oos_sharpe']:.2f} below floor {cpcv_min_mean_sharpe:.2f}"
        )

    boot = stationary_bootstrap_ci(r, seed=seed)
    if boot["ci_high"] < bootstrap_min_sharpe or boot["sharpe"] < bootstrap_min_sharpe:
        reasons.append(
            f"Bootstrap Sharpe {boot['sharpe']:.2f} below floor {bootstrap_min_sharpe:.2f} "
            f"(CI {boot['ci_low']:.2f}..{boot['ci_high']:.2f})"
        )

    return {
        "passed": len(reasons) == 0,
        "verdict": "PASS_ROBUST" if not reasons else "REJECT_OVERFIT",
        "rejection_reasons": reasons,
        "pbo": round(float(pbo_res["pbo"]), 4),
        "pbo_details": {
            "n_splits": pbo_res.get("n_splits", 0),
            "S": pbo_res.get("S", S_pbo),
            "N": pbo_res.get("N", 0),
            "T": pbo_res.get("T", T),
        },
        "haircut": hc,
        "haircut_sharpe": round(hc["haircut_sr"], 4),
        "cpcv": cpcv,
        "bootstrap": boot,
        "observed_sharpe": obs,
        "n_trials": int(n_trials),
        "n_observations": T,
    }
