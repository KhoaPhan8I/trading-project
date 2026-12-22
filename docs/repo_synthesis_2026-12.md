# Trading Assets Synthesis — Local Repos + cocoloop.cn / GitHub (2026-12-23)

> **Purpose**: one map of every trading/quant asset on this machine and the cocoloop.cn / GitHub
> sources already researched, with a gap analysis and a ranked, executable integration plan for
> `gold_trading_system/`.
>
> **Snapshot boundary**: the main working tree `C:/Users/khoa phan/.zcode/workspace/trading-agents`
> was being edited concurrently by another worker while this report was written. Its `HEAD` is
> `3ebee70` (2026-10-19) with **125 dirty entries (17 modified, 108 untracked)** — everything below
> about the main system is a **read-only snapshot of the working tree on 2026-12-23**, not a commit.
> This document lives in the worker worktree
> `C:/Users/khoa phan/orca/workspaces/trading-agents/sander` (branch
> `consolidate-trading-assets-synthesis`). No code was changed outside this file; no backtests,
> no live orders, no pushes.
>
> **Counts legend**: "test files" = files whose name contains `test` with a code/test extension
> (Python/JS/TS/MQ5/GO/RS), counted by walking the tree without `.git/`, `.venv/`, `node_modules/`.
> For the main `tests/` suite the exact number is **19 files / 280 `def test_*` functions**.

---

## 0. How this was produced (method + what is unverified)

- Verified by direct filesystem/git inspection: paths, `git remote get-url origin`, `git rev-parse
  --short HEAD`, `git log -1 --format=%cs` per repo; file/extension counts; README one-liners; key
  source files (directory listings + docstrings where cited).
- Verified live: FCC server `http://127.0.0.1:8082/health` → `{"status":"healthy"}`;
  `GET /v1/models` with `Authorization: Bearer public` → 16 models, only DeepSeek id =
  `anthropic/opencode_zen/deepseek-v4.1-flash-free`; `POST /v1/messages` with that model →
  **HTTP 200** (`stop_reason: end_turn`, text `pong`, ~15 output tokens).
- Verified via arXiv API: all 6 arXiv IDs hard-coded in `github_quant_harvester.py`
  (`CURATED_ACADEMIC_PAPERS`) resolve to **unrelated physics/math papers** (see §3.3).
- Verified via cocoloop Discourse JSON (`https://www.cocoloop.cn/t/topic/<id>.json`) for the 12
  handoff topics and via `search.json` for extra trading/quant topics; GitHub existence/stars via
  `api.github.com` (unauthenticated; search endpoints hit a 403 rate limit after 3 queries).
- **Marked `unverified`**: anything not directly observed (e.g. TradingAgents-Studio canonical URL,
  OpenChart repo URL, MicroWorld URL, the "GIM/HKU ACL" paper repo, exact provenance of
  `systematic-trading-framework`, and the handoff's "885 mq5 files" for `orca/dca-bot` — my
  extension count gives 383 `.mq5`).

---

## 1. Local inventory

### 1.1 Main system (current state, read-only snapshot)

**`C:/Users/khoa phan/.zcode/workspace/trading-agents`** — `HEAD 3ebee70` (2026-10-19,
"Audit the live gold daemon and stop repeat orders."), working tree dirty (17 modified / 108
untracked), no top-level LICENSE file found, README: *"Unified Gold Trading Agent System
(`trading-agents` v2.0.0)"* for XAUUSD / XAUUSDc / XAUUSDm on MT5 (`C:\Program Files\MetaTrader 5
- Pro`, login `184131385`, `Exness-MT5Real25`, Real Cent USC), FCC :8082 + Laya :8090 AI, TradingView
Desktop v3.4.1.0 + Pine v6 bridge, 10-stage deterministic risk governor, realistic backtester,
24/7 daemon with local webhook `127.0.0.1:8788`.

What already exists in the working tree (24 modules in `gold_trading_system/`, ~1.0 MB of Python):

| Module (KB / lines) | Role (docstring summary) |
|---|---|
| `config.py` (40 KB / 863 L) | MT5/Exness risk params, `ExecutionMode` (`LIVE_UNLOCKED`), FCC + Laya config, per-symbol specs |
| `mt5_bridge.py` (114 KB / 2679 L) | MT5 connect/execute, `trade_tick_value==0` fix via `order_calc_profit`, 3-state broker reconciliation (`FOUND/ABSENT/UNKNOWN`), `.npz` cache loader |
| `data_engine.py` (50 KB / 1130 L) | M5–D1 indicators (Wilder ATR/RSI, EMA, VWAP±bands, Asian box, ADX), `regime8_mae_usd` (from dca-bot), `detect_fvg_imbalances`, `detect_liquidity_sweeps` |
| `strategies.py` (99 KB / 2123 L) | 11 concrete gold strategy classes + `GoldConsensusCoordinator`: session breakout (retired), VWAP volatility fader, trend pullback harvest, institutional order flow, VWAP regime convexity, H4 breakout-pullback, M30 VWAP pullback, session liquidity sweep, NY VWAP pullback, H1 Donchian, H1 squeeze expansion |
| `risk_governor.py` (68 KB / 1385 L) | 10-stage deterministic fail-closed risk governor (synthesized from `forex-gold/backend/src/services/risk/governor.py`, dca-bot) |
| `backtest_engine.py` (124 KB / 2721 L) | pessimistic intrabar fill model, Exness spread 240 pt + slippage 50 pt + swap (3x Wed), WFO, Monte Carlo, verdict classifier |
| `pipeline.py` (79 KB / 1683 L) | full pipeline + `ShadowLedgerDB` (SQLite WAL), live execution engine |
| `fcc_agents.py` (38 KB / 829 L) | Laya System-1 (:8090) + FCC System-2 (:8082) hub, Evidence Grounding Gate, multi-turn debate (37 "debate" hits) |
| `tradingview_bridge.py` (12 KB / 275 L) | HMAC webhook validator from Pine v6, signal freshness, MT5 Bid/Ask cross-check, optional CDP inspector |
| `autonomous_daemon.py` (39 KB / 772 L) | 24/7 daemon: 5s guardian (TP attach, breakeven/profit lock) + scan loop + webhook server |
| `dashboard.py` (72 KB / 1632 L) | zero-dependency HTML/Canvas dashboard on :8788, 2s auto-refresh |
| `macro_calendar.py` (13 KB / 338 L) | USD macro blackout guard, zero-key ForexFactory weekly feed + JSON cache |
| `overfit_verifier.py` (10 KB / 294 L) | Monte Carlo sign-permutation p-value, Deflated Sharpe Ratio, WFO IS/OOS gate |
| `bayesian_ensemble.py` (21 KB / 537 L) | Beta-Bernoulli regime-conditioned strategy weights + dimmer |
| `research_hunter.py` (20 KB / 548 L) | strategy scanner (`parse_mql5_strategy`, `parse_pinescript_strategy`, `scan_repository_for_alphas`) + built-in alpha catalog |
| `github_quant_harvester.py` (28 KB / 699 L) | arXiv q-fin + GitHub alpha harvester with `CURATED_ACADEMIC_PAPERS` (6 entries — citations are wrong, §3.3) |
| `alpha_mutator.py` (11 KB), `quant_arena.py` (33 KB), `strategy_incubator.py` (27 KB), `self_improving_coordinator.py` (20 KB), `trade_reflector.py` (13 KB), `market_ontology.py` (14 KB), `research_gate.py` (3 KB) | genetic alpha mutation; Attack/Defend/Judge tournament; SQLite shadow incubator with graduation/decommission; 5-pillar coordinator; post-trade reflection memory; ontology/grounding; live-entry research gate (walk-forward) |
| `cli.py` (34 KB / 872 L) | `status`, `scan`, `guardian`, `daemon`, `backtest`, `webhook-sim`, incubator/harvester commands |

Verified live/state evidence in the main tree (2026-12-23):
- `data/autonomous_daemon_heartbeat_184131385.json`: `status: RUNNING_AUTONOMOUS_LIVE_100PCT`,
  `execution_mode: live_unlocked`, `magic_number: 20261019`, pid 60480, last heartbeat
  `2026-12-22T22:48:23Z` — auto-trade daemon is armed.
- `config/system_config.json`: `execution_mode: "live_unlocked"`, `strict_symbol_lock: "XAUUSDc"`,
  `risk_per_trade_pct: 5.0`, `max_risk_per_trade_pct: 7.5`, `magic_number: 20261019`.
- `data/latest_oos_backtest.json`: 31 trades, WR 67.74%, PF 1.59, net +6.54%, but
  `in_sample_pf: 1.76` vs `out_of_sample_pf: 0.87`, `wfo_stability_ratio: 0.49`,
  `verdict: "NEEDS_TUNING"`.
- `data/research_gate.json`: `strategy_id: "live_consensus"`, `verdict: "PASS_CAUTIOUS"`,
  PF 1.93, IS PF 1.85 / OOS PF 1.98 (86 OOS trades), max DD 23.6%, 5,000 bars (period
  2026-09-09 → 2026-11-24).
- `data/cycle_report.json` (generated 2026-11-10): `discovered_count: 720`, `audited_count: 720`,
  `passed_count: 720`, `rejected_count: 0`; `incubating_strategy_ids` includes junk identifiers
  such as `model_interchange_modelinterchangeerror`, `models_questionextractionlitemodel`.
- Nested copies inside the main workspace: full git clones of `TradingAgents` (`1394a3f`),
  `Vibe-Trading` (`2620a396`), `trading-models` (`fdd14fb`), `systematic-trading-framework`
  (`195123d`) — same commits as `repos/`; plus stale `01_CORE_SYSTEMS/*`, `02_AUTONOMOUS_SYSTEMS/*`
  copies (git shows `3ebee70` for those paths) and the legacy mock scaffold
  `04_SHARED_RESOURCES/common/trading_utils.py`. `gold_trading_system/` imports none of them
  (only string mentions in docstrings/harvester IDs).

### 1.2 AI / agent / quant frameworks

| Path (under `C:/Users/khoa phan/`) | What it is (README one-liner) | Lang / test files | Last commit | License | Unique value vs `gold_trading_system` | Verdict | Prio |
|---|---|---|---|---|---|---|---|
| `.zcode/workspace/trading-agents` | Unified Gold Trading Agent System v2.0.0 (see §1.1) | Python, 24 modules; 19 test files / 280 test funcs; `HEAD 3ebee70` (2026-10-19) + 125 dirty | none found (top-level) | the target system itself | — | MAIN | — |
| `repos/TradingAgents` | TauricResearch TradingAgents v0.6.0 — multi-agent LLM financial trading framework | Python 181 files, 86 test files | 2026-10-03 `1394a3f` | Apache-2.0 | multi-role graph (analysts, bull/bear researchers, risk debators, portfolio mgr), run checkpointer, persistent memory reflection/settlement, backtest, dataflows (`fred`, `polymarket`, `reddit`, `sec_edgar`, `stocktwits`). Main already has 2-tier AI + debate; lacks checkpointed state, FRED/polymarket macro feeds, reflection→memory settled loop (its `trade_reflector` is separate) | **port ideas** (dataflows, memory/checkpointer) | P2 |
| `repos/trading-models` | Trading Model Engine (TME) — turns price behavior into events and models into state machines; "no lookahead / backtest == live detection" | Python 40, 12 test files (`test_no_lookahead.py`, `test_fvg.py`, `test_liquidity.py`, `test_swings.py`, `test_structure.py`, `test_sessions.py`, `test_smt.py`, `test_displacement.py`) | 2026-10-07 `fdd14fb` | none found | formal event→model DSL (`src/tme/core/*`: atr, context, displacement, fvg, htf, liquidity, sessions, structure, swings; `src/tme/models/*`: ict2022, liquidity_sweep, po3, smt, turtle_soup), prefix-invariance no-lookahead test, XAUUSD 15m & 1h CSVs. Main has FVG/sweep detectors but no event model abstraction and no prefix-invariance test | **port ideas** (event models + no-lookahead harness) | P1 |
| `repos/Vibe-Trading` | HKUDS Vibe-Trading — personal trading agent (CLI/agent + MCP + shadow account) | Python 1906 + TSX 129, 806 test files | 2026-10-08 `2620a396` | MIT | MCP server (`agent/mcp_server.py`), Shadow Account & hashed run card, Evidence Grounding Gate (idea already ported into `fcc_agents.py`), backtest constraints/factor costs/rebalance mask, skill format. Main lacks MCP surface & formal shadow-account run-card artifact | **port ideas** (run card, MCP pattern) | P2 |
| `repos/QuantDinger` | OpenByteInc QuantDinger — open-source self-hosted AI trading OS (research → strategy → backtest → paper/live → monitoring) | Python 873, 336 test files | 2026-10-07 `ba8cd66` | Apache-2.0 | process roles + leases/fencing, idempotency keys, execution stream ledger, factor-research-run schema migrations, MCP server, ops/monitoring. Too heavy (Kafka/Postgres/Docker) to adopt here; main already has SQLite WAL shadow ledger | **port ideas** (lease/idempotency, ledger schema) | P2 |
| `repos/Quant_Trading` | vrd07 Quant_Trading — production-grade multi-strategy XAUUSD/BTC/ETH/EURUSD system for MT5 surviving prop-firm risk rules | Python 357 + 21 MQ5, 96 test files, 12 weekly reports | 2026-10-25 `53e5c9a` | MIT | 13 strategies (Kalman regime, BOS structure, squeeze breakout, stoch pullback, London breakout, ORB, Monday/Wednesday drift, index overnight, …), `src/cycles/*` (causal DWT, goertzel, spectral, regime), `src/indicators/kalman.py` + `ou_model.py`, `src/microstructure/*` (volume_profile, liquidity_levels, liquidity_race, squeeze_volume), `src/backtest/walk_forward.py`, `src/optimization/{bayesian,genetic}.py`, `src/portfolio/*`, `src/monitoring/*` (trade_journal, performance_dashboard, atr_forecast), `src/sentiment/*` (gss, feeds, paper_broker), `mt5_bridge/EA_FileBridge.mq5` | **port ideas / adopt selected modules** | P1 |
| `repos/quant-research-framework` | DaruFinance Quant Research Backtester (Walk-Forward + Robustness) — "readable reference half of a dual-engine walk-forward backtester" | Python + Rust, 43 test files | 2026-09-25 `9418295` | Apache-2.0 | `backtester/pbo.py` (probability of backtest overfitting), `dsr.py`, `haircut.py`, `multitest.py`, `bootstrap.py`, `monte_carlo.py`, `overfit_report.py`, `invariants.py`, `ledger_lock.py`, `opt_surface.py`. Main has DSR + sign-permutation MC + WFO only — **zero hits for pbo/cpcv/purged/haircut/multitest** | **ADOPT** (port robustness gates) | P0 |
| `repos/systematic-trading-framework` | motional-tammy18/systematic-trading-framework — generic "make better trades with automated rules" README with release-zip download links | Python 21, 1 test file | 2026-10-08 `195123d` | MIT | none evident. README uses `.../raw/refs/heads/main/visualization/utils/...zip` download pattern; provenance low-trust | **skip** unless reviewed | P3 |
| `repos/autoresearch-trading` | Fork of karpathy/autoresearch for algo trading — LLM agent iteratively improves a strategy through backtests with WFO (MT5 + CCXT, M15) | Python 11, 1 test file | 2026-04-16 `83223ac` | none found | `program.md`-driven LLM loop, `monitor.py`, `risk.py`, `execute.py`. Main already has `alpha_mutator`/`quant_arena`/`self_improving_coordinator`; concept overlaps | **reference only** | P3 |
| `repos/forex-gold` | MooreSi/forex-gold — automated XAUUSD app: own signal engines, Telegram channel trade-calls, deterministic risk, real MT5 orders, local web dashboard | Python 1600 + TSX 316, 923 test files, notebooks + 2,000-test-style suite | 2026-10-07 `44c557c7` | MIT | **already ported**: risk `governor.py` ideas, 3-state broker check, `mt5_fill.py` IOC→RETURN→FOK only on 10030. **Still unused**: Telegram channel ingestion (`backend/src/services/telegram`, `channels`), `reversal_engine`, `dpm`, `feedback`, `brain`, EA template dispatch, notebooks `001-baseline-replay`…`004-reversal-edge-review` with `edge_holdout.py`, `fvg_signal_study.py`, `exit_policy_lab.py`, full React dashboard | **port remaining ideas** | P1 |
| `repos/OctoBot` | Drakkar-Software OctoBot — free open-source crypto trading bot (DCA, grid, trading modes, web UI, backtesting) | Python 3376 + TS 453, 1161 test files | 2026-10-07 `c45fdc2c` | MIT | crypto-only; good test/architecture reference for tentacles/evaluator separation, backtesting UI. Not XAU/MT5 | **reference only** | P3 |
| `repos/hummingbot` | Open-source framework for automated trading bots on CEX/DEX crypto venues | Python 1653 + Cython 61, 554 test files | 2026-09-22 `9af100d68` | Apache-2.0 | crypto market making/arbitrage/connectors; not applicable to MT5 XAUUSD | **skip** | P3 |
| `repos/BetfairAiTrading` | Betfair AI Trading — research hub for AI/quant/automation on Betfair Exchange (horse racing, football, dutching, EV) | F# 57 + Markdown 596, 11 test files | 2026-12-14 `1f1854b` | MIT | sports-betting exchange; no gold/forex transfer except generic EV/dutching math | **skip** | P3 |
| `repos/prediction-market-arbitrage-bot` | Educational synthetic-arbitrage bot between Polymarket and Kalshi (buy YES on one, NO on other) | JS 8, 3 test files | 2026-01-16 `0952524` | MIT | prediction-market arb, not XAU; potential only as macro/sentiment data source (Polymarket also in TradingAgents dataflows) | **reference only** | P3 |

### 1.3 XAUUSD / gold EA repos

| Path (under `C:/Users/khoa phan/repos/`) | What it is (README one-liner) | Lang / test files | Last commit | License | Unique value vs `gold_trading_system` | Verdict | Prio |
|---|---|---|---|---|---|---|---|
| `xauusd-mtf-quant-strategies` | Aurum MTF — XAU/USD multi-timeframe strategy research lab (V2–V6 backtest research) | Python 5 strategy files, 22 CSV results, 0 tests | 2026-12-09 `084e6ee` | MIT | V2–V6 evolved MTF basket strategies (shared basket risk budget, up to 5 layers, long-only V3+, ADX/ATR regime filters, drawdown-aware risk throttling, cost stress, buy-and-hold reference), equity/result CSVs. Main has no basket-layering or cost-stress harness | **port ideas** | P3 |
| `XAU-mt5-180-EA-Research` | Systematic research project developing/testing 180 Expert Advisors for XAUUSD on MT5 | MQ5 129, Markdown 525, PNG 476, 4 test-ish | 2026-10-27 `7d3d89e` | none found | 180-EA taxonomy across 7 families with per-EA backtest READMEs (though README status table still shows only EA-001/002 started — inconsistent; treat as corpus + doc template) | **reference corpus** | P2 |
| `backtrader-pullback-window-xauusd` | Backtrader Gold (XAU/USD) pullback strategy on 5m: 4-phase state-machine entry, volatility-expansion channel, ATR risk | Python 14, 6 test files | 2026-10-09 `4ab0213` | MIT | 4-phase state machine entry + `docs/` + `PERFORMANCE_METRICS.md` (2020–2025 backtest); overlaps with main trend-pullback but state machine structure is cleaner | **port ideas** | P3 |
| `EA_SCALPER_XAUUSD` | francomascareloai EA_SCALPER_XAUUSD — personal MQL5/Python research lab (public MQL5 snapshot; Python/NautilusTrader core private) | MQL5 531 .mqh + 18 .mq5 + Python 220, 55 test files | 2026-11-19 `dfb2a2f8` | PolyForm Noncommercial 1.0.0 | `MQL5/Indicators/Footprint_{CVD,Delta,POC}.mq5`, `SMC_Visual.mq5`, `UCluster.mq5`; `MQL5/Models/direction_model.onnx` + `direction_v2.onnx` + scaler params (ONNX inference in MQL5); `MQL5/Include/VirtualKeys.mqh`; docs (154 md). **License forbids commercial reuse**; research only | **reference only** (license) | P2 |
| `FvgGold-EA` | FvgGold — XAUUSD Fair Value Gap EA with Order Block confluence, H1 EMA trend filter, London/NY killzone, MT5 Market product id 186778 | 1 `.mq5`, 1 `.set`, 0 tests | 2026-09-17 `4fa57db` | MIT | single-file FVG+OB+killzone EA; main already has FVG detection + institutional order-flow strategy — largely redundant | **reference only** | P3 |
| `goldbot` | GoldBot v2.2 — XAUUSD liquidity-sweep EA for MT5 M15 (Asian-range sweep, BOS, 0.618 Fib limit, stepped 0.5R stop, daily/overall loss limits, news filter) | Python 8 backtest scripts + 3 mq5 + 21 CSV, 0 tests | 2026-12-15 `5ecaf28` | none found | strongest **methodology** asset: 931-version study on 2020–2026 Dukascopy M1 (~2.4M bars), pessimistic intrabar ordering, 1,705 high-impact USD news events with ±30-min blackout (closes open trades), stepped 0.5R trailing stop, web replay (`web/`), `docs/backtest-writeup.md` | **port ideas** (news replay, research design) | P2 |
| `gold-cot-divergence-detector` | Python tool to detect divergence between Commercial and Non-Commercial traders in CFTC COT report for gold | only `README.md` + `LICENSE` (no code) | 2025-07-31 `e4462ce` | Apache-2.0 | idea only (weekly COT positioning as macro filter); no implementation to take | **skip** (idea reference) | P3 |
| `mt5-gold-scalper-ea` | Free MT5 Gold Scalper EA: breakout + trend filter + fixed risk + London/NY session | Markdown/CHANGELOG only in repo (no `.mq5`), 0 tests | 2026-12-06 `8e231c2` | MIT | docs/installer/preset only; EA binary comes from GitHub Releases | **skip** (no source in repo) | P3 |
| `mt5-gold-scalper-ea-cis` | same README as above, identical commit | same | 2026-12-06 `8e231c2` | MIT | exact duplicate of `mt5-gold-scalper-ea` | **skip** | P3 |
| `mt5-gold-scalper-ea-mtal` | mt5-gold-scalper-ea variant by another author | 4 `.mq5` (`Experts/XAU_Quant_Reversion_*.mq5`) | 2026-10-15 `580ff75` | MIT | 4 reversion/breakout EA variants (M1 every-tick / OHLC / TickRobust) | **reference only** | P3 |
| `mt5-quant` | masdevid/mt5-quant — Rust MCP server for MT5 strategy dev on macOS/Linux: 89 tools to compile, backtest, analyze, optimize, debug MQL5 EAs | Rust 46, 5 test files | 2026-09-18 `62987f0` | MIT | MCP tool schema for compile→backtest→analyze deals (the Windows box already has a Python MT5 bridge, but tool surface + deal analysis ideas are reusable) | **port ideas** | P2 |
| `forex-gold` | see §1.2 (also an XAU EA repo — `mql5/ForexTraderBridge.mq5`) | — | 2026-10-07 `44c557c7` | MIT | see §1.2 | **port remaining ideas** | P1 |

### 1.4 Data / tooling / MCP repos

| Path (under `C:/Users/khoa phan/`) | What it is (README one-liner) | Lang / test files | Last commit | License | Unique value vs `gold_trading_system` | Verdict | Prio |
|---|---|---|---|---|---|---|---|
| `repos/metatrader-mcp-server` | ariadng MetaTrader MCP Server — "Let AI assistants trade for you using natural language" (PyPI `metatrader-mcp-server`) | Python 113, 10 test files | 2026-03-29 `bd2ff59` | MIT | MCP server over `metatrader_client` with account/market/history/order tools + OpenAPI router + quote server (`src/metatrader_mcp/server.py`, `src/metatrader_client/...`). Main has **0 'mcp' hits**. Warning from dossier still stands: raw order tools bypass risk governor — only read-only tools or governor-gated orders | **adopt read-only subset / port ideas** | P1 |
| `repos/tradingview-mcp-desktop` | tradesdontlie/tradingview-mcp — MCP bridge to local TradingView Desktop via Chrome DevTools Protocol (chart analysis, Pine dev, alerts, replay) | JS 63, 9 test files | 2026-07-28 `c05b8f5` | MIT | CDP client commands (`src/cli/commands/{data,chart,alerts,pine,replay,stream,watchlist}.js`); old workspace script already imports `src/core/data.js` `getOhlcv/getPineBoxes/getPineLabels` to stream SMC boxes. Requires TV launched with `--remote-debugging-port`; dossier recorded MSIX TV v3.4.1.0 opening no port by default | **port ideas** (optional read-only adapter) | P2 |
| `repos/tradingview-mcp-headless` | atilaahmettaner/tradingview-mcp — TradingView MCP market data, technical indicators, screeners, backtesting; 39 TA tools | Python 68, 39 test files | 2026-10-24 `8e3e2be` | MIT | alternative market data/TA source (stocks/crypto/forex/futures, Yahoo + sentiment); mostly redundant with MT5 data for XAU | **reference only** | P3 |
| `repos/tradingview-indicator-search-mcp` | daviddme tradingview-indicator-search-mcp — search TradingView public indicator/strategy library and pull full Pine source (no login) | JS 12, 3 test files | 2026-07-25 `1f86489` | MIT | could feed `research_hunter.py` a live catalog of open-source Pine strategies (search → source → `parse_pinescript_strategy`) | **port ideas** | P2 |
| `repos/forexfactory-scraper` | ehsanrs2 Forex Factory economic calendar scraper — persistent CSV cache, incremental updates, dup-aware merge, tz-aware, offline replay | Python 26, 9 test files | 2026-10-13 `3fefefd` | MIT | main `macro_calendar.py` only reads a live weekly JSON + short TTL cache; scraper has historical archive/incremental logic usable for backtest news replay (goldbot used 1,705 events) | **port ideas / adopt cache layer** | P2 |
| `Documents/Backtest Gold ML` | local parameter-evolution lab (`variant_v43.py`, `variant_v44.py`, `evolution_loop.py`, `evolve_system.py`, `runner.py`, `process_guard.py`, `dashboard/server.py`, `strategy_evolution_report.md`) | Python 8, 13 files, 0 tests | no git; latest mtime 2026-09-11 | none | v44 trend-pullback is already in main (trade sample `strategy_id: gold_trend_pullback_harvest_v44`); residual: hot-reload config / `process_guard.py` / evolution loop | **reference only** | P3 |

### 1.5 Additional trading/quant assets found by scanning `repos/`, `Documents/`, `.zcode/workspace/`, `orca/`, `C:/makemoney/`

| Path | What it is (evidence) | Size / latest | Unique value vs `gold_trading_system` | Verdict | Prio |
|---|---|---|---|---|---|
| `C:/makemoney/ea_portfolio` | "EA PORTFOLIO — Trung Tâm Quản Lý Expert Advisors", single source of truth; `MASTER_CATALOG.json`: `total_unique_eas: 287`, `total_families: 14`, `total_duplicates: 1182` (generated 2026-08-27); `PNL_LEADERBOARD.md` (250 EAs, 7-gate); `GENEALOGY.md`, `EVOLUTION_MAP.md`, `backtest_results.json` | 658 files: 297 mq5, 227 ex5; mtime 2026-12-19 | the largest deduplicated EA corpus + gate history on the machine; feed to `research_hunter`/incubator as a candidate source and benchmark set | **adopt as corpus / benchmark** | P1 |
| `C:/makemoney/projects/mql5_trading_suite` | "MQL5 Trading Suite — bộ công cụ MT5 tập trung": curated EAs (Gold Session Breakout Master, VWAP Volatility Fader, DCA V10, FillWick), `Include/{Kalman_Zero_Lag_Filter.mqh, Wavelet_Kalman_Hybrid.mqh, ATR_Trailing_Stop_Engine.mqh, EmergencyRisk.mqh}`, `ONNX_POC/POC_OnnxSignal.mq5` + `poc_signal.onnx`, `mcp/mt5_mcp_extended.py`, Python auditors (monte carlo, parameter sensitivity, portfolio correlation, slippage auditor) | 376 files: 147 mq5, 152 ex5; mtime 2026-10-17 | ONNX-in-MQL5 POC, Kalman/Wavelet filters, MCP extended WFO/MC, EA stress/portfolio scripts | **port ideas** | P1 |
| `C:/makemoney/published_bots_mql5` | 24+ published MQL5 Market bots with `PUBLISHED_CATALOG.json`, `PNL_TRACKING_LEADERBOARD.md`, sets/screenshots | 1,004 files: 147 ex5, 29 mq5, 294 set; mtime 2026-12-16 | commercial products / leaderboards — reference only; **do not redistribute** | **reference only** | P3 |
| `C:/makemoney/projects/gold_market_analytics` | Gold analytics suite: `order_flow/` (footprint delta, sweeps), `macro_liquidity/` (DXY/real-yield/M2/bullion), `news_sentiment/` (news NLP), `scripts/` (economic calendar parser, real yield tracker, central bank trackers) | 88 files; mtime 2026-08-06 | macro-liquidity + news-sentiment + order-flow analytics to complement `macro_calendar.py`; older scripts, no tests | **port ideas** | P2 |
| `C:/makemoney/projects/signal_engine` | `signal_record.py`, `signal_store.py`, `performance_tracker.py`, `gold_report_build.py`, `broadcaster_adapter.py` | 8 py files; mtime 2026-08-06 | signal store/performance tracker pattern | **reference only** | P3 |
| `C:/makemoney/research` | research control plane: `campaign_c4.py`…`c6.py`, `lease_manager.py`, `control_plane_canary.py`, hypotheses/registry/contracts | 91 files; mtime 2026-10-17 | research-ops lease/canary pattern (pairs with QuantDinger lease idea) | **reference only** | P3 |
| `.zcode/workspace/tradingview mcp` | **older partial copy of `gold_trading_system`** (autonomous_daemon, backtest_engine, bayesian_ensemble, cli, config, dashboard, data_engine, fcc_agents, mt5_bridge, pipeline, quant_arena, research_gate) **plus unique modules**: `confluence_engine.py` (DXY + US10Y + USOIL + XAUUSD net confluence score −100…+100 from `smc_multi_feed.json`), `news_guard.py`, `risk_manager.py`, `smc_stream_daemon.mjs` (TV CDP → `smc_live_feed.json`), `run_247_radar_orchestrator.py`, `quick_market_scan.py`, `confluence_radar.json`, `smc_live_feed.json` | 52 files; mtime 2026-10-31 | intermarket confluence radar + SMC stream + news guard; **duplicate snapshot risk** (two copies of `gold_trading_system` diverge) | **port ideas + archive duplicate** | P1 |
| `orca/dca-bot` | Local DCA/Martingale research lab: hundreds of MT5 Strategy Tester runs (`bt_*_out/`, `research_tracks/`, `staged_v10/v11`, `ea_port/`), `DCA_Runner_BT.mq5`, `HyperPyramid.mq5`, `ARENA_DCA_*.md`, `FINDINGS`. Handoff said 885 mq5; my count: **383 `.mq5`, 1,899 `.ex5`, 502 `.mqh`, 1,671 `.set`, 465 `.py`, 3,817 `.json`, 12,747 files** (count discrepancy noted as `unverified` handoff figure) | mtime 2026-12-23 | MT5 Strategy Tester evidence corpus + sandbox terminal `orca/dca-bot/bt_sandbox` + `regime8` (already ported) + DCA capacity/risk findings | **reference / evidence corpus** | P2 |
| `orca/mql5-research` | MQL5 Market scrape (`scrape.mjs`, `data/*.csv` and `*.json`) | 5 files; mtime 2026-10-08 | market product listing research; no strategy logic | **reference only** | P3 |
| `orca/tmp-mql5-probe` | 11 `.mjs` probes for MQL5 Market listing/product pages | 11 files; mtime 2026-10-05 | scraping utilities only | **skip/reference** | P3 |
| `orca/tmp-mt5-info` | `mt5_info.py`, `mt5_positions.py` probes | 2 files; mtime 2026-10-17 | one-off probes | **skip** | P3 |
| `orca/research` | `xauusd_report.md` + `xauusd_study/` (a5m15 study, backtest.py, DCA grid sim, CSV/JSON evidence) | 66 files; mtime 2026-10-17 | A5M15 study experiments / evidence | **reference only** | P3 |
| `orca/workspaces/makemoney/trading-40usd-rnd` | git working copy holding docs (quant research), `research/`, `ea_portfolio/`, `published_bots_mql5/`, `rnd_40usd/` (`live_realized.py`, `sim.py`, `REPORT.md`), `release_ready/` EAs | 48 top entries | overlaps `C:/makemoney/*`; live realized vs sim comparison scripts | **reference only** | P3 |
| `repos/regime-trend-research` | Systematic research: can a rules-based strategy pass prop-firm evaluation (+8–10% target, −5% daily, −10% max loss) after costs; 6 strategy families | Python 9, 2 mq5, 7 csv; 2026-12-01 `66156c8`; MIT | prop-firm rule modeling / regime research methodology | **port ideas** | P2 |
| `repos/smart-money-concepts` | Python `smartmoneyconcepts` library (SMC: OB/FVG/BOS/liquidity) | 5 py; 2026-04-03 `1b62fd6`; MIT | overlaps main FVG/sweep detectors | **reference only** | P3 |
| `repos/aurum-momentum` | XAUUSD MT5 bot: MACD + price action | 1 py; 2025-01-23 `6fb6329`; MIT | minimal, superseded | **skip** | P3 |
| `repos/EA-Collection` | Consolidated local collection of MQL5/MQL4 EAs, indicators, utilities (generated 2026-11-20) | 427 files: 364 mq5, 17 mq4, 9 ex5; no git | bulk EA corpus (same family as `ea_portfolio`) | **reference corpus** | P3 |
| `repos/EA-Tester` | EA31337 EA Tester (MT4/MT5 CI testing) | 140 files; 2024-09-08 `e1bf19d`; MIT | EA test harness (older) | **reference only** | P3 |
| `repos/ex5-backtest` | MT5 Auto-Backtest Pipeline in PowerShell: turn MT5 Strategy Tester into an API for AI agents (275 mq5 + ps1); Quant score formula already adopted per `docs/RESEARCH_DOSSIER.md` | 299 files; 2026-04-24 `d2c53f5`; MIT | headless backtest runner ideas (existing runner scripts in main `scripts/` may supersede) | **reference only** | P3 |
| `repos/StrategyTester5` | StrategyTester5 (ST5) — Python framework for building/testing/optimizing MT5 strategies, `VirtualMetaTrader5` same-signature adapter | 87 files; 2026-08-08 `45e2a23`; MIT | virtual MT5 adapter idea (dossier already flagged) | **reference only** | P3 |
| `repos/ex5-re`, `repos/ex5lab`, `repos/EXKIT` | EX5 binary triage/forensics/reverse-engineering toolkits (no decompiler claimed) | 4,465 / 112 / 27 files; ex5-re no git, ex5lab 2026-12-13 `b7547bb`, EXKIT 2026-12-01 `8c4ddf1` | tooling for `.ex5` analysis, not trading alpha | **skip** (separate tooling) | P3 |
| `repos/kalshi-proper-betting`, `repos/dutchbook`, `repos/prediction-markets`, `repos/lob-market-maker`, `repos/prop-firm-pass-rates`, `repos/bitcoin-weekend-effect`, `repos/moneybench`, `repos/arbitrage-finder`, `repos/247_autonomous_engine`, `repos/_external_research` | side research projects: Kalshi favorite-longshot backtester (`2026-10-28`), Polymarket/Kalshi dutching (`2026-12-16`), prediction-market calibration study (`2026-10-17`), LOB market-maker study (`2026-09-24`), prop-firm pass-rate open data (`2026-12-15`), BTC weekend effect (`2026-12-09`), agent money benchmark (`2025-07-17`), odds arb (`2024-05-12`), misc (`247_autonomous_engine` 8,555 files `2026-07-25` no README; `_external_research` no git) | — | not XAUUSD trading core; only `prop-firm-pass-rates`/`regime-trend-research` touch prop-firm constraints | **skip / P3 reference** | P3 |

**Not trading repos** (checked in the top-level listing, deliberately excluded): `agent-crm`,
`facebook-*`, `zalo-*`, `cocobook`, `fcc-server-guide`, `free-claude-code`, `local-model-hub`,
`marketingskills`, `remotion`, etc. `C:/Users/khoa phan/Documents/zresearch` contains only two
`.ini` MT5 tester configs (`bt_champ.ini`, `bt_wick8.ini`) — no code.

---

## 2. cocoloop.cn / GitHub sources

### 2.1 Verified table (cocoloop topic titles/views as of 2026-12-23; GitHub stars/pushed as of API query)

| # | Source | URL / evidence | What to take | Priority |
|---|---|---|---|---|
| 1 | **TradingAgents-Studio** (cocoloop topic 23040, 2026-10-18, 3,079 views: "能看多空两个AI互撕 这个界面比结论好看多了") | cocoloop post has **no href**. GitHub repo search found two candidates: `frank-quant/TradingAgents-CN-studio` (★30, MIT, pushed 2026-08-17) and `Link-Start/TradingAgents-Studio_wjhccc` (★3, Apache-2.0, 2026-07-05, "可视化多智能体 LLM 交易研究平台 — 看见 Agent 怎么想、怎么辩、怎么决策"). **Canonical repo URL = unverified** | Visualization of multi-agent bull/bear debate transcript (our `fcc_agents.conduct_multi_agent_debate` + `dashboard.py` could render a debate timeline instead of only verdict) | P3 |
| 2 | **CNEquity** (topic 18247, 2026-09-14, 2,944 views: "自托管 A 股 Parquet 数据湖（日更 / PIT / 防幸存者偏差 / MCP）") | https://github.com/rootSunc/CNEquity — GitHub API verified ★1,222, Apache-2.0, pushed 2026-12-21; description says 86 daily datasets, adjustments/history constituents/PIT, row-level lineage, MCP native (post text mentions 42 datasets — count differs; note both) | **transferable pattern**, not the A-share data: local Parquet lake with PIT/as-of replay, survivorship-bias handling, row-level provenance, MCP-native data access. Main has no parquet/PIT cache | P2 |
| 3 | **MicroWorld** (topic 28018, 2026-12-10: "别再把金融智能体理解成几个角色开会了" —分层多智能体 + 均值场博弈市场世界模型) | Post link `github.com/hongjin-he/MicroWorld`; **GitHub API returned 404** for `hongjin-he/MicroWorld` → URL `unverified` / likely renamed or private | Research direction only: simulate market participants/information asymmetry instead of role-play debate; far from usable ("离能用还远" per post) | P3 (reference) |
| 4 | **Cue skills** (topic 9323, 2026-06-22, 3,152 views: 19 finance-research Agent Skills, `SKILL.md` format, 300+ public data sources) | https://github.com/sensedeal/cue-skills (MIT, ★8, pushed 2026-12-22 verified via API); site `https://cuecue.cn`; mirror `gitee.com/sensedeal/cue-skills`; `skills.sh/sensedeal/cue-skills` | Research-report skill structure (industry research, due-diligence cite-sources format) is stock/fundamental-oriented; transferable only as a template for **evidence-cited research memos** (each conclusion linked to source) — matches our grounding gate idea | P3 |
| 5 | **openstockdata stock-data-mcp + stock-data-skill** (topic 164, 2026-03-14, 653 views: OpenClaw stock-analysis skill install guide: `uvx --from git+https://github.com/openstockdata/...`) | `https://github.com/openstockdata/stock-data-mcp` (★15, no license detected, pushed 2026-08-06, FastMCP multi-vendor A-share/HK/US/crypto market-data aggregator with failover) and `https://github.com/openstockdata/stock-data-skill` (★17, MIT, 2026-03-16, OpenClaw skill) — both verified via API | MCP data-aggregator failover pattern (multi-vendor router) + OpenClaw skill packaging; US/A-share focus, not XAU/MT5 | P3 |
| 6 | **OpenChart** (topic 21566, 2026-10-07, 3,397 views: AI agent + K-line chart in one workspace, local-first, only Apple-Silicon Mac for now) | Post has no href; GitHub repo search for "OpenChart AI kline" / "OpenChart 交易" returned no matching repo; **URL = unverified** | Product idea only: local-first chart+chat workspace, shape→conditional trigger, AI anomaly study; not immediately usable on Windows | P3 |
| 7 | **GIM/HKU ACL factor-mining via LLM code evolution** (topic 4668, 2026-05-03, 1,673 views) | Post has no links; **paper/repo = unverified** | Direction for `alpha_mutator.py`: LLM generates + evolves factor code with automatic evaluation; no code to copy | P3 (reference) |
| 8 | **OpenClaw trading skills** topics 441 (Upbit auto-trade, 2026-03-19), 2155 (Q&A "有人用OpenClaw做量化交易吗", 2026-03-30), 306 (A-share auto stock assistant, 2026-03-17), 412 (market-breadth chart analyst, 2026-03-19), 451 (stock screener/growth analysis, 2026-03-19) | Discourse JSON fetched for all 5; content is A-share/US-stock skills (Stock-Watcher, Tushare, AkShare, Finnhub, Stock-Analysis, etc.), not XAU | Transferable to XAUUSD: (a) **skill packaging + pre-install security vetting** (`Skill-Vetter` pattern — audit third-party skills before use, relevant since we copied many external repos); (b) **scheduled push reports** (cron + report push) already covered by our daemon; (c) breadth/screener frameworks are equity-specific → not transferable. Upbit execution pattern is crypto-only | P3 |
| 9 | Extra: **"货币地图集 / Alternative Slowbar"** (topic 8459, 2026-06-14, 3,087 views) | cocoloop post (no external repo link): SKILL.md-style macro reasoning framework for BTC/gold/macro/FX; 3-step first-principles → systems thinking → scenario intelligence | Prompt structure for macro scenario briefs (could inform `fcc_agents` prompt templates) | P3 (reference) |
| 10 | Extra: **HKU 6-week LLM live forex experiment** (topic 26149, 2026-11-21, 81 views) | cocoloop post (no link, unverified): Qwen +9.85%, DeepSeek −15.1% over 6 weeks; commenters note 6 weeks is noise | Cautionary prior: do not let LLM sentiment dictate entries; keep deterministic risk governor + grounding gate. Also note the **DeepSeek** result when choosing a single model lane — use as fallback-tolerant routing, not blind trust | P3 (reference) |

Discourse `search.json` for `量化/回测/交易机器人/quant/黄金/XAUUSD/外汇/因子挖掘/期货/交易策略`
(58 relevant hits scanned) surfaced **no additional trading repos** beyond the 12 listed topics;
most hits were unrelated (model quantization, compute futures, GPU tokens).

### 2.2 Notes on verification of external sources
- `openstockdata` topic 164 links only `stock-data-skill` explicitly; `stock-data-mcp` exists
  under the same org (verified separately via API).
- TradingAgents-Studio: cocoloop text says "可视化分支" (visual fork); the two GitHub candidates are
  forks/variants; exact upstream canonical repo remains `unverified` — do not spend integration
  time on it until the URL is confirmed.
- MicroWorld 404 and OpenChart no-match mean those two are research/bookmark items only.

---

## 3. Duplication & gap analysis

### 3.1 Overlap / duplication map

| Capability | Where it exists | Overlap assessment |
|---|---|---|
| **Gold strategy logic** | main `strategies.py` (11 classes + consensus), `repos/FvgGold-EA`, `repos/goldbot`, `repos/xauusd-mtf-quant-strategies` (V2–V6), `repos/Quant_Trading/src/strategies/*` (13), `repos/EA_SCALPER_XAUUSD` (MQL5), `repos/gold-cot-divergence-detector` (idea), `C:/makemoney/ea_portfolio` (287 EAs), `C:/makemoney/projects/mql5_trading_suite`, `orca/dca-bot` (383 mq5) | Heavy. Main's 11 strategies already cover session breakout (retired), VWAP fader/pullback, trend pullback, order-flow FVG/sweep, H4/M30/H1 variants. New value is only from **Kalman/regime + cycle/spectral + volume-profile features** (Quant_Trading), **event/state-machine models** (trading-models), **basket/MTF layering & cost stress** (xauusd-mtf), and the **EA corpus** for systematic benchmarking — not from another FVG/sweep EA |
| **Backtest engine** | main `backtest_engine.py` (124 KB; pessimistic fills, Exness friction, WFO, MC), `Quant_Trading/src/backtest/*`, `quant-research-framework/backtester/*`, `Vibe-Trading/agent/backtest/*`, `trading-models/src/tme/backtest.py`, `TradingAgents/tradingagents/backtest.py`, `goldbot/backtest/*`, `xauusd-mtf-quant-strategies/strategies/*`, `OctoBot`, `hummingbot` | Keep main engine as execution/fill truth. Port only **statistical robustness** (PBO/CPCV/haircut/bootstrap/multitest from quant-research-framework) and **news-replay blackout** (goldbot + forexfactory-scraper) |
| **Risk management** | main `risk_governor.py` (10-stage, from forex-gold + dca-bot), `Quant_Trading/src/risk/*` (kill_switch, circuit_breaker, kelly, volatility_breaker, exposure_manager…), old workspace `risk_manager.py`, `mql5_trading_suite/Include/EmergencyRisk.mqh`, `repos/regime-trend-research` (prop-firm rules) | Main is the most complete (fail-closed 10-stage); check Quant_Trading `kill_switch.py`/`volatility_breaker.py` and regime-trend-research prop-firm rules for missing gates; avoid a second risk engine |
| **Execution / MT5 bridge** | main `mt5_bridge.py` (114 KB), `metatrader-mcp-server`, `mt5-quant`, `forex-gold/mt5_*.py` + `mql5/ForexTraderBridge.mq5`, `Quant_Trading/src/connectors/mt5_connector.py` + `mt5_bridge/EA_FileBridge.mq5`, `StrategyTester5`, `orca/dca-bot/bt_sandbox` | Main bridge is authoritative. Only add a **read-only MCP façade** for agents; never expose raw order tools |
| **Data feeds** | main: MT5 API + FF weekly JSON (`macro_calendar.py`) + TV webhook; **missing**: parquet/PIT cache, historical calendar archive, intermarket (DXY/US10Y/OIL), COT; available locally via `forexfactory-scraper`, old workspace `confluence_engine.py`/`smc_stream_daemon.mjs`, `gold_market_analytics`, `tradingview-mcp-*`; external: CNEquity pattern, TradingAgents `fred.py`/`polymarket.py`, `openstockdata` | Biggest under-used area: no local historical feature store, no news archive, no intermarket context. Data layer is the #1 architectural gap after model routing/robustness |
| **AI-agent orchestration** | main `fcc_agents.py` (2-tier + debate), `quant_arena.py`, `self_improving_coordinator.py`, `research_hunter.py`, `github_quant_harvester.py`; `TradingAgents` graph/memory; `Vibe-Trading` agent + MCP + grounding; `autoresearch-trading`; `QuantDinger`; `247_autonomous_engine`; `orca/workspaces/makemoney/trading-40usd-rnd` docs/playbook | Main already re-implements 5-pillar chain; unused value: **TradingAgents memory/checkpointer + FRED/polymarket dataflows**, **Vibe-Trading hashed run card / shadow account**, **QuantDinger lease/idempotency**, **OpenClaw skill-vetting** |
| **Duplicated copies / stale scaffolds** | (a) main workspace root contains nested full clones of TradingAgents/Vibe-Trading/trading-models/systematic-trading-framework (same SHAs as `repos/`); (b) `01_CORE_SYSTEMS/*`, `02_AUTONOMOUS_SYSTEMS/*`, `03_INTEGRATION_LAYER/*`, `04_SHARED_RESOURCES/common/trading_utils.py` are stale/mock copies; `03_INTEGRATION_LAYER/event-bus` is empty; `common/` empty; (c) `.zcode/workspace/tradingview mcp` holds an **older partial copy of `gold_trading_system`** (same module names, no `docs/`); (d) `repos/mt5-gold-scalper-ea` and `-cis` are identical (`8e231c2`) | Archive/remove stale copies after main worker confirms nothing imports them; keep one source of truth per repo (prefer `repos/` clone, reference by path). **Do not let two `gold_trading_system` copies diverge** |

### 3.2 Gap analysis — what `gold_trading_system` lacks that other assets have

All grep counts below are against the 24 `.py` files in
`C:/Users/khoa phan/.zcode/workspace/trading-agents/gold_trading_system/` (2026-12-23 snapshot):

| Gap | Evidence in main | Available elsewhere | Severity |
|---|---|---|---|
| **DeepSeek is not routed / is blacklisted** despite owner requiring DeepSeek default via FCC :8082 | `config.py` `fast_analyst_models` = kilo nemotron/beam/gemini; `deep_reviewer_models` = beam/nemotron/gemini; `blacklisted_models` contains `anthropic/intern/deepseek-v4-flash-0731`. Live FCC `/v1/models` (Bearer public) lists 16 models including **`anthropic/opencode_zen/deepseek-v4.1-flash-free`**, and a live POST returned **HTTP 200** | FCC server live; nothing to port — config change + test | **P0** |
| **Fabricated research citations + rubber-stamp gate** | `github_quant_harvester.py` `CURATED_ACADEMIC_PAPERS`: 6 arXiv ids — e.g. `1112.0234` titled "Order Flow Imbalance and Microstructure Price Impact in Gold Futures", but arXiv API says *"Hyperons and massive neutron stars: vector repulsion and SU(3) symmetry"*; `1102.1386` → *"Aubry-Mather Theory for Lorentzian Manifolds"*; `1506.02701` → *"Minimum time generation of SU(2) transformations..."*; `1801.04567` → *"dynamical density functional theory for dense suspensions..."*; `2009.11045` → *"Global solutions to the free boundary value problem of a chemotaxis-Navier-Stokes system"*; `1911.08722` → *"Small cap decoupling inequalities"*. `data/cycle_report.json`: discovered 720 / audited 720 / **passed 720 / rejected 0**, incubating IDs include `model_interchange_modelinterchangeerror`, `models_questionextractionlitemodel` | arXiv API verification; Quant_Trading/quant-research-framework real modules; need candidate name/strategy filter + citation check | **P0** |
| **Statistical robustness incomplete** | grep: `pbo` 0, `cpcv` 0, `purged` 0, `haircut` 0, `multitest` 0; only `overfit_verifier.py` (DSR + sign permutation + WFO) and `backtest_engine.py` MC | `quant-research-framework/backtester/{pbo,haircut,multitest,bootstrap,dsr,monte_carlo,overfit_report,invariants}.py` + `mc_bar_permutation/` | **P0** |
| **Conflicting live gate evidence** | `research_gate.json` PASS_CAUTIOUS (PF 1.93, OOS 1.98) vs `latest_oos_backtest.json` NEEDS_TUNING (IS PF 1.76 → OOS PF 0.87, stability 0.49) for the same live system family | Needs PBO/haircut + consistent gate input; evidence in both files | **P0/P1** |
| **No local data lake / PIT / provenance** | grep `parquet` 0; `data/` has 0 `.npz/.parquet/.csv` cache files (only JSON/SQLite/logs); backtest depends on MT5 `.npz` loader | CNEquity pattern (Parquet + PIT + row-level lineage + MCP), `trading-models/data/XAUUSD_{15m,1h}.csv`, `Quant_Trading/data/historical`, `dca-bot` M1 Exness npz/weeks caches, `forexfactory-scraper` CSV archive | **P1** |
| **No MCP connector surface** | grep `mcp` 0 in all 24 modules | `metatrader-mcp-server` (account/market/history/order tools + OpenAPI), `mt5-quant` (89 tools), `tradingview-mcp-desktop`/`headless`, `tradingview-indicator-search-mcp`, `stock-data-mcp` pattern | **P1** (read-only only) |
| **No intermarket macro context** | `macro_calendar.py` only blackouts USD events; no DXY/US10Y/USOIL/COT code | old workspace `confluence_engine.py` (DXY + US10Y + OIL + XAUUSD → score −100…+100), `gold_market_analytics/macro_liquidity/*`, TradingAgents `fred.py`, `polymarket.py` | **P1** |
| **No Kalman / volume profile / cycle features / ONNX ML** | grep `kalman` 0, `volume_profile` 0, `onnx` 0; strategies are rule-based price/ATR/VWAP/sweep | `Quant_Trading/src/indicators/{kalman,ou_model}.py`, `src/cycles/*`, `src/microstructure/volume_profile.py`, `EA_SCALPER_XAUUSD/MQL5/Models/*.onnx`, `mql5_trading_suite/ONNX_POC/*`, `Include/Kalman_Zero_Lag_Filter.mqh` | **P1** |
| **News/event replay for backtests** | `macro_calendar.py` live guard only; no historical event archive | `forexfactory-scraper` (incremental CSV cache/validation), `goldbot/backtest/build_news.py` + `docs/backtest-writeup.md` (1,705 high-impact USD events, ±30 min, closes open trades) | **P2** |
| **Strategy corpus under-used** | `research_hunter.py` has built-in catalog + regex scanners; not wired to `ea_portfolio` (287 unique EAs) / `mql5_trading_suite` (147 mq5) / `XAU-mt5-180-EA-Research` (129 mq5) / `dca-bot` (383 mq5) | catalogs + MQL5 sources exist locally | **P1** |
| **Persistent agent memory / checkpointing / run cards** | `trade_reflector.py` writes `trade_memory.json`; no graph checkpointing, no hashed run card | `TradingAgents/tradingagents/graph/checkpointer.py`, `memory/{reflection,settlement}.py`, `agents/utils/tradememory_bridge.py`; `Vibe-Trading` Shadow Account hashed run card | **P2** |
| **Telegram channel ingestion + ops telemetry** | grep `telegram` 0; no latency/drift reports | `forex-gold/backend/src/services/{telegram,channels,analytics,diagnostics}`, `brain`, `feedback`, `dpm`; `Quant_Trading/src/monitoring/*` (trade_journal, performance_dashboard, atr_forecast), `scripts/analyze_*`, weekly reports | **P2** |
| **TradingView CDP read path unused** | `tradingview_bridge.py` only validates webhooks + optional process inspector; dossier says TV MSIX v3.4.1.0 opens no TCP port by default | `tradingview-mcp-desktop` CDP client + old workspace `smc_stream_daemon.mjs` (uses `getOhlcv/getPineBoxes/getPineLabels`) + `run_247_radar_orchestrator.py` | **P2** (requires explicit TV debug flag) |
| **Licensing hygiene** | no top-level LICENSE in main repo; embedded copies of third-party repos have their own licenses | `EA_SCALPER_XAUUSD` PolyForm Noncommercial; `published_bots_mql5` commercial products; `systematic-trading-framework` low-trust | **P1 (process)** |

### 3.3 Data-integrity findings (must be fixed before trusting the "self-improving" loop)

1. **Fabricated arXiv citations** — verified live against `http://export.arxiv.org/api/query?id_list=...`:
   all 6 IDs in `gold_trading_system/github_quant_harvester.py` `CURATED_ACADEMIC_PAPERS` resolve
   to unrelated physics/math titles. Any "arXiv alpha" generated from this list is fiction.
2. **Zero rejection in the verification loop** — `data/cycle_report.json` (2026-11-10) shows 720
   candidates discovered, audited and **all 720 passed**, `rejected_count: 0`, with non-strategy
   class names (`modelinterchangeerror`, `questionextractionlitemodel`) listed as incubating
   strategy IDs. This means `overfit_verifier`/`research_gate` is not actually gating the
   harvester's output; the pipeline is inflating candidates.
3. **Stale artifacts** — `cycle_report.json` is dated 2026-11-10 while the daemon heartbeat is
   2026-12-22; `research_gate.json` (PASS_CAUTIOUS) and `latest_oos_backtest.json` (NEEDS_TUNING,
   OOS PF 0.87) disagree about the same live consensus family; the README still describes "3
   chiến lược" while `strategies.py` has 11 concrete classes.
4. **Duplicate/stale code copies** — main workspace root clones + `01_CORE_SYSTEMS` stale copies +
   old `.zcode/workspace/tradingview mcp/gold_trading_system` partial snapshot; risk of editing
   the wrong copy (or an agent importing an old module). `04_SHARED_RESOURCES/common/trading_utils.py`
   is the legacy mock scaffold.

---

## 4. Consolidated target architecture + top 10 actionable integrations

### 4.1 Target architecture (one diagram)

```mermaid
flowchart TB
    subgraph DATA["Data Layer (new/extended)"]
        MT5["MT5 terminal / mt5_bridge.py (authoritative broker data)"]
        LAKE["Parquet/PIT local lake (data_lake.py - CNEquity pattern)"]
        CAL["Macro event archive + blackout (macro_calendar.py + forexfactory-scraper cache)"]
        INTER["Intermarket confluence: DXY, US10Y, USOIL, COT (intermarket_confluence.py)"]
        TV["TradingView Desktop CDP read-only (optional, tradingview_bridge.py)"]
        NEWS["News/sentiment analytics (gold_market_analytics ideas)"]
    end

    subgraph FEATURES["Feature / Model Layer"]
        IND["Indicators: Wilder ATR/RSI, EMA, VWAP, ADX, FVG, sweeps (data_engine.py)"]
        KAL["Kalman/OU + cycles + volume profile (port from Quant_Trading)"]
        EVENT["Event/state-machine models (port from trading-models TME)"]
        ONNX["Optional ONNX ML inference (EA_SCALPER / mql5_trading_suite POC)"]
    end

    subgraph STRAT["Strategy & Ensemble"]
        S["11 gold strategies + GoldConsensusCoordinator (strategies.py)"]
        CAND["Candidate strategies (research_hunter/harvester -> incubator)"]
        BAY["Bayesian ensemble + dimmer (bayesian_ensemble.py)"]
        ARENA["Quant arena + alpha_mutator + trade_reflector"]
    end

    subgraph AI["AI Hub"]
        S1["Laya System-1 (:8090) regime probabilities"]
        S2["FCC System-2 (:8082) - DeepSeek default lane + fallbacks"]
        GATE["Evidence Grounding Gate + multi-agent debate"]
        MCP["Read-only MCP server (MT5 account/market/history + research tools)"]
    end

    subgraph RISK["Risk Governor (fail-closed)"]
        RG["10-stage GoldRiskGovernor (risk_governor.py) + macro blackout + confluence veto"]
    end

    subgraph EXEC["Execution & Ledger"]
        PIPE["pipeline.py: scan -> signal -> risk -> shadow/live"]
        BRIDGE["mt5_bridge.py order_send + 3-state reconciliation"]
        LEDGER["ShadowLedgerDB SQLite WAL + idempotency/lease keys"]
        DAEMON["autonomous_daemon.py 24/7 + webhook :8788"]
    end

    subgraph VERIFY["Verification & Learning Loop"]
        HV["harvester/research_hunter with citation+name validation"]
        ROB["Overfit verifier: DSR, MC, WFO, PBO, CPCV, haircut, bootstrap"]
        INC["Strategy incubator (shadow paper) -> graduation/decommission"]
        COORD["self_improving_coordinator"]
        MON["Dashboard :8788 + trade journal + drift/latency telemetry"]
    end

    MT5 --> IND
    LAKE --> IND
    CAL --> RG
    INTER --> RISK
    TV --> IND
    NEWS --> INTER
    IND --> S
    KAL --> S
    EVENT --> S
    ONNX --> S
    HV --> CAND --> ROB --> INC --> BAY --> S
    S --> BAY --> ARENA --> RG
    AI --> GATE --> RG
    S1 --> S2
    MCP --> AI
    RG --> PIPE --> BRIDGE --> LEDGER
    LEDGER --> MON
    LEDGER --> ARENA
    COORD --> HV
    COORD --> ROB
    COORD --> INC
```

### 4.2 Top 10 actionable integrations (ranked P0 → P3)

Summary ranking:

| Rank | Prio | Integration | Primary source → target |
|---|---|---|---|
| 1 | P0 | DeepSeek default FCC lane | live FCC `anthropic/opencode_zen/deepseek-v4.1-flash-free` → `gold_trading_system/config.py` + `fcc_agents.py` |
| 2 | P0 | Harvester citation + candidate integrity gate | `github_quant_harvester.py`, `research_hunter.py`, `self_improving_coordinator.py` (self-repair) |
| 3 | P0 | PBO / CPCV / haircut / bootstrap robustness gates | `repos/quant-research-framework/backtester/*` → `overfit_verifier.py` / new `robustness_gates.py`, `research_gate.py` |
| 4 | P1 | Read-only MT5 MCP connector | `repos/metatrader-mcp-server/src/metatrader_mcp/server.py` → new `gold_trading_system/mcp_server.py` |
| 5 | P1 | Intermarket confluence + historical news replay/blackout | `.zcode/workspace/tradingview mcp/confluence_engine.py`, `repos/forexfactory-scraper`, `repos/goldbot/backtest/build_news.py` → `macro_calendar.py`, new `intermarket_confluence.py`, `risk_governor.py` |
| 6 | P1 | Kalman/OU + cycles + volume-profile features & prop-firm risk ideas | `repos/Quant_Trading/src/{indicators,cycles,microstructure,risk}` → `data_engine.py`, `strategies.py`, `risk_governor.py` |
| 7 | P1 | EA corpus + ONNX/Kalman MQL5 assets as calibrated candidate/benchmark set | `C:/makemoney/ea_portfolio/*`, `C:/makemoney/projects/mql5_trading_suite/*`, `repos/XAU-mt5-180-EA-Research` → `research_hunter.py`, `backtest_engine.py` |
| 8 | P2 | Trading-models event/state-machine models + no-lookahead invariant harness | `repos/trading-models/src/tme/{core,models}`, `tests/test_no_lookahead.py` → new `event_models.py`, `tests/test_no_lookahead_invariants.py` |
| 9 | P2 | TradingView CDP read-only data adapter / SMC stream | `repos/tradingview-mcp-desktop/src/core/data.js`, `.zcode/workspace/tradingview mcp/smc_stream_daemon.mjs` → `tradingview_bridge.py` |
| 10 | P2 | Local Parquet/PIT data lake with row-level provenance | `github.com/rootSunc/CNEquity` pattern → new `gold_trading_system/data_lake.py` + `data/lake/` |

Detailed cards:

#### 1. [P0] Route DeepSeek as default via local FCC :8082
- **Source**: live FCC server `http://127.0.0.1:8082` — `/health` healthy; `/v1/models` (Bearer `public`) lists **`anthropic/opencode_zen/deepseek-v4.1-flash-free`**; POST `/v1/messages` with that model returned **HTTP 200** (text `pong`, `stop_reason: end_turn`, usage input 171 / output 15). Existing `gold_trading_system/config.py` `FCCAgentConfig` does not list any DeepSeek in `fast_analyst_models` / `deep_reviewer_models` and blacklists `anthropic/intern/deepseek-v4-flash-0731`.
- **What to port**: add `default_model: str = "anthropic/opencode_zen/deepseek-v4.1-flash-free"` (or prepend the id to both lane lists); keep current kilo/gemini lanes as ordered fallbacks after DeepSeek; leave the old `intern/deepseek-v4-flash-0731` blacklisted (it was the 502/timeout lane, a different route).
- **Target path**: `gold_trading_system/config.py` (`FCCAgentConfig`), `gold_trading_system/fcc_agents.py` (`call_fcc_messages`, `conduct_multi_agent_debate`, `review_trade_candidate`), `config/system_config.json` if FCC overrides live there.
- **Acceptance test/evidence**: unit test in `tests/test_gold_trading_system.py` asserting the first lane/model used by `FCCAgentHub.call_fcc_messages` equals the DeepSeek id; a live probe command that logs `FCC /v1/messages model=anthropic/opencode_zen/deepseek-v4.1-flash-free HTTP 200`; `cli status` shows FCC healthy. Evidence line to capture in report: model id + HTTP status + latency.
- **Risk**: free-lane rate limits/429 or latency spikes (previous deepseek lane timed out at 16s; keep 40s timeout and fallback order); do not let a DeepSeek outage block `fcc_agents` — circuit-breaker must fall through to existing lanes. Re-verify `GET /v1/models` at deploy because catalog can drift.

#### 2. [P0] Repair harvester citation provenance + candidate classification gate
- **Source**: `gold_trading_system/github_quant_harvester.py` `CURATED_ACADEMIC_PAPERS` (6 hard-coded arXiv entries; all 6 IDs resolve to unrelated physics/math titles on arXiv API — see §3.3), `gold_trading_system/research_hunter.py` `scan_repository_for_alphas` / `parse_mql5_strategy` (produces non-strategy IDs), `gold_trading_system/self_improving_coordinator.py`, `data/cycle_report.json` (720/720 passed, 0 rejected, junk IDs in `incubating_strategy_ids`).
- **What to port**: (a) replace fabricated curated entries with real arXiv metadata fetched/validated at runtime (title+abstract+id must match `export.arxiv.org/api/query?id_list=`); (b) add a candidate classifier/allowlist requiring a real strategy name/constructor/entry logic (reject classes ending in `Error`, models/config classes, class names from non-strategy modules); (c) make `overfit_verifier` reject candidates without OOS trades / with p-value not significant / DSR ≤ 0, and record `rejected_count > 0`.
- **Target path**: `gold_trading_system/github_quant_harvester.py`, `gold_trading_system/research_hunter.py`, `gold_trading_system/self_improving_coordinator.py`, `tests/test_github_quant_harvester.py`, `tests/test_research_hunter.py`, `tests/test_self_improving_coordinator.py`.
- **Acceptance test/evidence**: a test that fetches/mocks the arXiv API and asserts each curated paper's returned title matches the curated title (all 6 currently fail); a coordinator run on `data/harvested_alphas.json` producing `rejected_count > 0` and no `*error*`/`questionextraction*` IDs in `incubating_strategy_ids`; refreshed `data/cycle_report.json` with a sane passed/rejected ratio.
- **Risk**: stricter filter may shrink the incubator list to near zero (expected and desirable); existing `data/incubator*.sqlite` may need reset; arXiv API rate limits (cache responses). Don't delete historical data without backup.

#### 3. [P0] Port PBO / CPCV / haircut / bootstrap / multitest robustness gates
- **Source**: `repos/quant-research-framework/backtester/pbo.py`, `haircut.py`, `multitest.py`, `bootstrap.py`, `monte_carlo.py`, `dsr.py`, `overfit_report.py`, `invariants.py`, `opt_surface.py`; `mc_bar_permutation/` runner; tests under `repos/quant-research-framework/tests/`. Main grep: `pbo` 0, `cpcv` 0, `purged` 0, `haircut` 0, `multitest` 0.
- **What to port**: PBO (probability of backtest overfitting via combinatorial splits), combinatorial purged cross-validation (CPCV) or at least purged walk-forward, multiple-testing haircut (deflated Sharpe across `n_trials`), bootstrap CI on returns/Sharpe, and an `overfit_report` combining them with existing DSR/MC permutation.
- **Target path**: `gold_trading_system/overfit_verifier.py` (extend) or new `gold_trading_system/robustness_gates.py`; wire into `gold_trading_system/research_gate.py`, `backtest_engine.py` verdict classifier, `self_improving_coordinator.py`. Add tests in `tests/test_overfit_verifier.py`.
- **Acceptance test/evidence**: deterministic unit tests on synthetic series: (i) pure-noise trials → high PBO / rejection; (ii) stable synthetic edge → low PBO / pass; (iii) haircut reduces Sharpe when `n_trials` grows; capture `pbo`, `haircut_sharpe`, `bootstrap_ci` in a generated `research_gate.json` / backtest report. Real evidence: rerun on `data/latest_oos_backtest.json` fixture and show it still verdicts `NEEDS_TUNING` / rejects.
- **Risk**: lookahead/purge bugs in ported splits; runtime cost (cap combinations); Apache-2.0 attribution required (keep NOTICE/header). Do not overwrite main's existing DSR/MC functions — compose them.

#### 4. [P1] Read-only MT5 MCP connector for agents (no raw order tools)
- **Source**: `repos/metatrader-mcp-server/src/metatrader_mcp/server.py`, `src/metatrader_client/{client_account.py,client_market.py,client_history.py,client_connection.py,client_order.py}`, `src/metatrader_openapi/routers/{accounts,market,history,orders,positions}.py`, `claude-skill/trading/SKILL.md`. Main grep `mcp` = 0.
- **What to port**: a thin MCP server exposing **read-only** tools mirroring `MT5GoldBridge` (`get_account_info`, `get_symbol_price`, `get_symbol_info`, `get_candles_by_date`, `get_positions`, `get_history_deals`), plus optional `research_hunter`/`backtest` query tools. **Exclude** `order/` tools from the MCP surface unless every call is routed through `GoldRiskGovernor.evaluate` + `MT5GoldBridge.execute` (prefer no order tools at all in v1). Dossier warning stands: original server lets NL place orders with no risk gate.
- **Target path**: new `gold_trading_system/mcp_server.py` (or `gold_trading_system/mcp/`), reuse `gold_trading_system/mt5_bridge.py` `MT5GoldBridge`; tests new `tests/test_mcp_server.py`.
- **Acceptance test/evidence**: test enumerating registered MCP tools asserts none of `place_order`, `close_position`, `close_all_positions`, `cancel_*` is exposed; a live read test asserting returned `XAUUSDc` Bid/Ask equals `MT5GoldBridge` quote within tolerance; document MCP client config.
- **Risk**: MCP server and daemon both attaching to the same MT5 terminal can conflict (MT5 Python API session limits) — use the existing bridge process, or lazy connect with cooldown; read-only must be enforced in code not only tool naming; keep all trading write paths in daemon.

#### 5. [P1] Intermarket confluence + historical news archive & replay blackout
- **Source**: `.zcode/workspace/tradingview mcp/confluence_engine.py` (`IntermarketConfluenceEngine`: DXY/US10Y/USOIL/XAUUSD from `smc_multi_feed.json` → Net Confluence Score −100…+100, ±50 thresholds), `news_guard.py`; `repos/forexfactory-scraper/src/forexfactory/{incremental.py,normalizer.py,cache_validation.py,date_logic.py,providers/*}` (persistent CSV cache, incremental updates, tz-aware, offline replay); `repos/goldbot/backtest/{build_news.py,engine.py,validate.py}` + `docs/backtest-writeup.md` (1,705 high-impact USD events, no new trades ±30 min, closes open trades); `C:/makemoney/projects/gold_market_analytics/{macro_liquidity,news_sentiment,order_flow}/*` (idea only).
- **What to port**: (a) a macro-event archive loader (CSV with UTC timestamps, impact, currency) into `macro_calendar.py` and a backtest news-replay hook; (b) a deterministic `IntermarketConfluenceEngine` fed from MT5/cached DXY/US10Y/USOIL bars (not only a TV JSON file) with unit-testable scoring; (c) optional risk-governor veto when confluence conflicts.
- **Target path**: `gold_trading_system/macro_calendar.py` (archive + replay API), new `gold_trading_system/intermarket_confluence.py`, `gold_trading_system/risk_governor.py` (new optional gate input), `gold_trading_system/backtest_engine.py` (news blackout in simulation), tests `tests/test_macro_calendar.py`.
- **Acceptance test/evidence**: fixture test: given cached event rows around a bar timestamp, `MacroCalendarGuard` blocks 30 min before/after; intermarket fixture returns score ≥ +50 / ≤ −50 / neutral deterministically; a backtest of a small bar window with news blackout shows fewer/blocked entries vs baseline and logs event ids; evidence file `data/macro_calendar_cache.json` + a committed fixture CSV.
- **Risk**: external feeds (FF, TV, macro symbols) may be unavailable/rate-limited; decide fail-open (trade) vs fail-closed for missing intermarket data (recommend: missing macro data does not block, but if event cache is stale then risk gate warns); timezone errors can silently shift blackout windows — test UTC explicitly.

#### 6. [P1] Kalman/OU + cycle + volume-profile features and prop-firm risk gates
- **Source**: `repos/Quant_Trading/src/indicators/kalman.py` (univariate random-walk Kalman filter q/r), `src/indicators/ou_model.py`, `src/indicators/volatility.py`, `src/cycles/{regime.py,causal_dwt.py,spectral.py,goertzel.py,cycle_tracker.py}`, `src/microstructure/{volume_profile.py,liquidity_levels.py,liquidity_race.py,live_marks.py}`, `src/risk/{kill_switch.py,circuit_breaker.py,volatility_breaker.py,kelly.py,drawdown_tracker.py}`, `src/backtest/walk_forward.py`; `repos/regime-trend-research/` (prop-firm daily/max-loss rule research); `repos/backtrader-pullback-window-xauusd/src/strategy/sunrise_ogle_xauusd.py` (4-phase state machine, optional).
- **What to port**: Kalman/OU trend-regime filter + volume-profile levels into `data_engine.py`; optionally one candidate `KalmanRegimeStrategy` (sibling of `src/strategies/kalman_regime_strategy.py`) fed to incubator/arena, not live consensus by default; prop-firm rule checks (daily loss cap, max loss, trailing DD) into risk governor only if not already equivalent (main has daily loss / loss streak / DD gates — diff first).
- **Target path**: `gold_trading_system/data_engine.py` (new indicator functions), `gold_trading_system/strategies.py` (candidate strategy class), `gold_trading_system/risk_governor.py` (only missing gates), tests `tests/test_gold_trading_system.py` + new indicator tests.
- **Acceptance test/evidence**: parity tests comparing Kalman filter output on a fixture series against Quant_Trading's implementation (or hand-computed values), and a `pytest` test for volume-profile POC/VAH/VAL on synthetic bars; strategy candidate must pass research gate (PBO/DSR/WFO) before any live weighting; evidence in incubator SQLite row + gate JSON.
- **Risk**: strategy/indicator sprawl and overfitting (every new feature looks good in-sample); keep candidates out of live consensus until OOS gate passes; Quant_Trading MIT license permits reuse with attribution; avoid importing its trading/execution layer.

#### 7. [P1] EA corpus + ONNX/Kalman MQL5 assets → hunter/benchmark
- **Source**: `C:/makemoney/ea_portfolio/MASTER_CATALOG.json` (287 unique EAs, 14 families, 1,182 duplicates, generated 2026-08-27), `PNL_LEADERBOARD.md`, `C:/makemoney/projects/mql5_trading_suite/{EAs,Include/ATR_Trailing_Stop_Engine.mqh,Include/Kalman_Zero_Lag_Filter.mqh,Include/Wavelet_Kalman_Hybrid.mqh,ONNX_POC/POC_OnnxSignal.mq5,mcp/mt5_mcp_extended.py,scripts/*}`, `repos/XAU-mt5-180-EA-Research/{EAs,Backtest,README.md}`, `repos/EA_SCALPER_XAUUSD/MQL5/{Indicators,Models}` (reference only, noncommercial), `repos/xauusd-mtf-quant-strategies/strategies/*` + `results` (basket/cost-stress ideas).
- **What to port**: (a) an adapter in `research_hunter.py` that reads `MASTER_CATALOG.json` / EA folders into `StrategyCandidate` records with family/name/source/hash metadata, dedup by sha256, and rejects non-strategy names; (b) a benchmark harness in `backtest_engine.py` that can compare candidate results to the leaderboard metrics (PF, DD, Calmar, trade count); (c) evaluate `ONNX_POC`/Kalman MQL5 ideas offline (do not ship MQL5 Market binaries).
- **Target path**: `gold_trading_system/research_hunter.py` (catalog adapter), `gold_trading_system/backtest_engine.py` (benchmark/report), optional `gold_trading_system/onnx_models/`; tests `tests/test_research_hunter.py`.
- **Acceptance test/evidence**: unit test ingesting a fixture slice of `MASTER_CATALOG.json` yields exactly the unique EA count (287) with zero duplicates and no `*error*` names; a benchmark run logs ranked candidates vs PNL leaderboard; document license/provenance per EA family.
- **Risk**: MQL5 Market / published bots are commercial — **do not redistribute source/binaries or publish leaderboards**; `EA_SCALPER_XAUUSD` is PolyForm Noncommercial; running 287+ EAs is compute-heavy (use existing `ea_portfolio/backtest_queue.json` results as prior, not full reruns).

#### 8. [P2] Event/state-machine models (TME) + no-lookahead invariant harness
- **Source**: `repos/trading-models/src/tme/core/{atr.py,context.py,displacement.py,fvg.py,htf.py,liquidity.py,sessions.py,structure.py,swings.py}`, `src/tme/models/{base.py,ict2022.py,liquidity_sweep.py,po3.py,smt.py,turtle_soup.py}`, `src/tme/{backtest.py,outcome.py,scoring.py,stats.py,types.py}`, `tests/test_no_lookahead.py`, `data/XAUUSD_15m.csv` / `XAUUSD_1h.csv`.
- **What to port**: (a) the prefix-invariance invariant test pattern applied to `data_engine.detect_fvg_imbalances` / `detect_liquidity_sweeps` / strategies (assert processing a data prefix equals full-series slice up to prefix); (b) optionally one or two event models (liquidity_sweep / turtle_soup) as researcher candidates, not live strategies; (c) load `XAUUSD_15m.csv`/`1h.csv` as offline fixtures for parity tests.
- **Target path**: new `gold_trading_system/event_models.py` (or extend `data_engine.py` detectors), new `tests/test_no_lookahead_invariants.py`.
- **Acceptance test/evidence**: `pytest` prefix-invariance test passes for all detectors; event model emits deterministic events with bar index + timestamp; a small fixture backtest matches TME's `outcome.py` semantics.
- **Risk**: duplicated logic vs existing detectors; license is missing (repo has no LICENSE file) → treat as reference/ideas, don't copy code verbatim without permission; scope creep — keep to invariant tests first.

#### 9. [P2] TradingView Desktop CDP read-only adapter + SMC stream
- **Source**: `repos/tradingview-mcp-desktop/src/core/data.js` (`getOhlcv`, `getPineBoxes`, `getPineLabels` imported by old workspace script), `src/core/chart.js` (`getState`), `src/cli/commands/{data,chart,alerts,stream}.js`, `skills/chart-analysis/SKILL.md`; `.zcode/workspace/tradingview mcp/smc_stream_daemon.mjs`, `run_247_radar_orchestrator.py`, `smc_live_feed.json`, `confluence_radar.json`.
- **What to port**: optional read-only adapter inside `tradingview_bridge.py` that, when TV Desktop is started with `--remote-debugging-port`, can read OHLCV/Pine boxes/labels for cross-checking MT5 data and writing a `smc_live_feed.json`-like snapshot. **Never** send UI actions/clicks or alerts that could trigger trades.
- **Target path**: `gold_trading_system/tradingview_bridge.py` (new class/methods), tests `tests/test_gold_trading_system.py` (mock CDP).
- **Acceptance test/evidence**: mocked CDP test returns fixture OHLCV/boxes; live optional manual check: with `TradingView.exe --remote-debugging-port=9222`, fetched XAUUSD 15m last bar close matches MT5 `XAUUSDc` within tolerance; log evidence path; no order side-effects.
- **Risk**: dossier verified TV Desktop MSIX v3.4.1.0 has **no listening TCP port by default** — CDP may require relaunch/registry and can break on TV updates; UI/DOM fragility; keep behind config flag and read-only. Do not depend on it for core risk/execution decisions.

#### 10. [P2] Local Parquet/PIT data lake + row-level provenance (CNEquity pattern)
- **Source**: `https://github.com/rootSunc/CNEquity` (Apache-2.0, ★1,222, pushed 2026-12-21): local Parquet lake, daily updates, PIT/as-of, survivorship-bias handling, row-level lineage, MCP-native. Local data candidates: MT5 `.npz` loader in `mt5_bridge.py`, `repos/trading-models/data/XAUUSD_{15m,1h}.csv`, `repos/dca-bot` M1 Exness npz caches, `repos/Quant_Trading/data/historical`, `repos/forexfactory-scraper` CSV archive.
- **What to port**: a `data_lake.py` module writing per-symbol/timeframe Parquet partitions keyed by `(symbol, timeframe, date)` with columns `ts_utc, open, high, low, close, tick_volume, spread, source, ingested_at, as_of`; `load(symbol, timeframe, start, end, as_of=...)` API that filters rows with `as_of <= query_date` (no lookahead); optional MCP read tool. Keep MT5 live feed as primary source; lake is offline cache/research/replay.
- **Target path**: new `gold_trading_system/data_lake.py`, `data/lake/` directory, `gold_trading_system/backtest_engine.py` offline-loader integration (`_resolve_offline_cache_path` / `load_offline_cached_bars`), tests `tests/test_data_lake.py`.
- **Acceptance test/evidence**: load cached M15 bars for a date range and assert bar-by-bar equality with MT5-sourced fixture; assert `as_of` filter hides rows ingested later; row-level `source`/`ingested_at` visible; offline backtest runs with MT5 disconnected.
- **Risk**: storage growth; schema/clock drift (broker vs UTC; DST); duplicate/partial bars — add validation and dedup keys; do not let stale lake data silently drive live signals.

### 4.3 Also considered (not in top 10, lower urgency)
- **TradingAgents** `dataflows/vendors/fred.py`, `polymarket.py`, `reddit.py`, `stocktwits.py` — macro/retail sentiment feeds for intermarket layer; `memory/reflection.py` + `graph/checkpointer.py` for agent state persistence **[P2/P3]**.
- **Vibe-Trading** `agent/mcp_server.py`, shadow account hashed run card, `agent/backtest/{constraints,correlation,factor_costs}.py` **[P2/P3]**.
- **QuantDinger** leases/idempotency keys + `execution_stream_ledger` schema (port to SQLite WAL ledger) **[P2]**.
- **forexfactory-scraper** already folded into #5; **tradingview-indicator-search-mcp** (public Pine library search → `research_hunter`) **[P2]**.
- **mt5-quant** 89-tool MCP schema & deal analysis ideas; **StrategyTester5** `VirtualMetaTrader5` adapter; **ex5-backtest** quant score formula (already adopted per dossier) **[P3]**.
- **forex-gold** remaining: Telegram channel ingestion (`services/telegram`, `services/channels`), `feedback`, `brain`, `notebooks/00x` edge studies **[P2]**.
- **Quant_Trading** `src/sentiment` (GSS, paper broker), `src/monitoring/{trade_journal,performance_dashboard}.py`, weekly reports **[P2]**.
- **OpenClaw `Skill-Vetter`** pre-install audit pattern — apply before consuming any external skill/repo in trading automation (security hygiene) **[P2 process]**.
- **TradingAgents-Studio** debate-timeline UI (only after canonical repo URL is confirmed) **[P3]**.
- Skipped: OctoBot, hummingbot, BetfairAiTrading, prediction-market-arbitrage-bot, gold-cot-divergence-detector (no code), mt5-gold-scalper-ea/-cis (docs-only), systematic-trading-framework (low trust), EX5 reverse tooling.

---

## 5. Evidence log (paths, hashes, URLs)

### 5.1 Main tree (snapshot 2026-12-23)
- `C:/Users/khoa phan/.zcode/workspace/trading-agents` — `git rev-parse --short HEAD` → `3ebee70`;
  `git log -1 --format=%cs` → `2026-10-19`; `git status --porcelain` → 125 entries (17 modified,
  108 untracked); working-tree modules: `gold_trading_system/{alpha_mutator,autonomous_daemon,backtest_engine,bayesian_ensemble,cli,config,dashboard,data_engine,fcc_agents,github_quant_harvester,macro_calendar,market_ontology,mt5_bridge,overfit_verifier,pipeline,quant_arena,research_gate,research_hunter,risk_governor,self_improving_coordinator,strategies,strategy_incubator,trade_reflector,tradingview_bridge}.py`
  (24 modules; sizes/lines listed in §1.1).
- Tests: `tests/` 19 files, 280 `def test_*`; `config/system_config.json`
  (`execution_mode: live_unlocked`, `strict_symbol_lock: XAUUSDc`, `magic_number: 20261019`);
  `data/autonomous_daemon_heartbeat_184131385.json` (`RUNNING_AUTONOMOUS_LIVE_100PCT`, pid 60480,
  last heartbeat `2026-12-22T22:48:23.358295+00:00`); `data/latest_oos_backtest.json`
  (IS PF 1.76, OOS PF 0.87, verdict `NEEDS_TUNING`); `data/research_gate.json`
  (`PASS_CAUTIOUS`, PF 1.93, OOS PF 1.98); `data/cycle_report.json` (720/720/720/0, junk IDs).
- Grep counts over `gold_trading_system/*.py`: `mcp` 0, `parquet` 0, `telegram` 0, `kalman` 0,
  `volume_profile` 0, `onnx` 0, `pbo` 0, `cpcv` 0, `purged` 0, `haircut` 0, `multitest` 0;
  `data/` has zero `.npz/.parquet/.csv` files.
- `docs/RESEARCH_DOSSIER.md` (updated 2026-10-19) and `docs/DECISION_LOG.md` (ADR-001…ADR-044)
  in main tree — prior research confirming ported ideas from `forex-gold`, `dca-bot`, `Vibe-Trading`,
  `TradingAgents`, `ex5-backtest`, `StrategyTester5`.

### 5.2 Repo metadata (verified via git / README)
All rows in §1.2–§1.4 carry path + commit + date + license + the file names cited above. Key SHAs:
`TradingAgents 1394a3f` (Apache-2.0, 2026-10-03); `trading-models fdd14fb` (2026-10-07, no license);
`Vibe-Trading 2620a396` (MIT, 2026-10-08); `QuantDinger ba8cd66` (Apache-2.0, 2026-10-07);
`Quant_Trading 53e5c9a` (MIT, 2026-10-25); `quant-research-framework 9418295` (Apache-2.0,
2026-09-25); `systematic-trading-framework 195123d` (MIT, 2026-10-08);
`autoresearch-trading 83223ac` (2026-04-16); `forex-gold 44c557c7` (MIT, 2026-10-07);
`OctoBot c45fdc2c` (MIT, 2026-10-07); `hummingbot 9af100d68` (Apache-2.0, 2026-09-22);
`BetfairAiTrading 1f1854b` (MIT, 2026-12-14); `prediction-market-arbitrage-bot 0952524` (MIT,
2026-01-16); `xauusd-mtf-quant-strategies 084e6ee` (MIT, 2026-12-09);
`XAU-mt5-180-EA-Research 7d3d89e` (2026-10-27); `backtrader-pullback-window-xauusd 4ab0213` (MIT,
2026-10-09); `EA_SCALPER_XAUUSD dfb2a2f8` (PolyForm Noncommercial, 2026-11-19); `FvgGold-EA 4fa57db`
(MIT, 2026-09-17); `goldbot 5ecaf28` (2026-12-15); `gold-cot-divergence-detector e4462ce`
(Apache-2.0, 2025-07-31); `mt5-gold-scalper-ea` & `-cis 8e231c2` (MIT, 2026-12-06);
`mt5-gold-scalper-ea-mtal 580ff75` (MIT, 2026-10-15); `mt5-quant 62987f0` (MIT, 2026-09-18);
`metatrader-mcp-server bd2ff59` (MIT, 2026-03-29); `tradingview-mcp-desktop c05b8f5` (MIT,
2026-07-28); `tradingview-mcp-headless 8e3e2be` (MIT, 2026-10-24);
`tradingview-indicator-search-mcp 1f86489` (MIT, 2026-07-25); `forexfactory-scraper 3fefefd` (MIT,
2026-10-13); `regime-trend-research 66156c8` (MIT, 2026-12-01).

### 5.3 FCC live check (verified 2026-12-23)
- `GET http://127.0.0.1:8082/health` → `{"status":"healthy"}`.
- `GET http://127.0.0.1:8082/v1/models` header `Authorization: Bearer public` → 16 ids; DeepSeek
  id present: `anthropic/opencode_zen/deepseek-v4.1-flash-free`; sample of others:
  `anthropic/opencode_zen/{flint-v1.1-free,hy4-flash-free,iceman-free,mimo-v2.6-flash-free,muse-ember-1.1-free,nemotron-3.5-lightning-free,nemotron-3.5-super-vl-free,subq-savant-1.4-free}`,
  `anthropic/kilo/kilo-auto/free`, `anthropic/kilo/nvidia/{nemotron-3-nano-omni-30b-a3b-reasoning:free,nemotron-3-ultra-550b-a55b:free}`.
- `POST http://127.0.0.1:8082/v1/messages` `{"model":"anthropic/opencode_zen/deepseek-v4.1-flash-free","max_tokens":8,"messages":[{"role":"user","content":"ping"}]}`
  → HTTP 200, `usage: input_tokens 171, output_tokens 15`, `stop_reason: end_turn`, text `pong`.

### 5.4 arXiv citation verification (verified 2026-12-23 via export.arxiv.org API)
| Curated id in `github_quant_harvester.py` | Claimed title (file) | Actual arXiv title (API) |
|---|---|---|
| `1112.0234` | Order Flow Imbalance and Microstructure Price Impact in Gold Futures | Hyperons and massive neutron stars: vector repulsion and SU(3) symmetry |
| `1102.1386` | Volume-Synchronized Probability of Toxicity (VPIN) and Intraday Volatility Cascades | Aubry-Mather Theory for Lorentzian Manifolds |
| `1506.02701` | Hawkes Point Processes for Intraday Volatility Bursts and Jump Arrival | Minimum time generation of SU(2) transformations with asymmetric bounds on the controls |
| `1801.04567` | Fractional Differentiation of Asset Prices: Preserving Memory while Achieving Stationarity | Dynamical density functional theory for dense suspensions of colloidal hard spheres |
| `2009.11045` | Real Yield Momentum and Dollar Volatility Spillover in Precious Metals | Global solutions to the free boundary value problem of a chemotaxis-Navier-Stokes system |
| `1911.08722` | Intraday Liquidity Sweeps and Momentum Following the LBMA Gold Price Fixing | Small cap decoupling inequalities: Bilinear methods |

### 5.5 cocoloop.cn verification (verified 2026-12-23)
- Topic JSONs fetched: 23040 (TradingAgents-Studio, 2026-10-18, 3,079 views, no external links in
  post), 18247 (CNEquity, 2026-09-14, 2,944 views, links
  `https://github.com/rootSunc/CNEquity`, `https://rootsunc.github.io/CNEquity/`), 28018 (MicroWorld,
  2026-12-10, 73 views, link `github.com/hongjin-he/MicroWorld`), 9323 (Cue skills, 2026-06-22,
  3,152 views, `https://github.com/sensedeal/cue-skills`, `https://cuecue.cn`), 164 (openstockdata,
  2026-03-14, 653 views, `https://github.com/openstockdata/stock-data-skill`), 21566 (OpenChart,
  2026-10-07, 3,397 views, no links), 4668 (GIM/HKU ACL factor mining, 2026-05-03, 1,673 views,
  no links), 441 (Upbit auto-trade, 2026-03-19), 2155 (OpenClaw quant Q&A, 2026-03-30, 2,416
  views), 306 (OpenClaw A-share assistant, 2026-03-17), 412 (breadth analyst, 2026-03-19), 451
  (stock screener, 2026-03-19), 8459 (Alternative Slowbar, 2026-06-14, 3,087 views), 193 (18
  finance Skills, 2026-03-14), 26149 (HKU LLM forex experiment, 2026-11-21).
- `search.json` queries `量化, 回测, 交易机器人, quant, 黄金, XAUUSD, 外汇, 因子挖掘, 期货,
  交易策略` → 58 relevant hits scanned; no additional trading repos beyond the list above.
- GitHub API checks: `rootSunc/CNEquity` ★1,222 Apache-2.0 pushed 2026-12-21; `sensedeal/cue-skills`
  ★8 MIT pushed 2026-12-22; `openstockdata/stock-data-skill` ★17 MIT pushed 2026-03-16;
  `openstockdata/stock-data-mcp` ★15 no-license pushed 2026-08-06; `hongjin-he/MicroWorld` → 404;
  repository search "TradingAgents-Studio" → `frank-quant/TradingAgents-CN-studio` (★30 MIT
  2026-08-17) + `Link-Start/TradingAgents-Studio_wjhccc` (★3 Apache-2.0 2026-07-05);
  search "OpenChart AI kline"/"OpenChart 交易" → no matching repo; GitHub search rate limit hit
  after 3 queries (remaining queries = `unverified`).

### 5.6 Local scan extras (mtime-based since no git)
- `C:/makemoney/ea_portfolio` 658 files, latest mtime 2026-12-19; `MASTER_CATALOG.json` generated
  2026-08-27 (`total_unique_eas: 287`, `total_families: 14`, `total_duplicates: 1182`);
  `PNL_LEADERBOARD.md` updated 2026-08-27 (250 EAs / 14 families).
- `C:/makemoney/projects/mql5_trading_suite`: 376 files (147 mq5, 152 ex5), latest mtime
  2026-10-17; `C:/makemoney/published_bots_mql5`: 1,004 files (147 ex5, 29 mq5), latest mtime
  2026-12-16; `C:/makemoney/projects/gold_market_analytics`: 88 files, 2026-08-06;
  `C:/makemoney/projects/signal_engine`: 8 files, 2026-08-06; `C:/makemoney/research`: 91 files,
  2026-10-17.
- `.zcode/workspace/tradingview mcp`: 52 files, latest mtime 2026-10-31; unique scripts listed
  in §1.5.
- `orca/dca-bot`: 12,747 files (383 `.mq5`, 1,899 `.ex5`, 502 `.mqh`, 1,671 `.set`, 465 `.py`,
  3,817 `.json`), latest mtime 2026-12-23; `orca/mql5-research` 5 files 2026-10-08;
  `orca/tmp-mql5-probe` 11 files 2026-10-05; `orca/tmp-mt5-info` 2 files 2026-10-17;
  `orca/research` 66 files 2026-10-17; `Documents/Backtest Gold ML` 13 files 2026-09-11;
  `Documents/zresearch` 2 `.ini` files.
- Duplicate check: `repos/mt5-gold-scalper-ea` and `repos/mt5-gold-scalper-ea-cis` both at
  `8e231c2`; main workspace nested clones match `repos/` SHAs (`TradingAgents 1394a3f`,
  `Vibe-Trading 2620a396`, `trading-models fdd14fb`, `systematic-trading-framework 195123d`);
  `01_CORE_SYSTEMS/*` report `3ebee70`.

### 5.7 Unverified items (explicitly flagged)
- Canonical GitHub URL for **TradingAgents-Studio**, **OpenChart**, **MicroWorld** (404 on the
  linked name), and the **GIM/HKU ACL** paper/repo.
- The handoff's "885 mq5 files" count for `orca/dca-bot` (actual extension count: 383 `.mq5`).
- Whether `systematic-trading-framework` is safe/legit (readme download-zip pattern; not executed).
- Long-run profitability of any strategy in this report — no backtests were run in this task, and
  the existing `latest_oos_backtest.json` shows OOS PF 0.87 for `unified_consensus`.
