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
