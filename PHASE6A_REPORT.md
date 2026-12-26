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
