# Autonomous Self-Improving Quantitative Trading Ecosystem Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a modular, automated, and self-improving quantitative trading system that discovers strategies from global repositories, verifies them with Monte Carlo/walk-forward tests, incubates them in shadow paper mode, dynamically adjusts Bayesian weights, and reflects on trade outcomes to continuously learn without human intervention.

**Architecture:** 
A 5-layer decoupled pipeline: 
1) Research Hunter (`research_hunter.py`) scans local & global quant repos and normalizes strategy candidates;
2) Overfit Verifier (`overfit_verifier.py`) conducts Monte Carlo bar permutations and time-split walk-forward stress tests to eliminate curve-fitted models;
3) Strategy Incubator (`strategy_incubator.py`) tests passing strategies on streaming live market bars in shadow mode and tracks forward metrics;
4) Trade Reflector (`trade_reflector.py`) conducts automated post-mortems on settled trades and extracts persistent memory lessons into `data/trade_memory.json`;
5) Bayesian Ensemble Integration (`bayesian_ensemble.py` + `autonomous_daemon.py`) dynamically updates weights and adapts to shifting market regimes.

**Tech Stack:** Python 3.10+, MetaTrader 5 (XAUUSDc Real Cent), NumPy, Pandas, SQLite WAL, Pytest, FCC AI Server (:8082).

**Spec:** `docs/superpowers/specs/2026-11-09-self-improving-global-quant-system-design.md`

## Global Constraints

- Must never risk real capital on unverified strategies (strict sandboxing via Shadow Incubator).
- Zero-tick-value safe: always calculate profit via `order_calc_profit` or verified point values (`point = 0.001` for `XAUUSDc`).
- Monte Carlo tests must reject strategies whose empirical edge is indistinguishable from random permutations ($p \ge 0.05$).
- Output files and logs must use atomic writes (`tempfile` + `replace`) or SQLite WAL to prevent race conditions.
- Test-Driven Development (TDD): Every module must have automated unit and integration tests with 100% pass rate.

---

### Task 1: Global Research Hunter (`research_hunter.py`)

**Files:**
- Create: `gold_trading_system/research_hunter.py`
- Test: `tests/test_research_hunter.py`

**Interfaces:**
- Consumes: Local repositories paths (`repos/quant-research-framework`, `TradingAgents`, `QuantDinger`, Pine Script files) and built-in quant strategy catalogs.
- Produces: `StrategyCandidate` dataclass, `scan_local_repositories(repos_root: Path) -> List[StrategyCandidate]`, `save_discovered_strategies(candidates: List[StrategyCandidate], out_path: Path) -> None`.

- [x] **Step 1: Write the failing test for Research Hunter**

```python
# tests/test_research_hunter.py
from pathlib import Path
import json
import pytest
from gold_trading_system.research_hunter import (
    StrategyCandidate,
    ResearchHunter,
    scan_repository_for_alphas,
)

def test_strategy_candidate_dataclass():
    cand = StrategyCandidate(
        id="alpha_momentum_01",
        name="Trend Momentum Breakout",
        source_repo="quant-research-framework",
        author="WorldQuant/QuantResearch",
        hypothesis="H1 breakout followed by M15 pullback in direction of EMA50",
        preferred_regimes=["trending_up", "trending_down"],
        parameters={"ema_period": 50, "atr_multiplier": 1.5},
        status="DISCOVERED"
    )
    assert cand.id == "alpha_momentum_01"
    assert "trending_up" in cand.preferred_regimes
    d = cand.to_dict()
    assert d["status"] == "DISCOVERED"

def test_research_hunter_catalog_and_discovery(tmp_path):
    hunter = ResearchHunter(workspace_root=tmp_path)
    candidates = hunter.discover_built_in_alphas()
    assert len(candidates) >= 5
    ids = [c.id for c in candidates]
    assert "vwap_fader_m15" in ids
    assert "asian_range_breakout" in ids

    out_file = tmp_path / "data" / "discovered_strategies.json"
    hunter.save_candidates(candidates, out_file)
    assert out_file.is_file()
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert len(loaded) >= 5
```

- [x] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_research_hunter.py -v`
Expected: FAIL with ModuleNotFoundError: No module named 'gold_trading_system.research_hunter'

- [x] **Step 3: Write minimal implementation in `gold_trading_system/research_hunter.py`**

Implement `StrategyCandidate`, `ResearchHunter`, and discovery scanners for quant repos.

- [x] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_research_hunter.py -v`
Expected: PASS

---

### Task 2: Quant Overfit Verifier (`overfit_verifier.py`)

**Files:**
- Create: `gold_trading_system/overfit_verifier.py`
- Test: `tests/test_overfit_verifier.py`

**Interfaces:**
- Consumes: Historical OHLCV bar series, `StrategyCandidate`, parameter dictionaries.
- Produces: `MonteCarloPermutationResult`, `WalkForwardAuditResult`, `OverfitVerifier.audit_candidate(candidate, bars) -> WalkForwardAuditResult`.

- [x] **Step 1: Write the failing test for Overfit Verifier**

```python
# tests/test_overfit_verifier.py
import numpy as np
import pytest
from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.overfit_verifier import (
    OverfitVerifier,
    monte_carlo_bar_permutation,
    calculate_deflated_sharpe_ratio,
)

def test_monte_carlo_permutation_null_distribution():
    # Synthetic returns with zero mean (pure noise)
    np.random.seed(42)
    noise_returns = np.random.normal(0.0, 0.01, 500)
    res = monte_carlo_bar_permutation(noise_returns, n_permutations=100)
    # p-value for zero edge should be non-significant (> 0.05)
    assert res.p_value > 0.05
    assert not res.is_significant

def test_overfit_verifier_verdict(tmp_path):
    verifier = OverfitVerifier(workspace_root=tmp_path)
    cand = StrategyCandidate(
        id="test_alpha",
        name="Test Alpha",
        source_repo="internal",
        author="quant",
        hypothesis="test",
        preferred_regimes=["trending_up"],
        parameters={"risk_multiplier": 1.0},
        status="DISCOVERED"
    )
    # Run audit on synthetic trend data
    audit = verifier.audit_candidate(cand, in_sample_pf=1.45, out_sample_pf=1.20, n_oos_trades=40, max_dd_pct=8.5)
    assert audit.verdict in {"PASS_INSTITUTIONAL_GRADE", "PASS_CAUTIOUS"}
    assert audit.passed_gate
```

- [x] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_overfit_verifier.py -v`
Expected: FAIL with ModuleNotFoundError: No module named 'gold_trading_system.overfit_verifier'

- [x] **Step 3: Write minimal implementation in `gold_trading_system/overfit_verifier.py`**

Implement Monte Carlo permutation tests, Deflated Sharpe Ratio calculation, and time-split walk-forward evaluation.

- [x] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_overfit_verifier.py -v`
Expected: PASS

---

### Task 3: Strategy Incubator (`strategy_incubator.py`)

**Files:**
- Create: `gold_trading_system/strategy_incubator.py`
- Test: `tests/test_strategy_incubator.py`

**Interfaces:**
- Consumes: Live or simulated market bars (`MarketBar`), active candidates.
- Produces: `StrategyIncubator.process_bar(bar) -> Dict[str, Any]`, forward trade ledger, promotion/demotion criteria.

- [x] **Step 1: Write the failing test for Strategy Incubator**

```python
# tests/test_strategy_incubator.py
from datetime import datetime, timezone
import pytest
from gold_trading_system.strategy_incubator import StrategyIncubator, IncubatedTrade
from gold_trading_system.research_hunter import StrategyCandidate

def test_incubator_registration_and_shadow_execution(tmp_path):
    incubator = StrategyIncubator(db_path=tmp_path / "incubator.sqlite")
    cand = StrategyCandidate(
        id="cand_test",
        name="Candidate Test",
        source_repo="quant-research",
        author="quant",
        hypothesis="test",
        preferred_regimes=["ranging"],
        parameters={},
        status="DISCOVERED"
    )
    incubator.register_candidate(cand)
    assert incubator.is_registered("cand_test")

    # Record shadow trade
    trade = IncubatedTrade(
        trade_id="ST_001",
        strategy_id="cand_test",
        direction="BUY",
        entry_price=2700.0,
        exit_price=2708.5,
        pnl_usd=8.5,
        regime="ranging",
        timestamp=datetime.now(timezone.utc).isoformat()
    )
    incubator.record_trade(trade)
    perf = incubator.get_candidate_metrics("cand_test")
    assert perf["trade_count"] == 1
    assert perf["win_rate"] == 1.0
    assert perf["total_pnl"] == 8.5
```

- [x] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_strategy_incubator.py -v`
Expected: FAIL with ModuleNotFoundError: No module named 'gold_trading_system.strategy_incubator'

- [x] **Step 3: Write minimal implementation in `gold_trading_system/strategy_incubator.py`**

Implement SQLite-backed shadow paper trading ledger, metric tracking, and graduation rules.

- [x] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_strategy_incubator.py -v`
Expected: PASS

---

### Task 4: Post-Mortem Reflection & Trade Memory (`trade_reflector.py`)

**Files:**
- Create: `gold_trading_system/trade_reflector.py`
- Test: `tests/test_trade_reflector.py`

**Interfaces:**
- Consumes: Settled live orders or shadow paper trades, market regime at fill time.
- Produces: `TradeLesson` dataclass, `TradeReflector.reflect_on_trade(trade_record) -> TradeLesson`, `TradeReflector.query_active_lessons(regime: str) -> List[TradeLesson]`.

- [x] **Step 1: Write the failing test for Trade Reflector**

```python
# tests/test_trade_reflector.py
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
        "slippage_points": 12.0
    }
    lesson = reflector.reflect(trade_data)
    assert lesson.strategy_id == "asian_breakout"
    assert lesson.outcome == "LOSS"
    assert len(lesson.summary) > 20
    assert "volatile_crash" in lesson.regime

    # Verify memory persistence
    active_lessons = reflector.get_lessons_for_regime("volatile_crash")
    assert len(active_lessons) >= 1
    assert active_lessons[0].strategy_id == "asian_breakout"
```

- [x] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_trade_reflector.py -v`
Expected: FAIL with ModuleNotFoundError: No module named 'gold_trading_system.trade_reflector'

- [x] **Step 3: Write minimal implementation in `gold_trading_system/trade_reflector.py`**

Implement automated structured post-mortem reflection rules, memory persistence, and dynamic constraint retrieval.

- [x] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_trade_reflector.py -v`
Expected: PASS

---

### Task 5: End-to-End Self-Improving Engine Integration & Verification

**Files:**
- Create: `gold_trading_system/self_improving_coordinator.py`
- Create: `scripts/run_self_improving_cycle.py`
- Test: `tests/test_self_improving_coordinator.py`

**Interfaces:**
- Consumes: All 4 pillars (Research Hunter, Overfit Verifier, Strategy Incubator, Trade Reflector, Bayesian Ensemble).
- Produces: Automated single-command or scheduled self-improvement cycle: Ingest -> Audit -> Incubate -> Reflect -> Re-weight.

- [x] **Step 1: Write integration test**
- [x] **Step 2: Run integration test to verify it fails**
- [x] **Step 3: Implement Coordinator and CLI Runner**
- [x] **Step 4: Run all tests to verify 100% PASS**
- [x] **Step 5: Run full test suite with physical proof**

---
