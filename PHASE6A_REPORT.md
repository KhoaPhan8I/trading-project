# Phase 6a Report — Autonomous Loop Wiring (Paper/Simulated Only)

- **Branch:** `superchart-phase6` (worktree `superchart-phase6`, cut from `agi-webapp`).
- **Isolation:** no edits under `trading_web/static/*`; paper/simulated only; `live_trading_armed=False`; no ports 8788/8789; MT5 read-only adapter untouched; no push / no PR.

## Step 0 — Merge of `superchart-phase4` and `superchart-phase5`

- Merge commits: `faff72c` (phase4, `d5dfa26`), `da5d585` (phase5, `eebb763`). Both merged cleanly with the `ort` strategy; `trading_web/app.py` and `trading_web/server.py` kept both sides (phase4 was the only side editing them).
- Full suite after merge:
  ```
  Ran 155 tests in 27.631s

  OK (skipped=2)
  ```
- `skipped=2` are the pre-existing `test_trading_web.py` live-smoke tests (`TRADING_WEB_LIVE_SMOKE` unset).

## Deliverable 1 — Loop stages as chart activity

- **Status: Implemented / Tested / Simulated / Connected. Not production ready (paper only).**
- New `trading_web/agent_loop.py`: `AgentLoop.run_cycle(symbol, tf, source, auto_run, job_id)` runs one cycle at a time (cycle lock) and always emits exactly eleven `LOOP_STAGE` events in order — `OBSERVE, ANALYZE, FORM_HYPOTHESIS, VALIDATE, RISK_CHECK, EXECUTE, MONITOR, ADAPT, CLOSE, EVALUATE, LEARN`. Each event carries top-level machine-readable `stage`, `outcome`, `cycle_id` (plus `symbol`, `timeframe`, monotonic `seq`, `label`, `meta`). Outcomes seen: `ok, no_action, filled, blocked, stale_data, skipped, error`. Stages after a pause are emitted with `outcome="skipped"` and `meta.reason="cycle_paused:<why>"`.
- `trading_web/agent_activity.py`: added activity type `LOOP_STAGE`; `AgentActivityFeed.emit(..., stage=, outcome=, cycle_id=)`; `AgentChartController.emit_stage(cycle_id, stage, outcome, symbol, timeframe, label, meta)`.
- Loop safety state persisted in `<state_dir>/loop_state.json` (`RUNNING | PAUSED | EMERGENCY_STOP | SAFE_LOCK`, with `reason`, `updated_at`); readable at `GET /api/state` → `loop{state, reason, updated_at, cycles_completed, stages[]}`. Any exception inside a stage → that stage `error`, loop `SAFE_LOCK`, all later stages skipped, no order. `SAFE_LOCK` clears only after the next cycle's broker maintenance succeeds (Deliverable 8 replaces this with `reconcile_with_broker()`). `PAUSED` / `EMERGENCY_STOP` block every new order (`block_reasons: ["loop_state:<STATE>"]`) and survive restart.
- `trading_web/app.py`: `_run_council_job` is now a thin wrapper over the loop (job bookkeeping, verdict stamping, memory rows, FCC backoff); `_process_verdict` is dissolved into the stages (its PAPER branch lives in `RISK_CHECK/EXECUTE/MONITOR/CLOSE/EVALUATE`; the LIVE branch is still `_process_live_auto_verdict`, called from `EXECUTE`). Verdicts carry `verdict["loop"] = {cycle_id, stages, paused}`. Execution notes kept verbatim.
- View / AI-cursor events per cycle (OBSERVE): `OBSERVING_ZONE` (observe symbol), `SWITCHING_TIMEFRAME` M5→H1 (confluence look) and H1→M5 (back), `OBSERVING_ZONE` "Focus zone low–high" (last 12 closed bars, price-zone focus). The H1 fetch is supplementary: a failure there is recorded as "no H1" and never fails the cycle.
- Stale market: AUTO cycle → `OBSERVE=stale_data` (`meta.stale_symbol`, `last_bar_time`, `stale_sec`, `stale_limit_sec`), all later stages skipped, zero model calls, no order. Manual decide-now still runs the council with `stale_data=true` on the verdict (pre-existing behaviour kept) but never executes.
- Tests: `trading_web/tests/test_phase6_loop_stages.py` (7 tests): eleven ordered stage events with strictly increasing `seq`; view/AI-cursor events; stale pause; manual-stale; in-cycle exception → `SAFE_LOCK` → recovery; `PAUSED` blocks orders and survives restart; HTTP: `GET /api/chart/activity?since_seq=` incremental polling and `/api/state.loop` through the real `app.py` routes on port 0.
- Full discovery after this deliverable:
  ```
  Ran 162 tests in 88.624s

  OK (skipped=2)
  ```
  (`skipped=2` = the same two live-smoke tests.)
- Observed, not introduced here: a `FileNotFoundError ... decisions.jsonl.tmp` traceback is printed by one background council job that writes after a test's `tearDown` removed its temp dir. Reproduced on a `HEAD` copy of the package before any Phase 6a change (`Ran 43 tests` baseline, 1 occurrence); the test itself passes. Reported, not silenced.

## Deliverable 2 — Analysis drawn on the chart

- **Status: Implemented / Tested / Simulated / Connected. Not production ready (paper only).**
- Every ANALYZE stage calls `AgentChartController.sync_market_analysis(symbol, tf, bars, mtf_bars={"H1": …})`, which reconciles first, runs the SMC/MTF detectors, then upserts with stable identities:
  - Market structure (`bos_choch`), FVG (`fvg`), order blocks (`order_block`), liquidity (`liquidity_zone`, `liquidity_sweep`) keep the detectors' natural keys (`fvg:BULLISH:<t>` …) on the working timeframe, and the H1 confluence objects (`meta.is_htf_projection=true`, `meta.source_timeframe="H1"`) on H1. M5 objects that line up with H1 points of interest carry `meta.htf_confluence`.
  - S/R (`support_resistance`): the detector key is an ATR bucket (`sr:2488`, `sr:2319`, … for one level, measured), so the controller reuses the key of the existing object whose price range the detected zone overlaps; a level that was broken or changed role restarts its reference bar at the current bar (`meta.role_reset_at_t`, `meta.transition_reason="reactivated_by_analysis"`).
  - Current bias: exactly one `bias_marker` per symbol/timeframe (`dedup_key="bias:current"`, `bias`, `probability=confluence_score`, `meta.{ltf_bias, htf_bias, htf_biases, alignment, confluence_score, active_by_kind}`), updated in place each pass.
  - Watched zones: the three nearest active OB/FVG/S/R/liquidity points of interest, published as `focus_region` objects (`dedup_key="watch:<tf>:<kind>:<key>"`, `meta.{watch_rank, source_object_id, source_kind, source_timeframe, distance_score}`), re-ranked each pass and deleted when no longer watched.
  - Signal and plan (VALIDATE stage): `signal_marker` (`signal:<decision_id>`, `meta.{action, confidence, uncertainty, rr}`) and `entry_plan` (`entry_plan:<decision_id>`, `meta.{entry, sl, tp, position_size, rr, risk_pct, regime, confidence, uncertainty}`).
- Bounded by construction: detector objects absent from the latest analysis expire (`ChartObjectRegistry.expire_unreferenced`, `transition_reason="not_in_latest_analysis"`); a detector upsert never revives an object the registry already closed (FVG filled, OB broken, liquidity swept, S/R broken — only S/R may restart); a new valid verdict cancels the previous unfilled signal/plan (`superseded_by_newer_decision`, `meta.superseded_by`); terminal history is pruned oldest-first by the registry cap (500).
- Measured, 80 sliding-window analysis cycles (window 300 M5 bars + H1, verdict every 2nd cycle; scratch script, not committed):
  - Before: active objects 55 → 189, total hit the 500 cap (`support_resistance` 78, `signal_marker` 40, `entry_plan` 9, `liquidity_sweep` 16 active at cycle 79).
  - After: active objects 59 → 56 / 59 / 62 / 62 / 59 / 59 / 61 / 61 (every 10 cycles), total 210; `support_resistance` 5 (= detector output), `bias_marker` 1, `focus_region` 3, `signal_marker` 1, `entry_plan` 1; cycles 10–79 created 0–2 objects each while updating 82–87.
- Loop wiring: `OBSERVE` stores the H1 bars in `ctx["mtf_bars"]`; both the ANALYZE and the VALIDATE sync receive them, so bias/alignment/confluence come from M5+H1. ANALYZE stage meta: `bias, alignment, confluence_score, confluent_match_count, confluent_matches[≤5], created_count, updated_count, active_object_count, active_by_kind, htf_timeframes, watched_zone_count, expired_count`.
- Read side: `GET /api/chart/objects?symbol=…&state=active` returns the objects above (`bias_marker`, watch `focus_region`, H1 projections); `GET /api/state` → `chart_workspace` gained `bias{bias, alignment, confluence_score, ltf_bias, htf_bias, htf_biases, bar_t, object_id, updated_at}` and `watched_zones[{id, label, timeframe, source_kind, source_object_id, watch_rank, low, high, price, bias}]`; `active_by_kind` is counted after every upsert of the pass. Existing keys (`only_view`, `viewport`, `active_object_count`, `latest_activity`, `ai_cursor`) unchanged.
- Tests: `trading_web/tests/test_phase6_chart_analysis.py` (6 tests): 40 sliding-window cycles — active set ≤ first-cycle count + 8 after every cycle, per-(timeframe, kind) counts within the detector caps, one bias marker with a constant id, ≤3 watched zones, ≤1 active signal and ≤1 active plan, registry analysis kinds equal to the latest detector output, H1 projections flagged, M5 objects with `htf_confluence`; identical bars → 0 created / 0 expired / unchanged states; new verdict supersedes the old unfilled plan; registry lifecycle is authoritative (manually mitigated FVG stays mitigated, expired sweep stays expired, `expire_unreferenced` keeps referenced keys, terminal objects and other symbols); through the real `app.py` routes on port 0 with a pinned clock: all six analysis kinds published on M5 and H1 after one cycle, `/api/chart/objects` ids equal to the registry, `/api/state.chart_workspace` consistent, ANALYZE stage event meta; second cycle on the same bars creates no analysis object.
- Full discovery after this deliverable:
  ```
  Ran 168 tests in 177.137s

  OK (skipped=2)
  ```
- Not done here by instruction: `trading_web/static/*` is untouched, so the renderer does not draw the new kinds yet (`chart_model.js` ignores unknown kinds; wiring is the follow-up task). The S/R detector itself still emits ATR-bucketed keys; identity is stabilised in the controller, not in `smc_detectors.py`.

## Deliverable 3 — All trades through the execution engine

- **Status: Implemented / Tested / Simulated / Connected. Not production ready (paper only).**
- Commit: `20f3885` (code + tests + this section).
- Flow in the loop (`trading_web/agent_loop.py`):
  - `RISK_CHECK`: `app.paper.precheck(payload, quotes, decision)` → `ExecutionEngine.preview_risk` → `IndependentRiskPolicy.evaluate` (all 11 gates, no ledger row, no broker write). Not approved → stage `blocked` with `status="RISK_REJECTED"`, `block_reasons` (gate codes) and `risk_gates` (gate, name, passed, codes, detail) in the stage meta; `AgentChartController.notify_order_rejected` emits `ORDER_REJECTED` (meta `side, position_size, status, block_reasons, decision_id, risk_gates`) and cancels the decision's `signal_marker` / `entry_plan` (`state="cancelled"`, `meta.cancel_reason="risk_rejected"`). No order exists.
  - `EXECUTE`: `app.paper.open_position(payload, quotes, decision)` → `ExecutionEngine.submit_market_order` (idempotency key `decision:<id>`) → `PaperSimulatedBrokerAdapter` → `TradeLedger`. The engine's rejection is reported the same way (`status` = the outcome status, `block_reasons` = the policy codes, `meta.error`). A fill is published only through `notify_order_filled` (`ORDER_FILLED`, meta `side, position_size, sl, tp, ticket, decision_id`): the decision objects become `state="consumed"` with `meta.{filled, ticket, fill_price, filled_at_t, consumed_reason}`.
  - Legacy blockers kept in order in `RISK_CHECK`: council veto, invalid plan, `max_positions` from the engine view, loop state (no new order unless `RUNNING`).
- `trading_web/paper.py` is now a facade (`PaperBroker`) over the Phase 5 stack: `mark` (push quotes → broker enforces SL/TP → `reconcile_with_broker` → hand over each new close once), `open_position`, `precheck`, `close_position(reason=…)`, `close_symbol`, `reset`, `view`/`state` (projection of ledger records into the legacy shapes). It holds no trade state of its own. Files in the state dir: `paper.engine.json` (simulated broker), `trade_ledger.jsonl` (hash-chained ledger), `paper.json` v2 (display equity curve, day stats, delivered-closes list, legacy history).
- "Every confirmed broker event is passed into `AgentChartController`": `app._deliver_paper_closes(trades, timeframe, origin)` is the single hand-over point for closes (memory outcome + journal + `notify_position_closed` → `CLOSING_POSITION` with meta `side, pnl, reason, decision_id`; consumed objects get `meta.{closed_price, pnl, exit_reason}`). It is called from the loop's OBSERVE (broker closes) and CLOSE (council), and from `get_state` / `get_candles` / `close_paper_position`. The ledger's close is marked delivered in `paper.json` (`delivered[]`), so a close is reported exactly once, also across a restart.
- Broker disconnect: `mark` → `reconcile_with_broker()` fails → engine `is_safe_locked`; OBSERVE returns `broker_disconnected`, the loop goes to `SAFE_LOCK` (reason `broker_disconnected: …`), the other ten stages are `skipped` (`cycle_paused:broker_disconnected`), no model call, no order. After recovery the next OBSERVE reconciles first (`engine_connected=true`), the loop returns to `RUNNING`, and only then can an order be submitted.
- Reconciliation: `mark()` runs `reconcile_with_broker()` on every OBSERVE and on every `/api/state` or `/api/candles` read, i.e. before any retry (the retry path of the engine also reconciles first, Phase 5).
- `/api/state` compatibility (verified against `trading_web/static/*.js`): `positions[]` (`id, symbol, side, lot, entry, sl, tp, source, pnl, ticket, mark, age_sec, decision_id`), `orders[]` (`ticket, symbol, side, lot, sl, tp, entry, mode, status, source, ts`), `closed_trades[]` (`entry, exit, exit_reason, exit_reason_vi, pnl, pnl_r, outcome, closed_at, side, symbol`), `account.*` (`mode, currency, balance, equity, floating_pnl, initial_balance, live_readonly, live_positions, live_orders`), `performance.*` (`avg_r, be, best_win_streak, decisions, gross_loss, gross_profit, largest_win, losses, max_drawdown_abs, max_drawdown_pct, paper_trades, per_symbol, profit_factor, profit_factor_label, streak, total_pnl, total_pnl_r, winrate, wins, worst_loss_streak`), `paper_stats.*`, `equity_curve[]`, the council `levels` + `level_lines[]` in `/api/candles` (`from: "COUNCIL"`). Same names and shapes; now filled from the ledger/engine projection. New fields only: `source_mode`, `is_simulated`, `strategy_id`, `agent_id`, `risk_amount`, `ticket` on closed trades, `features{}`; `paper.view()["engine"]{connection_state, safe_locked, ledger_seq}`. Nothing renamed.
  - Note: the `perf.*` names `closed, consecutive_losses, currency, day_pl, expectancy_r, open, today, today_pnl, today_trades, total_r, trades, trades_today` that the JS reads come from `live_performance` / `paper_stats`, not from `state.performance`; they were never produced by `compute_performance` and are unchanged.
- Existing app state (importer): on the first start with a v1 `paper.json` (no `version` key, `positions[]` + `balance`), `_import_legacy` adopts every open paper position into the engine (`adapter.adopt_position`) and the ledger (`adopt_broker_position`, `source_mode="PAPER"`, `strategy_id="legacy_paper_import"`, `agent_id="legacy_paper"`, comment `LEGACY_IMPORT:<legacy id>`, entry/SL/TP/volume/open time preserved, `features{source, confidence, risk_pct, regime, legacy_position_id}`, `initial_risk_amount = |entry − sl| × lot × value-per-point`), seeds the ledger baseline from the legacy **balance** (realized), copies the legacy equity curve and day stats, keeps the legacy closed trades as labelled history (`source_mode="PAPER"`, `is_simulated=true`, `imported_legacy=true`) under `paper.json.legacy.closed`, and writes `paper.json.legacy-backup.json`. No trade is invented: the ledger contains only the adopted records. Simpler and equally honest alternative considered and rejected: writing the legacy closed trades into the chain would fabricate broker events that never went through the engine; keeping them as labelled history outside the chain keeps the chain's "every row came from the engine" property. Idempotent: a second start sees `version: 2` and does not import again.
- Prices: the policy rounds entry/SL/TP to the symbol's tick size (XAUUSDc 3588.547915 → 3588.548), so paper positions now carry broker-precision prices.
- Tests: `trading_web/tests/test_phase6_execution_engine.py` (11 tests, port 0 for the HTTP test, no network, no real model call):
  - order through the engine: Section 7 fields (`order_id, broker_ticket, strategy_id, agent_id, symbol, created_at, execution_status, order_type, entry, sl, tp, volume, actual_fill_price, magic 20261224, source_mode "PAPER", is_simulated`), `verify_chain()` valid, transition path `SIGNAL_DETECTED → SIGNAL_VALIDATED → RISK_APPROVED → ORDER_SUBMITTED → FILLED → POSITION_OPEN` with `broker_confirmed` on broker states, all 11 gates passed, chart shows `ORDER_FILLED` with the broker ticket and the consumed plan, no `SUBMITTING_ORDER`/`ORDER_REJECTED` event.
  - RISK_REJECTED (RR 0.33 < 1.5 injected into the verdict): RISK_CHECK `blocked`, `status="RISK_REJECTED"`, `block_reasons=["risk_per_trade"]`, gate detail `rr_below_min(0.33<1.50)`, ledger `all_trades() == []`, one `ORDER_REJECTED` event, decision objects cancelled.
  - broker-side TP (`TP_HIT`, WIN, `pnl_r > 1.4`) and SL (`SL_HIT`, LOSS, `pnl_r ≈ −1.0`) closes through `mark`, chain valid, close handed over once, `CLOSING_POSITION` + one memory outcome.
  - broker reject hook (`simulate_reject`): EXECUTE `blocked` with status + `block_reasons`, `ORDER_REJECTED` event, nothing open or closed, chain valid.
  - idempotent retry of the same decision: `idempotent_replay=true`, same position, no second ledger row.
  - close delivered once across a restart (position from the ledger after restart; next cycle's OBSERVE reports `broker_closed=[id]`; exactly one memory outcome with `confidence`, `uncertainty`, `rr` filled; one `CLOSING_POSITION`).
  - broker disconnect → SAFE_LOCK (all later stages skipped, no model call, no order, `/api/state loop.state="SAFE_LOCK"`) → recovery: `reconcile_with_broker` before `submit_market_order` (call order recorded), loop back to `RUNNING`, new order filled, chain valid.
  - legacy importer on a synthetic v1 state dir (balance 10056.88, 2 open positions, 1 closed trade, equity curve, day): baseline 10056.88, both positions adopted with entry/SL/TP preserved and `source_mode "PAPER"`, only 2 ledger rows, legacy close kept labelled, backup file written, second start does not re-import, adopted position closes through the broker with `TP_HIT` and the realized balance moves by its PnL.
  - `/api/state` field compatibility (lists above) and the end-to-end run: 3 cycles through `run_council_async(auto_run=True)` (the auto tick's entry) with reads on `http://127.0.0.1:<port 0>`: `GET /api/chart/activity` (seq advancing, 11 `LOOP_STAGE` events per cycle in order), `GET /api/chart/objects` (filled plan with the broker ticket), `GET /api/state` (position from the ledger view, then the TP close after the market is moved past TP, `performance.paper_trades=1`, `wins=1`, `total_pnl` = the trade's PnL), `verify_chain()` valid after every cycle.
- Pre-existing tests modified (behaviour change, not a weakened assertion):
  - `test_phase6_loop_stages.py`: the AI cursor now lands on `ORDER_FILLED` after a fill (was `SUBMITTING_ORDER`, which the loop no longer emits); one `ORDER_FILLED` event with the decision id; `SUBMITTING_ORDER`/`ORDER_REJECTED` absent in a filling cycle.
  - `test_trading_web.py::test_paper_tp_and_sl_auto_close`: SL 3594.0 (RR 1.58) instead of a plan with RR 0.96, which the risk gate now rejects.
  - `test_trading_web.py::test_manual_paper_order_validation`: the rejection text now comes from the policy (`risk_per_trade` in `error` and `block_reasons`); the old `risk_above_hard_cap` wording is gone.
  - `test_phase2.py::test_auto_tick_opens_paper_position_and_exposes_state`: entry/SL/TP compared with `places=3` (broker precision).
  - `test_phase4_followup.py::PaperCurrencyTests`: stored values read from `trade_ledger.jsonl` instead of the v1 `paper.json` keys.
- Full discovery after this deliverable:
  ```
  Ran 179 tests in 227.302s

  OK (skipped=2)
  ```
  (the 2 skips are pre-existing `LiveSmokeTests` in `test_trading_web.py`, skipped because `TRADING_WEB_LIVE_SMOKE` is unset; this note first named the wrong tests and was corrected at Deliverable 7.)
- Not done here: Deliverable 4 changes the CLOSE stage (a council HOLD still closes positions as `COUNCIL_HOLD` today); Deliverable 6 moves `performance` to the ledger; Deliverable 7 moves `/api/paper/*`, `/api/auto`, `/api/mode`, `/api/live/*` behind the control plane.

## Deliverable 4 — Position management and exits (audit lead 2)

- **Status: Implemented / Tested / Simulated / Connected. Not production ready (paper only).** Commit `74d44b5`.
- Exit rules (`trading_web/agent_loop.py`): a position is closed only by
  - (a) the broker's SL/TP: OBSERVE calls `paper.mark` (engine + ledger) before the council votes → `SL_HIT` / `TP_HIT`, reported on the chart as `CLOSING_POSITION` before `FORM_HYPOTHESIS`;
  - (b) an explicit strategy rule: council `CLOSE` → `COUNCIL_CLOSE`; structure invalidation → `STRUCTURE_INVALIDATION` when an active `bos_choch` object on the position's symbol, on the working timeframe or `H1`, is biased against the position's side and the analysis first drew it after the position opened (registry `created_at` > position `opened_ts`; a break the entry cycle had already drawn was part of the entry decision and does not count);
  - (c) a risk gate: MONITOR reads the policy's own `max_daily_loss` / `max_drawdown` gate results through the side-effect-free `precheck` probe → `MONITOR risk_breach` (`meta.risk_gates`, `meta.risk_breaches[{gate, exit_reason, detail}]`), CLOSE closes every open position through `engine.close_position` with `RISK_DAILY_LOSS_STOP` or `RISK_MAX_DRAWDOWN`.
  - A council HOLD never closes (`CLOSE no_action`, `meta {action: "HOLD", open_positions: n}`); the loop no longer produces `COUNCIL_HOLD` (its label stays in `EXIT_REASON_VI` for legacy history rows). The emergency stop and the circuit breaker block new orders only: open positions keep their broker SL/TP (the control plane closes them only with its explicit flag, Deliverable 7). CLOSE priority: risk gate → council CLOSE → structure rule → HOLD / other.
- Every CLOSE meta carries `action` and `open_positions`; closes add `reason` (the exit_reason), `closed` (ids) and `rule` (`risk_gate` with `risk_gate` + `risk_detail`, or `structure_invalidation` with `invalidated_by[{position_id, side, object_id, break_timeframe, break_bias, break_time, break_first_seen}]`). `notify_position_closed(..., meta=)` merges the same rule fields into `CLOSING_POSITION`.
- `min_rr` before the order exists: VALIDATE computes `_plan_rr` from the verdict's own levels (0 when the geometry is invalid) and rejects below `app.risk_limits(symbol)["min_rr"]` (relative tolerance 0.1 % for 6-decimal rounding) → `VALIDATE rejected`, `meta {action, rr, min_rr, reason: "min_rr"}`; RISK_CHECK then reports `RISK_REJECTED` with `min_rr` first in `block_reasons` plus the policy's gate codes (`risk_per_trade`, `rr_below_min`), EXECUTE `blocked`, no ledger row, one `ORDER_REJECTED` carrying the combined reasons. The policy's gate 1 on tick-rounded prices remains the authoritative check.
- Ledger and memory: `features["rr"]` is the plan's R:R as placed, `confidence` / `uncertainty` come from the verdict. Each close goes through `_deliver_paper_closes(trades, tf, origin=broker|council|risk|strategy, meta)` → one memory outcome with `confidence`, `uncertainty`, `rr`, `exit_reason` (`source`/`mode` `PAPER`), one `CLOSING_POSITION` event, a journal line per origin, EVALUATE / LEARN `ok` with the ids. `paper.EXIT_REASON_VI` gained `STRUCTURE_INVALIDATION`, `RISK_DAILY_LOSS_STOP`, `RISK_MAX_DRAWDOWN`; `/api/state closed_trades[].exit_reason_vi` shows them.
- Known gap (reported, not changed): the policy's `min_rr` is read from `cfg["risk"]` when the engine is created and does not include evolution-genome overrides, while VALIDATE uses `app.risk_limits(symbol)` (stricter or equal).
- Tests: `trading_web/tests/test_phase6_exits.py` (10 tests, PAPER / simulated): broker TP fires before a HOLD council votes; plan R:R checked at VALIDATE and stored in the ledger; `min_rr` at VALIDATE + RISK_CHECK with no order; structure invalidation on M5 and on H1 (the cited object is a real registry `bos_choch`; conf/unc/rr present in ledger, memory outcome and chart event; chain valid); a same-direction break keeps the position; a break the entry already saw does not close (its `created_at` is kept on re-draw); daily-loss-stop and max-drawdown closes through the engine (`broker_confirmed` transition, `exit_reason` in ledger and `/api/state`); no breach → no exit.
- Test fixture note: the demo series is reseeded every 5 minutes, so a bucket change between two cycles could add detector objects and close a position mid-test. After the first fill these tests serve the same M5 and H1 bars to every cycle (`_serve` / `_freeze`), and `test_phase2`'s two-cycle helper does the same for its second app.
- Pre-existing tests modified (behaviour change, not a weakened assertion): `test_phase2.py::test_auto_hold_closes_positions_and_records_outcome` asserted the audited defect (HOLD closed with `COUNCIL_HOLD`) and is replaced by `test_auto_hold_keeps_the_position` + `test_auto_close_closes_positions_and_records_outcome`; `test_phase6_execution_engine.py::test_risk_rejected_order_is_not_a_trade` now expects `VALIDATE rejected` (reason `min_rr`) before the policy's `RISK_REJECTED`.
- Module runs: `python -m unittest trading_web.tests.test_phase6_exits -v` → `Ran 10 tests in 83.000s` / `OK`; the four affected modules (`test_phase6_exits`, `test_phase6_loop_stages`, `test_phase6_execution_engine`, `test_phase2`) → `Ran 48 tests in 182.163s` / `OK`.
- Full discovery after this deliverable:
  ```
  Ran 190 tests in 301.015s

  OK (skipped=2)
  ```
  (the 2 skips are the pre-existing `LiveSmokeTests` in `test_trading_web.py`, skipped because `TRADING_WEB_LIVE_SMOKE` is unset; this note first named the wrong tests and was corrected at Deliverable 7.). The new module was then re-run twice more: `Ran 10 tests in 75.579s` / `OK` and `Ran 10 tests in 75.413s` / `OK`.
- Not done here: Deliverable 5 (freshness on the traded symbol), 6 (performance from the ledger), 7 (Only View audit + control plane), 8 (failure safety), 9 (docs).

## Deliverable 5 — Per-symbol data freshness (audit lead 1)

- **Status: Implemented / Tested / Simulated / Connected. Not production ready (paper only; the LIVE AUTO status and arm block are evaluated the same way, but no live order exists in this phase).** Commit `08cdd70`.
- "Traded symbols" = `auto_cycle["symbols"]` filtered by the configured symbols, else the watched symbol (`app._auto_symbols()`). Freshness is judged on those symbols and on the watched timeframe, never on the watched chart's symbol:
  - Tick guard `_auto_tick`: already evaluated per auto symbol. The result now carries `stale_data: true`, `stale_symbols: [names]`, `stale: [{symbol, last_bar_time, last_bar_time_iso, stale_sec, stale_limit_sec, stale_reason}]`, `paused_reason: "market_stale"`, and the reason text is `market_stale (stale_data) — <symbols>: dữ liệu đông cứng từ bar <iso> (<n>s trước > giới hạn <limit>s) — tạm dừng auto cycle, không gọi hội đồng`. No council job, no model call, no decision row.
  - Loop OBSERVE (`agent_loop._stage_observe`): already evaluated on the cycle symbol (`_market_stale_info(md, symbol, tf)`) — unchanged: outcome `stale_data` with `meta.stale_symbol`, the other ten stages `skipped` (`cycle_paused:stale_data`), no order.
  - Risk gate 11 `broker_connection_and_symbol_freshness` (`risk_policy.evaluate_symbol_freshness`): already strict on the traded symbol — it accepts only the traded symbol's own payload (its `market_by_symbol` entry, else the broker quote) and adds the code `stale_data`; the watched symbol is never consulted. Unchanged, now covered by a test.
  - `/api/state auto`, `/api/auto`, `health().auto` (`_auto_view`): **changed** — computed through the new `_traded_stale_info(now)` (every auto symbol) instead of the watched symbol. New fields `stale_data`, `stale_symbols` (names) and `stale` (per-symbol details); the scalar fields (`last_bar_time`, `stale_sec`, `stale_limit_sec`, …) describe the first stale symbol. `_auto_view` now takes `(now)` only (the unused `md` / `stale_info` arguments and the `_last_stale_info` cache write are removed). Top-level `/api/state market_stale` and `health market_stale` still describe the watched chart's own data (by design: the chart the viewer looks at).
  - LIVE AUTO (`live_auto_status()` → `/api/live/auto/status`, `health live_auto`, the `live_auto` block of every arm/disarm response): **changed** — same `_traded_stale_info`; new field `stale_symbols` (names); `stale_data` true → `can_trade false`, `trade_block_reason "stale_data"`.
  - `_process_live_auto_verdict`: **changed** — bars of another symbol passed as `md` are ignored (`md = None` when `md["symbol"] != verdict["symbol"]`) and the traded symbol is re-read; stale → `live_auto_blocked` audit event with `reason: "stale_data"` and the symbol, no broker call.
  - Arming LIVE AUTO on frozen data is still accepted (unchanged): the existing design keeps the arm and vetoes + audits every order attempt (`test_phase4_followup.py::test_stale_market_skips_council_no_llm_no_decision_state_flags_and_live_refuses` asserts `armed` stays, lines 360–385). The arm endpoint's own `live_auto` status block now names the stale traded symbols. `arm_live_execution` (`/api/live/arm`, the session arm for manual orders) has no freshness check today and is unchanged — reported, not changed; it moves to the control plane in Deliverable 7.
- Tests: `trading_web/tests/test_phase6_freshness.py` (4 tests; watched `BTCUSDc` fresh, traded `XAUUSDc` frozen 20 M5 bars back, PAPER / simulated): the tick pauses with `stale_data` and `stale_symbols ["XAUUSDc"]`, no job, no model call, empty ledger, `/api/state auto` and `health auto` stale while the top-level `market_stale` is false; the loop's OBSERVE is `stale_data` with `meta.stale_symbol "XAUUSDc"`, ten stages skipped, no order event; gate 11 rejects when XAUUSDc is frozen (explicit snapshot, or the broker's own frozen quote) even with fresh BTCUSDc bars and passes when XAUUSDc is fresh while BTCUSDc is frozen; LIVE AUTO status and arm response show `stale_data` / `stale_symbols ["XAUUSDc"]`, the arm stays, a verdict escorted by BTCUSDc bars is vetoed (`stale_data`, broker calls `[]`, audit `live_auto_blocked`), and the status clears when the data is fresh.
- Module runs: `python -m unittest trading_web.tests.test_phase6_freshness -v` → `Ran 4 tests in 0.486s` / `OK`; three more runs `0.484s`, `0.466s`, `0.477s`, all `OK`. `test_phase4_followup` → `Ran 21 tests in 12.304s` / `OK`.
- Full discovery after this deliverable:
  ```
  Ran 194 tests in 316.944s

  OK (skipped=2)
  ```
  (the 2 skips are the pre-existing `LiveSmokeTests` in `test_trading_web.py`, skipped because `TRADING_WEB_LIVE_SMOKE` is unset; this note first named the wrong tests and was corrected at Deliverable 7.).
- Not done here: Deliverable 6 (performance from the ledger), 7 (Only View audit + control plane), 8 (failure safety), 9 (docs).

## Deliverable 6 — Metrics from the persistent ledger (audit lead 3)

- **Status: Implemented / Tested / Simulated / Connected. Not production ready (PAPER ledger only).** Commit `c594483`.
- Cause of audit lead 3 (`max_drawdown_abs 0.0`, peak == trough, flat curve after a restart, evolution `scored: 0 / unscored: 11`): `/api/state performance` was computed from the mark-to-market display buffer in `paper.json` (`extra["equity_curve"]`, at most 600 points, appended only when its time/equity conditions hold) — a buffer that can be flat or trimmed while the ledger holds every closed trade, and that no longer carries the closes after a restart. The evolution stats were computed from the memory outcomes only (`collect_samples(memory)`), whose rows carry no decision features, so nothing was scorable.
- Changes:
  - `TradingWebApp._performance_block()` (`app.py`): reads `paper.all_closed()` and `paper.ledger.equity_curve()` under the paper lock — the ledger's restart-persistent realized equity (one GENESIS point at the initial balance plus one point per realized event, replayed from `trade_ledger.jsonl` in event order) — and returns `compute_performance(closed, curve, initial_balance, decisions)` plus `equity_curve` (last 600 points, each `{seq, t, ts_epoch, ts, equity, realized_pnl_delta, cumulative_pnl, order_id, event_type}`) and `equity_source: "ledger"`. `peak_equity`, `trough_equity`, `max_drawdown_abs`, `max_drawdown_pct` and `equity_points` come from this curve. The top-level `/api/state equity_curve` (display curve) is unchanged.
  - `performance.compute_performance`: `per_symbol` rows gain `scored` / `unscored` and now carry the same counters as the totals (`trades, wins, losses, be, winrate, total_pnl, total_pnl_r, avg_r, profit_factor, profit_factor_label`); new `per_regime` list with the same row shape (`regime` instead of `symbol`; the regime comes from the trade's `regime` / feature block, `"—"` when absent); new `initial_balance`. `performance.is_scored(trade)` is true when confidence, uncertainty and R:R are all present. The signature is unchanged, so the existing unit test with an explicit curve (`test_phase3.py::PerformanceTests`) still passes.
  - `evolution.collect_samples(memory, closed=None)`: ledger rows first (`_extract_sample` on the ledger's closed rows, `source` = the ledger's `source_mode`, i.e. the PAPER / LIVE label), then memory outcomes whose decision is not in the ledger; sorted by close time when ledger rows are present (`_ts_epoch`). `EvolutionEngine(..., outcomes=...)` — `app.evolution` is built with `outcomes=lambda: self.paper.all_closed()` — and the new `EvolutionEngine.samples()` is what `run_cycle`, `reflect_once`, `tick` and `evolution_view()` consume. The LLM narrative (`_recent_decisions_for_prompt`) is unchanged.
- Reload comparison: the ledger's GENESIS point carries the ledger creation time; on reload the replay re-stamps it from the first stored row (`trade_ledger.py` `_load`), a sub-second difference. Every equity value, `order_id` and whole-second `t` are identical, so the test compares the reloaded curve by `(t, equity, order_id)` and every other performance field exactly.
- Two consecutive losses trip the policy's consecutive-loss circuit breaker (`circuit_breaker=True (consecutive_losses=2>=2)` → `RISK_REJECTED`), so the drawdown test closes loss, win, loss, loss.
- Tests: `trading_web/tests/test_phase6_performance.py` (2 tests; PAPER / simulated data, no network, no model call): four closes through the engine (3 losses) give `paper_trades 4, losses 3, wins 1`, a 5-point ledger curve whose equity equals the running realized balance, `max_drawdown_abs > 0` equal to initial − trough, and a reload (`make_app()` on the same state dir) reproduces every performance field; three closes (two with decision features, one without, none written to memory) give `per_symbol` `(3 trades, 2 scored, 1 unscored)`, `per_regime` TREND_UP / RANGE / "—" and the evolution stats `(total 3, scored 2, unscored 1)` before and after a reload.
- Module runs: `python -m unittest trading_web.tests.test_phase6_performance -v` → `Ran 2 tests in 1.204s` / `OK`; three more runs `1.173s`, `1.143s`, `1.143s`, all `OK`. `test_phase3` → `Ran 15 tests in 1.810s` / `OK`; `test_phase3` + `test_phase4` → `Ran 45 tests in 49.964s` / `OK`.
- Full discovery after this deliverable:
  ```
  Ran 196 tests in 305.828s

  OK (skipped=2)
  ```
- Not done here: Deliverable 7 (Only View audit + control plane), 8 (failure safety), 9 (docs).

## Deliverable 7 — Only View audit and protected control plane

- **Status: Implemented / Tested / Simulated / Connected. Not production ready (the control plane has no authentication beyond loopback + a required header + the confirm phrase; the legacy static UI's mutating buttons now receive 403 until the renderer is wired to the control plane).** Commit `6568ca3`.
- Model: the Agent acts in process (`AgentChartController`, `IndependentRiskPolicy`, `ExecutionEngine`) and never uses HTTP. HTTP has two callers: the human viewer (GET only) and the control plane (`/api/control/*`, explicit server-side confirmation per action).
- Route / permission table (every route of the app; "viewer" = any HTTP client; each row is exercised by `test_phase6_control_plane.py`):

| Method | Path | Who may call it | What a viewer gets |
|---|---|---|---|
| GET | `/`, `/index.html`, `/static/*` | viewer | 200 static files (HEAD also serves these) |
| GET | `/favicon.ico` | viewer | 204 |
| GET | `/api/health` | viewer | 200, now with a `control` block |
| GET | `/api/stream` | viewer | 200 SSE state stream |
| GET | `/api/structure`, `/api/candles`, `/api/watchlist` | viewer | 200 |
| GET | `/api/state` | viewer, read-only | 200; with a `symbol` or `timeframe` query → 403 `viewer_read_only` (the workspace is the Agent's) |
| GET | `/api/ask/history`, `/api/ask/status` | viewer | 200 (404 unknown job) |
| GET | `/api/council/latest`, `/api/council/status`, `/api/council/history` | viewer | 200 (404 unknown job) |
| GET | `/api/auto` | viewer | 200 |
| GET | `/api/live/status`, `/api/live/positions`, `/api/live/audit` | viewer | 200 through the read-only MT5 adapter |
| GET | `/api/live/auto`, `/api/live/auto/status`, `/api/live/auto-status` | viewer | 200 |
| GET | `/api/decisions/<id>` | viewer | 200 (404 unknown id) |
| GET | `/api/journal`, `/api/journal.csv`, `/api/systems`, `/api/evolution` | viewer | 200 |
| GET | `/api/chart/objects`, `/api/chart/activity`, `/api/chart/viewport` | viewer | 200 |
| GET | `/api/control/status`, `/api/control/risk_limits`, `/api/control/audit?limit=` | viewer (read side of the control plane) | 200 |
| GET | any other path | nobody | 404 |
| POST | `/api/auto`, `/api/mode`, `/api/config`, `/api/council/run`, `/api/ask`, `/api/paper/order`, `/api/paper/close`, `/api/paper/reset`, `/api/evolution/cycle`, `/api/evolution/reflect` | nobody (legacy routes) | 403 `viewer_read_only` + `control_path` naming the replacement |
| POST | `/api/live/arm`, `/api/live/disarm`, `/api/live/order`, `/api/live/close`, `/api/live/close_all`, `/api/live/auto/arm`, `/api/live/auto-arm`, `/api/live/auto/disarm`, `/api/live/auto-disarm` | nobody (legacy routes) | 403 `viewer_read_only` + `control_path` |
| POST, PUT, PATCH, DELETE | `/api/chart`, `/api/chart/*` | nobody | 403 `only_view_enforced` (unchanged) |
| PUT, PATCH, DELETE | any other path, including `/api/control/*` | nobody | 405 |
| POST | unknown `/api/*` | nobody | 404 |
| OPTIONS | any path | nobody | 501 — no CORS preflight is ever approved |

  Control plane (`POST /api/control/<action>`; every row needs the `X-Control-Who` header and `confirm` equal to the phrase; POSTs with a non-loopback `Host` header get 403 before any action):

| Action | Confirm phrase | Extra gate inside the app | Body |
|---|---|---|---|
| `pause` / `resume` | `PAUSE` / `RESUME` | refused (409) while `EMERGENCY_STOP` is in force | `reason` (optional) |
| `emergency_stop` | `EMERGENCY_STOP` | — | `reason`; `close_positions: true` closes open PAPER positions through the engine (other modes: skipped with a note) |
| `emergency_release` | `EMERGENCY_RELEASE` | refused (409) when no stop is in force | — |
| `risk_limits` | `SET_RISK_LIMITS` | validated by `RiskPolicyConfig.with_updates` (400 on any invalid name, type, negative, or a value above its cap) | `limits` object |
| `live/arm` / `live/disarm` | `ARM_LIVE` / `DISARM_LIVE` | the existing LIVE gate: 403 when live execution is disabled or the mode is not LIVE; `confirm_live`, `confirm_risk` and `confirm_phrase` ("XAC NHAN LIVE") required (400) | unchanged |
| `live/auto/arm` / `live/auto/disarm` | `ARM_LIVE_AUTO` / `DISARM_LIVE_AUTO` | the existing LIVE AUTO gate (`confirm_auto_risk`, `confirm_phrase`) | unchanged |
| `live/order`, `live/close` | `LIVE_ORDER` / `LIVE_CLOSE` | session token; **new: refused (409, `order_rejected_emergency_stop` audit event) while the emergency stop is in force** | unchanged |
| `live/close_all` | `LIVE_CLOSE_ALL` | session token (the control plane sets the legacy `confirm: true` after its own phrase) | unchanged |
| `auto`, `mode`, `workspace` | `SET_AUTO` / `SET_MODE` / `SET_WORKSPACE` | `mode` keeps the LIVE confirm phrase; `workspace` is the only way to change the symbol / timeframe the Agent works on | unchanged |
| `council/run`, `ask` | `RUN_COUNCIL` / `ASK` | `council/run` refused (409) while paused or stopped | unchanged |
| `paper/order`, `paper/close`, `paper/reset` | `PAPER_ORDER` / `PAPER_CLOSE` / `PAPER_RESET` | orders go through the independent policy, so the emergency gate applies; `paper/reset` re-applies saved limits and the stop | unchanged |
| `evolution/cycle`, `evolution/reflect` | `EVOLUTION_CYCLE` / `EVOLUTION_REFLECT` | — | — |
| unknown action | — | 404 | — |

- Changes:
  - `trading_web/control_plane.py` (new): `ControlPlane.handle(action, body, who)` — `who` comes from the `X-Control-Who` header only (400 `who_required` without it; a custom header cannot be sent cross-origin without the CORS preflight this server never approves), 403 `confirmation_required` (with `required_confirm`) unless `confirm` equals the action's phrase, then the handler; **every attempt (accepted or refused) is appended to `control_audit.jsonl` in the state dir** with `who`, `ts`, `request`, `status`, `ok`, `result` (phrases and session tokens are redacted). `ACTIONS` maps the 22 actions to phrases and handlers; `LEGACY_POST_ROUTES` maps the 19 legacy POST paths to their action. Operator state: pause / resume, emergency stop (the policy gate is activated **first**, then the loop state, so every new order is rejected whatever happens next), emergency release, risk limits (validated, applied to `paper.policy.config`, persisted to `control_limits.json`, re-applied on restart and after `paper/reset` by `reapply()`). Each operator action is also emitted to the activity feed as a `LOOP_STAGE` event with stage `RISK_CHECK` and outcome `agent_paused` / `agent_resumed` / `emergency_stop` / `emergency_released`. `status()` feeds the `control` block of `/api/state`, `/api/health` and `GET /api/control/status`.
  - `trading_web/server.py`: `do_POST` refuses everything outside `/api/control/*` — legacy POST routes 403 `viewer_read_only` (with `control_path`), unknown `/api/*` 404, other paths 405; `/api/chart*` keeps 403 `only_view_enforced`; PUT/PATCH/DELETE 405 everywhere else. `GET /api/state?symbol=…|timeframe=…` → 403 `viewer_read_only`. New GETs: `/api/control/status`, `/api/control/risk_limits`, `/api/control/audit?limit=` (default 50, max 1000). `/api/control/*` POSTs with a non-loopback `Host` header are refused (DNS-rebinding guard). The unused `X-Live-Token` header fallback is removed (the token goes in the body; no caller used the header).
  - `trading_web/agent_loop.py`: `HOLD_STATES = ("PAUSED", "EMERGENCY_STOP")`. A held loop runs **no stage**: all eleven stages are `skipped` with `{"reason": "cycle_paused:<state>"}`, no model call, no order. A stage exception no longer overrides an operator hold with `SAFE_LOCK`. The `loop_state` blocker inside `_stage_risk_check` stays as the backstop for a hold that arrives mid-cycle (tested).
  - `trading_web/app.py`: `self.control = ControlPlane(self)`; `/api/state` gets a `control` block (`loop_state`, `agent_paused`, `emergency_stop`, `emergency_stop_reason`, `circuit_breaker_open`, `live_trading_armed`, `mode`, `risk_limits`), `/api/health` the same without `risk_limits`; `auto.agent_paused`, `auto.emergency_stop`, `auto.paused_reason` (`agent_paused` / `emergency_stop` / `market_stale`); `_auto_tick` returns `{"ran": false, "launched": [], "skipped": "agent_paused" | "agent_emergency_stop", "paused_reason": …}` on a hold without touching `next_cycle_at`; `run_council_async` → 409 on a hold; `_evolution_tick` → `{"enabled": true, "held": …}` on a hold; emergency closes are delivered with origin `emergency` (warn-level journal line); **emergency stop on the LIVE paths**: `live_order` → 409 `order_rejected_emergency_stop` and `_process_live_auto_verdict` → `live_auto_blocked emergency_stop`, both before any broker call (`control.emergency_stopped()`).
  - `trading_web/risk_policy.py`: `RiskPolicyConfig.with_updates(current, updates)` — merges a partial update into a config and refuses unknown names, wrong types, negatives, non-positive integers, bools for numbers, an empty `default_timeframe`, non-dict / non-list containers, `hard_max_risk_pct > 1.0` and `max_risk_per_trade_pct > hard_max_risk_pct`.
  - Tests: `trading_web/tests/control_helpers.py` (new, `as_control` + `CONTROL_HEADERS`) and the HTTP helpers of `test_trading_web.py`, `test_phase2.py`, `test_phase3.py`, `test_phase4.py` now send the legacy POST bodies through `/api/control/<action>` with the phrase and the who header (test bodies unchanged). `test_phase6_loop_stages.py::test_paused_loop_blocks_every_new_order_and_survives_restart` **updated**: `PAUSED` used to let the cycle run the council and block only at RISK_CHECK; it is now the control plane's hold, so the test asserts that all stages are `skipped`, no model call is made and no order exists, plus the unchanged restart / resume checks. Its former mid-flow assertions (`loop_state:PAUSED` blocker, `loop PAUSED — không vào lệnh mới`) moved to the new `test_pause_arriving_mid_cycle_still_blocks_the_order`.
- Audit record: `<state_dir>/control_audit.jsonl`, one row per attempt: `{"id": "au_…", "ts": <iso>, "event": <action>, "data": {"who", "request", "status", "ok", "result"}}`; read with `GET /api/control/audit?limit=N` (newest last). Risk limits: `<state_dir>/control_limits.json`.
- Manual dev-server run (observed 2026-12-27). Started by hand from the worktree with a temporary state dir and a free port (never 8788 / 8789): `python -m trading_web.server --host 127.0.0.1 --port 20760 --state-dir <worktree>\.scratch\d7_devstate --source demo --no-scheduler`; the server banner printed `Mở trình duyệt: http://127.0.0.1:20760`, `Chế độ mặc định: PAPER (mô phỏng) · LIVE read-only cần xác nhận kép` and the temp state dir. Calls were made with `curl.exe --noproxy "*"` through a small driver that only launches the server, calls curl and trims each answer to the keys shown (full capture kept locally in `.scratch/d7_devserver_run.log`); the server process was terminated and the temp state dir removed afterwards (both checked). Read endpoints:
  ```
  GET /api/health                → 200 {"ok": true, "mode": "PAPER", "live_execution_enabled": false, "control": {"loop_state": {"state": "RUNNING", "reason": null, "updated_at": null}, "agent_paused": false, "emergency_stop": false, "emergency_stop_reason": null, "circuit_breaker_open": false, "live_trading_armed": false, "mode": "PAPER"}}
  GET /api/state                 → 200 {"ok": true, "mode": "PAPER", "watched": {"symbol": "XAUUSDc", "timeframe": "M5"}, "loop": {"state": "RUNNING", "reason": null, "updated_at": null, "cycles_completed": 0, "stages": ["OBSERVE", "ANALYZE", "FORM_HYPOTHESIS", "VALIDATE", "RISK_CHECK", "EXECUTE", "MONITOR", "ADAPT", "CLOSE", "EVALUATE", "LEARN"]}, "control": {"loop_state": {"state": "RUNNING", …}, "agent_paused": false, "emergency_stop": false, "emergency_stop_reason": null, "circuit_breaker_open": false, "live_trading_armed": false, "mode": "PAPER", "risk_limits": {"max_risk_per_trade_pct": 0.5, "hard_max_risk_pct": 1.0, "min_rr": 1.5, "require_tp": false, "max_lot": 1.0, "max_daily_loss_pct": 3.0, "max_drawdown_pct": 8.0, "max_open_positions": 2, "max_positions_per_symbol": 1, …}}}
  GET /api/chart/objects         → 200 {"ok": true, "only_view": true, "objects": [], "count": 0, "filters": {"symbol": null, "timeframe": null, "state": null, "kind": null}}
  GET /api/chart/activity?limit=2 → 200 {"ok": true, "only_view": true, "events": [], "count": 0, "latest_seq": 0}
  GET /api/control/status        → 200 {"ok": true, "loop_state": {"state": "RUNNING", "reason": null, "updated_at": null}, "agent_paused": false, "emergency_stop": false, "live_trading_armed": false, "live_execution_enabled": false, "mode": "PAPER", "actions": {"pause": "PAUSE", "emergency_stop": "EMERGENCY_STOP"}}
  GET /api/control/risk_limits   → 200 {"ok": true, "limits": {"max_risk_per_trade_pct": 0.5, "hard_max_risk_pct": 1.0, "min_rr": 1.5, "max_open_positions": 2, "max_daily_loss_pct": 3.0}}
  ```
  Refusals (after all of them `/api/state` still showed `loop_state.state "RUNNING"`, `agent_paused false`, `emergency_stop false`, watched `XAUUSDc M5`, mode `PAPER`):
  ```
  POST /api/control/pause  body {} + X-Control-Who: khoa           → 403 {"ok": false, "error": "confirmation_required", "action": "pause", "required_confirm": "PAUSE", "control": {"action": "pause", "who": "khoa", "audit_id": "au_eda0742d62"}}
  POST /api/control/emergency_stop  body {"confirm":"yes"} + who   → 403 {"ok": false, "error": "confirmation_required", "action": "emergency_stop", "required_confirm": "EMERGENCY_STOP", "control": {"action": "emergency_stop", "who": "khoa", "audit_id": "au_5b80208cf1"}}
  POST /api/control/pause  body {"confirm":"PAUSE"}, no who header → 400 {"ok": false, "error": "who_required", "message": "control actions must carry the X-Control-Who header", "control": {"action": "pause", "who": "", "audit_id": "au_5e382a4a67"}}
  POST /api/control/pause  phrase + who, Host: evil.example         → 403 {"ok": false, "error": "control plane answers loopback clients only"}
  POST /api/mode  body {"mode":"LIVE"}                              → 403 {"ok": false, "error": "viewer_read_only", "message": "Only View: HTTP clients are read-only outside the control plane; state changes go through POST /api/control/<action> with a confirmation.", "control_path": "/api/control/mode"}
  POST /api/chart/objects  body {"confirm":"PAUSE"}                 → 403 {"ok": false, "error": "only_view_enforced", "message": "SuperChart is strictly Only View for external HTTP clients; chart mutations are restricted to AgentChartController."}
  GET /api/state?symbol=BTCUSDc                                    → 403 {"ok": false, "error": "viewer_read_only", "message": "GET /api/state is read-only; the workspace follows the Agent (chart_workspace). Control plane: POST /api/control/workspace."}
  PUT /api/control/pause                                           → 405 {"ok": false, "error": "method not allowed"}
  ```
  Accepted actions (each with `X-Control-Who: khoa` and the phrase):
  ```
  POST /api/control/pause  {"confirm":"PAUSE","reason":"manual check"}                → 200 {"ok": true, "loop_state": {"state": "PAUSED", "reason": "paused by khoa: manual check", "updated_at": "2026-12-27T00:43:40+00:00"}, "control": {"action": "pause", "who": "khoa", "audit_id": "au_46b8ccfee2"}}
  GET /api/state (paused)     → "control": {"loop_state": {"state": "PAUSED", "reason": "paused by khoa: manual check", "updated_at": "2026-12-27T00:43:40+00:00"}, "agent_paused": true, "emergency_stop": false}, "auto": {"agent_paused": true, "auto_paused": false, "paused_reason": "agent_paused"}
  POST /api/control/emergency_stop  {"confirm":"EMERGENCY_STOP","reason":"manual check"} → 200 {"ok": true, "loop_state": {"state": "EMERGENCY_STOP", "reason": "khoa: manual check", "updated_at": "2026-12-27T00:43:41+00:00"}, "closed": [], "note": null, "control": {"action": "emergency_stop", "who": "khoa", "audit_id": "au_506eae3285"}}
  GET /api/health (stopped)   → "control": {"loop_state": {"state": "EMERGENCY_STOP", "reason": "khoa: manual check", "updated_at": "2026-12-27T00:43:41+00:00"}, "agent_paused": false, "emergency_stop": true, "emergency_stop_reason": "khoa: manual check", "circuit_breaker_open": false, "live_trading_armed": false, "mode": "PAPER"}
  GET /api/chart/activity?limit=200 → {"seq": 1, "type": "LOOP_STAGE", "stage": "RISK_CHECK", "outcome": "agent_paused", "label": "Agent PAUSED by khoa"}, {"seq": 2, "type": "LOOP_STAGE", "stage": "RISK_CHECK", "outcome": "emergency_stop", "label": "EMERGENCY STOP by khoa: manual check"}
  POST /api/control/resume  {"confirm":"RESUME"}  (while stopped)                     → 409 {"ok": false, "error": "emergency_stop đang bật — release trước khi resume", "control": {"action": "resume", "who": "khoa", "audit_id": "au_105a2f9d31"}}
  POST /api/control/emergency_release  {"confirm":"EMERGENCY_RELEASE"}                 → 200 {"ok": true, "loop_state": {"state": "RUNNING", "reason": "emergency released by khoa", "updated_at": "2026-12-27T00:43:41+00:00"}, "control": {"action": "emergency_release", "who": "khoa", "audit_id": "au_4d57b333c4"}}
  GET /api/control/audit?limit=100 → {"ok": true, "count": 7, "events": [
    {"id": "au_eda0742d62", "ts": "2026-12-27T00:43:40+00:00", "event": "pause", "data": {"who": "khoa", "status": 403, "ok": false, "request": {}}},
    {"id": "au_5b80208cf1", "ts": "2026-12-27T00:43:40+00:00", "event": "emergency_stop", "data": {"who": "khoa", "status": 403, "ok": false, "request": {}}},
    {"id": "au_5e382a4a67", "ts": "2026-12-27T00:43:40+00:00", "event": "pause", "data": {"who": "", "status": 400, "ok": false, "request": {}}},
    {"id": "au_46b8ccfee2", "ts": "2026-12-27T00:43:41+00:00", "event": "pause", "data": {"who": "khoa", "status": 200, "ok": true, "request": {"reason": "manual check"}}},
    {"id": "au_506eae3285", "ts": "2026-12-27T00:43:41+00:00", "event": "emergency_stop", "data": {"who": "khoa", "status": 200, "ok": true, "request": {"reason": "manual check"}}},
    {"id": "au_105a2f9d31", "ts": "2026-12-27T00:43:41+00:00", "event": "resume", "data": {"who": "khoa", "status": 409, "ok": false, "request": {}}},
    {"id": "au_4d57b333c4", "ts": "2026-12-27T00:43:41+00:00", "event": "emergency_release", "data": {"who": "khoa", "status": 200, "ok": true, "request": {}}}]}
  ```
  (Refused rows show `"request": {}` because the phrase is redacted and those bodies carried nothing else.)
- Tests: `trading_web/tests/test_phase6_control_plane.py` (11 tests; PAPER / simulated data, loopback server on port 0, mock broker for the LIVE rows, no network, no real model call):
  - `RouteTableTests`: 36 GET rows with their status; a completeness check reads every `/…` literal out of the source of `do_GET` and fails if a route is missing from the table; all 19 legacy POST routes 403 `viewer_read_only` even with the right phrase and who header; chart writes 403 `only_view_enforced` for POST/PUT/PATCH/DELETE; 405 / 404 / 501 rows; `GET /api/state` query 403 and the chart following a `workspace` change; a snapshot of watched symbol, mode, auto cycle, positions, closed trades, loop state, jobs, live audit rows, limits and live token is identical before and after every refused request.
  - `ControlHoldTests`: pause (403 without phrase, 400 without who, then `PAUSED`: `_auto_tick` launches nothing, `run_council_async` 409, `run_cycle` all skipped, `_evolution_tick` held, `/api/state`, `/api/health`, `/api/control/status` and the feed show the hold, survives `make_app()` reload; `resume` → `RUNNING`, council 202); a pause arriving after ANALYZE still blocks the order at RISK_CHECK; emergency stop (open PAPER position: gate `emergency_stop_and_circuit_breaker` code `emergency_stop`, second order `RISK_REJECTED`, loop `EMERGENCY_STOP`, visible on every read surface, survives reload with the rebuilt policy stopped again, pause/resume 409, `close_positions: true` closes through the engine with `exit_reason "EMERGENCY_STOP"` + `source_mode "PAPER"` in the ledger, chain valid, `CLOSING_POSITION` event with `rule: emergency_stop`; `emergency_release` → `RUNNING`, gate cleared, release again 409); risk limits (13 invalid bodies → 400 with the policy unchanged; valid set → policy, GET and `/api/state` agree; `max_open_positions` enforced by the next order; survives reload and `paper/reset`).
  - `ControlAuditTests`: every one of the 22 actions × 2 bodies without the phrase → 403 and one audit row each (who, status 403, ok false, `required_confirm`); `who` only from the header; `Host: evil.example` → 403 with no audit row and no state change; accepted pause audited (200, request without `confirm`, result state); handler refusal audited (409); LIVE arm phrases redacted from the audit row; `limit` paging.
  - `ControlPlaneLiveTests` (`live_execution_enabled`, mock broker): default adapter `live_trading_armed` false; `live/arm` refused in PAPER mode, wrong LIVE phrase 400, correct phrase arms, token never in the audit, `live/close_all` needs the token, `live/disarm` disarms; emergency stop blocks `live_order` (409) and a LIVE AUTO verdict (`live_auto_blocked emergency_stop`) with zero broker calls, and both paths are free again after the release.
- Module runs: `python -m unittest trading_web.tests.test_phase6_control_plane` → `Ran 11 tests in 10.067s` / `OK`; with `test_phase6_loop_stages` → `Ran 18 tests in 22.047s` / `OK`. The four legacy HTTP classes after the migration → `Ran 12 tests in 9.874s` / `OK`.
- Full discovery after this deliverable (`python -m unittest discover -s trading_web/tests -p "test_*.py"`):
  ```
  Ran 207 tests in 322.759s
  OK (skipped=2)
  ```
  (the 2 skips are the pre-existing `LiveSmokeTests` `test_live_fcc_council_smoke` and `test_market_source_live_or_labelled_fallback` in `test_trading_web.py`, skipped because `TRADING_WEB_LIVE_SMOKE` is unset — checked with a verbose run of `test_trading_web` + `test_phase5_execution` + `test_chart_model`: `Ran 57 tests in 19.440s` / `OK (skipped=2)`. The dca-bot and MT5 read-only probe tests ran.)
- Known limits, stated plainly:
  - No authentication: `who` is self-declared in the header. Protection = loopback binding of the server (unchanged default `127.0.0.1`), the non-loopback `Host` refusal, the required custom header (forces a CORS preflight that is never approved) and the per-action confirm phrase. A process on this machine can call the control plane.
  - `trading_web/static/*` was not touched (another worker owns the renderer): the legacy UI's mutating buttons now get 403 `viewer_read_only`. Wiring the UI to `/api/control/*` is the follow-up task.
  - `app.risk_limits(symbol)` (config + genome overrides, used by the loop's own pre-checks) is a different object from the order authority's `RiskPolicyConfig`; the control plane sets the latter. A genome override of `max_positions` therefore does not change the policy's `max_open_positions`.
  - No circuit-breaker reset action (not requested); the policy's consecutive-loss breaker clears on its own terms.
  - Evolution ticks are held during `PAUSED` / `EMERGENCY_STOP` (the Agent is stopped as a whole).
- Not done here: Deliverable 8 (failure safety), 9 (docs).

## Deliverable 8 — Failure safety (the owner's Test 8)

- **Status: Implemented / Tested / Simulated / Connected. Not production ready (PAPER account with the Phase 5 simulated broker adapter only; the broker faults are the adapter's fault hooks, no real broker was involved).** Commits `6f9c74c` (code + tests) and `0419d72` (regression test: `resume` cannot bypass a broker lock).
- Requirement: a broker disconnect, stale data, an LLM/agent error or an exception inside a cycle put the loop into a safe state — no new orders, the state visible in `/api/state` and as a stage outcome in the activity feed, retries bounded and idempotent, and `reconcile_with_broker()` before any new order after recovery; tests with the Phase 5 fault hooks, never depending on the network or on a real model call.
- Safe states. "Stage outcome" is a `LOOP_STAGE` event in `GET /api/chart/activity` (`stage`, `outcome`, `label`, `meta`, `cycle_id`); every row is asserted by a test listed below.

| Cause | Loop state (`loop.state`, `loop.reason`) | Stage outcome | `/api/state` | What does not happen |
|---|---|---|---|---|
| FCC gateway unhealthy at the scheduler tick | `SAFE_LOCK`, `agent_error: FCC OFFLINE: <error>` | `VALIDATE agent_error`, `meta.reason "fcc_offline"`, `consecutive_failures`, `cooldown_until`, `backoff_sec` (own cycle id, no cycle ran) | `loop.state`, `loop.reason`, `auto.safe_lock true`, `auto.paused_reason "safe_lock"`, `auto.consecutive_failures`, `auto.cooldown_until`, `auto.backing_off`, `auto.last_error "FCC OFFLINE: …"` | no cycle, no model call (`client.calls == []`), no ledger row; a tick inside the cooldown is skipped (`"cooldown"`) with no second event |
| Every analyst fails, or the judge fails (model error while the gateway is healthy) | `SAFE_LOCK`, `agent_error: <error>` | `VALIDATE agent_error`, `meta {decision_id, action "WAIT", error, market_source, is_demo_data}`; the 7 later stages `skipped` with `reason "cycle_paused:agent_error"` | `loop.state`, `loop.reason`, `auto.safe_lock`, `auto.paused_reason "safe_lock"`, `auto.consecutive_failures 1`, `auto.cooldown_until` set | 3 model calls (all analysts fail) or 4 (judge fails): no risk-review call, no `SUBMITTING_ORDER` / `ORDER_FILLED` / `ORDER_REJECTED` event, no ledger row; the failed verdict is still recorded in memory (`decision_count() == 1`) |
| Exception inside a stage (e.g. `sync_market_analysis` raising) | `SAFE_LOCK`, `<STAGE>: <ExceptionType>: <message>` (`ANALYZE: RuntimeError: simulated analysis failure`) | that stage `error` with `meta.error`; the later stages `skipped` | `loop.state`, `loop.reason`, `auto.safe_lock`, `auto.paused_reason "safe_lock"` | no order from that cycle |
| Broker disconnect before a cycle (adapter `simulate_disconnect`) | `SAFE_LOCK`, `broker_disconnected: <error>` | `OBSERVE broker_disconnected`, `meta.engine_connected false`, `meta.broker_error`; the 10 later stages `skipped` with `reason "cycle_paused:broker_disconnected"` | `loop.state`, `loop.reason`, `auto.safe_lock`, `auto.paused_reason "safe_lock"`, `positions []` | no model call, no order |
| Order submitted, timeout after the broker accepted (`simulate_timeout_after_accept`) | `SAFE_LOCK`, `broker_disconnected: simulated_timeout…` | `EXECUTE blocked`, `meta.status "ORDER_SUBMITTED"`, `meta.block_reasons`; MONITOR … LEARN `skipped`; chart: exactly one `SUBMITTING_ORDER` (with `meta.sl`), the entry plan stays `active` | `auto.safe_lock`, `auto.paused_reason "safe_lock"` | no `ORDER_FILLED` / `ORDER_REJECTED` until reconciliation resolves it; exactly one `submit_market_order` call, the order is never re-sent |
| Order submitted, timeout before the broker accepted (`simulate_timeout_before_accept`) | same | same | same | same; reconciliation closes it as `ORDER_REJECTED` / `reconciled_absent_on_broker`, the next order is a fresh decision (`sent == ["XAUUSDc", "XAUUSDc"]`) |
| Stale data at the scheduler tick (every traded symbol stale) | `RUNNING` (the auto cycle is paused, the loop is not locked) | `OBSERVE stale_data`, `meta {reason "market_stale", stale_symbol, stale_symbols, last_bar_time, stale_sec, stale_limit_sec}` | `auto.market_stale`, `auto.paused_reason "market_stale"`, `auto.auto_paused`, `auto.stale_symbols`, top-level `market_stale`, `last_bar_time`, `stale_sec` | no cycle, no model call; resumes by itself when the data is fresh. Inside a cycle the same data gives `OBSERVE stale_data` and the later stages `skipped` (Deliverable 5) |
| Operator hold `PAUSED` / `EMERGENCY_STOP` (Deliverable 7) | unchanged | all 11 stages `skipped` (`cycle_paused:paused` / `cycle_paused:emergency_stop`) | `auto.agent_paused` / `auto.emergency_stop`, `auto.paused_reason` | no stage, no model call, no order |

- Recovery: `SAFE_LOCK` is released only by a successful OBSERVE. `paper.mark()` runs `engine.reconcile_with_broker()` first; when the engine is no longer locked the loop returns to `RUNNING` with reason `recovered: broker reconciliation ok`. The FCC-offline test, both submit-timeout tests and the resume test wrap `reconcile_with_broker` and `submit_market_order` on the engine and assert that the first engine call after recovery is `reconcile_with_broker` (`order[0] == "reconcile_with_broker"`) before any `submit_market_order` (also `test_phase6_execution_engine.py:341`); the agent-error and HTTP tests assert recovery through the stage outcomes and the loop state. In `RISK_CHECK` the `loop_state:<STATE>` blocker stays as the backstop for a lock that arrives mid-cycle. `PAUSED` / `EMERGENCY_STOP` never release by themselves (control plane only).
- An operator `resume` during a broker lock does not bypass it (`OperatorResumeTests::test_resume_cannot_bypass_a_broker_lock`, commit `0419d72`): after a disconnect the loop is `SAFE_LOCK broker_disconnected: …`; `resume` answers 200 and sets `RUNNING`; with the broker still down the next cycle gives `OBSERVE broker_disconnected`, all 10 later stages `skipped`, no ledger row, and the loop is `SAFE_LOCK` again; with the broker back the next cycle gives `OBSERVE ok`, `EXECUTE filled`, `reconcile_with_broker` first, loop `RUNNING` with reason `recovered: broker reconciliation ok`, 1 ledger trade.
- Timed-out orders and the chart: the order's true state is unknown at the timeout, so the chart shows `SUBMITTING_ORDER` only. `AgentLoop._unresolved` holds such order ids (seeded from the ledger's `submitted_unconfirmed_trades()` when the loop starts, so it survives a restart); at every OBSERVE `_report_resolved_orders()` reports each resolved order exactly once, from the ledger's status only: `ORDER_FILLED` with the broker ticket, the actual fill price / volume and the fill time (plan objects consumed with `meta.filled`, `meta.ticket`), or `ORDER_REJECTED` with `block_reasons ["reconciled_absent_on_broker"]` (plans cancelled). The OBSERVE meta carries `orders_resolved: [{order_id, status, ticket}]`.
- Retries are bounded and idempotent:
  - Gateway offline: exponential backoff 15 s, 30 s, … capped at 300 s (`live.backoff_base_sec` / `live.backoff_max_sec`), one attempt per cooldown. Asserted: `(1, 15)` then `(2, 30)`, reset to `0` / `None` after a recovered cycle.
  - Model error with a healthy gateway: at most 5 model calls per cycle (3 analysts, judge, risk review — a failed analyst set stops after 3, a failed judge after 4), one cycle per auto interval (≥ 30 s), and the failed cycle now counts for the same backoff.
  - Orders: one submission per decision (ledger idempotency key). A timed-out order is never re-sent: reconciliation adopts it (`POSITION_OPEN` with the broker ticket; the after-accept test ends with `sent == ["XAUUSDc"]` after three cycles) or closes it (`ORDER_REJECTED`, terminal). The next order is a new decision that passes `RISK_CHECK` (independent policy pre-check, 11 gates) again. The ledger chain stays valid in every test (`verify_chain().valid`).
- Changes:
  - `trading_web/onchart_bridge/council.py`: `_fallback_wait` verdicts carry `"fallback": True` — no model answer backs them.
  - `trading_web/agent_loop.py`: `_stage_validate` reports a fallback verdict as `agent_error` (stage meta keeps the error and the data label), sets `SAFE_LOCK` / `agent_error: <error>` unless an operator hold is in force, and pauses the cycle; the verdict is still stamped (`market_source`, `is_demo_data`, …) and recorded in memory. `_stage_execute`: an outcome that left the engine locked pauses the cycle, locks the loop and emits `SUBMITTING_ORDER` instead of `ORDER_REJECTED`. New `emit_hold()` for safe states the scheduler reaches before any cycle, `_unresolved` and `_report_resolved_orders()` as above.
  - `trading_web/app.py`: `_auto_tick` emits `OBSERVE stale_data` (all symbols stale) and `VALIDATE agent_error` + `SAFE_LOCK` (FCC offline) before it returns; `_auto_view` adds `safe_lock` and the `paused_reason` value `"safe_lock"`; `_run_council_job` runs the backoff bookkeeping before the job reads as finished (a test could observe a `done` job whose `consecutive_failures` was not reset yet), counts a fallback verdict as a failure, and logs an `OSError` from the config write instead of leaving the job `running`.
- Tests: `trading_web/tests/test_phase6_failure_safety.py` (9 tests; PAPER / simulated data, loopback server on port 0 for the HTTP class, mock FCC, no network, no real model call):
  - `FccOfflineTests::test_fcc_offline_at_the_tick_is_a_visible_safe_state_with_bounded_retries` — the offline row, the cooldown skip, the backoff `(1, 15)` → `(2, 30)`, then recovery with a healthy client: cycle runs, `EXECUTE filled`, `reconcile_with_broker` first, `RUNNING`, failures `0`.
  - `AgentErrorTests::test_every_analyst_failing_is_an_agent_error_safe_state_then_recovers` — the agent-error row through `run_council_async` (VALIDATE meta exactly `{decision_id, action, error, market_source, is_demo_data: true}`, 3 model calls, `decision_count() == 1`, failures `1`, cooldown set), then a recovered cycle fills.
  - `AgentErrorTests::test_judge_failing_is_an_agent_error_safe_state_without_an_order` — judge only fails (`_FailingFCC(only="Thực thi")`): 4 model calls, no order event, no ledger row.
  - `SubmitTimeoutTests::test_submit_timeout_after_accept_is_adopted_by_reconciliation_not_resubmitted` — the broker holds 1 position while `ledger.open_positions()` is empty; a viewer poll (`get_state()`) makes the ledger follow the broker while the chart shows nothing yet and the loop stays `SAFE_LOCK`; the next OBSERVE reports `orders_resolved == [{order_id, POSITION_OPEN, ticket}]`, exactly one `ORDER_FILLED` (decision id + broker ticket, non-null `t`), plans consumed with `meta.filled`, loop `RUNNING 'recovered: broker reconciliation ok'`; two more cycles leave `sent == ["XAUUSDc"]` and the same single `ORDER_FILLED`.
  - `SubmitTimeoutTests::test_submit_timeout_before_accept_is_closed_by_reconciliation_and_not_retried` — the broker holds nothing; the next OBSERVE reports `ORDER_REJECTED` / `reconciled_absent_on_broker` with one `ORDER_REJECTED` event (`block_reasons`, `order_id`) for that decision; that cycle's fresh decision fills (`sent == ["XAUUSDc", "XAUUSDc"]`).
  - `FailureHttpTests::test_broker_disconnect_is_visible_over_http_and_recovers`, `::test_stale_data_at_the_tick_is_visible_over_http`, `::test_agent_error_and_an_in_cycle_exception_are_visible_over_http` — the same states over real HTTP (`GET /api/state`, `GET /api/chart/activity`), each ending in `RUNNING` / a filled order after recovery.
  - `OperatorResumeTests::test_resume_cannot_bypass_a_broker_lock` — the resume paragraph above.
- Module runs: `python -m unittest trading_web.tests.test_phase6_failure_safety` → on commit `6f9c74c` `Ran 8 tests in 47.721s` / `OK` and `Ran 8 tests in 32.095s` / `OK`; with the resume test (commit `0419d72`) `Ran 9 tests in 34.145s` / `OK`.
- Full discovery (`python -m unittest discover -s trading_web/tests -p "test_*.py"`) after this deliverable, on `6f9c74c` (`.scratch/d8_discovery.log`):
  ```
  Ran 215 tests in 342.033s
  OK (skipped=2)
  ```
  and on the final test tree `0419d72` (`.scratch/d8_discovery_2.log`):
  ```
  Ran 216 tests in 345.996s
  OK (skipped=2)
  ```
  (207 before + 9 new; the 2 skips are the pre-existing `LiveSmokeTests`, which need `TRADING_WEB_LIVE_SMOKE`.)
- Known limits, stated plainly:
  - `GET /api/state` and `GET /api/candles` mark the paper account (pre-existing): every viewer poll runs the simulated SL/TP check and `reconcile_with_broker()`. A read places no order and never releases the lock, but it can resolve a timed-out order before the loop's next OBSERVE; the chart then learns the outcome at that OBSERVE (the after-accept test covers this order of events).
  - A timed-out order that is filled and closed before the next OBSERVE (e.g. by its SL during the lock) gets its `CLOSING_POSITION` event before its `ORDER_FILLED` event.
  - An adopted order is reported on the current cycle's chart timeframe; the ledger record keeps the symbol only.
  - `SAFE_LOCK` is released by reconciliation alone: no operator acknowledgement and no N-clean-cycles rule. An operator `resume` during a broker lock is temporary — the next OBSERVE locks again until reconciliation succeeds (tested).
  - The timeout row's loop reason is asserted by its prefix `broker_disconnected: simulated_timeout`; the suffix is the engine's error string (`simulated_timeout_after_broker_accept` / `simulated_timeout_before_broker_accept`).
  - Fault-hook coverage: `simulate_disconnect` and both timeouts run through the loop (this module) and at engine level (`test_phase5_execution.py`); `simulate_reject` at app level (`test_phase6_execution_engine.py:234`) and engine level (`test_phase5_execution.py`); `simulate_partial_fill` only in the Phase 5 engine suite (`test_phase5_execution.py:372`), never through the loop.
  - A simulated adapter fault stands in for a real broker disconnect; no real broker was involved.
- Not done here: Deliverable 9 (docs).

## Deliverable 9 — Run and configuration documentation

- **Status: Implemented / Tested / Simulated / Connected. Not production ready (documentation of a PAPER-only backend).** Commit `a837d75` (docs). This section is committed after it.
- What was written:
  - `docs/PHASE6_LOOP.md` (new, 414 lines, English; `docs/SUPERCHART_AGI_ARCHITECTURE.md` was neither created nor edited — another worker owns it):
    - §1 the model: the Agent acts in process through `AgentChartController` + `ChartObjectRegistry`, `IndependentRiskPolicy`, `ExecutionEngine` + `TradeLedger`, `AgentLoop`; HTTP has two callers only (viewer `GET`; control plane `POST /api/control/<action>`).
    - §2 the loop: the four states (`RUNNING / PAUSED / EMERGENCY_STOP / SAFE_LOCK`) with what sets each, what clears each and what a cycle does in it; the scheduler tick decision tree (`_auto_tick` → `run_council_async` → `_run_council_job` → `AgentLoop.run_cycle`); what each of the 11 stages does; a table of every stage outcome with its `meta` keys; the failure-safety table of the owner's Test 8 (cause → loop state → stage outcome → `/api/state` fields) and the recovery rules.
    - §3 stage events and the activity feed: query (`limit`, `since_seq`, `symbol`), event fields, every event type with its `meta`, the trade state → chart mapping of Test 4, and the exit reasons.
    - §4 the route / permission table (same table as below).
    - §5 the control plane: the header, the confirm phrase, the loopback guard, the audit record, the 22 actions with phrases, extra gates and handler bodies, the read side.
    - §6 every field the chart renderer needs: `GET /api/state` (top-level keys and the blocks `watched`, `chart_workspace`, `loop`, `control`, `auto`, freshness, `market`, `account`, `positions[]`, `orders[]`, `closed_trades[]`, `paper_stats`, `performance`, `equity_curve`, `council`); `GET /api/chart/objects` (query, response, object schema, per-kind `coords` / `source` / `meta`); `GET /api/chart/activity`, `GET /api/chart/viewport`, `GET /api/candles`.
    - §7 where the ledger and audit records live (the state dir and every file in it); §8 running the loop on PAPER in four steps.
  - `trading_web/README.md` (Vietnamese; +224 / −55 lines):
    - New section "Cấu hình `RiskPolicyConfig`": a 24-row table `config.json` key → `RiskPolicyConfig` field → value with the shipped `config.json` → gate; the two gates without a config key (`duplicate_order_protection`, the `emergency_stop` code); the evaluation order; how to change limits at runtime through `POST /api/control/risk_limits` with the exact error codes (400 `who_required`, 403 `confirmation_required`, 400 `risk limits không hợp lệ: …`); where `control_limits.json` lives and when it is re-applied; the note that `app.risk_limits()` is a different object.
    - New section 5D "Vòng lặp Agent tự chủ ở PAPER": run on a free port with a temporary state dir and `--source demo`; set the Agent's workspace; enable AUTO; run a manual cycle (which never opens an order); observe through the GETs; stop (auto off, pause, emergency stop with `close_positions`, release, resume); the loop-state table; the ledger and audit file table.
    - Every mutating call in sections 5, 5B, 5C and 6 rewritten in control-plane form (`X-Control-Who` header + `confirm` phrase) with the 400 / 403 / 409 / 423 codes; the 19 legacy POST routes documented as 403 `viewer_read_only`; new GET rows (`/api/chart/objects|activity|viewport`, `/api/control/status|risk_limits|audit`); the architecture diagram; the feature list (a council HOLD no longer closes a position; exits by SL/TP, council CLOSE, structure invalidation, day risk gates); the test section (Phase 5 / 6a modules, the measured discovery time, the evidence pointer); the folder tree with the Phase 5 / 6a modules and tests; the runtime state files; troubleshooting rows for `SAFE_LOCK`, 403 `viewer_read_only` from UI buttons, 400 `who_required` / 403 `confirmation_required`, and changing the Agent's workspace.
- Verification (Golden Rule — nothing in the two documents is taken from memory):
  - Doc smoke on a real loopback server bound to port 0 (fake FCC, mock broker, demo source, temporary state dir; scratch script `.scratch/d9_doc_smoke.py`, not committed): `Ran 1 test in 3.562s` / `OK`. It exercised and captured the exact responses quoted in the documents (`.scratch/d9_doc_smoke.txt`): `auto` without the header → 400 `who_required`; wrong confirm → 403 `confirmation_required` + `required_confirm "SET_AUTO"`; legacy `POST /api/live/auto/arm`, `/api/auto`, `/api/config` → 403 `viewer_read_only` + `control_path`; `PUT /api/control/auto` → 405; `POST /api/chart/objects` → 403 `only_view_enforced`; `workspace` → 200; `auto` → 200; `interval_sec 10` → 400 "interval_sec phải trong khoảng 30..600"; `council/run` → 202 with `job_id`; `council/run` while paused → 409 "agent is PAUSED — no council cycle"; pause / resume / emergency_stop / emergency_release responses; `risk_limits` accepted and its three invalid forms; `paper/reset` keeps the limits set before (0.25 / 2.0); `paper/order` → `FILLED`, `is_simulated true`; `paper/close`; `ask` → 202 `read_only true`; `/api/control/audit` events; the key lists of `/api/state`, `/api/health`, `loop`, `control`, `journal.performance` and `state.performance`.
  - Ledger and state-file facts from one PAPER round trip in a temporary state dir (`.scratch/d9_ledger_dump.txt`): the state entries, 9 ledger rows, the row keys (`entry_hash, event_id, event_type, order_id, payload, prev_hash, seq, ts, ts_epoch`), the event types `TRADE_CREATED` / `STATE_TRANSITION` / `PENDING_INTENT`, the first transition `SIGNAL_DETECTED → SIGNAL_VALIDATED` with note `signal_parameters_validated`.
  - Every value in the `RiskPolicyConfig` table was read from `trading_web/config.json` (`live.max_consecutive_losses 2`, `live.deviation 20`, `live.max_volume 1.0`, `risk.max_lot 1.0`, `data.max_stale_bars 10`, …) and from the policy built from it; every field list was read from the source or from a captured response; the server CLI flags (`--port`, `--state-dir`, `--source`, `--no-scheduler`) and `TRADING_WEB_STATE_DIR` were grepped before being cited.
  - Three statements written first were wrong and were corrected before the commit after re-reading the source: `/api/chart/activity` has no `state` query (only `limit`, `since_seq`, `symbol`); `paper.engine.json` holds the simulated broker's positions / orders / deals / balance, not the engine lock; a `SAFE_LOCK` is cleared by the next OBSERVE that finds the engine unlocked, whatever raised it, or by control plane `resume` — not by reconciliation only. The markdown tables of both files were checked for a consistent cell count (0 mismatches; two pre-existing broken rows of the README API table were fixed in passing).
  - No Python file changed in this deliverable: `git diff --stat 0419d72..a837d75` lists `PHASE6A_REPORT.md`, `docs/PHASE6_LOOP.md`, `trading_web/README.md` only (3 files, 696 insertions, 55 deletions).
- Known limits, stated plainly:
  - The documents describe the backend as implemented in Phase 6a. The static UI is not wired to the control plane, so the README's UI-button steps now say that those buttons get 403 until the renderer follow-up.
  - The README's curl examples follow the README's existing form (`curl.exe` in a `powershell` fence, JSON bodies not escaped for Windows PowerShell 5.1 quoting); only the section 6 example uses the escaped form.
  - No real model was called for this deliverable; the manual-cycle statement ("never opens an order") comes from the code path and the smoke's response, not from a live council run.

## Final summary

### Commits on `superchart-phase6`

Base: merge commit `da5d585` (merge of `superchart-phase5`; `faff72c` merged `superchart-phase4` before it).

| Deliverable | Code / tests | Report |
|---|---|---|
| 1 Loop stages as chart activity | `cacbb23` | in `cacbb23` |
| 2 Analysis drawn on the chart | `13e613e` | in `13e613e` |
| 3 All trades through the execution engine | `20f3885` | `da16a1f` |
| 4 Position management and exits | `74d44b5` | `c831f29` |
| 5 Per-symbol data freshness | `08cdd70` | `e34a304` |
| 6 Metrics from the persistent ledger | `c594483` | `9adb84a` |
| 7 Only View audit and protected control plane | `6568ca3` | `5227dc8` |
| 8 Failure safety | `6f9c74c`, `0419d72` (resume regression test) | `0d90924` |
| 9 Run and configuration documentation | `a837d75` | `818ec7b` (this section), then one report-only commit that records the manual dev-server check re-run (Tests below) |

### `git diff --stat da5d585..a837d75`

```
 PHASE6A_REPORT.md                                 | 340 ++++++++++
 docs/PHASE6_LOOP.md                               | 414 ++++++++++++
 trading_web/README.md                             | 279 +++++++--
 trading_web/agent_activity.py                     | 328 +++++++++-
 trading_web/agent_loop.py                         | 574 +++++++++++++++++
 trading_web/app.py                                | 456 +++++++-------
 trading_web/chart_registry.py                     |  27 +-
 trading_web/control_plane.py                      | 229 +++++++
 trading_web/evolution.py                          |  50 +-
 trading_web/execution_engine.py                   | 346 ++++++++--
 trading_web/onchart_bridge/council.py             |   2 +
 trading_web/paper.py                              | 729 ++++++++++++++--------
 trading_web/performance.py                        |  92 +--
 trading_web/risk_policy.py                        |  47 +-
 trading_web/server.py                             | 133 ++--
 trading_web/tests/control_helpers.py              |  20 +
 trading_web/tests/test_phase2.py                  | 110 ++--
 trading_web/tests/test_phase3.py                  |   4 +-
 trading_web/tests/test_phase4.py                  |   4 +-
 trading_web/tests/test_phase4_followup.py         |  10 +-
 trading_web/tests/test_phase6_chart_analysis.py   | 328 ++++++++++
 trading_web/tests/test_phase6_control_plane.py    | 481 ++++++++++++++
 trading_web/tests/test_phase6_execution_engine.py | 640 +++++++++++++++++
 trading_web/tests/test_phase6_exits.py            | 308 +++++++++
 trading_web/tests/test_phase6_failure_safety.py   | 444 +++++++++
 trading_web/tests/test_phase6_freshness.py        | 192 ++++++
 trading_web/tests/test_phase6_loop_stages.py      | 287 +++++++++
 trading_web/tests/test_phase6_performance.py      | 106 ++++
 trading_web/tests/test_trading_web.py             |  16 +-
 trading_web/trade_ledger.py                       |  17 +-
 30 files changed, 6211 insertions(+), 802 deletions(-)
```

Not in the diff (checked): `trading_web/static/*`, `trading_web/config.json`, `docs/SUPERCHART_AGI_ARCHITECTURE.md`, any requirements / dependency file. The commits after `a837d75` change `PHASE6A_REPORT.md` only; `git diff --shortstat da5d585..HEAD` on the last one is `30 files changed, 6373 insertions(+), 802 deletions(-)`.

### Tests

- Whole discovery on the final tree `a837d75` (`python -m unittest discover -s trading_web/tests`, no network, no real model call, HTTP on port 0; `.scratch/d9_discovery_final.log`):
  ```
  Ran 216 tests in 391.865s
  OK (skipped=2)
  ```
  0 failures, 0 errors. The 2 skips are the pre-existing `LiveSmokeTests` (`TRADING_WEB_LIVE_SMOKE` unset). The log prints three tracebacks, none from a failing test: the pre-existing `FileNotFoundError … decisions.jsonl.tmp` of a background council job writing after a test's `tearDown` (reported in Deliverable 1, reproduced before Phase 6a) and the two faults the tests inject on purpose (`RuntimeError: simulated analysis failure`, `RuntimeError: chart analysis exploded`).
- Previous whole discoveries: `0419d72` `Ran 216 tests in 345.996s` / `OK (skipped=2)`; `6f9c74c` `Ran 215 tests in 342.033s` / `OK (skipped=2)`; merge base `da5d585` `Ran 155 tests in 27.631s` / `OK (skipped=2)`.
- Doc smoke for this deliverable: `Ran 1 test in 3.562s` / `OK`.
- Manual dev-server curl check, re-run after `818ec7b` on a free port with a temporary state dir (`.scratch/d7_devserver_run.py`: `python -m trading_web.server --host 127.0.0.1 --port 53800 --state-dir .scratch/d7_devstate --source demo --no-scheduler`, `curl.exe --noproxy "*"`, `X-Control-Who: khoa`; log `.scratch/d9_devserver_run.log`, 88 lines, `exit=0`; the server process was terminated and the state dir removed afterwards):
  - 200: `GET /api/health` (`mode PAPER`, `live_execution_enabled false`, `live_trading_armed false`), `/api/state` (`watched XAUUSDc M5`, loop `RUNNING`), `/api/chart/objects` (`only_view true`, 0 objects), `/api/chart/activity?limit=2`, `/api/control/status`, `/api/control/risk_limits` (`max_risk_per_trade_pct 0.5`, `hard_max_risk_pct 1.0`, `min_rr 1.5`, `max_open_positions 2`, `max_daily_loss_pct 3.0`).
  - refused, and the loop is still `RUNNING` on `XAUUSDc` / `M5` afterwards: `POST /api/control/pause {}` → 403 `confirmation_required`; `POST /api/control/emergency_stop {"confirm":"yes"}` → 403 `confirmation_required`; `POST /api/control/pause {"confirm":"PAUSE"}` without `X-Control-Who` → 400 `who_required`; the same with `Host: evil.example` → 403 `control plane answers loopback clients only`; `POST /api/mode {"mode":"LIVE"}` → 403 `viewer_read_only`; `POST /api/chart/objects` → 403 `only_view_enforced`; `GET /api/state?symbol=BTCUSDc` → 403 `viewer_read_only`; `PUT /api/control/pause` → 405 `method not allowed`.
  - accepted: `pause {"confirm":"PAUSE","reason":"manual check"}` → 200 `PAUSED`; `emergency_stop` → 200 `EMERGENCY_STOP` with `closed: []`; `resume` while stopped → 409; `emergency_release` → 200 `RUNNING`; `/api/chart/activity` lists `LOOP_STAGE` seq 1 `agent_paused` (Agent PAUSED by khoa) and seq 2 `emergency_stop`; `GET /api/control/audit?limit=100` returns 7 records (three refused control POSTs, the accepted pause and emergency stop, the refused resume, the release).
- No test was weakened or skipped to get green. One test was updated with its meaning changed on purpose and is documented: `test_phase6_loop_stages.py::test_paused_loop_blocks_every_new_order_and_survives_restart` (a `PAUSED` loop now runs no stage at all; its former mid-flow assertions moved to `test_pause_arriving_mid_cycle_still_blocks_the_order`). Phase 2's `HOLD` test was changed by Deliverable 4 together with the behaviour it pins (a council HOLD keeps the position; CLOSE closes it).

### Route / permission table

| Method | Path | Who may call it | What a viewer gets |
|---|---|---|---|
| GET | `/`, `/index.html`, `/static/*` | viewer | 200 static files (HEAD also serves these) |
| GET | `/favicon.ico` | viewer | 204 |
| GET | `/api/health` | viewer | 200, with a `control` block |
| GET | `/api/stream` | viewer | 200 SSE state stream |
| GET | `/api/structure`, `/api/candles`, `/api/watchlist` | viewer | 200 |
| GET | `/api/state` | viewer, read-only | 200; with a `symbol` or `timeframe` query → 403 `viewer_read_only` (the workspace is the Agent's) |
| GET | `/api/ask/history`, `/api/ask/status` | viewer | 200 (404 unknown job) |
| GET | `/api/council/latest`, `/api/council/status`, `/api/council/history` | viewer | 200 (404 unknown job) |
| GET | `/api/auto` | viewer | 200 |
| GET | `/api/live/status`, `/api/live/positions`, `/api/live/audit` | viewer | 200 through the read-only MT5 adapter |
| GET | `/api/live/auto`, `/api/live/auto/status`, `/api/live/auto-status` | viewer | 200 |
| GET | `/api/decisions/<id>` | viewer | 200 (404 unknown id) |
| GET | `/api/journal`, `/api/journal.csv`, `/api/systems`, `/api/evolution` | viewer | 200 |
| GET | `/api/chart/objects`, `/api/chart/activity`, `/api/chart/viewport` | viewer | 200 |
| GET | `/api/control/status`, `/api/control/risk_limits`, `/api/control/audit?limit=` | viewer (read side of the control plane) | 200 |
| GET | any other path | nobody | 404 |
| POST | `/api/auto`, `/api/mode`, `/api/config`, `/api/council/run`, `/api/ask`, `/api/paper/order`, `/api/paper/close`, `/api/paper/reset`, `/api/evolution/cycle`, `/api/evolution/reflect` | nobody (legacy routes) | 403 `viewer_read_only` + `control_path` naming the replacement |
| POST | `/api/live/arm`, `/api/live/disarm`, `/api/live/order`, `/api/live/close`, `/api/live/close_all`, `/api/live/auto/arm`, `/api/live/auto-arm`, `/api/live/auto/disarm`, `/api/live/auto-disarm` | nobody (legacy routes) | 403 `viewer_read_only` + `control_path` |
| POST | `/api/control/<action>` (22 actions) | control plane: `X-Control-Who` header + `confirm` = the action's phrase, loopback `Host` only | 400 `who_required`, 403 `confirmation_required`, 404 unknown action, 403 non-loopback; every attempt audited in `control_audit.jsonl` |
| POST, PUT, PATCH, DELETE | `/api/chart`, `/api/chart/*` | nobody | 403 `only_view_enforced` |
| PUT, PATCH, DELETE | any other path, including `/api/control/*` | nobody | 405 |
| POST | unknown `/api/*` | nobody | 404 |
| OPTIONS | any path | nobody | 501 — no CORS preflight is ever approved |

The SuperChart follows the Agent's workspace (`/api/state.chart_workspace`, `/api/chart/viewport`); a viewer has no route that changes it.

### Labels

| Deliverable | Implemented | Tested | Simulated | Connected | Production ready |
|---|---|---|---|---|---|
| 1 Loop stages as chart activity | yes | `test_phase6_loop_stages.py` | PAPER / demo bars, fake FCC | in the council job path (`_run_council_job` → `AgentLoop.run_cycle`) | no — paper only; renderer not wired |
| 2 Analysis drawn on the chart | yes | `test_phase6_chart_analysis.py` | demo bars, pinned clock | ANALYZE / VALIDATE stages → `ChartObjectRegistry` → `/api/chart/objects` | no — paper only; renderer not wired |
| 3 All trades through the execution engine | yes | `test_phase6_execution_engine.py`, Phase 5 engine suite | `PaperSimulatedBrokerAdapter`, `TradeLedger` | PAPER branch of EXECUTE, `paper/order`, `paper/close`, `paper/reset`, emergency close | no — PAPER account only |
| 4 Position management and exits | yes | `test_phase6_exits.py` (+ updated Phase 2 tests) | simulated SL/TP, policy gates, structure | OBSERVE / MONITOR / CLOSE stages | no — paper only |
| 5 Per-symbol data freshness | yes | `test_phase6_freshness.py` | demo bars with per-symbol clock | OBSERVE, `_auto_tick`, `_market_stale_info` | no — paper only; LIVE AUTO uses the same evaluation but no live order exists in this phase |
| 6 Metrics from the persistent ledger | yes | `test_phase6_performance.py` | PAPER ledger | `performance`, `equity_curve`, journal, evolution stats | no — PAPER ledger only |
| 7 Only View audit and protected control plane | yes | `test_phase6_control_plane.py` (every route row) | loopback server on port 0 | `server.py` do_GET / do_POST, `ControlPlane` | no — no authentication beyond loopback + header + phrase; static UI not wired |
| 8 Failure safety | yes | `test_phase6_failure_safety.py` (9) | adapter fault hooks, fake FCC | `_auto_tick`, every stage, `paper.mark()` → `reconcile_with_broker()` | no — simulated broker faults stand in for a real broker |
| 9 Documentation | yes | statements verified against source, config and a port-0 smoke | examples on PAPER / DEMO | documents commit `a837d75` | n/a — documentation |

Owner's tests (section 12), backend side: Test 4 (executed state only after the broker confirms) — `test_phase6_execution_engine.py`, `test_phase6_failure_safety.py`; Test 5 (position management) and Test 6 (closing) — `test_phase6_exits.py` (broker TP before a council vote, structure breaks, day risk gates), `test_phase6_execution_engine.py` (broker-side SL/TP closes through the engine, a close delivered once across a restart); Test 7 (Only View) — `test_phase6_control_plane.py`; Test 8 (failure recovery) — `test_phase6_failure_safety.py`; Test 9 (visual clarity) — not verifiable here, the renderer is a follow-up task.

### Not done / limits, stated plainly

1. `trading_web/static/*` is untouched (instruction): the renderer does not draw the new chart kinds and the legacy UI's mutating buttons get 403 `viewer_read_only` until the renderer is wired to `/api/control/*` and `/api/chart/*` (follow-up task).
2. `docs/SUPERCHART_AGI_ARCHITECTURE.md` was not written (another worker owns it); `docs/PHASE6_LOOP.md` covers the loop, stage events, wiring, the route table, the control plane and the chart API fields.
3. The control plane has no authentication: `who` is self-declared. Protection = loopback `Host` refusal, the required custom header (no CORS preflight is ever approved) and the per-action confirm phrase. A process on this machine can call it.
4. PAPER / simulated only: `live_trading_armed` stays `False`; no real order was sent, modified or closed; the read-only MT5 adapter stays read-only and scoped to magic `20261224`; the LIVE paths are unchanged and only covered by the existing mock tests.
5. No PAPER SL/TP modification path exists, so the loop never emits `MODIFYING_SL_TP` and the ledger state `POSITION_MODIFIED` has no trigger in PAPER (the controller API exists).
6. `simulate_partial_fill` is covered at engine level only, never through the loop.
7. A timed-out order that is filled and closed before the next OBSERVE gets its `CLOSING_POSITION` event before its `ORDER_FILLED` event; an adopted order is reported on the current cycle's chart timeframe.
8. `SAFE_LOCK` is released by the next OBSERVE that finds the engine unlocked or by control plane `resume`: no operator acknowledgement and no N-clean-cycles rule. `PAUSED` / `EMERGENCY_STOP` are released by the control plane only.
9. `GET /api/state` and `GET /api/candles` mark the paper account (pre-existing): a read places no order and never releases the lock, but it can resolve a timed-out order; the chart learns the outcome at the next OBSERVE.
10. `app.risk_limits()` (council pre-check thresholds, genome overrides) and the policy's `RiskPolicyConfig` are separate objects; the control plane sets the latter. There is no circuit-breaker reset action (not requested).
11. Evolution ticks are held during `PAUSED` / `EMERGENCY_STOP`. `close_positions` on `emergency_stop` closes PAPER positions only (other modes: skipped with a note).
12. A manual (non-automatic) cycle on stale data continues to `RISK_CHECK`, where the policy blocks with `stale_data`; an automatic cycle stops at `OBSERVE stale_data` (pre-existing manual path kept).
13. The test log prints the pre-existing `decisions.jsonl.tmp` traceback of a background council job writing after a test's `tearDown` (the test passes; present before Phase 6a). Reported, not silenced.
14. Safety constraints honoured: no push, no pull request, no dependency added, `trading_web/config.json` unchanged, the production app / its state dir / port 8788 and port 8789 never touched (tests bind port 0; the manual dev-server run of Deliverable 7 used port 20760 with a temporary state dir under `.scratch/`; the server process was terminated and the state dir removed afterwards).
