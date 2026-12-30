# ARCHITECTURAL SPECIFICATION: Autonomous Self-Improving Quantitative Trading Ecosystem

**Date:** 2026-11-09  
**Status:** Approved  
**Author:** AI Lead Quantitative Architect  
**Scope:** `gold_trading_system` + `TradingAgents` + `quant-research-framework` + Global Repos Ecosystem  

---

## 1. Executive Summary & Philosophy

A static trading system is guaranteed to experience alpha decay as market microstructure, volatility regimes, and liquidity dynamics evolve. To achieve long-term profitability on institutional instruments (e.g. XAUUSD / Gold), a trading system must not merely execute static rules; it must be an **Autonomous, Self-Improving Living Organism**.

This architecture unifies three proven institutional quantitative foundations:
1. **Mathematical Rigor & Overfitting Prevention** (from Marcos López de Prado and `quant-research-framework`): Combinatorial Purged Cross-Validation (CPCV), Monte Carlo Bar Permutations, and Deflated Sharpe Ratios.
2. **Multi-Agent Deliberation & Memory Reflection** (from Tauric Research / `TradingAgents`): Separation of research, adversarial debate, and post-trade reflection loops that convert execution outcomes into persistent memory lessons.
3. **Evidence-Driven Execution & Bayesian Adaptation** (from `gold_trading_system`): Online Beta-Bernoulli regime-conditioned Bayesian weighting, micro-lot margin safety, and strict execution risk gates.

---

## 2. Core Pillars of the Self-Improving Ecosystem

```
+----------------------------------------------------------------------------------------------------+
|                                    1. GLOBAL RESEARCH HUNTER                                       |
|                               (gold_trading_system/research_hunter.py)                             |
|  - Scans global GitHub repos, local repositories (TradingAgents, quant-research, QuantDinger)      |
|  - Ingests quantitative papers, mathematical alpha formulas, and Pine Script indicator suites      |
|  - Synthesizes normalized Strategy Candidates with parameter spaces and regime hypotheses          |
+-------------------------------------------------+--------------------------------------------------+
                                                  |
                                                  v
+-------------------------------------------------+--------------------------------------------------+
|                           2. QUANT OVERFIT VERIFIER & RESEARCH GATE                                |
|                         (gold_trading_system/overfit_verifier.py)                                  |
|  - Combinatorial Purged Cross-Validation (CPCV) & Walk-Forward Time-Split Analysis                 |
|  - Monte Carlo Bar Permutation: tests if edge is statistically distinguishable from noise          |
|  - Deflated Sharpe Ratio (DSR) & Worst-Regime Drawdown stress testing                              |
|  - Issues Formal Verdicts: PASS_INSTITUTIONAL_GRADE | PASS_CAUTIOUS | REJECT_OVERFIT              |
+-------------------------------------------------+--------------------------------------------------+
                                                  |
                                                  v
+-------------------------------------------------+--------------------------------------------------+
|                            3. SHADOW INCUBATOR & BAYESIAN ENSEMBLE                                 |
|                       (gold_trading_system/strategy_incubator.py)                                  |
|  - Zero-Risk Shadow Paper Trading on Live MT5 M5/M15/H1 data streams                               |
|  - Tracks real-time forward Sharpe, Calmar, and Regime-specific Hit Rates                          |
|  - Bayesian Posterior Dimmer: automatically scales up winning alphas & silences decaying alphas    |
|  - Promotes verified alphas to Active Portfolio with dynamic capital weight                        |
+-------------------------------------------------+--------------------------------------------------+
                                                  |
                                                  v
+-------------------------------------------------+--------------------------------------------------+
|                           4. AUTONOMOUS EXECUTION & RISK GOVERNOR                                  |
|                      (gold_trading_system/autonomous_daemon.py)                                    |
|  - MT5 Live Bridge (XAUUSDc Real Cent, tick_value safe, slippage guard, magic isolation)           |
|  - G0-G9 Hard Risk Gates (Drawdown ceiling, max daily loss, basis divergence protection)          |
+-------------------------------------------------+--------------------------------------------------+
                                                  |
                                                  v
+-------------------------------------------------+--------------------------------------------------+
|                       5. POST-MORTEM REFLECTION & TRADE MEMORY                                     |
|                         (gold_trading_system/trade_reflector.py)                                   |
|  - Evaluates settled trades: PnL, holding duration, MAE/MFE, slippage vs expected execution        |
|  - Extracts concise 2-4 sentence lessons via LLM or rule-based expert system                       |
|  - Persists into data/trade_memory.json; dynamically updates market ontology and regime filters    |
+----------------------------------------------------------------------------------------------------+
```

---

## 3. Detailed Component Specifications

### 3.1. Global Research Hunter (`research_hunter.py`)
- **Objective**: Continuously discover, parse, and catalog alpha ideas and strategies from worldwide repositories and algorithmic frameworks.
- **Data Ingestion Sources**:
  1. `C:\Users\khoa phan\repos\quant-research-framework`: Extracts benchmark models, Permutation tests, indicators.
  2. `C:\Users\khoa phan\repos\TradingAgents`: Ingests multi-agent prompts, debate structures, sentiment extraction.
  3. `C:\Users\khoa phan\repos\QuantDinger`: Ingests market microstructure metrics, orderflow signatures.
  4. Global GitHub / Academic Alpha Catalog: WorldQuant 101 Alphas, momentum-volatility interactions, statistical arbitrage.
- **Candidate Interface**:
  ```python
  @dataclass
  class StrategyCandidate:
      id: str
      name: str
      source_repo: str
      author: str
      hypothesis: str
      preferred_regimes: List[str]
      parameters: Dict[str, Any]
      status: str  # "DISCOVERED" | "TESTING" | "INCUBATING" | "ACTIVE" | "DECOMMISSIONED"
  ```

### 3.2. Quant Overfit Verifier (`overfit_verifier.py`)
- **Objective**: Ensure that no curve-fitted, over-optimized, or martingale strategies ever enter live execution.
- **Verification Battery**:
  1. **Time-Split Walk-Forward**: Splits data into In-Sample (IS: 70%) and Out-of-Sample (OOS: 30%). Requires OOS Profit Factor >= 1.05 and OOS Trade Count >= 30.
  2. **Monte Carlo Bar Permutation**: Permutes price bars while preserving daily volatility to establish the null hypothesis distribution. An alpha must achieve $p < 0.05$ against permutation noise.
  3. **Adverse Stress Matrix**: Tests strategy under 3x baseline spread and 20-pip slippage.
  4. **Deflated Sharpe Ratio**: Penalizes backtests based on the number of parameter permutations attempted.

### 3.3. Strategy Incubator (`strategy_incubator.py`)
- **Objective**: Provide a safe bridge between backtesting and real capital.
- **Operation**:
  - Ingests live bar and tick streams from `mt5_bridge.py`.
  - Runs shadow paper execution for candidate strategies that cleared the Overfit Verifier.
  - Logs every theoretical fill, slippage estimate, and PnL in `data/incubator_ledger.sqlite`.
  - Graduation Criteria: Strategy must complete >= 20 shadow trades with forward Profit Factor >= 1.15 and Max Drawdown < 12% before promotion to the live `bayesian_ensemble`.

### 3.4. Post-Mortem Reflection & Memory Engine (`trade_reflector.py`)
- **Objective**: Convert every historical win and loss into structured institutional knowledge.
- **Operation**:
  - Subscribes to order settlement events from `autonomous_daemon.py` / `MT5GoldBridge`.
  - Compares expected entry/exit with actual fills (slippage tracking).
  - Determines if the trade aligned with the prevailing market regime (`market_ontology.py`).
  - Synthesizes lessons:
    ```json
    {
      "trade_id": "T_20261109_001",
      "strategy_id": "trend_pullback_continuation",
      "regime": "trending_up",
      "pnl_usd": -1.45,
      "holding_minutes": 42,
      "lesson": "H1 trend was bullish but M5 entered directly into Asian session high liquidity sweep without waiting for candle close. Future entries must require liquidity sweep confirmation when ATR is compressed.",
      "actionable_patch": "Increase confirmation threshold by 0.5 ATR during Asian session transition."
    }
    ```
  - Re-injects active lessons into future signal evaluations to avoid repeating the same mistake.

### 3.5. Continuous Self-Improvement Coordinator (`self_improving_daemon.py`)
- Runs as an autonomous asynchronous service or as an integrated background task inside `start_autonomous_daemon.py`.
- Scheduled cycle:
  - **Every 1 hour**: Updates Bayesian posterior weights and checks for alpha degradation.
  - **Every 6 hours**: Runs Post-Mortem Reflection batch on settled trades; updates trade memory.
  - **Every 24 hours (End-of-Day)**: Runs Research Hunter on candidate repositories; executes Overfit Verifier on new candidates; promotes/demotes strategies in the Incubator.

---

## 4. Integration with Existing Architecture

1. **Non-Breaking & Additive**: The existing `gold_trading_system` (with its proven `MT5GoldBridge`, `RiskGovernor`, `DataEngine`, and `BayesianEnsemble`) remains the rock-solid operational core.
2. **Safety First**: The research and incubation processes operate in a strictly decoupled sandbox. Only strategies meeting the institutional research gate can emit signals to the execution pipeline.
3. **Hardware & Resource Efficient**: Research jobs run as low-priority batch workers or utilize local FCC server models (:8082) without interrupting sub-second live order execution.

---

## 5. Verification & Definition of Done

1. **Research Hunter Verification**: Scans local quant repositories, catalogs >= 5 strategies, and writes candidates to `data/discovered_strategies.json`.
2. **Overfit Verifier Verification**: Executes walk-forward and Monte Carlo permutation tests against historical Gold data, producing verifiable verdict reports.
3. **Trade Reflector Verification**: Successfully processes simulated/historical settled trades and generates structured lessons in `data/trade_memory.json`.
4. **End-to-End Suite Integration Test**: A comprehensive automated test verifying the entire discovery -> verify -> incubate -> reflect cycle with 100% pass rate.
