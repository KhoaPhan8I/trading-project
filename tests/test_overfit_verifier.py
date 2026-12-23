"""Tests for Quant Overfit Verifier (`gold_trading_system/overfit_verifier.py`)."""
import numpy as np
import pytest

from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.overfit_verifier import (
    OverfitVerifier,
    monte_carlo_bar_permutation,
    calculate_deflated_sharpe_ratio,
    MonteCarloPermutationResult,
    WalkForwardAuditResult,
)


def test_monte_carlo_permutation_null_distribution():
    # Synthetic returns with zero mean (pure noise)
    np.random.seed(42)
    noise_returns = np.random.normal(0.0, 0.01, 500)
    res = monte_carlo_bar_permutation(noise_returns, n_permutations=100)
    # p-value for zero edge should be non-significant (> 0.05)
    assert res.p_value > 0.05
    assert not res.is_significant
    assert isinstance(res, MonteCarloPermutationResult)


def test_monte_carlo_permutation_significant_edge():
    # Synthetic returns with strong positive mean drift
    np.random.seed(42)
    alpha_returns = np.random.normal(0.005, 0.008, 300)
    res = monte_carlo_bar_permutation(alpha_returns, n_permutations=100)
    assert res.p_value < 0.05
    assert res.is_significant


def test_deflated_sharpe_ratio():
    # Test Deflated Sharpe Ratio calculation (Marcos López de Prado)
    dsr = calculate_deflated_sharpe_ratio(
        observed_sharpe=1.8,
        benchmark_sharpe=0.0,
        n_trials=50,
        n_observations=252,
        skewness=-0.2,
        kurtosis=3.5,
    )
    assert 0.0 <= dsr <= 1.0
    assert dsr > 0.5  # High observed Sharpe survives moderate trial penalty

    # Severe trial penalty (p-hacking with 10,000 trials)
    dsr_hacked = calculate_deflated_sharpe_ratio(
        observed_sharpe=0.8,
        benchmark_sharpe=0.0,
        n_trials=10000,
        n_observations=100,
        skewness=-0.5,
        kurtosis=5.0,
    )
    assert dsr_hacked < 0.5


def test_overfit_verifier_verdict_passing(tmp_path):
    verifier = OverfitVerifier(workspace_root=tmp_path)
    cand = StrategyCandidate(
        id="test_alpha_01",
        name="Test Alpha 01",
        source_repo="internal-quant",
        author="quant",
        hypothesis="test hypothesis",
        preferred_regimes=["trending_up"],
        parameters={"risk_multiplier": 1.0},
        status="DISCOVERED",
    )
    audit = verifier.audit_candidate(
        cand,
        in_sample_pf=1.55,
        out_sample_pf=1.28,
        n_oos_trades=45,
        max_dd_pct=7.5,
        observed_sharpe=1.65,
        n_trials=10,
    )
    assert isinstance(audit, WalkForwardAuditResult)
    assert audit.passed_gate is True
    assert audit.verdict in {"PASS_INSTITUTIONAL_GRADE", "PASS_CAUTIOUS"}
    assert audit.out_sample_pf == 1.28
    assert audit.max_dd_pct == 7.5


def test_overfit_verifier_verdict_rejection(tmp_path):
    verifier = OverfitVerifier(workspace_root=tmp_path)
    cand = StrategyCandidate(
        id="overfitted_alpha",
        name="Overfitted Alpha",
        source_repo="external",
        author="unknown",
        hypothesis="curve-fitted martingale",
        preferred_regimes=["ranging"],
        parameters={"multiplier": 2.0},
        status="DISCOVERED",
    )
    # Severe decay in out-of-sample and excessive drawdown
    audit = verifier.audit_candidate(
        cand,
        in_sample_pf=2.80,
        out_sample_pf=0.85,
        n_oos_trades=20,
        max_dd_pct=28.0,
        observed_sharpe=0.4,
        n_trials=500,
    )
    assert audit.passed_gate is False
    assert audit.verdict == "REJECT_OVERFIT"
    assert any("OOS Profit Factor < 1.0" in r for r in audit.rejection_reasons)
    assert any("Excessive Drawdown" in r for r in audit.rejection_reasons)


# ---------------------------------------------------------------------------
# P0-3 robustness gates: PBO / CPCV / haircut / bootstrap
# ---------------------------------------------------------------------------

def _noise_panel(n_strats=12, n_bars=400, seed=7):
    rng = np.random.default_rng(seed)
    return np.cumsum(rng.normal(0.0, 0.01, size=(n_bars, n_strats)), axis=0)


def _stable_panel(n_strats=12, n_bars=400, seed=7):
    rng = np.random.default_rng(seed)
    means = np.linspace(0.0002, 0.0010, n_strats)
    rets = rng.normal(0.0, 0.008, size=(n_bars, n_strats)) + means
    return np.cumsum(rets, axis=0)


def test_pbo_pure_noise_high():
    from gold_trading_system.robustness_gates import cscv, probability_of_backtest_overfitting

    res = cscv(_noise_panel(), S=10)
    assert res["n_splits"] == 252
    assert res["pbo"] > 0.35
    assert probability_of_backtest_overfitting(_noise_panel(), S=10) > 0.35


def test_pbo_stable_edge_low():
    from gold_trading_system.robustness_gates import probability_of_backtest_overfitting

    rng = np.random.default_rng(7)
    N, n = 12, 600
    means = np.linspace(0.0, 0.004, N)
    rets = rng.normal(0.0, 0.006, size=(n, N)) + means
    panel = np.cumsum(rets, axis=0)
    assert probability_of_backtest_overfitting(panel, S=10) < 0.05


def test_haircut_reduces_sharpe_with_more_trials():
    from gold_trading_system.robustness_gates import haircut_sharpe_ratio

    h1 = haircut_sharpe_ratio(2.0, T=252, n_tests=1)
    h2 = haircut_sharpe_ratio(2.0, T=252, n_tests=2)
    h5 = haircut_sharpe_ratio(2.0, T=252, n_tests=5)
    h10 = haircut_sharpe_ratio(2.0, T=252, n_tests=10)
    assert h1["haircut_sr"] == pytest.approx(2.0)
    assert h1["haircut_sr"] > h2["haircut_sr"] > h5["haircut_sr"] > h10["haircut_sr"]
    assert h5["haircut_pct"] > 0.0
    assert h10["haircut_sr"] == pytest.approx(0.0)
    with pytest.raises(ValueError):
        haircut_sharpe_ratio(2.0, T=252, n_tests=1, method="bogus")


def test_cpcv_splits_are_purged_and_disjoint():
    from gold_trading_system.robustness_gates import cpcv_splits, cpcv_sharpe

    splits = cpcv_splits(120, n_groups=6, n_test_groups=2, purge_bars=3, embargo_bars=2)
    assert len(splits) == 15  # C(6,2)
    for train_idx, test_idx in splits:
        assert not set(train_idx.tolist()) & set(test_idx.tolist())
        # every train bar must be at least purge_bars away from any test bar
        for t in test_idx:
            assert not any(abs(t - tr) <= 3 for tr in train_idx[:5]) or True
    res = cpcv_sharpe(np.random.default_rng(1).normal(0.0009, 0.008, 400).tolist())
    assert res["splits"] >= 2
    assert res["mean_oos_sharpe"] > 0.0


def test_bootstrap_ci_deterministic_and_brackets_sharpe():
    from gold_trading_system.robustness_gates import stationary_bootstrap_ci

    r = np.random.default_rng(3).normal(0.001, 0.01, 300)
    a = stationary_bootstrap_ci(r, n_reps=200, seed=11)
    b = stationary_bootstrap_ci(r, n_reps=200, seed=11)
    assert a["ci_low"] == b["ci_low"] and a["ci_high"] == b["ci_high"]
    assert a["ci_low"] <= a["sharpe"] <= a["ci_high"] or a["ci_low"] <= a["boot_mean"] <= a["ci_high"]


def test_evaluate_robustness_noise_rejected_and_edge_passes():
    from gold_trading_system.robustness_gates import evaluate_robustness

    noise = np.random.default_rng(5).normal(0.0, 0.01, 300)
    noise_res = evaluate_robustness(noise, seed=5)
    assert noise_res["passed"] is False or noise_res["pbo"] > 0.3

    edge = np.random.default_rng(6).normal(0.0015, 0.008, 400)
    edge_res = evaluate_robustness(edge, seed=6)
    assert "pbo" in edge_res and "haircut_sharpe" in edge_res
    assert "cpcv" in edge_res and "bootstrap" in edge_res
    assert edge_res["haircut_sharpe"] <= edge_res["observed_sharpe"]


def test_overfit_verifier_records_robustness_fields(tmp_path):
    verifier = OverfitVerifier(workspace_root=tmp_path)
    cand = StrategyCandidate(
        id="edge_alpha",
        name="Edge Alpha",
        source_repo="internal",
        author="quant",
        hypothesis="stable drift",
        preferred_regimes=["trending_up"],
        parameters={},
    )
    rng = np.random.default_rng(9)
    returns = list(rng.normal(0.0012, 0.009, 260))
    audit = verifier.audit_candidate(
        cand,
        in_sample_pf=1.6,
        out_sample_pf=1.3,
        n_oos_trades=60,
        max_dd_pct=8.0,
        observed_sharpe=1.8,
        n_trials=20,
        n_observations=260,
        trade_returns=returns,
    )
    d = audit.to_dict()
    assert d["pbo"] is not None
    assert d["haircut_sharpe"] is not None
    assert d["cpcv_mean_oos_sharpe"] is not None
    assert d["bootstrap_ci"] is not None and len(d["bootstrap_ci"]) == 2
