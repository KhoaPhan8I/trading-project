# SuperChart AGI Architecture

Status of this document: architecture assessment written from a read-only repository audit of the `superchart-arch` worktree (branch `superchart-arch`, commit `56c819f`) and, where stated, read-only inspection of sibling worktrees. Every claim about code carries a path; anything not checked against code or official documentation is marked `UNVERIFIED`. No production data files were opened.

Citation convention: a bare `path:line` means a file in the `superchart-arch` worktree at `56c819f`. A bare file name is searched first in the `trading_web/` package (`README.md` and `app.py` are in `trading_web/`; front-end files such as `app.js` are in `trading_web/static/`; bridge modules such as `risk.py` and `fcc_client.py` are in `trading_web/onchart_bridge/`; test files are in `trading_web/tests/`), then in the folder named in the same sentence or table row, then at the repository root. A path with a directory prefix is relative to `trading_web/` when it starts with a package directory (`onchart_bridge/`, `skills/`, `static/`) and otherwise relative to the repository root (`docs/`, `config/`, `gold_trading_system/`, `trading_web/`, or a top-level file name written in full such as `OPERATIONS_GUIDE.md`). `path@<branch>:line` means the same file as it exists on a sibling branch at the commit listed in Section 2.13 (none of these branches is merged). A bare `:line` refers to the file named last in the same sentence, otherwise to the file named in the table-column header or the section heading. Inside a bullet whose lead-in names a branch ("Finished on branch …"), a file name written without a branch is on that branch. In the branch-asset lists of Section 2.13 every path is on the branch named in the list heading, and a file name without a directory is in the directory of the bullet's first path. In the two paragraphs of Section 2.13 that describe external directories, names that do not exist in this repository (`README.md`, `ea_port/README.txt`, `laya_research/README.md`) are relative to the directory described. `owner_master_prompt.md:line` means the owner's master prompt (682 lines) supplied with the task. Test counts quoted from branch reports are reports by the branch authors; no test suite was run for this audit.

## 1. Product definition and principles

The owner's product definition, quoted verbatim from the master prompt (`owner_master_prompt.md:664-680`):

> **I am not building an AI trading dashboard. I am building an autonomous AGI trader that lives and operates inside a SuperChart environment.**
>
> The AGI is the trader.
>
> The SuperChart is its working environment.
>
> The chart is the primary interface.
>
> The broker is the execution authority.
>
> The human is the observer.
>
> The AGI must be able to observe the market, manipulate the chart, draw its analysis, detect signals, calculate entry/stop-loss/take-profit, execute trades, manage positions, and continuously evaluate its performance.
>
> The human should be able to watch all of this happening visually in real time, without having to read lengthy text reports or manually approve individual trades.
>
> **Build the trading system around this vision. Do not reduce this vision to a conventional AI dashboard.**

The owner's five principles (`owner_master_prompt.md:27-31`):

1. **Chart First** — SuperChart is the centre of the whole application.
2. **Agent First** — the AI is the subject performing all trading activity, not the human.
3. **Visual First** — every important analysis, decision and action is visualised directly on the chart.
4. **Autonomous Execution** — the agent may trade automatically without per-order human approval.
5. **Human Only View** — the human only observes and cannot directly control the agent or intervene on orders through the SuperChart UI.

Supporting requirements set by the owner that this document treats as acceptance constraints:

- SuperChart must show market visualisation (candles, multi-timeframe, volume, market structure, BOS/CHoCH, FVG, order blocks, liquidity zones, support/resistance, agent-detected zones), agent visualisation (areas of interest, bias, new signals, reasoning/strategy changes, actions), trading visualisation (entry, SL, TP, size, R:R, pending/filled orders, open positions, live PnL, profit/loss zones, trade history) and agent activity visualisation (`owner_master_prompt.md:49-106`).
- The agent manipulates the chart through a programmatic API first; native chart interaction is preferred over computer use, which is preferred over raw mouse automation; trading must go through a broker execution API/adapter, never through clicking the chart (`owner_master_prompt.md:164-176`).
- Chart state may only change from real broker events: the broker is the final authority on execution state (`owner_master_prompt.md:301-344`).
- Live trading is off by default, is enabled only through a protected operations path, and remains subject to independent risk limits, circuit breaker, kill switch and a non-tamperable audit log (`owner_master_prompt.md:423-445`).
- When several technical options exist, compare feasibility, stability, latency, scalability, autonomy, operating cost and vendor dependency (`owner_master_prompt.md:615-622`).
- Status labels to use everywhere: `Implemented`, `Tested`, `Simulated`, `Connected`, `Production Ready` (`owner_master_prompt.md:649-654`).

## 2. Current architecture (audit)

### 2.1 Repository map

| Folder | Purpose | Language | Entry point | Used by `trading_web`? |
|---|---|---|---|---|
| `trading_web/` | Local trading terminal: HTTP server, app logic, council bridge, static UI, tests | Python (stdlib) + vanilla JS/CSS/HTML | `run_server.py` → `trading_web.server:main` (`run_server.py:34`), or `python -m trading_web.server` (`trading_web/README.md:21`) | — |
| `trading_web/onchart_bridge/` | Vendored stdlib copy of the on-chart AGI bridge: config, schema, FCC client, indicators, risk, council, memory, skills loader (`trading_web/onchart_bridge/PROVENANCE.md:3-23`) | Python | imported by `trading_web/app.py:23-26` | Yes — direct imports |
| `trading_web/skills/` | Five prose skill prompts: `context-sentiment`, `execution-trader`, `market-structure`, `momentum-volatility`, `risk-manager` (`trading_web/skills/<name>/SKILL.md` each); copied unchanged from branch `onchart-agi` (`PROVENANCE.md:25`) | Markdown | `SkillLoader` (`app.py:26,130`) | Yes |
| `trading_web/static/` | Single-page UI: `index.html` (24.7 KB), `styles.css` (51.5 KB), `app.js` (199.1 KB), `favicon.svg` | HTML/CSS/JS, no framework, no build step (`trading_web/README.md:13`) | served at `/` and `/static/*` (`server.py:132-140`) | — |
| `trading_web/tests/` | `test_phase2.py`, `test_phase3.py`, `test_phase4.py`, `test_phase4_followup.py`, `test_trading_web.py`; sizes 31–60 KB each | Python | `pytest` or unittest discovery | — |
| `gold_trading_system/` | Separate quant/backtest package: 30 Python modules incl. `backtest_engine.py`, `risk_governor.py`, `overfit_verifier.py`, `robustness_gates.py`, `strategy_incubator.py`, `trade_reflector.py`, `self_improving_coordinator.py`, `mt5_bridge.py`, `data_engine.py`, `pipeline.py`, `strategies.py`, `mcp_server.py`, `tradingview_bridge.py`; not imported by `trading_web` (no import in `app.py`); `trading_web` only reads a gold daemon's runtime directory through `existing_systems.py:329,361` | Python | `cli.py` / `autonomous_daemon.py` (not inspected further) | No direct import; read-only data source |
| `config/` | `system_config.json`, `trial_config.json` (not inspected) | JSON | — | UNVERIFIED |
| `pine/` | `xauusd_unified_gold_suite.pine` (single Pine indicator/strategy file) | Pine Script | — | No |
| `scripts/` | Ops scripts: `autonomous_daemon` launcher, start/stop shell scripts, watchdog, `system_test.py` | Python/shell | — | No |
| `tests/` | Top-level test suite: 18 files incl. `test_gold_trading_system.py` (164 KB), plus `tests/e2e/` (6 files); targets `gold_trading_system`, not `trading_web` | Python | `pytest` | No |
| `docs/` | `AUDIT_2026-10-19.md`, `DECISION_LOG.md` (59.8 KB), `RESEARCH_DOSSIER.md`, `evidence/` | Markdown | — | No |

### 2.2 `trading_web` backend modules and responsibilities

| Module | Responsibility (evidence) |
|---|---|
| `server.py` | Stdlib HTTP server `TradingWebServer` (`server.py:431`), routes, SSE `/api/stream` (`server.py:144,362-419`). Default host `127.0.0.1`, port `8788` (`server.py:431`; `config.json` `host`/`port`). |
| `app.py` (179 KB) | `TradingWebApp` (`app.py:100`): owns config, state directory, market service, paper broker, live broker, memory, council/ask executors, scheduler thread (`app.py:200-215`), evolution engine (`app.py:211`), decision/event/outcome recording, live auto execution, HTTP-facing methods. |
| `onchart_bridge/risk.py` | Deterministic risk evaluation `evaluate_risk` (`risk.py:110`), lot sizing `calc_lot` (`risk.py:28`), optional LLM risk review merge `apply_llm_risk_review` (`risk.py:347`). |
| `onchart_bridge/council.py` | `run_council` (`council.py:279`), 3 analysts → execution proposal → deterministic risk; FCC-offline or all-models-failed returns fallback WAIT (`council.py:238,315`). |
| `onchart_bridge/fcc_client.py` | Client for FCC gateway at `http://127.0.0.1:8082`: Anthropic `/v1/messages`, `/health`, `/v1/models`, per-model cooldown (`fcc_client.py:1,89,108-131`). |
| `onchart_bridge/indicators.py` | Indicator/feature computation used by the council (functions not enumerated). |
| `onchart_bridge/memory.py` | `MemoryStore`: decisions, outcomes, events, lessons, bounded counts from config (`memory.max_decisions=200`, `max_outcomes=500`, `max_events=300`, `recall_k=4`). |
| `onchart_bridge/skills_loader.py` | Loads the five `skills/<name>/SKILL.md` prompts (`app.py:26,130,436-445`). |
| `onchart_bridge/schema.py` | Verdict schema validation (`PROVENANCE.md:30`). |
| `advisor.py` | Grounded prompt builder for read-only "Hỏi AGI" chat: `ASK_SYSTEM_PROMPT` (`advisor.py:15-21`), `build_ask_prompt` (`advisor.py:32`). Prompt states it does not execute orders. |
| `evolution.py` (50.7 KB) | `EvolutionEngine` (`evolution.py:552`): bounded numeric genome, mutation, replay evaluator on closed outcomes, promotion with margin, FCC reflection into lessons (`evolution.py:101,109,135,184,339,452,499,728,828,916,1055`). |
| `live_auto.py` | Pure live-auto helpers: state files, perf summary (`:140`), `size_live_volume` (`:209`), `vote_alignment` (`:290`), `evaluate_live_auto_entry` (`:306`), deal summary (`:435`). |
| `live_broker.py` | `LiveAuditLog` (`:46`), `evaluate_live_order` (`:106`), `LiveBroker` adapter spawning `mt5_trade.py` as a subprocess (`live_broker.py:210-251`), snapshot cache, `place_order` (`:312`), `close_position` (`:321`), `close_all` (`:327`), `history` (`:332`). |
| `mt5_trade.py` | Subprocess script importing MetaTrader5: market order via `mt5.order_send` (`:124-170`), close position (`:173-205`), historical deals (`:230`), dispatcher `handle` (`:249`). |
| `mt5_probe.py` | Separate subprocess reading MT5 account/symbol/quote/bar data (read-only probe; `main` at `:37`). |
| `market.py` | `MarketService` (`:95`): tries MT5 probe (`:225`), then external feed fallback (`:284`), then deterministic demo generator (`:53,308`), assembles payload with source label (`:346`); `extract_feed_quote` (`:411`). |
| `paper.py` | `PaperBroker` (`:47`): JSON-persisted simulated account, `mark` (`:140`), `open_position` (`:193`), `close_position` (`:267`), `_close_locked` (`:304`), `reset` (`:335`), `view` (`:360`); USD-equivalent helpers (`:32-46`). |
| `structure.py` | Deterministic market structure: `fractal_swings` (`:51`), `detect_events` (`:99`), `_build_zones` (`:147`), `compute_structure` (`:213`). |
| `performance.py` | `compute_drawdown` (`:32`), `compute_performance` (`:66`), streaks (`:15`). |
| `existing_systems.py` | Read-only aggregator of other local systems: dca-bot (`:156`), gold daemon DB (`:361,442`), HTTP service probes (`:519,554`), `ExistingSystems` (`:589`). |
| `systems_view.py` | `aggregate_systems` (`:67`) for the `/api/systems` view. |

### 2.3 Frontend approach and charting engine

- Single static page, no framework, no bundler; `index.html` loads `styles.css` and a favicon (`trading_web/static/index.html:8-9`), then the vendored `lightweight-charts.standalone.production.js`, `chart_model.js`, `superchart.js` and `app.js` (`trading_web/static/index.html:316-319`); README states stdlib + vanilla JS, no CDN, no build step (`trading_web/README.md:13`).
- Charting engine is **vendored lightweight-charts 5.4.0**: `superchart.js` creates the chart with `LWC.createChart` (`trading_web/static/superchart.js:17`) on `#sc-chart` (`index.html:13`), adds candlesticks, EMA20/EMA50, volume and RSI series (`superchart.js:33-40`) and draws the AGI layers (ATR band, registry zones, marks, AI cursor) through one custom series primitive plus `LWC.createSeriesMarkers` (`superchart.js:43`, `:142-145`); the pure mapping helpers live in `chart_model.js` (`registryDrawables`, `registryBoxes`, `registryMarkers`, `registryTags`, `registryPlans`, `activityMerge`, `aiCursor`; `chart_model.js:122-252`). The earlier hand-written canvas `drawChart()` is gone from the page; `chart_model.js` is the model layer the tests exercise in Node.
- Other charts are also canvas-drawn: equity curve `#equity-canvas` and journal equity `#journal-equity-canvas` are still in the drawer (`index.html`); watchlist sparklines are inline SVG.
- UI layout is one TradingView-style SuperChart: chart canvas, toolbar with read-only workspace chips (`#ws-symbol`, `#ws-timeframe`), loop-state chip, source chip, drawer button; legend rows (`#sc-legend-0`, `#sc-legend-1`); an Agent activity panel (`#sc-activity`); a bottom status line (`#sc-status`); and a details drawer (`#drawer`) with the AGI brain, positions, risk, systems, journal and evolution views. There are no manual trading controls (`test_phase4_followup.LiveWordingAndViewOnlyTests.test_page_has_no_trading_control`).
- SuperChart exists on this branch: the chart-object registry, activity feed, AI cursor and viewport are drawn (D4/D5), the workspace follows the Agent (D3), and the page calls only the viewer GETs (D2/D6); see section 12.3.

### 2.4 HTTP API table (current production code)

All routes are direct branches in `server.py` (`do_GET` `:160-351`, `do_POST` `:354-388`). There is still no user authentication, but the viewer/control split now exists: every legacy POST (`LEGACY_POST_ROUTES` in `control_plane.py:221`) is refused with 403 `viewer_read_only`, every `/api/chart/*` POST is refused with 403 `only_view_enforced`, and the only accepted POSTs are the `POST /api/control/<action>` routes (`control_plane.py:195` `ACTIONS`), loopback-only and gated by a confirm phrase plus a separate process/listener in the target design (Section 7). "UI" below means the current SuperChart page (`app.js`), which sends GETs only.

| Method | Path | Purpose | Caller today | Where |
|---|---|---|---|---|
| GET | `/`, `/index.html` | Serve chart page | Browser | `server.py:165` |
| GET | `/favicon.ico` | Favicon | Browser | `server.py:168` |
| GET | `/static/*` | Static assets | Browser | `server.py:171` |
| GET | `/api/health` | App health | UI | `server.py:174` |
| GET | `/api/stream` | SSE state snapshots (`interval` clamped to 0.25–10 s, default 2 s; `max_seconds` clamped to at most 900 s, default 120 s) | UI | `server.py:177,390-418` |
| GET | `/api/structure` | Market structure/compute_structure | UI | `server.py:180` |
| GET | `/api/watchlist` | Watchlist quotes | UI | `server.py:191` |
| GET | `/api/ask/history`, `/api/ask/status` | Chat advisor history / job status (legacy; the page no longer calls them) | — | `server.py:194,201` |
| GET | `/api/state` | Full state snapshot; **read-only** — `symbol`/`timeframe` query params are refused with 403 `viewer_read_only` (Phase 6b D2), workspace follows the Agent | UI | `server.py:209-218` |
| GET | `/api/candles` | OHLC candles (+indicators) | UI | `server.py:219` |
| GET | `/api/council/latest`, `/api/council/status`, `/api/council/history` | Latest verdicts, async job status, stored decisions | UI (`status` only) | `server.py:229,242,250` |
| GET | `/api/auto` | Auto-cycle view | UI (drawer) | `server.py:258` |
| GET | `/api/live/status`, `/api/live/positions`, `/api/live/audit` | Live config/arm state, MT5 positions (read-only), live audit tail | UI | `server.py:262-274` |
| GET | `/api/decisions/<id>` | One stored decision | UI | `server.py:275` |
| GET | `/api/journal`, `/api/journal.csv` | Journal JSON / CSV export | UI | `server.py:283,286` |
| GET | `/api/systems`, `/api/evolution` | External systems aggregate, evolution view | UI | `server.py:291,294` |
| GET | `/api/live/auto`, `/api/live/auto/status`, `/api/live/auto-status` | Live auto status | UI | `server.py:297` |
| GET | `/api/chart/objects` | Registry objects the Agent drew (Phase 6a/6b) | UI | `server.py:300` |
| GET | `/api/chart/activity` | Agent activity feed + on-chart event marks (`since_seq`, `limit`) | UI | `server.py:309` |
| GET | `/api/chart/viewport` | Viewer-follows-agent viewport + `ai_cursor` | UI | `server.py:327` |
| GET | `/api/control/status`, `/api/control/risk_limits`, `/api/control/audit` | Read-only control-plane status / limits / audit tail | UI (`status` only) | `server.py:331,334,337` |
| POST | any route in `LEGACY_POST_ROUTES` (`/api/council/run`, `/api/ask`, `/api/auto`, `/api/mode`, `/api/live/*`, `/api/config`, `/api/paper/*`, `/api/evolution/*`) | Refused: legacy write path | nobody (removed from the page in D2) | `server.py:361-365` → `_reject_viewer_write` `server.py:106`, 403 `viewer_read_only` |
| POST | `/api/chart/*` | Refused: Only View | nobody | `server.py:357-360` → `_reject_chart_mutation` `server.py:99`, 403 `only_view_enforced` |
| POST | `/api/control/<action>` | Operator control plane: `ACTIONS` keys `pause`, `resume`, `emergency_stop`, `emergency_release`, `risk_limits`, `live/arm`, `live/disarm`, `live/auto/arm`, `live/auto/disarm`, `live/order`, `live/close`, `live/close_all`, `auto`, `mode`, `workspace`, `council/run`, `ask`, `paper/order`, `paper/close`, `paper/reset`, `evolution/cycle`, `evolution/reflect` | operator only, never the page | `server.py:370-388`; `control_plane.py:195-220`; handlers `app.py:1569,1624,1973,1982,2028,2103,2129,2170,2217,2241,2270,2327,2499,2570,2582,3134,946` |

### 2.5 State files under `data/trading_web` (not opened)

`TradingWebApp` resolves `state_dir` to `TRADING_WEB_STATE_DIR` or `<repo>/data/trading_web` and creates it (`app.py:108-110`). By code inspection it writes: `council/` memory store (`app.py:128`), `paper.json` (`:138`), `live_audit.jsonl` (`:149`), `live_day_state.json` (`:153`), `live_auto_state.json` (`:155`), `live_performance.json` (`:156`), `position_features.json` (`:160`), `auto_config.json` (`:183`), `latest_verdicts.json` (`:192`), `ask_history.jsonl` (`:205`), `logs/app.log` (`:111,224`), and evolution state `evolution.json` plus `evolution_history.jsonl` (`evolution.py:584-585`). The `council/` store holds `decisions.jsonl`, `outcomes.jsonl`, `events.jsonl`, `day_state.json` and `evolution_lessons.jsonl` (`onchart_bridge/memory.py:84-88`). These are production runtime files and were not read.

### 2.6 Config keys and defaults (`trading_web/config.json`)

| Group | Keys and defaults |
|---|---|
| Server | `host=127.0.0.1`, `port=8788`, `default_symbol=XAUUSDc`, `default_timeframe=M5`, `timeframes=[M1,M5,M15,M30,H1,H4]`, `watchlist=[XAUUSDc,BTCUSDc]` |
| Symbols | `XAUUSDc`: digits 3, point 0.001, tick_size 0.001, tick_value 0.1, contract_size 1.0, lot_min 0.01, lot_step 0.01, lot_max 50, demo base 3600; `BTCUSDc`: digits 2, point 0.01, tick_size 0.01, tick_value 0.01, contract_size 0.01, lot_min 0.01, lot_step 0.01, lot_max 50, demo base 46900. **Hardcoded in config, not fetched from the broker.** |
| Paper | `initial_balance=10000.0`, `currency=USD` |
| FCC | `base_url=http://127.0.0.1:8082`, `api_key=test`, `health_timeout_sec=2.0`, `request_timeout_sec=25.0`, `council_budget_sec=90.0`, `model_cooldown_sec=20.0`; model lists for analyst/judge/risk (`anthropic/opencode_zen/*`, `anthropic/kilo/kilo-auto/free`) |
| `risk` | `max_risk_pct=0.5`, `hard_max_risk_pct=1.0`, `daily_loss_stop_pct=3.0`, `max_positions=2`, `max_spread_points=350`, `max_daily_trades=10`, `min_confidence=0.55`, `max_uncertainty=0.6`, `min_rr=1.5`, `min_sl_atr=1.0`, `max_sl_atr=3.5`, `max_entry_atr=1.5`, `max_lot=1.0`, `min_lot=0.01`, `lot_step=0.01`, `fallback_lot=0.01`, `default_rr=2.0`, `default_sl_atr=1.5`; `risk_by_symbol.XAUUSDc.max_spread_points=350`, `.BTCUSDc=1500` |
| `memory` | `max_decisions=200`, `max_outcomes=500`, `max_events=300`, `recall_k=4` |
| Stream / ask | `stream.interval_sec=2.0`, `max_seconds=120.0`; `ask.min_interval_sec=10.0`, `max_tokens=1200`, `timeout_sec=30.0`, `history_limit=100` |
| `auto_cycle` | `enabled=false`, `interval_sec=60`, `symbols=[]`, `auto_execute=true` |
| `safety` | `live_execution_enabled=false`, `live_confirm_phrase="LIVE READ-ONLY"`, `live_execution_confirm_phrase="XAC NHAN LIVE"`, `paper_default=true` |
| `live` | `symbol_whitelist=[XAUUSDc,BTCUSDc]`, `max_risk_pct=0.5`, `daily_loss_stop_pct=3.0`, `max_positions=2`, `max_spread_points=350` (per symbol 350/1500), `max_volume=1.0`, `magic=20261224`, `deviation=20`, `token_ttl_sec=600`, `timeout_sec=12.0`, `snapshot_cache_ttl_sec=3.0`, `backoff_base_sec=15.0`, `backoff_max_sec=300.0`, `auto_arm_ttl_sec=604800`, `max_positions_per_symbol=1`, `max_daily_trades=5`, `max_consecutive_losses=2`, `max_errors=5`, `order_retry_cooldown_sec=60.0` |
| `mt5` | `enabled=true`, `python_candidates=["C:\\Python314\\python.exe"]`, `probe_timeout_sec=10.0`, `cache_ttl_sec=2.0` |
| `sources` | `dca_bot_dir`, `gold_runtime_dir=""`, `health_ttl_sec=5.0`, `dca_cache_ttl_sec=5.0`, service health URLs for fcc/laya/bridge |
| `evolution` | `enabled=true`, `min_samples=20`, `population_size=4`, `mutation_scale=1.0`, `promotion_margin=0.05`, `cycle_interval_sec=1800`, `cycle_every_outcomes=20`, `reflection_interval_sec=14400`, `reflection_every_outcomes=10`, `history_limit=500`, `lessons_limit=20`, `recency_decay=0.97`, `max_tokens=700`, `timeout_sec=30.0` |
| `data` | `max_stale_bars=10` |

Environment overrides exist for some keys: `TRADING_WEB_HOST`, `TRADING_WEB_PORT`, `TRADING_WEB_SYMBOL`, `TRADING_WEB_TIMEFRAME`, `FCC_BASE_URL`, `FCC_API_KEY` (`app.py:72-79`); `TRADING_WEB_LIVE_EXECUTION_ENABLED` (`app.py:88-90`); `TRADING_WEB_EVOLUTION_ENABLED` (`app.py:91`); `TRADING_WEB_CONFIG`, `TRADING_WEB_STATE_DIR` (`app.py:69,108`); `TRADING_WEB_MT5_PYTHON` (`market.py:129`).

### 2.7 Agent framework

**Decision path.** A cycle is started by the scheduler thread (`app.py:215-216`, loop `app.py:2481`, wakes every 0.3 s), which calls `_auto_tick`; the cycle is due per `auto_cycle.interval_sec` (default 60 s, clamped to 30–600 s: `app.py:32-33,279`). A cycle can also be started by `POST /api/council/run` (`server.py:284`). `_run_council_job` (`app.py:941`) builds a snapshot (`build_council_snapshot`, `app.py:827`) and calls `council.run_council` (`council.py:279`).

`run_council` is a fixed five-role pipeline:

1. **Three LLM analysts** run in parallel in a thread pool (`ThreadPoolExecutor`, `council.py:339-345`; worker `_run_analyst`, `council.py:153`), each given the relevant `trading_web/skills/<name>/SKILL.md` (market-structure, momentum-volatility, context-sentiment). Each returns a JSON verdict (stance, confidence, uncertainty, rationale, key factors).
2. **Votes** are derived deterministically from stances and confidences (`_votes_from_results`, `council.py:127`).
3. **Execution Trader / Judge** is a fourth LLM call whose system prompt combines the `execution-trader` and `risk-manager` skills (`council.py:401`) and returns the trade proposal (action/side/entry/sl/tp/risk_pct/confidence/uncertainty/rationale).
4. **Deterministic risk engine** `risk.evaluate_risk` runs on the proposal (`council.py:436`; `risk.py:110`). It can clamp, rewrite or veto (see 2.10).
5. **Optional LLM Risk Manager review** (`council.py:464`; `risk.apply_llm_risk_review`, `risk.py:347`; prompt from the `risk-manager` skill, `council.py:455`). Its veto can only be added; it cannot clear a deterministic veto or raise a cap.

If FCC health is not OK, or all analyst or judge calls fail, the council returns a fail-closed WAIT verdict (`_fallback_wait`, `council.py:238`). FCC multi-model routing, per-model cooldown (`fcc_client.py:108-131`) and fallbacks live in `onchart_bridge/fcc_client.py`; every model attempt is recorded in the verdict's `fcc.attempts` diagnostics.

**LLM vs rule-based.** Real LLM calls: 3 analyst verdicts, 1 judge proposal, 1 optional risk review per council cycle (`council.py`), plus advisor chat (`app.py:3199-3206`) and evolution reflection (`evolution.py:916`). Pure rule-based and LLM-free: risk evaluation and lot sizing (`risk.py`), market structure (`structure.py`), performance/drawdown (`performance.py`), paper fills (`paper.py`), live gates (`live_broker.py:106`, `live_auto.py:306`), auto-cycle scheduling (`app.py:2370`), evolution genome bounds, replay scoring and promotion (`evolution.py`), and all frontend rendering.

**Autonomous loop.** The only loop is `_auto_tick` (`app.py:2370`): guarded by `auto_cycle.enabled` (default false), no overlapping jobs, market-staleness skip with zero LLM calls (`app.py:2410` region), FCC offline backoff, and an evolution tick (`app.py:2374-2377`). A verdict opens/closes PAPER positions through `_process_verdict` (`app.py:1027`): BUY/SELL only when the risk block approved and the position/lot fields are valid; CLOSE/HOLD closes PAPER positions of the symbol. In LIVE mode `_process_live_auto_verdict` (`app.py:1703`) requires live auto arm, `live_execution_enabled`, circuit closed, fresh data and `evaluate_live_auto_entry` (`live_auto.py:306`). Duplication note: `_evolution_tick` (`app.py:1960`) is invoked three times per scheduler iteration (once inside `_auto_tick`, `app.py:2374-2377`; twice directly, `app.py:2489-2501`). A cycle is not repeated because `run_cycle` stamps `last_cycle_ts` (`evolution.py:755-756`), but every call re-collects samples (`evolution.py:1063`) and the first direct result is discarded.

**Memory, journal, outcomes.** `MemoryStore` (in `onchart_bridge/memory.py`) persists bounded decisions (200), outcomes (500), events (300), lessons (20) and `recall_k=4` (`config.json` `memory.*`; constructed at `app.py:128`). `_record_paper_trade` (`app.py:646`) and `_record_live_closed_trade` (`app.py:1259`) write outcomes the evolution replay scorer consumes. No separate journal database exists: `/api/journal` and `/api/journal.csv` are projections of the stored decisions/outcomes (`app.py:2947-3056`).

**Reflection.** `EvolutionEngine.reflect_once` (`evolution.py:916`) sends recent trades and decisions to the FCC model and stores the resulting free-text lessons in memory so `council.build_context_text` (`council.py:42`) can include them. Failures are fail-closed per the `evolution.py` module docstring.

**Evolution engine.** The genome is six bounded numeric strategy parameters (`min_confidence`, `max_uncertainty`, `min_rr`, `default_sl_atr`, `risk_pct`, `vote_min_alignment`) with bounds in `GENOME_BOUNDS` (`evolution.py:30-38`) and defaults derived from the `risk` config (`evolution.py:92-97`). `run_cycle` (`evolution.py:728`) generates bounded mutants, replays them against closed outcomes (`replay_genome`, `evolution.py:452`), and promotes a candidate only when it beats the active genome by `promotion_margin` (default 0.05) with at least `min_samples` (20) outcomes. History is appended under the state dir. Evolution can only move parameters inside the deterministic caps.

### 2.8 Market data pipeline

- **Source order** (`market.py:186-222`): a result cache keyed by symbol/timeframe/limit/source is checked first (`market.py:196-203`); when the requested source is `demo` the generator is used directly (`market.py:205-207`); otherwise the MT5 probe subprocess is tried first (`_try_mt5`, `market.py:225-281`; skipped for 8 s after a failure, `market.py:212-217`), then the feed fallback (`_feed_fallback`, `market.py:284-305`: a quote from an injected snapshot provider anchors demo bars, otherwise pure demo). Both fallbacks build the payload through `_demo_payload` (`market.py:308-336`; generator `generate_demo_bars`, `market.py:53`). The payload carries `source`, `source_label`, `is_live`, `is_demo`, `quote_source` (`market.py:374-408`).
- **MT5 probe**: `mt5_probe.py` calls only read functions (`initialize`, `terminal_info`, `account_info`, `symbol_info`, `symbol_info_tick`, `copy_rates_from_pos`, `positions_get`, `orders_get`) plus `last_error`/`shutdown`, and never calls `order_send`. Its docstring (`mt5_probe.py:6-9`) lists these minus `orders_get`, which the code calls at `mt5_probe.py:180` to return pending orders; open positions are returned from `mt5_probe.py:157`. It runs as a fresh Python subprocess using the first interpreter from `TRADING_WEB_MT5_PYTHON`, `mt5.python_candidates` (default `C:\Python314\python.exe`), `sys.executable` and `python` on PATH that can `import MetaTrader5` (`market.py:126-159`).
- **Symbols and timeframes**: configured symbols are `XAUUSDc` and `BTCUSDc`; timeframes are `M1, M5, M15, M30, H1, H4` (`config.json`). The probe supports `D1` as well (`TF_MAP`, `mt5_probe.py:21-29`).
- **Bar history length**: the UI asks for at most 1000 bars and at least 60 (`market.py:192`); the scheduler stale check asks for 120; council snapshots pass 300 (`app.py:944`).
- **Staleness detection**: `_market_stale_info` (`app.py:338`) compares last bar time / data age against `data.max_stale_bars` (default 10). `_demo_payload` (demo and feed-anchored bars alike) passes `stale = age > 120` to `_assemble` (`market.py:332`); MT5 data sets `forming_last=True` (`market.py:277`), the demo generator `forming_last=False` (`market.py:334`).
- **Volume and spread**: bars carry MT5 `tick_volume` as `v` (`mt5_probe.py:147`); the assembled payload's quote carries `bid`, `ask`, `spread`, `spread_points`, `point`, `digits` (`market.py:383-390`); the probe reads `symbol_info_tick` fields `bid`, `ask`, `last`, `volume` (returned as `tick_volume`), `time`, `time_msc` (`mt5_probe.py:94-110`).
- **Tick data**: no tick history is stored or used; the probe reads only the current tick snapshot (`mt5_probe.py:94`). **No.**
- **Multi-timeframe**: the API/council can request any configured timeframe, but each snapshot is one symbol + one timeframe. No simultaneous multi-timeframe analysis exists in this worktree; indicator data for other timeframes is not precomputed.

### 2.9 Broker integration

- **How MT5 is reached**: two stdlib subprocess scripts invoked by `LiveBroker` (`live_broker.py:229-252`) and the market service: `mt5_probe.py` (read-only) and `mt5_trade.py` (writes). The runner launches `mt5_trade.py` with the interpreter returned by an injected `python_finder` (wired to the market service's `find_mt5_python`, `app.py:146-147`) and parses the sentinel line `__TW_JSON__` (`live_broker.py:31,229-252`). `mt5_trade.py` imports `MetaTrader5` and calls `mt5.order_send`.
- **What the probe covers**: `mt5_probe.py` returns terminal info, account info, symbol specs (`symbol_info`), current tick, bars via `copy_rates_from_pos`, positions (`positions_get`) and pending orders (`orders_get`). `mt5_trade.py`'s `snapshot` action returns account, positions, orders, quotes and terminal state (`mt5_trade.py:251-272`).
- **What `mt5_trade.py` covers**: market order `_place` (`mt5_trade.py:124-170`, `TRADE_ACTION_DEAL`, magic, comment, deviation, SL/TP, filling type), single close `_close_one` (`:173-205`, refuses a magic mismatch when scoped `:286-288`), `close_all` (`:291-303`), and deal history for our magic (`_history`, `:230-246`). It does **not** implement pending order placement, SL/TP modification, or partial close: the dispatcher `handle` (`:249-304`) exposes only `snapshot`, `place_order`, `history`, `close_position`, `close_all`.
- **Mock/paper broker**: `PaperBroker` (`paper.py:47`) is a JSON-persisted simulated account with quote marks, SL/TP triggering, and risk-based sizing. The live broker accepts an injected `runner` (`live_broker.py:213`) which tests use as a mock MT5 runner.
- **Magic numbers**: `live.magic=20261224` (`config.json`); `_live_auto_magic` (`app.py:1105`); live-auto filters positions by magic; `_place` sends the magic (`mt5_trade.py:150`); `close_position` refuses a mismatched magic (`mt5_trade.py:287-288`); `close_all` filters by magic (`:299`); `_history` filters deals by magic (`:243`).
- **Order/position sync**: `_sync_live_performance` (`app.py:1327`) syncs live performance from snapshots and deal history (`LiveBroker.history`, `live_broker.py:332`). `LiveBroker.snapshot` caches for `live.snapshot_cache_ttl_sec` (3 s) with `positions()/orders()/quote()/history()` (read-only wrappers, `:264-340`). Sync is **state polling on demand / per tick**, not a broker event stream, and there is no ledger reconciliation engine. Outage handling is backoff (`live.backoff_base_sec=15`, `backoff_max_sec=300`).
- **Read-only vs executing**: all data paths are read-only. Executing paths are gated: `safety.live_execution_enabled=false` by default; LIVE mode needs the typed confirmation phrase (`set_mode`, `app.py:2052`); a session token is minted by `POST /api/live/arm` (`arm_live_execution`, `app.py:2127`); LIVE AUTO needs `POST /api/live/auto/arm` (`arm_live_auto`, `app.py:1602`). Every live attempt is appended to `live_audit.jsonl` through `LiveAuditLog` (`live_broker.py:46-84`).

### 2.10 Risk management (as implemented today)

| Gate / limit | Default | Enforced at | Independent of LLM? |
|---|---|---|---|
| Risk per trade (`max_risk_pct`, `hard_max_risk_pct`) | 0.5 % / 1.0 % | `risk.py:289-313` (council); `live_broker.py:106` (`evaluate_live_order`) | Yes — deterministic; LLM review can only add a veto (`risk.py:347-373`) |
| Maximum daily loss (`daily_loss_stop_pct`) | 3.0 % | `risk.py:173`; `evaluate_live_order`; circuit breaker `_check_live_circuit_breakers` (`app.py:1228`) | Yes |
| Maximum drawdown | not present for enforcement — only realized-paper statistics (`compute_drawdown`, `performance.py:32`) | — | **missing** |
| Maximum open positions (`max_positions`, `max_positions_per_symbol`) | 2 / 1 | `risk.py:177`; `evaluate_live_order`; `live_auto.py:306` | Yes |
| Maximum exposure (aggregate risk/volume) | not present | — | **missing** |
| Maximum spread (`max_spread_points`, per-symbol map) | 350 (BTC 1500) | `risk.py:175`; `evaluate_live_order` | Yes |
| Slippage protection | `deviation=20` points sent in order requests (`mt5_trade.py:149,187`); no post-fill slippage gate | broker-side only | **partial** |
| Margin protection (margin level / free margin check) | not present | — | **missing** |
| Duplicate-order protection | per-symbol position cap (`live_auto.py:306`); `order_retry_cooldown_sec=60` retry cooldown; no idempotency key | `app.py:1703` region | **partial**, rule-based |
| Emergency stop | LIVE circuit breaker persists `circuit_open` for the UTC day on daily loss / consecutive losses (`max_consecutive_losses=2`) / errors (`max_errors=5`) (`_trip_live_auto_circuit`, `app.py:1136`; `_check_live_circuit_breakers`, `app.py:1228`); manual disarm endpoints `/api/live/disarm`, `/api/live/auto/disarm`; no single global kill switch | `app.py` | Partial — circuit breaker yes, global kill switch **missing** |
| Broker-connection failure protection | snapshot errors count toward the error counter (`app.py:1228`); backoff; no persistent safe-lock beyond the day's circuit | `app.py`, `live_broker.py` | **partial** |

Position sizing: `loss_per_lot = sl_distance × (tick_value / tick_size)` (fallback `sl_distance × contract_size`, `risk.py:61-68`); `risk_amount = equity × risk_pct/100`; lot = step-rounded-down `risk_amount / loss_per_lot`, capped at `max_lot` (`risk.py:76-78`); if the lot is below `min_lot`, the minimum is used only when its loss stays within `hard_max_risk_pct` (`risk.py:79-87`); broker lot constraints from the snapshot override config minimums upward only (`risk.py:45-53`) — all in `risk.calc_lot`, `risk.py:28-107`. The live path repeats this with live equity and symbol metadata (`live_auto.size_live_volume`, `live_auto.py:209-289`). Limits live in `config.json` (`risk`, `live`, `risk_by_symbol`) and are exposed to the council through `risk_limits(symbol)` (`app.py:451`).

The deterministic gates cannot be bypassed by an LLM verdict: `apply_llm_risk_review` only adds vetoes (`risk.py:347-373`) and the live gates are pure functions. They *can* be bypassed through the HTTP API, because the browser page itself can POST manual live orders (see 2.11).

### 2.11 Execution, human permissions, tests

**Trade state machine today:** none. A PAPER order is written directly as an open position (`paper.py:193-265`); a LIVE order is a single `order_send` call returning an ad-hoc dict (`mt5_trade.py:165-170`). No state enum, no transitions, no idempotency key, no reconciliation after reconnect. Performance is tracked by ticket (`_sync_live_performance`, `app.py:1327`).

**Audit log:** `LiveAuditLog` (`live_broker.py:46-84`) is labelled append-only (`live_broker.py:47`), but `append` re-reads the whole file, appends a row, truncates to the last `max_rows` (1000) rows, and atomically replaces the file (`live_broker.py:54-81`). It is therefore editable and not tamper-evident. `MemoryStore` decisions are a bounded mutable JSON store.

**Human controls today (all reachable from the browser page):** `POST /api/council/run` (run council); `POST /api/auto` (enable/disable auto-cycle); `POST /api/mode` (PAPER/LIVE with `confirm_live`, `confirm_risk` and typed phrase); `POST /api/live/arm|disarm` (session token); `POST /api/live/order|close|close_all` (manual LIVE orders); `POST /api/paper/order|close|reset` (manual paper); `POST /api/config` (watched symbol/timeframe, limits); `POST /api/evolution/cycle|reflect`; `POST /api/live/auto/arm|disarm`. Two-step confirmation exists only for LIVE mode and arm tokens (typed phrase + confirm flags). There is **no Only View mode**, no role separation in the HTTP layer, and the page's script can POST every mutation above.

**Tests (not run by this audit; `trading_web/tests/`):** `test_phase2.py`, `test_phase3.py`, `test_phase4.py`, `test_phase4_followup.py`, `test_trading_web.py`. Coordinator baseline for this branch: `Ran 109 tests OK (skipped=2)` — reported, not re-run here. Top-level `tests/` targets `gold_trading_system`, not `trading_web`.

### 2.12 What works, what is simulated, duplication, bottlenecks

- **Works (real code):** council with FCC LLM calls and fail-closed WAIT; deterministic risk engine; paper broker; live MT5 read-only probe and gated live order/close; auto-cycle scheduler; evolution genome/reflect; journal/performance views; the SuperChart page (lightweight-charts 5.4.0, registry objects, activity feed, AI cursor, read-only viewer calls); the advisor backend (`/api/ask*` still served but no longer called by the page).
- **Simulated/demo:** `generate_demo_bars` demo candles (`market.py:53`), feed-fallback payloads (`market.py:284-305`), `PaperBroker` (`paper.py:47`), injected mock MT5 runners in tests. The UI labels the source via `source_label`.
- **Duplicated:** two risk engines (`onchart_bridge/risk.py` and `live_broker.evaluate_live_order` + `live_auto.evaluate_live_auto_entry`); two broker paths (`PaperBroker` and subprocess `mt5_trade.py`); two equity/performance computations (`performance.py` vs `_live_perf_summary`, `app.py:1475`); two config surfaces (`config.json` defaults vs per-symbol `risk_by_symbol`); vendored `onchart_bridge/` under `trading_web/` alongside the unmerged `onchart-agi` branch. Duplicate chart layers removed in Phase 6b D4: the registry (`/api/chart/objects`) is the only source of zones, marks, levels and signals drawn; the legacy `structure.py` zones/swings/events are no longer drawn (table in `PHASE6B_REPORT.md` D4).
- **Bottlenecks:** the UI polls `/api/state` over SSE at `stream.interval_sec=2` (default), and `get_state` (`app.py:2705`) assembles a large payload each time; each council cycle is a multi-LLM pipeline with a 90 s budget; MT5 is a subprocess per probe with a 2 s cache; lightweight-charts redraws the visible pane on every 2 s render of the full series set (no incremental updates); the page polls 4 endpoints every 2 s (`/api/state` via SSE, `/api/chart/objects`, `/api/chart/activity`, `/api/chart/viewport`, plus `/api/control/status`); all state is bounded JSON rewritten atomically; there is no event bus between broker, agent and chart.

### 2.13 Reusable assets outside this worktree

Sibling branches. The three `superchart-*` branches and `agi-webapp` fork from `56c819f` (`git merge-base` of each with `HEAD` is `56c819f`); `onchart-agi` and `onchart-agi-2` fork from `9c32186` and do not contain `trading_web/`. `git merge-base --is-ancestor <branch> HEAD` is false for each, so none is merged. Sizes are from `git diff --stat <merge-base> <branch>`.

| Branch | Commit | Changed files vs `56c819f` | Content |
|---|---|---|---|
| `superchart-phase4` | `d5dfa26` | 9 files, +4014 | `chart_registry.py` (764 lines), `agent_activity.py` (1122), `smc_detectors.py` (1096), `server.py` (+71), `app.py` (+80), `tests/test_phase4_chart_interaction.py` (654), vendored chart library |
| `superchart-phase5` | `eebb763` | 7 files, +7510 | `execution_engine.py` (3185), `trade_ledger.py` (1381), `risk_policy.py` (1283), `tests/test_phase5_execution.py` (1434), vendored chart library. `server.py`, `app.py`, `live_auto.py`, `live_broker.py`, `mt5_trade.py` and `onchart_bridge/risk.py` are not changed |
| `superchart-phase6` | `cacbb23` | cut from `agi-webapp` at `b539157` (three later `agi-webapp` commits `037e0b0`, `fbf72ba`, `7f202c2` are not in it); merges `faff72c` (phase 4) and `da5d585` (phase 5); 25 files, +12840 / −881 vs `56c819f` | **In progress** — the tip moved from `da5d585` to `cacbb23` during this audit (commit dated 2026-12-27). Adds `agent_loop.py@superchart-phase6` (385 lines; `AgentLoop.run_cycle`, `:77`, runs one council cycle as eleven ordered `LOOP_STAGE` events, loop states `RUNNING | PAUSED | EMERGENCY_STOP | SAFE_LOCK`, `:26`, persisted in `loop_state.json`, `:44`), `tests/test_phase6_loop_stages.py@superchart-phase6` (281 lines) and the committed `PHASE6A_REPORT.md@superchart-phase6` (34 lines; `:3` cut from `agi-webapp`, `:4` "no edits under `trading_web/static/*`; paper/simulated only; `live_trading_armed=False`", `:9-14` "Ran 155 tests … OK (skipped=2)" after the merge, `:19` "Not production ready (paper only)", `:26` 7 loop tests, `:29-31` "Ran 162 tests … OK (skipped=2)", `:34` a pre-existing `FileNotFoundError … decisions.jsonl.tmp` traceback observed in the suite). `app.py` on this branch imports `AgentLoop`, `AgentChartController` and `ChartObjectRegistry` (`app.py@superchart-phase6:20-22`) but not `execution_engine`, `trade_ledger` or `risk_policy`: the Phase 5 modules are merged as files, not wired. During the final check the tip advanced to `13e613e` (2026-12-27 04:30 +0700; still none of the three later `agi-webapp` commits in it): 5 files changed against `cacbb23`, +610 / −23 — `PHASE6A_REPORT.md` now 58 lines (`:38` "Not production ready (paper only)", `:39` every ANALYZE stage calls `AgentChartController.sync_market_analysis`, `:51` six tests in `tests/test_phase6_chart_analysis.py`, `:54-56` "Ran 168 tests … OK (skipped=2)", `:58` still no edit under `trading_web/static/*`), `agent_loop.py` 389, `agent_activity.py` 1347, `chart_registry.py` 789 and the new `tests/test_phase6_chart_analysis.py` (328 lines); `app.py` is unchanged and still imports none of the Phase 5 modules. Everything cited as `@superchart-phase6` in this document was read at `cacbb23`; the code added by `13e613e` was not audited beyond the report, the line counts and the import lines |
| `agi-webapp` | `7f202c2` | 13 files, +1104 / −1608 | `static/superchart.js` (377), `static/chart_model.js` (110), `static/app.js` (−1467 lines), `static/index.html`, `static/styles.css`, vendored lightweight-charts 5.4.0, `market.py` (+2), `onchart_bridge/indicators.py` (+38), `tests/test_chart_model.py` (71), `tests/test_chart_series.py` (60). `server.py` and `app.py` are not changed, so every existing POST route is still served on that branch |
| `onchart-agi` | `3271a4f` | 33 files, +6674 vs `9c32186` | `onchart_agi/` Expert Advisor + bridge package (below) |
| `onchart-agi-2` | `9eadca2` | 18 files, +6225 vs `9c32186` | `gold_trading_system/onchart/` Python package (bridge, engine, paper broker, mock, memory, prompts, risk, schema), `gold_trading_system/mql5/AGI_OnChart.mq5` (1903 lines), `skills/`, `tests/test_onchart.py` (770) (below) |

`onchart-agi` branch assets — knowledge sources only (read with `git show onchart-agi:<path>`; never merged):

- `onchart_agi/mql5/OnChartAGI.mq5@onchart-agi` (1447 lines): an MT5 Expert Advisor with an on-chart panel. It talks to a localhost bridge through MT5 `WebRequest` (`AGIBridge.mqh:87,105`; the URL must be whitelisted in the terminal), inputs `InpBridgeURL="http://127.0.0.1:8099"` (`OnChartAGI.mq5:19`), `InpMagic=20261224` (`:33`). It trades with the standard `CTrade` class (`:15,44`; buy/sell `:809-811`, close `:921-923`) and draws native MT5 chart objects (`OBJ_HLINE` `:1254`, `OBJ_TEXT` `:1272`, `OBJ_RECTANGLE` `:1293`, `OBJ_ARROW` `:1316`) with `OnChartEvent` handling (`:1103`). It is a reference for native-chart drawing and for the EA-side transport — an alternative to the browser viewer, not a part of the `trading_web` path.
- `onchart_agi/mql5/AGIJson.mqh` (510 lines), `AGIPanel.mqh` (667), `AGIBridge.mqh`: JSON, panel and HTTP helpers in MQL5.
- `onchart_agi/bridge/` on `onchart-agi`: `server.py` (`ThreadingHTTPServer`, default `127.0.0.1:8099`; `GET /api/v1/poll|feed|decision|skills` `:292-305`; `POST /api/v1/context|outcome|event` `:325-331`), `council.py`, `fcc_client.py`, `risk.py`, `memory.py`, `schema.py`, `skills_loader.py`, `indicators.py`, `config.py`, `config.json`. The worktree's `trading_web/onchart_bridge/` is a diverged copy of this package: `git diff --stat onchart-agi:onchart_agi/bridge HEAD:trading_web/onchart_bridge` shows changes in `council.py` (111 lines), `memory.py` (170), `fcc_client.py` (34), `risk.py` (15), `schema.py` (15), `__init__.py` (2), removal of `server.py` (389) and `config.json`, and an added `PROVENANCE.md`; `indicators.py`, `skills_loader.py` and `config.py` are identical.
- `onchart_agi/skills/*/SKILL.md` (5 skills, identical to `trading_web/skills/`), `onchart_agi/tests/test_bridge.py` (683 lines), `onchart_agi/scripts/live_smoke.py`, `onchart_agi/docs/` (`TRENDS_2026.md`, evidence files).
- `onchart_agi/README.md@onchart-agi`: on-chart MT5 control with a HUD, bridge on port 8099, FCC gateway on port 8082, default PAPER mode, LIVE behind double confirmation (`:3`), 46 unit tests (`:5`, reported), architecture (`:11-33`), cycle "202 Accepted + poll", deterministic risk, LLM review that can only add a veto, fail-closed WAIT (`:36-46`).

`onchart-agi-2` branch assets (`9eadca2`, 2026-12-24; read with `git show onchart-agi-2:<path>`; never merged) — a second, independent attempt at "the whole interface on the MT5 chart, no web dashboard" (`gold_trading_system/onchart/README.md@onchart-agi-2:3-8`):

- `gold_trading_system/mql5/AGI_OnChart.mq5@onchart-agi-2` (1903 lines): an Expert Advisor that draws a canvas HUD, trade overlays and control buttons on the native chart (`#include <Canvas/Canvas.mqh>` `:18`; `OBJ_BUTTON` `:1286`; overlays `OBJ_TREND` `:1448`, `OBJ_RECTANGLE` `:1472`, `OBJ_ARROW` `:1495`, `OBJ_TEXT` `:1513`) and reads a localhost bridge with `WebRequest` (`InpBridgeUrl="http://127.0.0.1:8787"` `:21`, GET `:1625`, POST `:1650`, timeout `InpTimeoutMs=1500` `:27`). Its header states it has no trade functions (`:11`, `:16`); the two occurrences of `OrderSend` in the file are those comments. The README reports a compile of "0 errors, 0 warnings" (`gold_trading_system/onchart/README.md@onchart-agi-2:112`, reported, not re-run).
- `gold_trading_system/onchart/bridge.py@onchart-agi-2` (426 lines): `ThreadingHTTPServer` (`:229`), default port 8787 (`:50`), `GET /`, `/health`, `/state`, `/skills`, `POST /action`, `/cycle` (`:295-330`); `engine.py` (774), `paper.py` (`PaperBroker`, 192), `risk.py` (325), `memory.py` (212), `prompts.py` (330), `schema.py` (282), `mock.py` (136), `fcc.py` (159), `market.py` (242); `tests/test_onchart.py` at the repository root on `onchart-agi-2` (770 lines; the on-chart README reports 35 tests, `gold_trading_system/onchart/README.md@onchart-agi-2:67`).
- Relevance: the most complete existing example of drawing agent state on the native MT5 chart (candidate for option "MT5 native chart" in Section 11). It is built around the opposite permission model — control buttons on the chart (`gold_trading_system/onchart/README.md@onchart-agi-2:176-177,225`) — so its drawing code is reusable, its control code is not.

**Shared-magic hazard (`onchart-agi`).** `20261224` is the magic of that EA (`OnChartAGI.mq5@onchart-agi:33`), the default of `trading_web` (`live_auto.py:20`, `config.json:148`, `trading_web/README.md:60,190`) and the phase 5 default (`trade_ledger.py@superchart-phase5:28`). Order comments differ (`OnChartAGI` vs `agi:<short_id>`). If the EA and `trading_web` ran on the same account, each would adopt the other's positions as its own. A dedicated magic per execution engine is required before any live use.

`C:\Users\khoa phan\orca\dca-bot` (README and top-level listing only): a separate directory, outside this repository, holding DCA/grid research on MT5 — at the time of listing 50 `bt_*_out/` backtest-output directories, 246 top-level `.py` scripts, 7 top-level `.mq5` files (`DCA_Runner_BT.mq5`, `HyperPyramid.mq5`, four `_probe_*` files and `_t_min.mq5`), `models/`, `research_tracks/trackA..G`, `staged_v10/`, `staged_v11/`, `ex5_lab/`, `laya_research/` and a copy of `onchart_agi/`. There is no top-level `README.md`; the status documents are `DCA_COMPLETION_STATUS.md`, `RESEARCH.md`, `PROTOCOL_V5.md`, `SUPERPROFIT_GATE.md`, `SELF_REFUTE.md`. `ea_port/README.txt` describes HyperPyramid EA v1.10, an anti-martingale pyramiding EA for high-volatility symbols with trailing stops, a daily loss guard, a volatility filter and spread protection (`ea_port/README.txt:7-11,38-43`); `laya_research/README.md` describes an offline batch label-calibration proof that uses placeholder scores (`laya_research/README.md:1-14`). This repository refers to that directory as the holder of the Exness M1/M5/M15 historical-bar cache and of a separate MT5 sandbox terminal used for Strategy Tester runs (`docs/RESEARCH_DOSSIER.md:55`, `UNIFIED_TRADING_AGENT_ARCHITECTURE.md:105`, `OPERATIONS_GUIDE.md:26`, `config/trial_config.json:22`). Reusable value for this project: historical bar data for a research engine and MQL5 experience on pyramiding and daily guards; no code is shared.

`C:\Users\khoa phan\repos\free-claude-code` (README and top-level listing only): a clone of the FCC gateway project (upstream `Alishahryar1/free-claude-code`, `README.md:13`) — a local gateway through which coding agents (Claude Code, Codex, Pi) use free, paid or local model providers selected in an Admin UI, with per-agent model routing and local token-saving features (`README.md:24-29`). Top level includes `main_index.js` (5,552,760 bytes), `src/`, `tests/`, `scripts/`, `smoke/`, `docs/`, `ARCHITECTURE.md`, `TEST_INFRA.md`, `AGENTS.md`/`CLAUDE.md`. It is the LLM access layer under the agent stack: `trading_web/onchart_bridge/fcc_client.py` defaults to `http://127.0.0.1:8082` (`fcc_client.py:1,73`) and the `onchart-agi` bridge names the same gateway (`onchart_agi/README.md@onchart-agi:30`). Its availability and rate limits therefore bound council latency and reliability (2.12). The `.env` file in that directory was not opened.

## 3. Target architecture — components, responsibilities, reuse/new status

The target architecture follows the owner's six components (`owner_master_prompt.md:214-298`). Each subsection names what already exists in the `superchart-arch` worktree, what exists on a sibling branch (not merged), what is in progress, and what is not started. "Not merged" means that the branch commit is contained neither in `superchart-arch` (`56c819f`) nor in `master` (`9c32186`, the only non-feature branch of this repository, which has no remote); `git merge-base --is-ancestor` answers no for every sibling branch named here. Inside the sibling set, `superchart-phase6` does contain the phase 4 and phase 5 commits (`faff72c`, `da5d585`).

| Component | Target responsibility | Status in this worktree and siblings |
|---|---|---|
| SuperChart / Visual Engine | Render candles, indicators, annotations, entry/SL/TP, positions, agent activity, live PnL; sync state live | Partly existing canvas chart (`trading_web/static/app.js:636-1112`); renderer with lightweight-charts **finished on branch `agi-webapp` (commit `7f202c2`, not merged)**; chart-object model **finished on branch `superchart-phase4`**; viewport-follow behaviour by the viewer not yet implemented |
| AGI Agent Core | Observe, analyse, detect structure, form hypotheses, decide, manage strategy, self-evaluate, improve | Existing council + evolution loop (`council.py`, `evolution.py`); staged loop module `agent_loop.py@superchart-phase6` **in progress on `superchart-phase6`** (`cacbb23`: one council cycle run as eleven ordered `LOOP_STAGE` events published as chart activity, paper only — `PHASE6A_REPORT.md@superchart-phase6:19-26`; not merged) |
| Strategy Research Engine | Create strategies/indicators; backtest, forward, OOS, walk-forward; drawdown, profit factor, R/R, overfit detection; strategy versioning | **Not started** for `trading_web`; reusable material exists in `gold_trading_system/` (`backtest_engine.py`, `overfit_verifier.py`, `robustness_gates.py`, `strategy_incubator.py`) — separate package, not imported by `trading_web` |
| Market Data Engine | Tick data, OHLC, volume, spread, timeframes, sessions, real-time and historical | Existing `MarketService` (`market.py:95`) with MT5 probe + feed fallback + demo; no tick history, no multi-timeframe precompute, no session model |
| Risk Management Engine | Independent of AI: 11 gates | Existing partial gate set (`onchart_bridge/risk.py:110`, `live_broker.py:106`); full 11-gate `IndependentRiskPolicy` + dynamic `SymbolSpec` **finished and tested on branch `superchart-phase5` (commit `eebb763`, not merged)** |
| Broker Execution Engine | Submit, receive result, manage positions, modify, cancel, sync account, reconcile | Existing thin `LiveBroker`/`mt5_trade.py`; full `ExecutionEngine` (8 operations, paper and scoped-MT5 adapters, idempotency, reconciliation) **finished and tested on branch `superchart-phase5`, not merged**; merged into `superchart-phase6` as files (`da5d585`) but **not wired there** — `app.py@superchart-phase6:20-30` imports none of `execution_engine`, `trade_ledger`, `risk_policy` |

### 3.1 SuperChart / Visual Engine

- **Reused from this worktree:** static page served by `TradingWebServer` (`server.py:132-140`); SSE state stream (`server.py:144,362-419`); `/api/state`, `/api/candles`, `/api/structure` payloads; structure overlays in `structure.py`; write-free rendering functions in `app.js`.
- **Finished on branch `agi-webapp` (not merged):** vendored lightweight-charts 5.4.0 standalone build (`trading_web/static/vendor/lightweight-charts/lightweight-charts.standalone.production.js@agi-webapp`, loaded at `trading_web/static/index.html@agi-webapp:338`), renderer `trading_web/static/superchart.js@agi-webapp` (chart created with `LWC.createChart` at `superchart.js@agi-webapp:17`), model helper `chart_model.js@agi-webapp`; view-only page commit `fbf72ba` removes manual trading controls. Backend series additions `rsi14_series`/`atr14_series` (`market.py@agi-webapp:370-371`) and `indicators.py` `rsi_series`/`atr_series` (`rsi_series` at `indicators.py@agi-webapp:87`, `atr_series` at `indicators.py@agi-webapp:111`). State in that branch's tree: renderer does not yet call `/api/chart/*` endpoints (grep in `superchart.js`/`app.js` for `api/chart` finds none), so object/activity overlays are not wired yet.
- **Finished on branch `superchart-phase4` (not merged):** `chart_registry.py` (registry + lifecycle), `agent_activity.py` (`AgentViewportState`, `AgentActivityFeed`), chart GET endpoints (`server.py@superchart-phase4:284-314`).
- **New in target:** viewer-navigation detection so agent viewport commands apply only while the viewer is not navigating; an explicit `SIMULATED`/`PAPER`/`LIVE` provenance badge on every drawn object; the Only View UI layer is provided on `agi-webapp` (`fbf72ba`) and needs its backend pair.

### 3.2 AGI Agent Core

- **Reused:** `onchart_bridge/council.py` (`run_council`), `fcc_client.py`, `schema.py`, `memory.py`, `skills_loader.py`, `advisor.py`, `evolution.py`, `_auto_tick` scheduler (`app.py:2370`), `_process_verdict` (`app.py:1027`), `_process_live_auto_verdict` (`app.py:1703`).
- **Finished on branch `superchart-phase4`:** `AgentChartController` (`agent_activity.py:311`) — the agent-side API that draws, updates and deletes objects; `set_symbol`, `set_timeframe`, `zoom_to_range`, `pan_to_price_zone`, `draw_horizontal_line`, `draw_trendline`, `draw_price_zone`, `mark_fvg`, `mark_order_block`, `mark_liquidity_zone`, `mark_entry_sl_tp`, `update_object`, `delete_object`, `notify_order_submitted`, `notify_sl_tp_modified`, `notify_position_closed`, `sync_market_analysis`.
- **Finished on branch `superchart-phase4`:** `smc_detectors.py` — deterministic FVG, order block, liquidity, S/R, MTF confluence detectors (`detect_fvgs:51`, `detect_order_blocks:166`, `detect_liquidity:380`, `detect_support_resistance:582`, `analyze_timeframe_smc:899`, `analyze_mtf_confluence:946`); the docstring of `analyze_timeframe_smc` names closed candles as its input (`:904`), and the detectors themselves read the last bar they are given (`bars[-1]`, `:393`) without dropping one.
- **In progress on branch `superchart-phase6`** (`cacbb23`): the OBSERVE → ANALYZE → FORM_HYPOTHESIS → VALIDATE → RISK_CHECK → EXECUTE → MONITOR → ADAPT → CLOSE → EVALUATE → LEARN loop (`LOOP_STAGES`, `agent_loop.py@superchart-phase6:21-24`), plus a protected control plane (`owner_master_prompt.md:528-546`). Committed so far: the two merges `faff72c` (phase 4) and `da5d585` (phase 5), `agent_loop.py@superchart-phase6` (385 lines) with `tests/test_phase6_loop_stages.py@superchart-phase6` (281 lines), and `PHASE6A_REPORT.md@superchart-phase6` (34 lines). The report's own status is "Implemented / Tested / Simulated / Connected. Not production ready (paper only)" (`PHASE6A_REPORT.md@superchart-phase6:19`) and "no edits under `trading_web/static/*`" (`:4`). Not done on that branch: wiring of the Phase 5 `ExecutionEngine`/`TradeLedger`/`risk_policy` (none imported by `app.py@superchart-phase6:20-30` or `agent_loop.py@superchart-phase6:18-19`), and any front-end consumption of the chart registry (`superchart.js@superchart-phase6` has no `/api/chart`, `LOOP_STAGE` or `activity` reference). A later commit on that branch, `13e613e`, adds analysis objects written from every ANALYZE stage with `tests/test_phase6_chart_analysis.py`; six tests and a 168-test run are its report's own statements (`PHASE6A_REPORT.md` at `13e613e`, `:39`, `:51`, `:54-56`). That code was not audited here, and the two "not done" items above are unchanged at `13e613e`.
- **New:** continuous multi-symbol/multi-timeframe observation; position management calls (`modify_sl_tp`, `partial_close_position`, `cancel_pending_order`) reached from the loop; research hand-off (see 3.3).

### 3.3 Strategy Research Engine

**Not started** as a `trading_web` component. The owner requires strategy creation, indicator development, backtesting, forward testing, out-of-sample testing, walk-forward analysis, drawdown/profit-factor/R:R evaluation, overfitting detection and strategy versioning (`owner_master_prompt.md:240-253`).

- **Reuse candidates (`gold_trading_system/`):** `backtest_engine.py`, `overfit_verifier.py`, `robustness_gates.py`, `strategy_incubator.py`, `trade_reflector.py`, `self_improving_coordinator.py`, `data_engine.py`, `strategies.py` — separate package; no imports from `trading_web` (see 2.1).
- **Reuse candidates (`evolution.py`):** genome, bounded mutation and replay scoring (`evolution.py:452,728`) can supply candidate scoring inside a research pipeline, but the current replay is only over stored closed outcomes, not over bars.
- **New:** a walk-forward harness over historical bars; a versioned strategy registry (id, version, parameters, dataset window, metrics); overfitting checks (out-of-sample split, parameter stability, deflated metrics); a promotion path from research to the live loop that goes through the independent risk policy.

### 3.4 Market Data Engine

- **Reused:** `market.py` `MarketService` source ordering; `mt5_probe.py` read-only bars/quotes; `indicators.py`/`structure.py` feature and structure computation.
- **Finished on branch `agi-webapp` (not merged):** `rsi14_series` and `atr14_series` series in `market.py@agi-webapp:370-371` and `onchart_bridge/indicators.py` `rsi_series`/`atr_series` (`indicators.py@agi-webapp:87,111`) so the renderer can draw indicator panes.
- **New:** tick history storage (owner requirement); session calendar (sessions not modelled today; `smc_detectors._utc_session_key` uses UTC day/session keys, `smc_detectors.py@superchart-phase4:301`); multi-timeframe bar fetch + precomputation for all configured timeframes; a push-style stream rather than 2 s polling; staleness and gap detection per symbol; data lineage tags (`SIMULATED` vs broker source).

### 3.5 Risk Management Engine (independent of AI)

- **Reused:** `onchart_bridge/risk.py` `evaluate_risk` and `calc_lot` (council path), `live_broker.evaluate_live_order` (manual/live path), `live_auto.evaluate_live_auto_entry` (live auto path), circuit breaker state (`app.py:1136,1228`).
- **Finished on branch `superchart-phase5` (not merged):** `risk_policy.py`:
  - `SymbolSpec` (`risk_policy.py:74`) and `SymbolSpecResolver` (`:134`) — resolves digits, point, tick size, tick value, contract size, volume min/step/max, spread, session open (plus profit currency, trade mode and filling mode) from broker metadata; config fallback is explicitly tagged `spec_source="SIMULATED_CONFIG"` (module docstring, `:8`).
  - `IndependentRiskPolicy` (`:455`) with `evaluate(...)` (`:689`) and the 11 numbered gates (see Section 8), `activate_emergency_stop` (`:486`), `trip_circuit_breaker` (`:496`), `register_idempotency_key` (`:506`), `evaluate_symbol_freshness` (`:513`), `calculate_deterministic_lot` (`:612`).
  - No LLM import in the module: its docstring declares it independent of any AI/LLM module (`:3`); its imports are standard-library modules plus `.trade_ledger` (`:25-42`).
- **New:** wire the policy into every submission path (including the existing manual/API paths once those are removed or moved to the control plane); persistent emergency-stop state exposed to the loop; margin check against broker account data; global exposure accounting.

### 3.6 Broker Execution Engine

- **Reused:** `live_broker.py` subprocess runner and snapshot cache; `mt5_probe.py` (read-only); `mt5_trade.py` order/close scripts as the underlying MT5 calls.
- **Finished on branch `superchart-phase5` (not merged):** `execution_engine.py`:
  - `BrokerExecutionAdapter` abstract interface (`:199`): `snapshot`, `deal_history`, `resolve_symbol_spec`, `submit_market_order`, `submit_pending_order`, `modify_sl_tp`, `partial_close_position`, `close_position`, `cancel_pending_order`, `list_open_positions`, `list_pending_orders`.
  - `PaperSimulatedBrokerAdapter` (`:312`) — quote/bar fill engine with market/pending orders, partial fills, SL/TP triggers, partial close, SL/TP modify, pending cancel, and fault-injection hooks `simulate_reject`, `simulate_disconnect`, `simulate_timeout_after_accept`, `simulate_timeout_before_accept`, `simulate_partial_fill` (`:358-363`); `source_mode` must be `"SIMULATED"` or `"PAPER"` (`:329-332`).
  - `MT5ReadAndScopedAdapter` (`:1214`) — scoped strictly to `magic == 20261224`; `live_trading_armed` default false (`:1262`), `arm_live_trading(gate)` requires `ProtectedOperationsLiveGate` (`:123-140`: `allow_live_arming`, `confirm_live`, `confirm_risk`, `operator_id`, phrase `XAC NHAN LIVE`); comment tag `agi:<short_order_id>` through `make_agi_comment`/`parse_agi_comment` (`:85-107`); read-only by default until armed.
  - `ExecutionEngine` (`:1693`) — `submit_market_order` (`:1730`), `submit_pending_order` (`:1775`), `_submit_order_common` (`:1817`), `modify_sl_tp` (`:2166`), `partial_close_position` (`:2263`), `close_position` (`:2366`), `cancel_pending_order` (`:2488`), `list_open_positions` (`:2594`), `list_pending_orders` (`:2597`), `reconcile_with_broker` (`:2601`), `is_safe_locked` (`:1721`).
- **Not started beyond the merge:** wiring `ExecutionEngine` and `TradeLedger` into `app.py`/`server.py`/the loop. The files are merged into `superchart-phase6` (`da5d585`), but neither `app.py@superchart-phase6` nor `agent_loop.py@superchart-phase6` imports them, at `cacbb23` or at the later tip `13e613e` (there the only files under `trading_web/` that name them are the three modules and their test); the Phase 5 report itself states integration into `app.py`/`server.py`/chart UI is "Not done — out of scope" (Phase 5 report line 38).
- **New:** pending-order and SL/TP-modify/partial-close support in the MT5 subprocess script (current `mt5_trade.py` exposes only snapshot/place/history/close-position/close-all, `mt5_trade.py:249-304`); broker event notification (polling today).

## 4. Chart rendering flow and Agent-to-chart flow (server-side chart-object registry)

### 4.1 Rendering flow

1. **Bars and indicators.** `MarketService` (`market.py:95`) serves candles through `GET /api/candles` (`server.py:185-194`) and the SSE state stream `/api/stream` (`server.py:144`); market structure comes from `GET /api/structure` (`server.py:147`). On `agi-webapp` the candle payload additionally carries `rsi14_series` and `atr14_series` (`market.py@agi-webapp:370-371`).
2. **Renderer.** This worktree draws on a 2D canvas (`app.js:636-1112`). On `agi-webapp` (finished, not merged) `trading_web/static/superchart.js@agi-webapp` creates a lightweight-charts 5.4.0 chart with `LWC.createChart` (`superchart.js@agi-webapp:17`), adds candle, EMA20, EMA50 (`:30-33`), volume (`:35`) and RSI (`:37`) series, attaches a price-pane overlay primitive (`:39`) and series markers (`:40`); `render` (`:61-113`) sets the series data (`:69-72`), updates the last bar in place (`:77-82`) and feeds the overlay with the ATR band and the structure zones/swings/events (`:100-106`). `ChartModel` (`chart_model.js@agi-webapp`) converts state into candles (`:26`), volume (`:31`), indicator lines (`:37`), ATR band (`:43`), positions (`:65`), pending orders (`:82`), plan (`:89`) and trade markers (`:98`); `renderTrades` (`superchart.js@agi-webapp:240-269`) draws plan, positions and pending orders from `/api/state` and colours PAPER and LIVE positions differently (`:259`). `index.html@agi-webapp:338-340` loads the library, `chart_model.js@agi-webapp` and `superchart.js@agi-webapp`.
3. **Agent objects (target, backend finished on `superchart-phase4`).** The renderer is to read `GET /api/chart/objects` (`server.py@superchart-phase4:284-292`), `GET /api/chart/activity` (`:293-310`) and `GET /api/chart/viewport` (`:311-314`), and also receives `state.chart_workspace` inside the `/api/state` payload (`app.py@superchart-phase4:2856`). Objects and activity are drawn as overlays; the browser never mutates them. Today no branch consumes these three endpoints from the front end (grep for `api/chart` in `superchart.js@agi-webapp`, `chart_model.js@agi-webapp` and `app.js@agi-webapp`, all at `7f202c2`, finds nothing), so this wiring is **not started**.

### 4.2 Chart-object registry (`chart_registry.py@superchart-phase4`; finished on branch `superchart-phase4`, commit `d5dfa26`, not merged)

`ChartObjectRegistry` (`chart_registry.py@superchart-phase4:185`) keeps objects in memory under a lock, bounded to `max_objects=500` (`:189`), and persists them as JSON to `chart_objects.json` (`:188-191`) through an atomic write in `_save_locked` (`:239-249`). An `OSError` during that write is swallowed (`:246-249`), so a failed persistence is silent. Each record (`:364-380`) has:

| Field | Meaning | Code |
|---|---|---|
| `id` | stable object id | `:365` |
| `dedup_key` | deduplication key inside (symbol, timeframe, kind) | `:366`, `:252-253` |
| `kind` | one of 12 kinds: `horizontal_line`, `trendline`, `price_zone`, `liquidity_zone`, `liquidity_sweep`, `fvg`, `order_block`, `support_resistance`, `bos_choch`, `entry_plan`, `signal_marker`, `focus_region` | `:22-35` |
| `symbol`, `timeframe` | instrument and timeframe scope | `:368-369` |
| `coords` | `{t0, t1, p0, p1, price}`, normalised per kind | `:126`, `:370` |
| `label`, `bias`, `probability` | text, `BULLISH`/`BEARISH`/`NEUTRAL`, value 0–1 | `:95`, `:117`, `:371-373` |
| `state` | `active`, `mitigated`, `expired`, `cancelled`, `consumed`; the last four are terminal | `:48-49` |
| `source` | agent id, strategy id, decision id, origin | `:166`, `:375` |
| `meta` | free-form data, e.g. entry plan side, lot, R:R, zones | `:376` |
| `created_at`, `updated_at`, `expires_at` | ISO timestamps; `expires_at` accepts epoch or bar time | `:352-359`, `:377-380` |

Notes:

- The required state set is `active`, `expired`, `cancelled`, `consumed`; the implementation adds `mitigated` (touched or invalidated by price) and uses it in the lifecycle rules (`_evaluate_lifecycle`, `:597`).
- `upsert_with_status` (`:383`) and `upsert` (`:410`) update an existing object in place when the `(symbol, timeframe, kind, dedup_key)` tuple matches, so repeated agent ticks do not duplicate drawings.
- `cancel` (`:459`), `delete` (`:466`), `list_objects` (`:482`) and `active_count` (`:508`) are the remaining operations; `reconcile_with_bars` (`:541`) applies expiry, mitigation and consumption against newly closed bars.
- `_prune_locked` (`:255-277`) evicts terminal objects oldest-first when the bound is exceeded and only then active ones.

### 4.3 Agent writing path (internal calls only; `agent_activity.py@superchart-phase4`)

`AgentChartController` (`agent_activity.py@superchart-phase4:311`) is the only writer to the registry and the feed (the only other reference to the registry object outside the module, `app.py@superchart-phase4:3346`, is a `list_objects` read):

- Drawing: `draw_horizontal_line` (`:480`), `draw_trendline` (`:512`), `draw_price_zone` (`:545`), `mark_fvg` (`:586`), `mark_order_block` (`:627`), `mark_liquidity_zone` (`:668`), `mark_entry_sl_tp` (`:714`; plan meta side, entry, SL, TP, size, lot, R:R, risk and reward distance, profit and loss zone `:746-759`).
- Editing: `update_object` (`:793`), `delete_object` (`:851`).
- Trade events: `notify_order_submitted` (`:857`), `notify_sl_tp_modified` (`:873`), `notify_position_closed` (`:901`).
- Analysis: `sync_market_analysis` (`:918`) runs the SMC and multi-timeframe detectors and upserts their output; `workspace_summary` (`:1114`) is what `/api/state` exposes (`app.py@superchart-phase4:2856`).
- Viewport: `AgentViewportState` (`:51`) persists `symbol`, `timeframe`, `visible_from_t`, `visible_to_t`, `focus_price_low`, `focus_price_high`, `bias` and `ai_cursor` `{t, price, action, label, updated_at}` (`:62-78`) to `chart_viewport.json` (`:55`); the commands are `set_symbol` (`:353`), `set_timeframe` (`:386`), `zoom_to_range` (`:410`), `pan_to_price_zone` (`:440`).
- Activity feed: `AgentActivityFeed` (`:197`) persists to `chart_activity.json` (`:200`) and emits bounded, sequence-numbered events with `seq`, `id`, `type`, symbol, timeframe, `label`, `price`, `t`, `object_id`, `bias`, `meta`, `created_at` (`emit` `:259-287`, fields `:269-282`). The 11 types are `OBSERVING_ZONE`, `SWITCHING_TIMEFRAME`, `ZOOMING_REGION`, `LIQUIDITY_SWEEP_DETECTED`, `MARKING_FVG`, `MARKING_ORDER_BLOCK`, `CALCULATING_ENTRY`, `SUBMITTING_ORDER`, `MODIFYING_SL_TP`, `CLOSING_POSITION`, `BIAS_CHANGED` (`:29-41`). Readers: `list_events` (`:289`), `latest` (`:302`), `latest_seq` (`:306`).

### 4.4 Read-only boundary for the browser

On `superchart-phase4`, `TradingWebServer` serves only `GET` under `/api/chart/*`. `_reject_chart_mutation` (`server.py@superchart-phase4:98-103`) answers HTTP 403 `only_view_enforced`; it is called from the `POST` dispatch for `/api/chart` and `/api/chart/...` (`:327-330`) and from `_handle_mutation_verb` for `PUT`, `PATCH` and `DELETE` (`:474-481`, rejection at `:478`).

### 4.5 Viewer-follows-agent viewport (target rule)

Target behaviour: the viewer's chart follows the agent's viewport commands (symbol, timeframe, zoom, region) unless the viewer is navigating. The server-side state and the commands exist (4.3). The renderer-side follow logic is **not started** on any branch. The only follow rule present is the bar-roll rule on `agi-webapp`: the latest bar is followed only when the viewer was at the right edge (`superchart.js@agi-webapp:87-92`). A viewer-navigation signal has to come from the charting library; the names `subscribeVisibleLogicalRangeChange`, `subscribeVisibleTimeRangeChange`, `subscribeCrosshairMove`, `subscribeClick`, `setVisibleLogicalRange`, `fitContent` and `scrollToRealTime` occur in the vendored 5.4.0 bundle (string search in `trading_web/static/vendor/lightweight-charts/lightweight-charts.standalone.production.js@agi-webapp`), but their semantics were not checked against official documentation in this audit (**UNVERIFIED**).

### 4.6 Data-flow diagram

```mermaid
flowchart LR
    subgraph Broker["Broker / MT5 — source of truth"]
        MT5["MT5 terminal"]
    end
    subgraph Data["Market Data Engine"]
        MP["mt5_probe.py — read-only"]
        MS["MarketService — market.py"]
    end
    subgraph Agent["AGI Agent Core"]
        CO["council.run_council + FCC LLM"]
        LOOP["Autonomous loop — phase 6, in progress"]
        DET["smc_detectors.py — phase 4, not merged"]
    end
    subgraph ChartServer["Chart plane — server side"]
        CTRL["AgentChartController — phase 4"]
        REG[("chart_objects.json")]
        ACT[("chart_activity.json + chart_viewport.json")]
    end
    subgraph Exec["Broker Execution Engine — phase 5, not merged"]
        RP["IndependentRiskPolicy"]
        EE["ExecutionEngine"]
        LED[("trade_ledger.jsonl — hash chain")]
        AD["MT5 adapter — magic scope"]
        PB["Paper adapter"]
    end
    subgraph Viewer["SuperChart viewer — Only View"]
        UI["lightweight-charts renderer — agi-webapp, not merged"]
    end

    MT5 --> MP --> MS
    MS --> CO --> LOOP
    MS --> DET --> LOOP
    LOOP -->|"internal calls"| CTRL --> REG
    CTRL --> ACT
    LOOP --> RP --> EE
    EE --> LED
    EE --> AD --> MT5
    EE --> PB
    MS -->|"GET /api/candles, /api/stream"| UI
    REG -->|"GET /api/chart/objects"| UI
    ACT -->|"GET /api/chart/activity, /api/chart/viewport"| UI
    LED -->|"chart_view via /api/state"| UI
```

The browser has no edge back to the registry, the feed, the ledger or the broker.

## 5. Trading execution flow, trade state machine and trade ledger

Status: the flow below is **Implemented** and **Tested** on `superchart-phase5` (`execution_engine.py@superchart-phase5`, `trade_ledger.py@superchart-phase5`, `risk_policy.py@superchart-phase5`, commit `eebb763`); executions in its tests run against `PaperSimulatedBrokerAdapter` (**Simulated**); the MT5 adapter is **Connected** read-only (see Section 12). It is not wired into `app.py`, the loop or the chart on any committed branch.

### 5.1 Submission sequence (`ExecutionEngine._submit_order_common`, `execution_engine.py@superchart-phase5:1817-2165`)

Entry points: `submit_market_order` (`:1730`) and `submit_pending_order` (`:1775`). Both take `idempotency_key`, `strategy_id`, `agent_id`, `decision_id`, `timeframe`, `bar_timestamp`, `features`.

| Step | What happens | Code |
|---|---|---|
| 0 | Idempotency guard: an `idempotency_key` already in the ledger is never re-sent. If that trade is still `ORDER_SUBMITTED`, the engine reconciles with the broker first and returns the stored outcome with `idempotent_replay=True` | `:1842-1868` |
| 1 | Forced broker snapshot; on failure the engine enters the safe state `BROKER_DISCONNECTED` and the evaluation continues with `broker_connected=False`, so Gate 11 rejects the attempt | `:1872-1877` |
| 2 | The trade is created in the ledger at `SIGNAL_DETECTED` (`trade_ledger.py@superchart-phase5:750,776`) and moved to `SIGNAL_VALIDATED` | `:1899-1922` |
| 3 | Independent risk evaluation with the 11 gates; any block reason moves the trade to `RISK_REJECTED` with `block_reasons` stored | `:1962-1993` |
| 4 | `RISK_APPROVED` with the resolved entry, SL, TP, approved volume and initial risk amount | `:1996-2006` |
| 5 | `ORDER_SUBMITTED`; the pending request `{action, order_type, comment, submitted_ts}` is stored on the trade so a later reconciliation knows what was sent | `:2007-2019` |
| 6 | Dispatch to the adapter with the deviation cap | `:2021-2049` |
| 7 | Timeout, disconnect or invalid adapter response: safe state entered, trade stays `ORDER_SUBMITTED`, `reconciliation_required=True`, no re-send | `:2053-2070` |
| 8 | Explicit broker rejection: `ORDER_REJECTED` with `broker_confirmed=True` and the error text | `:2073-2092` |
| 9 | Broker acceptance: `ORDER_ACCEPTED` with ticket; for market orders a partial fill is detected from the result status, retcode `10010` or a filled volume below the approved volume and moves the trade to `PARTIALLY_FILLED` | `:2094-2123` |

All of this runs under one `RLock` (`:1714`), so submissions are serialised per engine instance.

### 5.2 Trade state machine (`trade_ledger.py@superchart-phase5`)

`TradeStatus` (`:100-115`) defines the eleven states required by the owner plus two more, `RISK_REJECTED` and `ORDER_CANCELLED`. Terminal states: `RISK_REJECTED`, `ORDER_REJECTED`, `ORDER_CANCELLED`, `POSITION_CLOSED` (`:133-138`). Eight states are *broker-authoritative*: `ORDER_ACCEPTED`, `ORDER_REJECTED`, `ORDER_CANCELLED`, `PARTIALLY_FILLED`, `FILLED`, `POSITION_OPEN`, `POSITION_MODIFIED`, `POSITION_CLOSED` (`:140-149`). `TradeStateMachine.ALLOWED_TRANSITIONS` (`:164-188`) is the only transition table; `validate_transition` (`:196-217`) raises `BrokerConfirmationRequiredError` when the target is broker-authoritative and `broker_confirmed=True` was not passed (`:213-217`). This is the mechanism behind "the broker is the source of truth": no code path can mark a trade accepted, filled, open, modified or closed without asserting a broker event.

```mermaid
stateDiagram-v2
    [*] --> SIGNAL_DETECTED
    SIGNAL_DETECTED --> SIGNAL_VALIDATED
    SIGNAL_VALIDATED --> RISK_APPROVED
    SIGNAL_VALIDATED --> RISK_REJECTED
    RISK_APPROVED --> ORDER_SUBMITTED
    ORDER_SUBMITTED --> ORDER_ACCEPTED : broker_confirmed
    ORDER_SUBMITTED --> ORDER_REJECTED : broker_confirmed
    ORDER_ACCEPTED --> PARTIALLY_FILLED : broker_confirmed
    ORDER_ACCEPTED --> FILLED : broker_confirmed
    ORDER_ACCEPTED --> ORDER_CANCELLED : broker_confirmed
    ORDER_ACCEPTED --> ORDER_REJECTED : broker_confirmed
    PARTIALLY_FILLED --> PARTIALLY_FILLED : broker_confirmed
    PARTIALLY_FILLED --> FILLED : broker_confirmed
    PARTIALLY_FILLED --> POSITION_OPEN : broker_confirmed
    PARTIALLY_FILLED --> ORDER_CANCELLED : broker_confirmed
    FILLED --> POSITION_OPEN : broker_confirmed
    POSITION_OPEN --> POSITION_MODIFIED : broker_confirmed
    POSITION_OPEN --> POSITION_CLOSED : broker_confirmed
    POSITION_MODIFIED --> POSITION_MODIFIED : broker_confirmed
    POSITION_MODIFIED --> POSITION_CLOSED : broker_confirmed
    RISK_REJECTED --> [*]
    ORDER_REJECTED --> [*]
    ORDER_CANCELLED --> [*]
    POSITION_CLOSED --> [*]
```

What the chart shows: `compute_chart_visible_status` (`:220-244`) passes the four pre-submission states through, shows `ORDER_SUBMITTED` as `PENDING_BROKER_CONFIRMATION`, and otherwise shows the last broker-confirmed status. `TradeRecord.chart_view()` (`:327-368`) hides the broker ticket and filled volume until broker-confirmed and exposes `confirmed_sl`/`confirmed_tp` instead of requested values. This is the backend rule for owner Test 4 ("only after the broker confirms does the chart show the executed state").

### 5.3 Append-only trade ledger (`TradeLedger`, `trade_ledger.py@superchart-phase5:390`)

- **Storage.** `trade_ledger.jsonl` with SHA-256 hash chaining: each appended event carries `prev_hash` (`_append_event_locked` `:657`, `:676`), the hash function is at `:387`, and a head seal file `<path>.head` (`:402`, `_write_head_seal_locked` `:698`) records the chain head. `verify_chain` (`:433`) re-reads the file and reports a `prev_hash` mismatch with line number (`:495-501`). `_reload_from_disk` (`:555`) rebuilds state from the file.
- **Identity and idempotency.** `order_id` is the trade id; `idempotency_key` defaults to `idem_<order_id>` (`:763`), so the idempotency key is derived from the trade id but kept as a separate field. `create_trade` (`:729-820`) raises `TradeLedgerError` for a duplicate `order_id` or `idempotency_key` (`:761-765`) and appends `TRADE_CREATED` (`:814-819`).
- **Record fields.** `TradeRecord` (`:268-311`): `order_id`, `idempotency_key`, `broker_ticket`, `strategy_id`, `agent_id`, `decision_id`, `symbol`, `timestamps` (a map state → ISO time), `execution_status`, `order_type`, `entry`, `sl`, `tp`, `volume`, `actual_fill_price` — the fields the owner requires — plus `filled_volume`, `exit_price`, `realized_pnl`, `magic`, `source_mode`, `chart_visible_status`, `last_broker_confirmed_status`, `confirmed_sl`, `confirmed_tp`, `open_volume`, `unrealized_pnl`, `mark_price`, `initial_risk_amount`, `realized_pnl_r`, `bar_timestamp`, `block_reasons`, `reject_reason`, `exit_reason`, `pending_request`, `features`, `adopted_from_broker`, `transition_log`. `is_simulated` (`:318`) is derived from `source_mode`.
- **Transition writes.** `transition` (`:823`) validates the move (`:861-865`), never lets an unconfirmed SL/TP overwrite a confirmed one (`:882-900`) and books realized PnL only when `broker_confirmed` is set (`:927-933`).
- **Submitted-but-unknown trail.** `record_pending_intent` (`:994`) stores the request before dispatch; `clear_pending_intent` (`:1020`) removes it after a broker answer; `submitted_unconfirmed_trades` (`:1268`) lists what reconciliation has to resolve.
- **Queries used by risk and chart.** `get_by_idempotency_key` (`:1198`), `get_by_broker_ticket` (`:1206`), `find_by_short_order_id` (`:1216`), `open_positions` (`:1232`), `pending_orders` (`:1249`), `closed_trades` (`:1280`), `daily_realized_pnl` (`:1297`), `consecutive_loss_streak` (`:1307`), `equity_curve` (`:1320`), `compute_drawdown_metrics` (`:1325-1381`), `sync_unrealized_pnl` (`:1045`).
- **Defaults.** `DEFAULT_MAGIC = 20261224` (`:28`), order types (`:31-38`), source modes (`:42`).

### 5.4 Mutations on open trades and their idempotency

`modify_sl_tp` (`execution_engine.py@superchart-phase5:2166`), `partial_close_position` (`:2263`), `close_position` (`:2366`) and `cancel_pending_order` (`:2488`) each accept an idempotency key. The key is looked up in the in-memory dict `_mutation_idempotency` (`:1718`; checks at `:2176-2177`, `:2273-2274`, `:2375-2376`, `:2497-2498`) and no second broker call is made: when the stored outcome still requires reconciliation the engine first runs `reconcile_with_broker()` (`:2178-2179`), then returns a replay outcome built from the latest ledger state (`:2180-2187`; the same pattern in the other three methods, `:2273-2276`, `:2375-2378`, `:2497-2500`). Keys are stored at `:2231`, `:2260`, `:2332`, `:2363`, `:2436`, `:2485`, `:2554`, `:2591`. This cache is not persisted: after a process restart a repeated modify/close/cancel key is sent again. The order path does not have this weakness because its keys live in the ledger.

### 5.5 Execution sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant Loop as AGI loop
    participant Eng as ExecutionEngine
    participant Led as TradeLedger
    participant Risk as IndependentRiskPolicy
    participant Ad as Broker adapter
    participant M as MT5 / paper broker

    Loop->>Eng: submit_market_order(idempotency_key, strategy_id, agent_id, decision_id, sl, tp, ...)
    Eng->>Led: get_by_idempotency_key
    Led-->>Eng: none
    Eng->>Ad: snapshot(force=True)
    Ad-->>Eng: account, quotes, positions, orders
    Eng->>Led: create_trade + transition SIGNAL_VALIDATED
    Eng->>Risk: evaluate(account, positions, orders, quotes, spec, ledger)
    Risk-->>Eng: approved | block_reasons
    alt blocked
        Eng->>Led: transition RISK_REJECTED (block_reasons)
        Eng-->>Loop: ok=False, status RISK_REJECTED
    else approved
        Eng->>Led: transition RISK_APPROVED then ORDER_SUBMITTED (pending_request)
        Eng->>Ad: submit (comment agi:short_order_id, magic)
        Ad->>M: order_send
        M-->>Ad: retcode, order, deal, price
        alt timeout or disconnect
            Eng->>Eng: enter BROKER_DISCONNECTED safe state (no re-send)
            Eng-->>Loop: status ORDER_SUBMITTED, reconciliation_required=True
        else rejected
            Eng->>Led: transition ORDER_REJECTED (broker_confirmed)
            Eng-->>Loop: ok=False, status ORDER_REJECTED
        else accepted
            Eng->>Led: transition ORDER_ACCEPTED, PARTIALLY_FILLED or FILLED (broker_confirmed)
            Eng-->>Loop: ok=True, trade with broker_ticket and chart_view
        end
    end
    Note over Loop,Eng: chart reads chart_view; it never writes the trade
```

### 5.6 Gaps found in this flow (`execution_engine.py@superchart-phase5` unless stated otherwise)

- **Confirmed SL/TP on MT5 are the requested values until reconciliation.** On acceptance the engine takes `sl`/`tp` from the adapter result and falls back to the requested values (`:2097-2098`); the MT5 script's `place_order` result carries no `sl`/`tp` (`mt5_trade.py:165-170`). The broker's actual SL/TP reach the ledger only through reconciliation Step C (6.1). The script should return the resulting deal/position SL/TP, or the engine should not mark them confirmed before that sync.
- **Mutation idempotency is in memory only** (5.4).
- **Pending-order, modify, partial-close and cancel actions are not implemented in the MT5 script**: the MT5 adapter sends `place_order` (`:1553`), `place_pending_order` (`:1582`), `modify_sl_tp` (`:1611`), `partial_close_position` (`:1637`), `close_position` (`:1662`) and `cancel_pending_order` (`:1685`), while `mt5_trade.py:249-304` answers `unknown action` (`:304`) for anything but `snapshot`, `place_order`, `history`, `close_position`, `close_all`. On MT5, owner Tests 5 and 6 (position management, closing by the agent) can therefore run today only with the paper adapter; a plain close is the one mutation the script supports.
- **The comment tag depends on broker behaviour.** Matching uses `agi:<short_order_id>` in the order comment (`make_agi_comment` `:85-90`, `parse_agi_comment` `:93-107`), truncated to 31 characters by the code and by `mt5_trade.py:130`. Whether the broker stores, alters or truncates comments is **UNVERIFIED** (not checked in official documentation). Ticket matching and magic scoping remain the primary keys; the comment is a secondary index.

## 6. Broker reconciliation

### 6.1 `reconcile_with_broker` (`execution_engine.py@superchart-phase5:2601-3185`)

**When it runs.** The method is called by its owner; the engine contains no scheduler thread or timer (no `threading.Thread`/`Timer` use in `execution_engine.py@superchart-phase5`). Today it is invoked from five places inside the engine: before an idempotent replay of an order that is still `ORDER_SUBMITTED` (`:1848`) and in each of the four mutation methods when the stored outcome of a repeated key still requires reconciliation (`:2179`, `:2276`, `:2378`, `:2500`). A periodic call and a call on reconnect are **not started** (they belong to the loop wiring of phase 6).

**Connection state.** The engine has one flag, `connection_state`. It is set to `BROKER_DISCONNECTED` by `_enter_disconnected_safe_state_locked` (`:1725-1727`), which is called on a failed snapshot before submission (`:1875`), on a submit/modify/close/cancel timeout or disconnect (`:2058`, `:2219`, `:2320`, `:2424`, `:2542`) and on a failed reconciliation snapshot (`:2620`). It is set back to `CONNECTED` only at the end of a successful reconciliation (`:3182`). While it is disconnected, submissions are blocked twice: `broker_connected` stays false (`:1877`) and Gate 11 `broker_connection_and_symbol_freshness` rejects with `broker_disconnected` (`risk_policy.py@superchart-phase5:780-824`; outcome flag at `execution_engine.py@superchart-phase5:1991`). This is the "disconnect → safe state, no new orders" rule; `is_safe_locked` (`:1721-1723`) exposes the state.

**Steps.**

| Step | What happens | Code |
|---|---|---|
| 0 | Forced snapshot. If it fails or reports `disconnected`, the engine enters the safe state and returns `ok=False` without changing any trade (docstring: "UNKNOWN != ABSENT") | `:2617-2625` |
| 1 | Deal history is requested for our magic only; positions and orders from the snapshot are filtered to our magic | `:2627-2647` |
| 2 | Indexes are built by ticket and by the `agi:<short_id>` parsed from comments, for positions, orders and deals | `:2650-2676` |
| A | In-flight `ORDER_SUBMITTED` trades: matched by ticket or comment (`:2688-2690`). Found as an open position → `ORDER_ACCEPTED`, then `PARTIALLY_FILLED` or `FILLED` (`:2702-2731`). Found only through deals (already closed) → closed with exit reason `BROKER_RECONCILED_CLOSE` (`:2826-2831`). Not found anywhere → `ORDER_REJECTED`, reason `reconciled_absent_on_broker` (`:2833-2845`) | `:2682-2846` |
| B | Resting pending orders are synced with the broker's order list | `:2847` |
| C | Open positions are synced: volume, confirmed SL/TP, floating PnL, broker-side closes | `:2973` |
| D | Unknown positions and orders that carry our magic are adopted into the ledger | `:3129-3181` |
| End | `connection_state=CONNECTED`, `last_error=None`, `last_reconcile_ts=now`; a `ReconciliationReport` lists adopted, rejected and closed trade ids | `:3182-3185` |

**Adoption of an unknown position with our magic.** `TradeLedger.adopt_broker_position` (`trade_ledger.py@superchart-phase5:1079`) requires a broker ticket (`:1102`), uses the idempotency key `adopt_ticket_{magic}_{ticket}` so the same position is adopted once (`:1127`), starts at `ORDER_ACCEPTED` for a pending order and at `POSITION_OPEN` for a position (`:1117`), and records `strategy_id="reconciled_broker"`, `agent_id="broker_reconciler"` (`:1094-1095`) and `adopted_from_broker`. Positions with another magic are ignored (docstring `execution_engine.py@superchart-phase5:2612-2613`).

**Scope to our own trades.** Every write goes through `_verify_magic_arg` (`:1509`) and `_verify_owned_ticket` (`:1515-1534`), which re-reads a snapshot and refuses a ticket whose magic differs; listings filter by magic (`:1492`, `:1506`); the engine refuses an adapter with a different magic at construction (`:1707-1708`); `ExecutionEngine` requires a positive magic (`:1705-1706`).

**Submitted but unknown on MT5.** The request built by `mt5_trade.py` has no client order id field (`mt5_trade.py:141-154`: action, symbol, volume, type, price, sl, tp, deviation, magic, comment, type_time, type_filling). The engine therefore identifies its orders by `magic` plus the comment tag `agi:<short_order_id>` (`make_agi_comment`/`parse_agi_comment`, `execution_engine.py@superchart-phase5:85-107`) written before dispatch (`:2007-2019`) and read back from position, order and deal comments (`:2655`, `:2664`, `:2674`).

### 6.2 Reconciliation sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant T as Timer / reconnect — not started
    participant Eng as ExecutionEngine
    participant Ad as Broker adapter
    participant Led as TradeLedger
    participant M as MT5

    T->>Eng: reconcile_with_broker()
    Eng->>Ad: snapshot(force=True)
    Ad->>M: positions, orders, account
    alt snapshot failed or disconnected
        Eng->>Eng: connection_state = BROKER_DISCONNECTED (no new orders)
        Eng-->>T: ok=False, nothing changed
    else snapshot ok
        Eng->>Ad: deal_history(magic)
        Ad->>M: history deals for magic
        M-->>Ad: deals
        Ad-->>Eng: deals (ok) or empty (failed)
        loop each ORDER_SUBMITTED trade
            Eng->>Eng: match by ticket or comment agi:short_order_id
            alt found as position
                Eng->>Led: ORDER_ACCEPTED, PARTIALLY_FILLED or FILLED (broker_confirmed)
            else found in deals only
                Eng->>Led: accepted then POSITION_CLOSED (BROKER_RECONCILED_CLOSE)
            else not found
                Eng->>Led: ORDER_REJECTED (reconciled_absent_on_broker)
            end
        end
        Eng->>Led: sync pending orders, open positions, floating PnL
        Eng->>Led: adopt unknown positions/orders with our magic
        Eng->>Eng: connection_state = CONNECTED, last_reconcile_ts
        Eng-->>T: ReconciliationReport
    end
```

### 6.3 Gaps found in reconciliation (`execution_engine.py@superchart-phase5` unless stated otherwise)

- **A failed deal-history call is treated as "no deals".** When the history call fails, the deal list is empty (`:2634-2635`); an in-flight trade that was filled and already closed is then absent from positions and orders and is marked `ORDER_REJECTED` with `broker_confirmed=True` (`:2833-2845`). The ledger then holds a rejection instead of a closed trade. The same happens by design when the adapter is unarmed and no trade runner is injected: `deal_history` then returns an empty list with `read_only=True` (`:1452-1463`), so after a disarm or a restart the closing evidence is never read. Required fix: distinguish "history unavailable" from "no deal found" and leave such trades `ORDER_SUBMITTED` or flag them for manual resolution.
- **No periodic and no on-reconnect trigger** exists in the engine (6.1); both must be added with the loop, with a minimum interval because each reconciliation starts a subprocess probe (default timeout `mt5.probe_timeout_sec=10.0`, `:1255`; timeout answer `:1335`).
- **History is requested from the beginning of the account history** (`since_ts=0.0`, `:2627`) on every call; a time window is needed once the account has a long history.
- **Pending-order and SL/TP actions are not available in the MT5 script** (5.6), so Steps B and C can only correct the ledger; the agent cannot yet act on what they report through MT5.

## 7. Permission model — Only View

Owner requirement (`owner_master_prompt.md:180-210`): the agent has full rights to analyse, to operate SuperChart, to manage chart objects, to trade within granted limits and to manage positions; the human only views SuperChart, every agent action, all positions, trade history, account state, PnL and the research process (`:184-198`). The human may not create manual orders from SuperChart, drag the entry, edit SL or TP, delete agent-managed objects or interfere with the running strategy (`:200-206`). Only View "must be enforced in both frontend and backend" (`:208`), and emergency and risk operations must sit in a separately protected control plane, not in SuperChart (`:210`).

### 7.1 Three zones

| Zone | Actor | Allowed | Path |
|---|---|---|---|
| Viewer zone — SuperChart page | human observer | read candles, state, chart objects, activity, viewport, trade ledger views | HTTP `GET` only; the page issues no order, object or config write |
| Agent zone — internal | AGI loop and its modules | draw/update/delete chart objects, set viewport, submit and manage trades, reconcile | in-process calls only: `AgentChartController`, `ExecutionEngine` (no HTTP route exists for them) |
| Control plane — protected | operator | arm, disarm, mode, emergency stop, circuit-breaker reset | separate listener and process with its own authentication (target; today the same listener) |

### 7.2 Enforcement points

Frontend:

- `agi-webapp` commit `fbf72ba` ("view-only superchart page, manual trading controls removed") leaves two `POST` calls in the page: `/api/ask` (`app.js@agi-webapp:1334`) and `/api/config` for the viewer's symbol and timeframe (`:2020`). `superchart.js@agi-webapp` states its contract in its header, "Read-only: nothing here creates, edits or deletes an order, a position or an AGI object" (`:1-2`), and contains no `fetch` call at all; it renders data handed to it by `app.js` (`SuperChart.render`, `app.js@agi-webapp:524`).
- The page in this worktree (`app.js` at `56c819f`) still carries the manual controls: `/api/paper/order` (`:2863`, `:2880`), `/api/paper/close` (`:2895`), `/api/paper/reset` (`:2907`), `/api/live/order` (`:3184`), `/api/live/close` (`:3198`), `/api/mode` (`:3065`, `:3080`), `/api/live/arm` (`:3152`), `/api/live/disarm` (`:3164`), `/api/live/auto/arm|disarm` (`:2649`, `:3256`, `:3271`), `/api/auto` (`:2919`), `/api/live/close_all` (`:3210`), `/api/evolution/cycle` and `/api/evolution/reflect` (`:3223`, `:3239`). The only other `POST` calls in the file are `/api/ask` (`:2075`) and `/api/config` (`:2830`).

Backend:

- Chart objects: on `superchart-phase4` every non-`GET` request under `/api/chart` is refused with HTTP 403 `only_view_enforced` (`server.py@superchart-phase4:98-103`, `:327-330`, `:474-481`). The registry has no HTTP write route, so the viewer cannot create, edit or delete agent objects by design; SL/TP dragging cannot reach the ledger either, because the chart only reads `chart_view`.
- Trading: `MT5ReadAndScopedAdapter` is unarmed by default and answers `live_trading_not_armed` to any write (`execution_engine.py@superchart-phase5:1262`, `:1549-1550`); arming requires a `ProtectedOperationsLiveGate` with `allow_live_arming`, `confirm_live`, `confirm_risk`, `confirm_phrase` and `operator_id` (`:123-140`, phrase `XAC NHAN LIVE`; `arm_live_trading` `:1266-1274`, `disarm_live_trading` `:1276`).
- Emergency stop and circuit breaker: `activate_emergency_stop(reason)` (`risk_policy.py@superchart-phase5:486`), `clear_emergency_stop` (`:491`), `trip_circuit_breaker` (`:496`); Gate 10 blocks every order while either is set (`:826-849`).
- Two-step confirmation already exists in this worktree: `set_mode` requires `confirm_live`, `confirm_risk` and the confirm phrase for LIVE (`app.py:2056-2064`); `arm_live_execution` (`:2127`) requires the same three plus mode LIVE (`:2132-2141`) and issues an arm token with a TTL of 30–3600 s, default 600 (`_live_ttl` `:2083-2087`, `_live_session_armed` `:2080-2081`); `disarm_live_execution` (`:2153-2162`). Session arm, disarm and both rejections are appended to the live audit log (`live_audit.append`, `:2130`, `:2135`, `:2147`, `:2159`), and so is the broker result of an order, a close and a close-all (`:2232`, `:2256`, `:2280`).

### 7.3 Permission zones

```mermaid
flowchart TB
    subgraph Viewer["Viewer zone — Only View"]
        Browser["SuperChart page — lightweight-charts, no fetch to chart API"]
    end
    subgraph Server["trading_web server — one HTTP listener today"]
        GET["GET /api/state, /api/candles, /api/stream, /api/chart/*"]
        CFG["POST /api/config — rewrites watched symbol/timeframe (gap)"]
        CTRL["POST /api/mode, /api/live/arm, /api/live/disarm, /api/live/auto/* (control-plane actions)"]
        ORD["POST /api/live/order, /api/paper/* — still served (gap)"]
    end
    subgraph AgentPlane["Agent zone — in-process only"]
        LOOP["AGI loop"]
        AC["AgentChartController"]
        EE["ExecutionEngine + IndependentRiskPolicy + TradeLedger"]
    end
    subgraph ControlPlane["Protected control plane — target"]
        OP["arm / disarm / mode / emergency stop — operator authentication, two-step confirmation"]
    end

    Browser -->|"GET only"| GET
    Browser -.->|"today: viewer navigation"| CFG
    CTRL -.->|"to move"| OP
    ORD -.->|"to remove or move"| OP
    GET --> AC
    LOOP --> AC
    LOOP --> EE
    OP -->|"internal call"| EE
    Browser ---|"never"| AC
    Browser ---|"never"| EE
```

### 7.4 Gaps against the requirement

- **Backend enforcement of Only View is incomplete on every branch.** The `agi-webapp` commits after `56c819f` change static files, tests, the vendored chart library, `market.py` (2 lines) and `onchart_bridge/indicators.py` (38 lines), and no route file: `server.py` is identical to `56c819f` (13 files in `git diff --stat 56c819f agi-webapp`, none of them `server.py`), so `POST /api/live/order`, `/api/live/close`, `/api/live/close_all`, `/api/paper/order|close|reset`, `/api/mode`, `/api/live/arm|disarm` and `/api/auto` are still served (`server.py@agi-webapp:294-339`). Removing the buttons satisfies the frontend half of `owner_master_prompt.md:208` only.
- **No operator authentication on the HTTP listener.** `server.py` has no `Authorization`, `Bearer` or `api_key` handling (no match for `Authorization|Bearer|api_key` at `56c819f` or `d5dfa26`). The only credential it reads is the live arm token for the three live order routes (`payload["token"]`, else the `X-Live-Token` header, `server.py:312-315`), a TTL token that `arm_live_execution` issues to whoever posts the two confirmations (`app.py:2144`); the only network boundary is the default bind address `127.0.0.1` (`server.py:431`, `:474`).
- **Viewer navigation rewrites agent state.** `GET /api/state?symbol=…&timeframe=…` calls `update_config` (`server.py:176-184`) and `POST /api/config` does the same (`:324`); the view-only page still posts `/api/config` when the viewer changes symbol or timeframe (`app.js@agi-webapp:2020`). Under Only View the viewer's navigation must stay in the browser or use the pure reads that already exist (`GET /api/candles?symbol=&timeframe=`, `server.py:185-194`).
- **The control plane is not separate.** Arm, disarm, mode, auto and live-auto arm/disarm routes share the listener and the process with the viewer and with the order routes (`server.py:294-310`, `:346`, `:350`). Target: a second process with its own listener and an operator credential, keeping the existing two-step confirmation and arm TTL, and removing the manual order routes entirely.
- **Emergency stop has no UI on any branch.** `activate_emergency_stop` exists only as a method (`risk_policy.py@superchart-phase5:486`); on `superchart-phase5` and `superchart-phase6`, the only branches that contain the name, its single caller is a test (`tests/test_phase5_execution.py@superchart-phase5:1026`), and no `server.py` on any audited branch contains it.

## 8. Risk management — mapping of the 11 gates

The owner's Risk Management Engine is "independent of the AI" and covers eleven items (`owner_master_prompt.md:267-283`); "AI không được phép tự ý vượt qua các giới hạn này" (`:283`). Phase 5 numbers the gates in evaluation order, Gate 11 first (`evaluate`, `risk_policy.py@superchart-phase5:689-1283`); the table keeps the owner's order and gives the phase 5 gate number. Gate ranges cover the whole gate block from its `# ---- Gate N` comment to the next one; defaults are the fields of `RiskPolicyConfig` (`:329-355`). The status words **Implemented** and **Tested** in the last column are the Phase 5 report's own, not a result of this audit (Section 10, `PHASE5_REPORT.md:34-38`).

| # | Owner gate (`owner_master_prompt.md`) | This worktree (`56c819f`) | Branch `superchart-phase5` (`risk_policy.py@superchart-phase5`) | Status |
|---|---|---|---|---|
| 1 | Risk per Trade (`:271`) | Present, three times: requested risk capped at `max_risk_pct` and vetoed above `hard_max_risk_pct` (`onchart_bridge/risk.py:133-134`, `:293-296`, `:310-311`; lot sizing `calc_lot` `:28-96` using broker lot constraints); `live_broker.py:195-198`; `live_auto.py:239-241`, `:400-411` | Gate 1 `:854-957`; `calculate_deterministic_lot` `:612`; defaults 0.5 % and hard cap 1.0 % (`:332-333`) | Present today (duplicated); **Implemented**, **Tested** on branch |
| 2 | Maximum Daily Loss (`:272`) | Present: `daily_loss_stop` (`onchart_bridge/risk.py:135`, `:173`; `live_broker.py:164-168`, from start-of-day equity) | Gate 2 `:958-986` from ledger `daily_realized_pnl` (`trade_ledger.py@superchart-phase5:1297`); default 3.0 % (`:337`) | Present; **Implemented**, **Tested** on branch |
| 3 | Maximum Drawdown (`:273`) | **Missing**: drawdown is only reported as `max_drawdown_r` (`live_auto.py:161`, `:180`); no check | Gate 3 `:987-1018` from `compute_drawdown_metrics` (`trade_ledger.py@superchart-phase5:1325-1381`); default 8.0 % (`:338`) | **Missing** today; **Implemented**, **Tested** on branch |
| 4 | Maximum Open Positions (`:274`) | Present: `max_positions` (`onchart_bridge/risk.py:136`, `:177`; `live_broker.py:10-11`) | Gate 4 `:1019-1043`; `max_open_positions=2`, `max_positions_per_symbol=1`, pending orders counted (`:339-341`) | Present; **Implemented**, **Tested** on branch |
| 5 | Maximum Exposure (`:275`) | Partial: per-order volume cap only (`live_broker.py:142-149`); no total-exposure limit | Gate 5 `:1044-1100`; `max_total_volume=2.0`, `max_total_exposure_risk_pct=2.0` (`:342-343`) | **Partial** today; **Implemented**, **Tested** on branch |
| 6 | Maximum Spread (`:276`) | Present: `spread_filter` (`onchart_bridge/risk.py:137`, `:175`; `live_broker.py:152-156`, per-symbol override) | Gate 6 `:1101-1129`; default `max_spread_points=350.0` (`:344`) | Present; **Implemented**, **Tested** on branch |
| 7 | Slippage Protection (`:277`) | Partial: broker-side `deviation` in the order request only (`mt5_trade.py:149`, default 20 points); no pre-submit drift check (no occurrence of `slippage` in `risk.py`, `live_broker.py`, `live_auto.py`, `app.py`, `mt5_trade.py`, `mt5_probe.py`) | Gate 7 `:1130-1161`: drift of the current price from `expected_price` for market orders plus the deviation cap; default `max_slippage_points=25.0` (`:346`) | **Partial** today; **Implemented**, **Tested** on branch |
| 8 | Margin Protection (`:278`) | **Missing**: margin is only read into snapshots (`mt5_probe.py:81-82`, `mt5_trade.py:87-88`, `app.py:847`); no check | Gate 8 `:1162-1202`: required margin, free-margin utilisation, post-order margin level; defaults 150 % margin level, 80 % utilisation (`:347-348`) | **Missing** today; **Implemented**, **Tested** on branch |
| 9 | Duplicate Order Protection (`:279`) | **Missing**: no idempotency key on any order path (no occurrence of `idempot`/`duplicate` in the six files); the daily trade cap and the retry cooldown after a broker failure (`app.py:1870-1876`) are not duplicate protection | Gate 9 `:1203-1266`: seen or ledger idempotency key, repeated `decision_id`, same symbol/side/bar, in-flight `ORDER_SUBMITTED`; `register_idempotency_key` `:506`; engine guard (5.1) | **Missing** today; **Implemented**, **Tested** on branch (limitation 5.4) |
| 10 | Emergency Stop (`:280`) | Partial: live-auto circuit breaker state (`live_auto.py:45-68`, tripped from `app.py:1136`, `:1228`); disarm (`app.py:2153`); no operator kill switch (no occurrence of `kill_switch`/`emergency`) | Gate 10 `:826-853`; consecutive-loss trip (`:832-835`, default 3 at `:350`); `activate_emergency_stop` `:486`, `clear_emergency_stop` `:491`, `trip_circuit_breaker` `:496` | **Partial** today; **Implemented**, **Tested** on branch; no route on any branch (7.4) |
| 11 | Broker Connection Failure Protection (`:281`) | Partial: a failed broker call returns an error and retries wait for the cooldown (`app.py:1870-1876`); `stale_data` check (`live_auto.py:346`); snapshot failure reported as `ok=False` (`live_broker.py:264-276`); no persistent safe state, no reconciliation | Gate 11 `:780-825`: `broker_disconnected`, `stale_data`, `market_closed`, `symbol_not_whitelisted`; default `max_stale_bars=10.0` (`:351`); safe state (6.1) | **Partial** today; **Implemented**, **Tested** on branch; trigger wiring **not started** |

Summary: today 4 gates are present (1, 2, 4, 6), 4 are partial (5, 7, 10, 11) and 3 are missing (3, 8, 9). On `superchart-phase5` all eleven exist in one deterministic module; what is **not started** is the wiring of that module into the application and the loop (the existing three risk implementations are still the active ones on every branch).

Independence from AI (`risk_policy.py@superchart-phase5`): the module imports only `trade_ledger` from the package (`:34-42`) and documents itself as "100% deterministic and completely independent of any AI/LLM module" (`:1-24`). In the council path of this worktree the LLM risk review can add a veto and never remove one (`apply_llm_risk_review`, `onchart_bridge/risk.py:347`; docstring `:4-5`).

Symbol specification from the broker: `SymbolSpec` (`risk_policy.py@superchart-phase5:74`) and `SymbolSpecResolver.resolve` (`:177`) derive digits, point, tick size, tick value, contract size, volume min/step/max, spread and session-open from the broker quote (`:210-243`, `:272`, `:276-285`); a config fallback is tagged `spec_source="SIMULATED_CONFIG"` (`:55`, `:263-266`) and `RiskPolicyConfig` sets `require_live_broker_spec_in_live_mode=True`; the MT5 adapter resolves with `allow_config_fallback=False` (`execution_engine.py@superchart-phase5:1465-1478`). This meets the owner's rule not to hardcode digits, point, contract size, volume step, spread or sessions (`owner_master_prompt.md:297`). The broker metadata itself comes from `mt5.symbol_info` / `mt5.symbol_info_tick` (`mt5_probe.py:90`, `:94`).

## 9. Integration options

### 9.1 MT5 / Exness

The owner's constraint: keep MT5 integration possible, pilot on XAUUSD without hardcoded digits, point, contract size, volume step, spread or sessions; take the values from the broker and symbol specification (`owner_master_prompt.md:295-297`).

- **Python `MetaTrader5` package through subprocess scripts (current path).** `mt5_probe.py` is read-only (`initialize`, `terminal_info`, `account_info`, `symbol_info`, `symbol_info_tick`, `copy_rates_from_pos`, `positions_get`; never `order_send`, `mt5_probe.py:6-8`; import at `:46`). `mt5_trade.py` sends orders with `order_send` (`:155`, `:193`) and carries magic, comment and deviation in the request (`:141-154`). Each call is a separate process (`live_broker._default_runner`, `live_broker.py:229-251`; `execution_engine.py@superchart-phase5:1319`), so a crash or hang of the script cannot take the server down, but every broker read costs a process start plus `initialize` (timeout `probe_timeout_sec` 10 s, `config.json:167`). Phase 5 wraps this path with magic scoping, read-only-by-default behaviour and reconciliation (Sections 5 and 6).
- **Symbol specification from the broker.** Resolved per evaluation from the broker quote; config fallback is tagged `SIMULATED_CONFIG` and disabled for the MT5 adapter (Section 8).
- **What the official reference confirms (pages fetched on 2026-12-27).** `https://www.mql5.com/en/docs/python_metatrader5/mt5ordersend_py`: the `MqlTradeRequest` structure has the fields action, magic, order, symbol, volume, price, stoplimit, sl, tp, deviation, type, type_filling, type_time, expiration, comment, position, position_by, and no field for a client order identifier — the reason the engine carries its trade id in `comment` and scopes positions by `magic`. `https://www.mql5.com/en/docs/python_metatrader5`: the package's installation example targets Windows; the page does not state that other systems are unsupported (platform restriction beyond that example: UNVERIFIED).
- **In-terminal execution through an Expert Advisor (alternative, exists on `onchart-agi`).** The EA trades with `CTrade` (`OnChartAGI.mq5@onchart-agi:809-811`, `:921-923`) and exchanges JSON with a Python bridge over MT5 `WebRequest` (`AGIBridge.mqh@onchart-agi:87,105`), which requires the URL to be whitelisted in the terminal. No Python `MetaTrader5` dependency; in exchange it needs a compiled `.ex5` attached to a chart, an MQL5 build step and a second transport to secure.
- **Not checked in this audit (UNVERIFIED):** availability or terms of any other Exness interface (FIX, Manager API), and the minimum latency of either path — no latency measurement exists in the repository.

### 9.2 Charting library — lightweight-charts

- TradingView Lightweight Charts™ 5.4.0, standalone production build, vendored under `trading_web/static/vendor/lightweight-charts/` with `LICENSE@agi-webapp` (Apache License 2.0) and a `NOTICE@agi-webapp` that records version, source URL and SHA-256 (`trading_web/static/vendor/lightweight-charts/NOTICE@agi-webapp:7-15`). The same three files are on `superchart-phase4` and `superchart-phase5`. The SHA-256 recomputed in this audit from the vendored file equals the value in `NOTICE@agi-webapp` (`c46c8cf0…f48cbd`); whether the file equals the npm artefact was not checked (no download was made).
- Used by `superchart.js@agi-webapp`: one chart with candle, EMA, volume and RSI series (`:17-40`), a price-pane overlay primitive (`:125-135`), series markers and an in-place last-bar update (`:77-82`).
- What is missing for the target on top of this library: consumption of `/api/chart/*`, viewport follow with viewer-navigation detection, activity feed rendering, and a test that an object drawn by the agent is visible to a viewer within the refresh interval. Library capabilities needed for these were not checked against official documentation (4.5).
- Official documentation (`https://tradingview.github.io/lightweight-charts/docs`, fetched on 2026-12-27, page shows "Version: 5.4"): the library is client-side only; the build variants include a standalone production build; `lightweight-charts.standalone.production.js@agi-webapp` is that build, vendored and loaded by the viewer (`index.html@agi-webapp:338`); the licence requires the attribution notice from the `NOTICE@agi-webapp` file on a public page of the website or application. No visible attribution exists in `index.html@agi-webapp`; the only mention in the front-end code is a comment (`superchart.js@agi-webapp:1`). This matters once the viewer is reachable outside the local machine.
- Vendor dependency: low — permissive licence per the vendored `LICENSE@agi-webapp`, source pinned by vendoring, upgrade is a manual copy (`NOTICE@agi-webapp:17-19`).

### 9.3 LuxAlgo — to be filled from ongoing research; nothing here is confirmed

The owner asks for an evaluation of luxalgo.com (LuxAlgo Quant, LuxAlgo MCP Server, Vela, charting capabilities, AI assistant integration, backtest loops, indicator library, broker connections, officially published APIs) and of the MCP endpoint `https://mcp.luxalgo.com/mcp` (`owner_master_prompt.md:348-367`). The ten questions to answer from current documentation (`:369-380`):

1. Which tools does the MCP provide?
2. Which tool can act directly on a chart?
3. Which tool reads market data?
4. Which tool supports creating or editing indicators and strategies?
5. Can backtesting be run automatically?
6. Can it execute real trades?
7. Can it integrate the MT5/Exness broker?
8. Is there an official SDK or API to build a separate interface?
9. What are the account and subscription limits?
10. Can LuxAlgo be a part of the AGI trading architecture?

Owner constraints (`owner_master_prompt.md:382-390`): do not assume MCP functions that documentation has not confirmed; do not assume Vela can replace MT5 or expose trading control through an API; if LuxAlgo does not cover a component, find a suitable alternative; LuxAlgo is an integration candidate, not a required dependency; do not make the whole system depend on one vendor where independent adapters can be built.

Status in the repository: **not started** — no file outside `docs/` and Markdown at `56c819f` mentions LuxAlgo (`git grep -i luxalgo`), and this audit did not consult LuxAlgo documentation. Until the research is done, no LuxAlgo component appears in the target architecture.

### 9.4 LLM access

`fcc_client.py` speaks the Anthropic `/v1/messages` format to the local FCC gateway (`http://127.0.0.1:8082`, `fcc_client.py:1`, `:73`, health `:94`, model list `:111`, message `:157`); `config.json:48` sets the URL and `config.json:52` the council budget of 90 s. The gateway is the free-claude-code project (2.13). The agent core therefore depends on one local process and on upstream free-tier providers; model names are ordered lists per role in configuration (`config.json:54-72`: `analyst`, `judge`, `risk`; the `onchart-agi` bridge has the same three lists, `onchart_agi/bridge/config.json@onchart-agi:10-28`), and the client skips a model that tripped its breaker for a cooldown window (`fcc_client.py:3-4`).

### 9.5 Process topology

| Option | Description | Found today |
|---|---|---|
| A — one process, one listener | server, agent, broker adapter and chart registry in one process; viewer and control actions on one port | yes (`server.py:431`, routes `:141-353`) |
| B — viewer / agent / control plane | read-only viewer server; agent process with registry, ledger and execution; separate authenticated control process | not started; required by `owner_master_prompt.md:210` |

Option B keeps the Only View guarantee structural (the viewer process has no write code) at the cost of one more process boundary; the registry and the ledger already persist to files, so the viewer can read their JSON through the existing `GET` routes without a new data store.

## 10. Vertical slices and the owner's Tests 1–9

The owner's acceptance tests (`owner_master_prompt.md:554-596`): Test 1 Signal Detection — the agent detects a new signal and marks the price zone on SuperChart (`:554-556`); Test 2 Chart Manipulation — the agent changes timeframe and creates and updates annotations without user action (`:558-560`); Test 3 Trade Preparation — the agent computes Entry, SL, TP and position size and visualises them (`:562-564`); Test 4 Trade Execution — the order goes through the Execution Engine and the chart shows the executed state only after broker confirmation (`:566-568`); Test 5 Position Management — the agent adjusts SL/TP and syncs PnL (`:570-572`); Test 6 Closing — the agent closes the position and the chart follows the real result (`:574-576`); Test 7 Only View — the user cannot interfere through the SuperChart UI (`:578-580`); Test 8 Failure Recovery — broker disconnect, data loss or agent error leads to a safe state without duplicate trades (`:582-584`); Test 9 Visual Clarity — an observer reads analysis, watched zones, signal, trade, position PnL and trade management from the chart alone (`:586-596`).

Slices in build order. "Branch" means finished on a sibling branch and not merged.

| Slice | Scope | Reused | New work | Owner tests | Status |
|---|---|---|---|---|---|
| S1 Market data and base chart | candles, indicators, structure, state stream, source labelling | `market.py`, `indicators.py`, `structure.py`, SSE stream, lightweight-charts renderer (branch `agi-webapp`) | viewer navigation without server side effects (7.4); provenance badge for paper/demo data | 9, base of 1 | **Implemented** on `agi-webapp`; data path **Simulated** when MT5 is absent; MT5 reads **Connected** |
| S2 Chart-object registry, activity feed, overlay | registry, agent controller, activity feed, viewport state; overlay and feed in the renderer | `chart_registry.py@superchart-phase4`, `agent_activity.py@superchart-phase4`, `/api/chart/*` (branch `superchart-phase4`) | renderer consumption of `/api/chart/objects`, `/activity`, `/viewport`; viewport follow with viewer-navigation detection; activity panel | 2, 9, 1 (zone marking) | Backend **Implemented** on branch; its tests (`tests/test_phase4_chart_interaction.py@superchart-phase4`, 654 lines) have no separate run record — the records are the Phase 6a runs on the merged branch: 155 tests (`PHASE6A_REPORT.md@superchart-phase6:9-14`) and 162 tests (`:29-31`), reported, and 168 tests after the analysis deliverable (`PHASE6A_REPORT.md` at `13e613e`, `:54-56`); front-end part **not started** (`superchart.js@superchart-phase6` has no `/api/chart`, `LOOP_STAGE` or `activity` reference, at `cacbb23` and at `13e613e`) |
| S3 Signal detection and trade preparation | structure detectors → zones → entry plan with entry, SL, TP, size, R:R | `smc_detectors.py@superchart-phase4`, `mark_entry_sl_tp` (branch `superchart-phase4`); lot calculation of Section 8 | link plan object, `decision_id` and later the ledger trade id | 1, 3 | Detectors and plan object **Implemented** on branch (test record as for S2); linking **not started** |
| S4 Execution in paper | risk policy, execution engine, ledger, paper adapter; chart reads `chart_view` | `execution_engine.py@superchart-phase5`, `trade_ledger.py@superchart-phase5`, `risk_policy.py@superchart-phase5` (branch `superchart-phase5`) | wiring into the loop and `/api/state`; drawing of ledger trades on the chart (today `renderTrades` reads plan/positions from `/api/state`, `superchart.js@agi-webapp:240-269`) | 4 | **Implemented**, **Tested**, **Simulated** (paper) on branch; wiring **not started** beyond the merge into `superchart-phase6` (`da5d585`; not imported there at `cacbb23` or at `13e613e`) |
| S5 Position management | modify SL/TP, partial close, close; PnL sync; chart follows broker state | engine methods `modify_sl_tp`, `partial_close_position`, `close_position` (branch) | `modify_sl_tp`, `partial_close`, `cancel_pending_order` actions in `mt5_trade.py`; management rules in the loop | 5, 6 | Paper: **Implemented**, **Tested** on branch; MT5: **not started** |
| S6 Reconciliation and failure recovery | safe state, idempotency, reconciliation, fault injection | `reconcile_with_broker`; paper fault hooks `simulate_reject`, `simulate_disconnect`, `simulate_timeout_after_accept`, `simulate_partial_fill` (`execution_engine.py@superchart-phase5:359-363`; read at `:582`, `:740`, `:753`, `:849`, `:935`) | periodic and on-reconnect triggers; "history unavailable" handling (6.3); persisted mutation idempotency (5.4) | 8 | Engine part **Implemented**, **Tested**, **Simulated** on branch; triggers and fixes **not started** |
| S7 Only View and control plane | GET-only viewer; no manual order routes; separate authenticated control process; emergency-stop entry point | 403 guard for `/api/chart/*` (branch `superchart-phase4`); `ProtectedOperationsLiveGate`; two-step confirmation and arm TTL in `app.py:2052-2162`; live audit log | removal of manual order routes; viewer navigation without side effects; control-plane process; emergency-stop route | 7 | Front end **Implemented** on `agi-webapp`; backend **partial**; control plane **not started** |
| S8 Research engine and LuxAlgo evaluation | backtest/walk-forward harness, strategy registry, promotion path; LuxAlgo answers | `gold_trading_system/` packages and `evolution.py` as candidates (3.3) | everything else | 1 (signal quality) | **not started** |
| S9 Live activation ladder | MT5 read-only → MT5 armed smallest volume under the gate | `MT5ReadAndScopedAdapter`, `arm_live_trading` | operator credential, runbook, monitoring, fixes from 5.6 and 6.3 | 4, 5, 6 on MT5 | **Connected** (read-only verified by the Phase 5 report); live writes not armed |

Order rationale: S1–S4 produce the first visible end-to-end run (signal marked, order simulated, chart following the ledger); S5 and S6 make that run safe under failures; S7 becomes a precondition the moment any live path is wired, and its cheapest part — removing the manual order routes — should be done with S4, because the agent must be the only trader in the paper run too. S8 is independent and can run in parallel. S9 comes after S6.

## 11. Comparison of technical options

Criteria required by the owner (`owner_master_prompt.md:615-622`): execution capability, stability, latency, scalability, autonomy, operating cost, vendor dependency. Rule: no technology is chosen only because it is new or marketed as AI (`:624`). Four decision points follow; only options that exist in the repository, or the explicit absence of one, are listed. The words high / medium / low are this document's judgement for one criterion, tied to the cited evidence. The repository holds no latency, throughput or uptime measurement for any option; the latency rows therefore cite configuration timeouts and budgets and say "not measured".

### 11.1 Chart surface

- **A1 — hand-written Canvas 2D chart** (production code at `56c819f`): `drawChart()` (`app.js:636-1112`), crosshair (`app.js:1069-1171`), wheel and pointer handlers (`app.js:3441-3445`), equity and journal canvases (`app.js:1679-1688`, `:2246-2255`).
- **A2 — vendored lightweight-charts 5.4.0** (branch `agi-webapp`): candle, line and histogram series in three panes with the library's panes and stretch factors (`superchart.js@agi-webapp:29-44`), series markers (`:40`), an overlay primitive attached to the candle series (`:39`, `:125-135`), crosshair subscription (`:45`), in-place tail update (`:77-82`), visible-range control (`:85-94`), trade markers from plan, positions and pending orders (`:240-269`).
- **A3 — native MT5 chart drawn by an Expert Advisor** (branches `onchart-agi`, `onchart-agi-2`): chart objects `OBJ_HLINE`, `OBJ_TEXT`, `OBJ_RECTANGLE`, `OBJ_ARROW` (`OnChartAGI.mq5@onchart-agi:1254-1316`); canvas HUD, overlays `OBJ_TREND`, `OBJ_RECTANGLE`, `OBJ_ARROW`, `OBJ_TEXT` and `OBJ_BUTTON` controls (`AGI_OnChart.mq5@onchart-agi-2:1286`, `:1441-1513`).

| Criterion | A1 hand-written canvas | A2 lightweight-charts | A3 native MT5 chart |
|---|---|---|---|
| Execution capability | Candles, EMA, volume, crosshair and wheel zoom exist; there is no object model and no overlay layer — every element of Tests 1, 2, 3, 5, 6, 9 is new drawing code with its own hit-testing | The library supplies panes, axes, crosshair, zoom, markers and a primitive plug-in point that the renderer already uses; the agent object layer is new code written as primitives. Library semantics beyond the calls in `superchart.js@agi-webapp` were not verified against official documentation (4.5) | A complete example of HUD, zones and trade overlays exists; it lives inside the terminal and reaches no browser |
| Stability | No third-party code; behaviour changes only with own commits; own bug surface grows with every element | One pinned, hash-recorded file (`NOTICE@agi-webapp:7-15`); upgrades are manual copies (`:17-19`) | Runs inside the terminal process; needs a compiled `.ex5` attached to the chart; no automated test of any `.mq5` file exists on either branch (the tests cover the Python bridge) |
| Latency | Redraw on each state update over the stream (interval 2 s, `config.json:113`); not measured | Same transport; render is scheduled with `requestAnimationFrame` (`superchart.js@agi-webapp:50`, `:94`); not measured | Polls the bridge with `WebRequest`, timeout 1.5 s (`AGI_OnChart.mq5@onchart-agi-2:27`); not measured |
| Scalability | One page per viewer; each viewer holds one stream connection (`EventSource`, `app.js:278`) to a threaded stdlib server (`server.py:17`); no load test exists | Same as A1 (`app.js@agi-webapp:247`) | One EA per chart window; viewing requires access to that terminal |
| Autonomy | Agent data reaches the page only through `/api/state` and the stream; drawing of agent objects is not implemented | Same transport; the overlay primitive is the attachment point for agent objects | The EA creates, moves and deletes objects itself on every poll |
| Operating cost | No licence; development and maintenance cost for every element | No licence fee; attribution notice required (9.2) | The terminal must run with the chart open; a compile step per change |
| Vendor dependency | None | Low: Apache 2.0 file vendored, no runtime call to the vendor | Medium: MetaQuotes object model and compiler |
| Fit to Only View (Test 7) | Not as built: the page carries manual paper order inputs and buttons (`index.html:167-180`) | Fits on the front end: the manual controls were removed on `agi-webapp`; the backend part is open (7.4) | Does not fit as built: both EAs put control buttons on the chart (`onchart_agi/README.md@onchart-agi:14-15`; `gold_trading_system/onchart/README.md@onchart-agi-2:176-177,225`) |

### 11.2 Agent runtime

- **R1 — Python bridge with an LLM council through the local FCC gateway** (production code): `onchart_bridge/council.py`, `memory.py`, `skills_loader.py`, `fcc_client.py`, `evolution.py`; the same design in the `onchart-agi` bridge (`onchart_agi/README.md@onchart-agi:20-31`).
- **R2 — deterministic rules written in MQL5 inside the EA, no LLM**: not implemented anywhere; both EAs send context to the Python bridge and draw what it returns (`OnChartAGI.mq5@onchart-agi:404` reads bars for the context; `AGI_OnChart.mq5@onchart-agi-2:1625`, `:1650`).

| Criterion | R1 Python + LLM council | R2 MQL5 rules |
|---|---|---|
| Execution capability | Analysis, council vote, memory, skills, journal and evolution cycle exist (2.7) | Only what is coded; none of the analysis, memory or review functions |
| Stability | Depends on the local gateway and its upstream providers; `onchart-agi`'s README describes a JSON-schema check, fallback `WAIT` and a circuit breaker in the FCC client (`onchart_agi/README.md@onchart-agi:22-27`, reported). During this audit the coordinator recorded two interruptions of the upstream model service (a failed API stream, an exhausted provider quota) — a fact of the task session, not of the repository | No external service in the loop |
| Latency | Council budget 90 s per cycle (`config.json:52`); evolution cycle 1800 s (`:187`), reflection 14400 s (`:189`): the agent works in cycles of seconds to minutes, so it cannot stand in a per-tick execution path; orders are placed by deterministic code (Section 5) | Event-driven in the terminal; not measured |
| Scalability | One council per cycle and process; model quota is the ceiling | Bounded by the terminal |
| Autonomy | Wide: reasoning over skills and memory with a deterministic risk layer in front of the broker | Narrow: fixed rules |
| Operating cost | Local compute plus model quota; the configured model ids carry a free marker in their names (`config.json:54-72`) | Lowest |
| Vendor dependency | Medium: Anthropic message format through one local gateway; models are configuration | MetaQuotes only |

### 11.3 Broker access

- **B1 — Python `MetaTrader5` package through subprocess scripts** (production code `mt5_probe.py`, `mt5_trade.py`, `live_broker.py:229-251`; Phase 5 adapter `MT5ReadAndScopedAdapter`, `execution_engine.py@superchart-phase5:1214-1692`).
- **B2 — Expert Advisor trading with `CTrade`, fed over `WebRequest`** (`OnChartAGI.mq5@onchart-agi:15`, `:44`, buy/sell `:809-811`, close `:921-923`; `AGIBridge.mqh@onchart-agi:87-105`). The EA places market orders and closes; it contains no pending-order, modify, partial-close, cancel or `OrderSend` call (`git grep -E` for `ORDER_TYPE_.*(LIMIT|STOP)|OrderModify|PositionModify|OrderDelete|ClosePartial|OrderSend|PositionsClose` on that file: 0 hits); its only `*Delete` calls remove chart objects (`ObjectDelete`, `:179`, `:1245`). `AGI_OnChart.mq5@onchart-agi-2` does not trade (`:11`, `:16`).
- **B3 — a broker interface other than the MT5 terminal**: no code, not evaluated; availability and terms UNVERIFIED.

| Criterion | B1 Python `MetaTrader5` subprocess | B2 EA with `CTrade` |
|---|---|---|
| Execution capability | Snapshot (`execution_engine.py@superchart-phase5:1371`), deal history (`:1448`), symbol specification (`:1465`), market order (`:1536`), pending order (`:1565`), modify (`:1594`), partial close (`:1620`), close (`:1646`) and cancel (`:1670`) are methods of the Phase 5 adapter; the script `mt5_trade.py` at `56c819f` handles only `snapshot`, `place_order`, `history`, `close_position`, `close_all` (`mt5_trade.py:249-304`), so the pending-order, modify, partial-close and cancel actions are not started in the script (5.6) | Market entry and close only; no pending, modify or cancel in the EA |
| Stability | Each call is a separate process with a timeout (`probe_timeout_sec` 10 s, `config.json:167`); a hung call ends with the timeout; read path exercised against the real terminal, unarmed (Phase 5 report, `PHASE5_REPORT.md:23`) | The order call runs inside the terminal; its trigger depends on the HTTP bridge |
| Latency | Process start plus `initialize` on every call; not measured | In-process `order_send`; not measured |
| Scalability | The scripts address one terminal | One EA per chart window |
| Autonomy | Full lifecycle behind `arm_live_trading` and `ProtectedOperationsLiveGate` (`execution_engine.py@superchart-phase5:123-140`, `:1266-1274`); idempotency, ledger and reconciliation designed in (Sections 5 and 6) | Gating by chart buttons and bridge flags; deal history is read only to compute the PnL of a closed position (`OnChartAGI.mq5@onchart-agi:968-987`); no ledger reconciliation |
| Operating cost | A Windows host with a running, logged-in terminal and Python | The same, plus a compile step and a URL whitelist in the terminal |
| Vendor dependency | MetaQuotes terminal and `MetaTrader5` package; the broker is reached only through the terminal | MetaQuotes terminal only |

### 11.4 Process topology (9.5)

| Criterion | A — one process, one listener | B — viewer, agent, control plane |
|---|---|---|
| Execution capability | Exists (`server.py:141-353`) | Not started; every part exists as code that can be moved (GET routes, registry, ledger, arm/disarm) |
| Stability | One failure domain: a fault in the agent or broker code takes the viewer down with it | Three failure domains; the viewer keeps showing the last persisted registry and ledger state |
| Latency | In-process calls | One local hop between viewer and agent; not measured |
| Scalability | One process serves streams and trading | Viewer and agent scale separately |
| Autonomy | Unaffected | Unaffected |
| Operating cost | One process to run and watch | Two or three processes, plus an authentication secret for the control plane |
| Vendor dependency | None added | None added |
| Only View | Not structural: viewer and control share one listener (`server.py:294-310`, `:346`, `:350`) | Structural: the viewer process contains no write code — the form the owner requires (`owner_master_prompt.md:210`) |

### 11.5 Recommendation

- Chart surface **A2**: reuse the `agi-webapp` renderer and the phase 4 registry; write the agent object layer as primitives. A1 stays the production fallback until `agi-webapp` is merged. A3 is kept as knowledge for drawing on the native chart, not built into the first slices.
- Agent runtime **R1**: the existing council, skills and memory, with the rule that model output never reaches the broker directly — risk policy and execution engine are deterministic code (Section 8).
- Broker access **B1** after the Phase 5 adapter, because it keeps ledger, idempotency and reconciliation in one Python execution engine and needs no `.ex5` deployment. Preconditions: the gaps in 5.6 and 6.3, the missing `mt5_trade.py` actions, and a magic per execution engine (2.13).
- Topology **B**: required for Only View; the route removal in 7.4 is its first step.
- Per `owner_master_prompt.md:624`: each choice is the option with code already in the repository and the shortest distance to Tests 1–9; none is chosen for novelty. The LuxAlgo evaluation (9.3) may later add or replace chart or analysis components.

## 12. Status legend and current status

### 12.1 Legend

The owner requires that the five labels be kept strictly apart (`owner_master_prompt.md:649-654`) and forbids declaring completion on the strength of an illustrative interface (`:656`). The owner gives no definitions. The working definitions below are this document's; they follow the way the Phase 5 report already uses the labels (`PHASE5_REPORT.md:34-38`, `:42-44`).

| Label | Working definition |
|---|---|
| **Implemented** | Code for the component exists at the cited path and revision and does what the component description says when read. Says nothing about a test run or a live connection. |
| **Tested** | An automated test exercises the code and a run was recorded as passing at the cited source. No suite was run for this audit, so **Tested** is always tied to a report line. |
| **Simulated** | The component ran against a simulated counterpart — the paper broker (`PaperSimulatedBrokerAdapter`), demo or synthetic bars, a `SIMULATED_CONFIG` symbol specification — not against the broker. |
| **Connected** | A read-only connection to the real broker terminal was exercised and recorded; trading writes were not armed. |
| **Production Ready** | No component qualifies. This document would require all of: **Implemented** and **Tested**; live writes exercised on a broker demo account with reconciliation and failure recovery (Test 8) passing; backend Only View with the separate control plane (Test 7); a runbook; merged into the branch that runs. |

### 12.2 Current status

`PHASE5_REPORT.md` (45 lines) is an untracked file in the `superchart-phase5` worktree; `PHASE6A_REPORT.md` (34 lines) is committed on `superchart-phase6` at `cacbb23`, the commit this document cites for that branch; the branch tip at the end of the audit, `13e613e`, carries a 58-line version whose lines 1–34 are identical. Line numbers refer to those files.

| Area | Where | Status |
|---|---|---|
| Market data: MT5 read-only probe, fallback bars, indicators, structure | `mt5_probe.py`, `market.py`, `indicators.py`, `structure.py` (2.8) | **Implemented** in production code; fallback data path **Simulated**; MT5 reads **Connected** (`PHASE5_REPORT.md:23`, `:43`) |
| Chart page | `app.js` at `56c819f`; `agi-webapp` | Hand-written canvas chart **Implemented**; lightweight-charts page drawing plan, positions, orders and closed trades **Implemented** on `agi-webapp` (commits `c163c3c`, `b539157`), not merged; no agent objects drawn from the registry |
| Chart-object registry, agent controller, activity feed, chart GET routes, 403 guard | `superchart-phase4` (`d5dfa26`) | **Implemented**; tests exist; the only recorded run is the Phase 6a run on the merged branch (`PHASE6A_REPORT.md:9-14`, reported) |
| Structure detectors | `smc_detectors.py@superchart-phase4` | **Implemented** |
| Agent core: council, ask, skills, memory, evolution | `onchart_bridge/*`, `evolution.py`, `app.py` (2.7) | **Implemented** in production code; runs on paper (**Simulated**); staged loop module `agent_loop.py@superchart-phase6` **in progress** on `superchart-phase6` (`cacbb23`, not merged; paper only per `PHASE6A_REPORT.md@superchart-phase6:19`; the later commit `13e613e` reports analysis objects drawn on the chart from every ANALYZE stage, still paper only — `PHASE6A_REPORT.md` at `13e613e`, `:38-39`) |
| Strategy research engine; LuxAlgo evaluation | — | **not started** (3.3, 9.3) |
| Risk management, 11 gates | `risk_policy.py@superchart-phase5` | **Implemented**, **Tested**, **Simulated** (`PHASE5_REPORT.md:35`); not wired into the application; in production code today 4 gates present, 4 partial, 3 missing (Section 8) |
| Execution engine, trade state machine, ledger | `execution_engine.py@superchart-phase5`, `trade_ledger.py@superchart-phase5` at `eebb763` | **Implemented**, **Tested**, **Simulated** (`PHASE5_REPORT.md:34`, `:36`); not wired (`PHASE5_REPORT.md:38`) |
| MT5 write path | `mt5_trade.py` at `56c819f`; `MT5ReadAndScopedAdapter` | **Connected** read-only; writes **not armed**; four script actions **not started** (5.6) |
| Reconciliation | `reconcile_with_broker` | **Implemented**, **Tested**, **Simulated** on the branch; periodic and on-reconnect trigger **not started** — the Phase 5 report lists enabling it as Phase 6 work (`PHASE5_REPORT.md:45`); gap 6.3 open |
| Permission model | `server.py`, `app.py`, `agi-webapp` front end | Front-end Only View **Implemented** on `agi-webapp` (commit `fbf72ba`); backend **partial** (7.4); separate control plane and authentication **not started**; emergency stop is a method without a route |
| Tests | `trading_web/tests/` | `56c819f`: `Ran 109 tests OK (skipped=2)` (coordinator baseline, reported); Phase 5: 32 phase tests and `139 passed, 2 skipped` (`PHASE5_REPORT.md:19-20`); merged branch: `Ran 155 tests` `OK (skipped=2)` (`PHASE6A_REPORT.md@superchart-phase6:11-13`); after the loop deliverable on the same branch: `Ran 162 tests` `OK (skipped=2)` (`:29-31`); after the analysis deliverable at `13e613e`: `Ran 168 tests` `OK (skipped=2)` (`PHASE6A_REPORT.md` `:54-56`). Not run by this audit |
| **Production Ready** | — | **No component** |

The shortest path towards the label, in the order of Section 10: wire the execution engine and ledger on paper (S4) together with the removal of the manual order routes (S7, first step), then position management (S5), reconciliation triggers and the two open gaps (S6), the control plane (S7), and only then the live ladder (S9).

### 12.3 Phase 6b update on `superchart-phase6` (merged code, commits `bbc5d4f` .. `033eea0`)

Audited against the working tree at `033eea0` on 2026-12-29 (paper/simulated only; `live_trading_armed` stays `False`; no edits to the production folder, ports 8788/8789, `.fcc` or `settings.json`; no push, no PR).

- **Page calls (D2, D6).** `app.js` makes GET calls only: `/api/state`, `/api/stream?interval=2`, `/api/candles?symbol&timeframe&limit=300&source=auto`, `/api/chart/objects`, `/api/chart/activity?since_seq=`, `/api/chart/viewport`, `/api/control/status`, `/api/council/status?job_id=`, `/api/systems`, `/api/journal`, `/api/journal.csv` (link), `/api/evolution`, `/api/live/auto` — the 13 viewer routes pinned by `test_page_has_no_trading_control`. The AGI chat box, symbol/timeframe picker and `/api/config` / `/api/ask` calls are removed; symbol and timeframe are read-only chips fed by `/api/state.watched`.
- **Workspace follows the Agent (D3).** `fetchCandles()` uses the Agent's `watched` symbol/timeframe; the chart re-renders when `/api/state` or `/api/stream` changes `chart_workspace`; `/api/state?symbol=…` is refused 403 `viewer_read_only`.
- **Registry objects and activity (D4, D5).**
  - `/api/chart/objects` (polled every 2 s) → `ChartModel.registryDrawables` → zones as primitive boxes, horizontal lines / entry plans as price-axis tags, signal / sweep / bias marks as series markers; terminal objects (`mitigated`, `expired`, `cancelled`, `consumed`) are skipped; the legacy structure layers (`zones`, `swings`, `events` from `structure.py`) are no longer drawn, so one concept has one layer (duplicate-layer table: `docs` section 2.12 and `CHART_MODEL` comment `chart_model.js:109-115`). Eye toggles (`zones`, `events`, `levels`, `signals`, `markers`, `ai`) still filter per layer.
  - `/api/chart/activity?since_seq=` (2 s) → append-only feed `#sc-activity-list` (`ChartModel.activityMerge`, `app.js` `fetchActivity`), one `<li>` per loop stage / analysis event, never re-rendered; the loop chip reads `/api/control/status` (`RUNNING`, `PAUSED`, `EMERGENCY_STOP`, …).
  - `/api/chart/viewport` (2 s) → `ChartModel.aiCursor` maps `ai_cursor.t` to a bar index and draws a dashed cross, dot and label in the price pane plus an `AI` legend row.
- **Visual fixes (D7).** Legend compacted to two rows of five metrics (68 px tall); TradingView attribution logo moved to the bottom-right corner of the time-axis lane, clear of the legend at 1600×900 and 1366×768 (`SuperChart.layout()` measured; `test_phase6b_d7_legend_and_attribution_lane`). The activity panel is placed inside the price pane, left of the price axis and above the status line, by `placeActivity()`; the chart now resizes with its container through a `ResizeObserver` calling `chart.applyOptions({width, height})` (evidence: `docs/evidence/phase6b/d7b_after_{1600x900,1366x768}.png`).
- **Agent State ↔ Visual Engine sync test (D8).** `trading_web/tests/test_phase6b_sync.py` feeds the real `ChartObjectRegistry` create/update/delete/cancel across two workspaces into the page model (`chart_model.js` via Node) and asserts the drawn set equals the registry set by id, kind, layer and coordinates; three deliberately broken models fail (`docs/evidence/phase6b/d8_sync_test_output.txt`).
- **Evidence (D9).** On a free port `31647` (`run_server.py --port 31647 --source demo --no-scheduler --state-dir .scratch/state_d9_final`, `mode=PAPER`, `live_execution_enabled=false`, `live_execution_active=false`, `live_armed=false`), true 1600×900 and 1366×768 screenshots (`docs/evidence/phase6b/d9_final_1600x900.png`, `d9_final_1366x768.png`), a 141-request HAR (`d9_final_31647_har.har`, all 2xx, GET only), a mapping file (`d9_final_mapping.json`: API last bar O/H/L/C == page read-out at 13:01:35, `source DEMO`, `mode PAPER`), and a clean console capture (`d9_console_after_reload.txt`: "No console entries").
- **Shutdown race (D11).** `TradingWebApp.shutdown` now waits for in-flight council jobs on both executors (`wait=True`, `app.py:3353-3360`), so a background job no longer writes `decisions.jsonl.tmp` into a deleted temp state dir after `tearDown`; the final full suite log has zero `FileNotFoundError` / `decisions.jsonl.tmp`.
- **Tests on this tree (2026-12-29).** Focused `test_phase6b_sync`, `test_chart_model`, `test_phase4_followup`: `Ran 26 tests in 13.641s` / `OK`. Whole suite: `Ran 221 tests in 359.762s` / `OK (skipped=2)` (`skipped=2` are the pre-existing live-smoke tests, `TRADING_WEB_LIVE_SMOKE` unset). Two tracebacks in the log are intentional simulated failures raised inside tests (`test_phase6_failure_safety.py:421`, `test_phase6_loop_stages.py:176`).
