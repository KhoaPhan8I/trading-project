# Phase 6a — the Agent loop, the chart API and the control plane

Scope: `trading_web` after Phase 6a (branch `superchart-phase6`). This document is for the person who
wires the SuperChart renderer to the backend and for the operator who runs the loop on PAPER. The
architecture overview lives in `docs/SUPERCHART_AGI_ARCHITECTURE.md` (owned by another worker); the
run and configuration instructions live in `trading_web/README.md`; the evidence (commits, test
summary lines, measured limits) lives in `PHASE6A_REPORT.md` at the worktree root.

Everything here runs on PAPER / simulated data. `live_trading_armed` stays `False`; the LIVE paths are
unchanged and gated exactly as before Phase 6a.

## 1. Model

- The Agent acts **in process**: it observes, analyses, draws, decides, trades and evaluates through
  Python objects — `AgentChartController` + `ChartObjectRegistry` (chart), `IndependentRiskPolicy`
  (risk), `ExecutionEngine` + `TradeLedger` (execution), `AgentLoop` (the cycle). The loop never
  calls HTTP and nothing in it bypasses these objects.
- HTTP has two kinds of callers only:
  - the **viewer**: `GET` only. A viewer cannot change what the Agent works on (symbol / timeframe),
    nor orders, positions, SL/TP, mode, strategy, risk limits or chart objects.
  - the **control plane**: `POST /api/control/<action>` with the `X-Control-Who` header and the
    action's confirm phrase, audited on every attempt (section 5).

## 2. The loop (`trading_web/agent_loop.py`)

### 2.1 States

`GET /api/state` → `loop.state` and `loop.reason`; also `auto.safe_lock`, `auto.paused_reason`.

| State | Set by | Cleared by | A cycle in this state |
|---|---|---|---|
| `RUNNING` | start-up; a successful OBSERVE after a lock (`recovered: broker reconciliation ok`); control plane `resume` / `emergency_release` | — | runs the 11 stages |
| `PAUSED` | control plane `pause` | control plane `resume` (409 while `EMERGENCY_STOP` is in force) | all 11 stages `skipped` (`cycle_paused:paused`), no model call, no order |
| `EMERGENCY_STOP` | control plane `emergency_stop` (the policy's emergency gate is activated first) | control plane `emergency_release` | all 11 stages `skipped` (`cycle_paused:emergency_stop`); every new order is rejected by policy gate 10 (`emergency_stop`), LIVE paths too |
| `SAFE_LOCK` | agent error (fallback verdict from the council), an exception inside a stage, the engine locking (broker disconnect / submit timeout), FCC offline at the scheduler tick | the next OBSERVE that finds the engine unlocked (`recovered: broker reconciliation ok`), whatever raised the lock; control plane `resume`. An operator `resume` during a broker lock is temporary — the next OBSERVE locks again | the failing stage reports its outcome, every later stage is `skipped` (`cycle_paused:<cause>`); `RISK_CHECK` carries the `loop_state:SAFE_LOCK` blocker as a backstop for a lock that arrives mid-cycle |

`loop.reason` carries the cause: `agent_error: <error>`, `broker_disconnected: <engine error>`,
`<STAGE>: <ExceptionType>: <message>`, `recovered: broker reconciliation ok`, or the operator's
reason. The state is persisted in `<state_dir>/loop_state.json` and survives a restart.

`PAUSED` and `EMERGENCY_STOP` are operator holds and never clear by themselves. `SAFE_LOCK` clears at
the next OBSERVE that finds the engine unlocked, whatever raised it (agent error, stage exception,
broker lock), or by control plane `resume`: an operator `resume` during a broker lock is temporary — the
next OBSERVE locks again until reconciliation succeeds (regression test `OperatorResumeTests`).

### 2.2 Scheduler and wiring

```
scheduler tick (0.3 s)
  ├─ _auto_tick
  │    hold (PAUSED / EMERGENCY_STOP)  → skipped, nothing runs
  │    inside the FCC cooldown         → skipped ("cooldown")
  │    next_cycle_at not reached       → skipped
  │    every traded symbol stale       → auto.paused_reason "market_stale", event OBSERVE stale_data (no cycle)
  │    FCC gateway unhealthy           → SAFE_LOCK "agent_error: FCC OFFLINE: <error>", event VALIDATE agent_error, backoff
  │    otherwise                       → run_council_async(symbol, watched timeframe, "auto", auto_run=True) per symbol
  └─ _evolution_tick (held while the loop is on a hold)
```

- One cycle per `auto_cycle.interval_sec` (30–600 s, default 60) for each symbol of
  `auto_cycle.symbols` (empty = the Agent's watched symbol; `auto.effective_symbols` lists them).
- `run_council_async` answers 409 on a hold, de-duplicates a running job per symbol/timeframe
  (202 `dedup: true`), and runs `_run_council_job` → `AgentLoop.run_cycle` on the executor. The job
  result is the council verdict plus `execution {auto, opened, closed, note}` and
  `loop {cycle_id, stages, paused}`; read it from `GET /api/council/status?job_id=` or
  `GET /api/council/latest`.
- FCC backoff: `live.backoff_base_sec` (15 s) doubling to `live.backoff_max_sec` (300 s), one attempt
  per cooldown; a fallback verdict or a failed cycle counts as a failure (`auto.consecutive_failures`,
  `auto.cooldown_until`, `auto.backing_off`, `auto.last_error`).

What each stage does (in order; every stage emits one `LOOP_STAGE` event):

```
OBSERVE           market snapshot for symbol/tf + H1 confluence view; paper.mark():
                  engine.reconcile_with_broker() first, then the simulated SL/TP check;
                  broker-confirmed closes → CLOSING_POSITION; timed-out orders resolved from the ledger
ANALYZE           chart_controller.sync_market_analysis: detectors draw structure objects on the registry
FORM_HYPOTHESIS   bias → direction (LONG / SHORT / NEUTRAL)
VALIDATE          council.run_council (FCC) → verdict; sync_market_analysis(verdict) draws signal_marker + entry_plan
RISK_CHECK        app.paper.precheck → policy preview of the 11 gates, no side effect
EXECUTE           app.paper.open_position → engine.submit_market_order → ledger
                  → ORDER_FILLED | ORDER_REJECTED | SUBMITTING_ORDER (timeout only)
MONITOR           policy account gates (max_daily_loss, max_drawdown) read on a probe order → risk_breach
ADAPT             no_action
CLOSE             policy / engine close → CLOSING_POSITION (origin risk, council or strategy)
EVALUATE, LEARN   outcomes and lessons recorded in memory
```

### 2.3 Stage outcomes and meta

`GET /api/chart/activity` → events of type `LOOP_STAGE` carry `stage`, `outcome`, `cycle_id`, `label`
(`"<STAGE>: <outcome>"`, plus the reason or error) and `meta`. The same mapping is in
`ctx["stages"]` / `ctx["stage_meta"]` of the cycle result.

| Stage | Outcome | `meta` |
|---|---|---|
| OBSERVE | `ok` | `market_source, last_bar_time, stale_sec, stale_limit_sec, broker_closed [position ids], engine_connected`; `orders_resolved [{order_id, status, ticket}]` when a timed-out order was resolved; `stale_symbol` when stale |
| | `stale_data` | same + `stale_symbol`; in an automatic cycle the later stages are `skipped` (`cycle_paused:stale_data`); a manual cycle continues and `RISK_CHECK` blocks with `stale_data` |
| | `broker_disconnected` | `engine_connected false, broker_error`; later stages `skipped` (`cycle_paused:broker_disconnected`) |
| ANALYZE | `ok` | `bias, alignment, confluence_score, created_count, updated_count, active_object_count, confluent_match_count, confluent_matches (first 5), active_by_kind, htf_timeframes, watched_zone_count, expired_count` |
| | `error` | `error` ("<ExceptionType>: <message>") |
| FORM_HYPOTHESIS | `ok` / `no_action` | `direction (LONG/SHORT/NEUTRAL), bias, alignment, confluence_score` |
| VALIDATE | `ok` | `decision_id, action, confidence, uncertainty, rr, stale_data`; for BUY/SELL `rr` is the plan's own R:R and `min_rr` is added |
| | `rejected` | same + `reason "min_rr"` |
| | `agent_error` | `decision_id, action "WAIT", error, market_source, is_demo_data`; loop `SAFE_LOCK agent_error: <error>`; later stages `skipped` (`cycle_paused:agent_error`) |
| RISK_CHECK | `ok` | `approved true, risk_pct, rr, risk_amount, open_positions, max_positions, gates {gate name: passed}` |
| | `no_action` | `reason` = `manual_run` / `auto_execute_off` / `live_mode` / `mode_not_paper`, or `action` when the verdict is not BUY/SELL |
| | `blocked` | `block_reasons`; `status "RISK_REJECTED"` + `risk_gates [failed gates]` when the independent policy refused (chart: `ORDER_REJECTED`, never a trade); `stale_data` + `last_bar_time` for stale data in a manual cycle |
| EXECUTE | `filled` | `position_id, order_id, side, lot, entry, sl, tp` (chart: `ORDER_FILLED` with the broker ticket) |
| | `blocked` | `status` (engine status) + `block_reasons`; a timeout leaves `status "ORDER_SUBMITTED"` only (chart: `SUBMITTING_ORDER`, loop `SAFE_LOCK broker_disconnected: <error>`) |
| | `no_action` | `reason` (the gate) or `action` |
| | `filled` / `blocked` (LIVE mode only, gate `live_mode`) | `note`, `live: true` — the LIVE AUTO path, unchanged by Phase 6a |
| MONITOR | `ok` | `open_positions, floating_pnl, equity, broker_closed`; `risk_gates {gate: passed}` when positions are open |
| | `risk_breach` | same + `risk_breaches [{gate, exit_reason, detail}]` |
| ADAPT | `no_action` | `{}` |
| CLOSE | `closed` | `reason, closed [trade ids]`; origin risk adds `rule "risk_gate", risk_gate, risk_detail`; origin strategy adds `rule "structure_invalidation", invalidated_by [...]` |
| | `no_action` | `action`, `open_positions`; or `reason` (the gate) |
| EVALUATE | `ok` / `no_action` | `closed [trade ids], recorded` |
| LEARN | `ok` / `no_action` | `outcomes_total, lessons_total` (`no_action` → `{}`) |
| any | `skipped` | `reason "cycle_paused:<cause>"` |
| any | `error` | `error`; loop `SAFE_LOCK "<STAGE>: <error>"` unless an operator hold is in force |

### 2.4 Failure safety (the owner's Test 8)

| Cause | Loop | Stage outcome | Visible in `/api/state` |
|---|---|---|---|
| FCC gateway unhealthy at the tick | `SAFE_LOCK agent_error: FCC OFFLINE: <error>` | `VALIDATE agent_error` (own cycle id, no cycle ran) | `auto.safe_lock, auto.paused_reason "safe_lock", auto.consecutive_failures, auto.cooldown_until, auto.backing_off, auto.last_error` |
| Every analyst fails, or the judge fails | `SAFE_LOCK agent_error: <error>` | `VALIDATE agent_error`, 7 later stages `skipped` | same |
| Exception inside a stage | `SAFE_LOCK <STAGE>: <error>` | that stage `error`, later stages `skipped` | same |
| Broker disconnect before a cycle | `SAFE_LOCK broker_disconnected: <error>` | `OBSERVE broker_disconnected`, 10 later stages `skipped` | same, `positions []` |
| Order submitted, timeout (before or after the broker accepted) | `SAFE_LOCK broker_disconnected: simulated_timeout…` | `EXECUTE blocked`, `status "ORDER_SUBMITTED"`; chart: one `SUBMITTING_ORDER` only | `auto.safe_lock, auto.paused_reason "safe_lock"` |
| Every traded symbol stale at the tick | `RUNNING` (auto cycle paused) | `OBSERVE stale_data` (no cycle) | `auto.market_stale, auto.paused_reason "market_stale", auto.auto_paused, auto.stale_symbols`, top-level `market_stale, last_bar_time, stale_sec` |
| Operator hold | `PAUSED` / `EMERGENCY_STOP` | all 11 stages `skipped` | `auto.agent_paused` / `auto.emergency_stop`, `auto.paused_reason` |

Recovery: `paper.mark()` runs `engine.reconcile_with_broker()` first; when the engine is no longer
locked the next OBSERVE returns the loop to `RUNNING` and that cycle's first engine call is
`reconcile_with_broker()` before any `submit_market_order()`. A timed-out order is never re-sent:
reconciliation adopts it (`POSITION_OPEN` with the broker ticket → `ORDER_FILLED`) or closes it
(`ORDER_REJECTED` / `reconciled_absent_on_broker`). The next order is a new decision that passes
`RISK_CHECK` again.

## 3. Stage events and the activity feed

`GET /api/chart/activity?limit=50&since_seq=&symbol=` → `{ok, only_view, events, count, latest_seq}`.

- `limit` 1–200 (default 50); `since_seq` returns only events with `seq > since_seq` (oldest → newest);
  `symbol` filters by the event's symbol. 400 "invalid limit" / "invalid since_seq".
- Poll with `since_seq=<latest_seq of the previous response>`. The feed holds the last 200 events and is
  persisted in `<state_dir>/chart_activity.json` (`{schema_version, last_seq, updated_at, events}`);
  `seq` is monotonic across restarts.

Event fields: `seq, id ("act_<seq>_<hex6>"), type, symbol, timeframe, label (≤110 chars), price, t,
object_id, bias, meta, created_at`; `LOOP_STAGE` events add `stage, outcome, cycle_id`.

| `type` | Emitted when | `meta` |
|---|---|---|
| `LOOP_STAGE` | every stage of every cycle; operator actions (stage `RISK_CHECK`, outcome `agent_paused` / `agent_resumed` / `emergency_stop` / `emergency_released`, cycle id `ctl_…`) | section 2.3 |
| `OBSERVING_ZONE` | OBSERVE: `set_symbol` moves the cursor to the symbol (`Observe XAUUSDc M5`) | `previous_symbol` |
| `SWITCHING_TIMEFRAME` | OBSERVE: the H1 confluence look and back (`Check H1 structure (XAUUSDc)`, `Back to M5 (XAUUSDc)`) | `previous_timeframe` (+ `timeframe` from `set_timeframe`) |
| `ZOOMING_REGION` | OBSERVE: focus zone of the last 12 closed bars (`Focus zone 2390-2410 (XAUUSDc M5)`) | `visible_from_t, visible_to_t, focus_price_low, focus_price_high` |
| `BIAS_CHANGED` | ANALYZE / VALIDATE: the structural bias changes (`Bias NEUTRAL → BULLISH (ALIGNED)`) | `previous_bias, new_bias, alignment, confluence_score` |
| `LIQUIDITY_SWEEP_DETECTED`, `MARKING_ORDER_BLOCK`, `MARKING_FVG` | ANALYZE / VALIDATE: a newly created active object of that kind in the latest analysis (at most one event per kind per sync) | — (`object_id`, `price`, `t`, `bias` of the object) |
| `SUBMITTING_ORDER` | the engine returned `ORDER_SUBMITTED` (timeout / disconnect): the order's true state is unknown | `side, position_size, sl, tp, ticket` |
| `ORDER_FILLED` | the (simulated) broker confirmed the fill — only from here on does the chart show the decision as a trade | `side, position_size, sl, tp, ticket, decision_id` |
| `ORDER_REJECTED` | policy refused before any order (`status "RISK_REJECTED"`), engine rejected / cancelled, or reconciliation found nothing on the broker (`reconciled_absent_on_broker`) | `side, position_size, status, block_reasons, decision_id`, + `risk_gates` (policy) or `error` / `order_id` |
| `MODIFYING_SL_TP` | controller API only — **no loop path moves SL/TP on a PAPER position in Phase 6a, the loop never emits it** | `sl, tp, ticket` |
| `CLOSING_POSITION` | a broker-confirmed close (simulated SL/TP at OBSERVE or on a viewer read, policy gate, council CLOSE, structure invalidation, emergency stop) | `side, pnl, reason (exit_reason), decision_id`, + `rule …` for risk / strategy closes |

Labels: `Submitting BUY 0.01 lot @ 2400.5`, `Filled BUY 0.01 lot @ 2400.5`,
`ORDER_REJECTED BUY XAUUSDc: stale_data`, `Closed BUY @ 2390.1 (-10.00) · SL_HIT`.

### 3.1 Trade state → chart (the owner's Test 4: executed state only after the broker confirms)

| Ledger state (`execution_status`) | Chart |
|---|---|
| `SIGNAL_DETECTED` … `RISK_APPROVED` | nothing (the `entry_plan` / `signal_marker` of the decision are `active`) |
| `RISK_REJECTED` | `ORDER_REJECTED` (`status "RISK_REJECTED"`, failed gates); plan and marker `cancelled` |
| `ORDER_SUBMITTED` (timed out) | `SUBMITTING_ORDER` only; the plan stays `active`; `loop SAFE_LOCK` |
| `ORDER_ACCEPTED` | nothing new until a fill or a reconciliation result |
| `ORDER_REJECTED` / `ORDER_CANCELLED` | `ORDER_REJECTED`; plan and marker `cancelled` |
| `PARTIALLY_FILLED` / `FILLED` | `ORDER_FILLED` with the broker ticket and actual fill price; plan `consumed` with `meta.filled, ticket, fill_price, filled_at_t, consumed_reason "order_filled"` |
| `POSITION_OPEN` | `positions[]` of `/api/state` carries it (`is_simulated true`); the consumed plan is the drawn trade |
| `POSITION_MODIFIED` | no trigger in Phase 6a (SL/TP are not moved) |
| `POSITION_CLOSED` | `CLOSING_POSITION`; the filled plan gets `meta.closed_price, pnl, exit_reason`; `closed_trades[]` |

Exit reasons (`closed_trades[].exit_reason`, Vietnamese label in `exit_reason_vi`): `SL_HIT`,
`TP_HIT`, `BROKER_SL_TP_CLOSE`, `BROKER_RECONCILED_CLOSE`, `BROKER_CLOSED` (broker side);
`COUNCIL_CLOSE`, `STRUCTURE_INVALIDATION`, `RISK_DAILY_LOSS_STOP`, `RISK_MAX_DRAWDOWN` (loop);
`EMERGENCY_STOP` (control plane); `MANUAL_CLOSE` (`paper/close`); `RESET`.

## 4. Route / permission table

Every route of the app ("viewer" = any HTTP client; each row is exercised by `test_phase6_control_plane.py`):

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
| POST, PUT, PATCH, DELETE | `/api/chart`, `/api/chart/*` | nobody | 403 `only_view_enforced` |
| PUT, PATCH, DELETE | any other path, including `/api/control/*` | nobody | 405 |
| POST | unknown `/api/*` | nobody | 404 |
| OPTIONS | any path | nobody | 501 — no CORS preflight is ever approved |

The SuperChart follows the Agent's workspace: `/api/state.chart_workspace` (section 6.1) and
`/api/chart/viewport`. The static UI in `trading_web/static/` makes GET calls only: since Phase 6b
it has no symbol/timeframe picker and no AGI chat box, so it no longer sends `/api/config` or
`/api/ask` (403 `viewer_read_only`). `test_phase4_followup.LiveWordingAndViewOnlyTests` pins the
page's call set to the viewer rows above. A viewer can still look at any symbol with
`GET /api/candles?symbol=…&timeframe=…`; that never changes the Agent's workspace
(`chart_workspace`, `watched`), and `GET /api/state` refuses (403) a `symbol` / `timeframe` query.

## 5. The control plane (`trading_web/control_plane.py`)

`POST /api/control/<action>` with JSON body:

- Header `X-Control-Who: <name>` (≤ 64 chars) is required — 400 `who_required` without it. A custom
  header cannot be sent cross-origin without the CORS preflight this server never approves.
- `confirm` in the body must equal the action's phrase (case-insensitive) — otherwise 403
  `confirmation_required` with `required_confirm`.
- A non-loopback `Host` header is refused (403) before any action (DNS-rebinding guard).
- Every attempt — accepted or refused — is appended to `<state_dir>/control_audit.jsonl`:
  `{"id": "au_…", "ts", "event": <action>, "data": {who, request (phrases and tokens redacted), status, ok, result}}`.
  Read it with `GET /api/control/audit?limit=` (default 50, max 1000 → `{ok, events, count}`).
- Handler exceptions → 500. Unknown action → 404.

| Action | Confirm phrase | Extra gate inside the app | Body |
|---|---|---|---|
| `pause` / `resume` | `PAUSE` / `RESUME` | refused (409) while `EMERGENCY_STOP` is in force | `reason` (optional) |
| `emergency_stop` | `EMERGENCY_STOP` | — | `reason`; `close_positions: true` closes open PAPER positions through the engine (other modes: skipped with a note) |
| `emergency_release` | `EMERGENCY_RELEASE` | refused (409) when no stop is in force | — |
| `risk_limits` | `SET_RISK_LIMITS` | validated by `RiskPolicyConfig.with_updates` (400 on any invalid name, type, negative, or a value above its cap) | `limits` object (non-empty) |
| `live/arm` / `live/disarm` | `ARM_LIVE` / `DISARM_LIVE` | the existing LIVE gate: 403 when live execution is disabled or the mode is not LIVE; `confirm_live`, `confirm_risk` and `confirm_phrase` ("XAC NHAN LIVE") required (400) | unchanged |
| `live/auto/arm` / `live/auto/disarm` | `ARM_LIVE_AUTO` / `DISARM_LIVE_AUTO` | the existing LIVE AUTO gate (`confirm_auto_risk`, `confirm_phrase`) | unchanged |
| `live/order`, `live/close` | `LIVE_ORDER` / `LIVE_CLOSE` | session token; refused (409, `order_rejected_emergency_stop` audit event) while the emergency stop is in force | unchanged |
| `live/close_all` | `LIVE_CLOSE_ALL` | session token (the control plane sets the legacy `confirm: true` after its own phrase) | unchanged |
| `auto`, `mode`, `workspace` | `SET_AUTO` / `SET_MODE` / `SET_WORKSPACE` | `mode` keeps the LIVE confirm phrase; `workspace` is the only way to change the symbol / timeframe the Agent works on | unchanged |
| `council/run`, `ask` | `RUN_COUNCIL` / `ASK` | `council/run` refused (409) while paused or stopped | unchanged |
| `paper/order`, `paper/close`, `paper/reset` | `PAPER_ORDER` / `PAPER_CLOSE` / `PAPER_RESET` | orders go through the independent policy, so the emergency gate applies; `paper/reset` re-applies saved limits and the stop | unchanged |
| `evolution/cycle`, `evolution/reflect` | `EVOLUTION_CYCLE` / `EVOLUTION_REFLECT` | — | — |

Bodies of the app-level handlers (unchanged from before Phase 6a, plus the phrase):

- `auto`: `{enabled?, interval_sec? (30–600), symbols? (list), auto_execute?}` — at least one of
  `enabled` / `interval_sec` / `symbols`; saved to `auto_config.json`.
- `mode`: `{mode: "PAPER"}`; `{mode: "LIVE", confirm_live: true, confirm_risk: true, confirm_phrase: "LIVE READ-ONLY"}`.
- `workspace`: `{symbol, timeframe, auto_cycle?: {enabled, interval_sec}}`.
- `council/run`: `{symbol?, timeframe?, source?}` → 202 `{job_id, status, dedup?}`.
- `paper/order`: `{decision_id}` or `{symbol, side, lot, sl?, tp?}`; `paper/close`: `{id}`; `paper/reset`: phrase only.
- `risk_limits`: `{limits: {"<RiskPolicyConfig field>": value, …}}` — applied to `paper.policy.config`,
  persisted in `<state_dir>/control_limits.json` (`{"limits", "set_by"}`), re-applied on restart and
  after `paper/reset`. Read back: `GET /api/control/risk_limits` → `{ok, limits}`, also
  `/api/state.control.risk_limits`. The config mapping and the validation rules are in the README
  (section "Cấu hình `RiskPolicyConfig`").

Read side: `GET /api/control/status` → `{ok, loop_state, agent_paused, emergency_stop,
emergency_stop_reason, circuit_breaker_open, live_trading_armed, mode, live_execution_enabled,
risk_limits, actions {action: phrase}, audit_tail (10)}`.

Operator actions also appear in the activity feed as `LOOP_STAGE` events (stage `RISK_CHECK`).

## 6. Fields for the chart renderer

### 6.1 `GET /api/state` (read-only; every GET also marks the paper account — a read never places an order and never releases a lock, but it can resolve a timed-out order; the chart then learns the outcome at the next OBSERVE)

Top-level keys: `ok, app {name, version}, server_time, server_epoch, uptime_sec, mode, safety, live,
live_auto, live_performance, evolution, auto, loop, control, market_stale, last_bar_time,
last_bar_time_iso, stale_sec, stale_limit_sec, stale_bars, watched, symbols, timeframes, market,
indicators, structure, chart_workspace, watchlist, account, positions, orders, closed_trades,
equity_curve, paper_stats, performance, ask, risk, council, journal, systems, errors`.

The blocks the renderer needs:

- `watched`: `{symbol, timeframe}` — the Agent's workspace (what the loop runs on).
- `chart_workspace` (the SuperChart follows this): `only_view true`, `viewport`, `active_object_count`,
  `active_by_kind {kind: count}`, `bias {bias, alignment, confluence_score, ltf_bias, htf_bias,
  htf_biases, bar_t, object_id, updated_at} | null`, `watched_zones [{id, label, timeframe,
  source_kind, source_object_id, watch_rank, low, high, price, bias}]` (max 3, by `watch_rank`),
  `latest_activity` (the last event, section 3), `ai_cursor {t, price, action, label, updated_at}`.
- `loop`: `{state, reason, updated_at, cycles_completed, stages [11 names]}`.
- `control`: `{loop_state, agent_paused, emergency_stop, emergency_stop_reason, circuit_breaker_open,
  live_trading_armed, mode, risk_limits}`.
- `auto`: `enabled, interval_sec, symbols, effective_symbols, auto_execute, agent_paused,
  emergency_stop, safe_lock, next_cycle_at, next_cycle_at_iso, remaining_sec, last_cycle_at,
  last_cycle_at_iso, last_cycle_symbols, consecutive_failures, cooldown_until,
  cooldown_remaining_sec, backing_off, last_error, evolution, market_stale, stale_data,
  stale_symbols, stale, last_bar_time, last_bar_time_iso, stale_sec, stale_limit_sec, stale_bars,
  max_stale_bars, auto_paused, paused_reason ("emergency_stop" | "agent_paused" | "safe_lock" |
  "market_stale" | null), min_interval_sec, max_interval_sec`.
- Data freshness (per watched symbol): `market_stale, last_bar_time, last_bar_time_iso, stale_sec,
  stale_limit_sec, stale_bars`; `market`: `symbol, symbol_label, timeframe, source, source_label,
  quote_source, is_live, is_demo, bid, ask, mid, last, spread, spread_points, point, digits,
  change_pct, bars_count, forming_last, as_of, age_sec, stale, note, fetched_at, latency_ms,
  feed_detail, other_quotes, cache_age_sec` (`source_label` / `is_demo` carry the SIMULATED / PAPER
  / DEMO label).
- `mode`: `"PAPER"`; `account`: `mode, currency, balance, equity, floating_pnl, initial_balance,
  is_cent_currency` (+ `usd_factor, equity_usd, balance_usd, floating_pnl_usd` for cent accounts),
  `live_readonly, live_positions, live_orders` (read-only MT5, magic `20261224` scope).
- `positions[]`: `id, ticket, symbol, side, lot, entry, sl, tp, opened_at, opened_ts, source,
  decision_id, confidence, risk_pct, regime, features, risk_amount, source_mode, strategy_id,
  agent_id, mark, is_simulated, pnl, age_sec`.
- `orders[]` (last 40, newest first): `id, ts, ts_epoch, symbol, side, lot, entry, sl, tp, status
  (FILLED | PARTIALLY_FILLED), mode "PAPER", source, position_id, decision_id, note, ticket,
  source_mode, is_simulated`.
- `closed_trades[]` (last 40, newest first): `id, position_id, ticket, symbol, side, lot, entry,
  exit, sl, tp, pnl, pnl_r, outcome (WIN | LOSS | BE), exit_reason, exit_reason_vi, opened_at,
  opened_ts, closed_at, closed_ts, decision_id, source, confidence, regime, features, risk_amount,
  source_mode, is_simulated`.
- `paper_stats`: `wins, losses, winrate, total_closed, total_pnl, total_pnl_r, streak, avg_r,
  open_positions, trades_today, realized_today`.
- `performance` (from the persistent ledger, `equity_source "ledger"`): `decisions, paper_trades,
  wins, losses, be, winrate, total_pnl, total_pnl_r, avg_r, avg_pnl, gross_profit, gross_loss,
  profit_factor (null = ∞), profit_factor_label, largest_win, largest_loss, max_drawdown_abs,
  max_drawdown_pct, peak_equity, trough_equity, equity_points, streak, best_win_streak,
  worst_loss_streak, per_symbol [...], per_regime [...], initial_balance, equity_curve (last 600
  ledger points `{seq, t, ts_epoch, ts, equity, realized_pnl_delta, cumulative_pnl, order_id,
  event_type}`); a bucket row is `{symbol | regime, trades, wins, losses, be, winrate, total_pnl,
  total_pnl_r, avg_r, profit_factor, profit_factor_label, scored, unscored}`.
- `equity_curve` (top level) is the mark-to-market display curve (last 300 points); use
  `performance.equity_curve` for anything measured.
- `council`: `status, running, running_symbols, job_id, job {job_id, symbol, timeframe, status,
  trigger, started_at, elapsed_sec, error, progress}, latest (verdict + execution + loop), history
  (50), history_limit, auto_cycle, fcc, pending_jobs, models, activity (25 memory events)`.

### 6.2 `GET /api/chart/objects?symbol=&timeframe=|tf=&state=&kind=`

→ `{ok: true, only_view: true, objects [...], count, filters {symbol, timeframe, state, kind}}`;
400 `invalid state` / `invalid kind`. Objects come in creation order (newest last); there is no limit
parameter. `state` ∈ `active | mitigated | expired | cancelled | consumed`.

Object fields: `id ("co_<hex12>"), dedup_key, kind, symbol, timeframe, coords {t0, t1, p0, p1, price},
label, bias, probability (0..1), state, source {agent_id "agi_core", strategy_id, decision_id, origin},
meta {}, created_at, updated_at, expires_at` (+ `meta._expires_ts`, `meta._expires_domain
("bar_time" | "epoch")` when `expires_at` is set).

| Kind | `coords` | `source` | `meta` |
|---|---|---|---|
| `horizontal_line` | `price` = `p0` (`p1`) | agent controller | — |
| `trendline` | `t0,p0` → `t1,p1` | agent controller | — |
| `price_zone`, `liquidity_zone`, `fvg`, `order_block`, `support_resistance` (ZONE_KINDS) | `p0`/`p1` sorted, `price` = midpoint | detector (`strategy_id smc_structure`, or `smc_mtf` for the H1 projection; `origin smc_detector / mtf_confluence`) | `source_timeframe, projected_to, is_htf_projection, formed_at_t`; fvg `gap_low, gap_high, unfilled_low, unfilled_high, fill_pct, partially_mitigated, mitigated_t`; order_block `structure_event, displacement_atr, has_fvg, tapped, touches, mitigated_t`; liquidity_zone `pool_kind, pool_side, touches, session, consumed_at_t` |
| `liquidity_sweep` | marker at `p1` | detector | `pool_kind, pool_side, swept_level, wick_extreme, close_price` |
| `bos_choch` | `t0,p0` → `t1,p1` | detector | `event_kind`, + `source_timeframe, projected_to, is_htf_projection, formed_at_t` |
| `support_resistance` | zone | detector | `role, is_flip, touches` |
| `bias_marker` (dedup `bias:current`) | `t1` = bar time | agent controller | `ltf_bias, htf_bias, htf_biases, alignment, confluence_score, confluent_matches, active_by_kind, formed_at_t` |
| `focus_region` (dedup `watch:<tf>:<kind>:<key>`, max 3) | zone | agent controller | `watch_rank, distance_score, source_object_id, source_kind, source_dedup_key, source_timeframe, watched_at_t` |
| `signal_marker` | marker | `agent_id agi_council`, `strategy_id council_smc`, `origin council_verdict`, `decision_id` | `action, formed_at_t, confidence, uncertainty, rr` |
| `entry_plan` | `t0` = bar time, `t1` = +16 bars, `p0` = SL, `p1` = TP, `price` = entry | council | `side, entry, sl, tp, position_size, lot, rr, risk_distance, reward_distance, profit_zone, loss_zone, formed_at_t, risk_pct, regime, confidence, uncertainty`; after the fill (`consumed`) `filled, ticket, fill_price, filled_at_t, consumed_reason "order_filled"`; after the close `closed_price, pnl, exit_reason` |

Objects are persisted in `<state_dir>/chart_objects.json` (max 500).

### 6.3 `GET /api/chart/activity` and `GET /api/chart/viewport`

- Activity: section 3.
- Viewport: `{ok, only_view, viewport {symbol, timeframe, visible_from_t, visible_to_t,
  focus_price_low, focus_price_high, bias, ai_cursor {t, price, action, label, updated_at},
  updated_at}, ai_cursor}`; file `chart_viewport.json`.

### 6.4 `GET /api/candles?symbol=&timeframe=&limit=300&source=auto`

→ `ok, symbol, timeframe, source, source_label, quote_source, is_live, is_demo, stale, age_sec,
as_of, note, bid, ask, mid, last, spread, spread_points, digits, point, bars, indicators, levels,
level_lines [{kind, price, action, from, veto}], markers, structure, fetched_at, latency_ms,
forming_last`. `limit` defaults to 300 (clamped 50–1000). The Agent's own drawings are not here —
they are in `/api/chart/objects`; `level_lines` / `markers` are the Phase 3 layers.

## 7. Where the ledger and audit records live

State dir: `data/trading_web/` by default (`--state-dir` or `TRADING_WEB_STATE_DIR` to change).

| File | Content |
|---|---|
| `trade_ledger.jsonl` | the trade ledger: append-only, SHA-256 hash chain (`TradeLedger.verify_chain()`). One JSON object per line: `{seq, event_id "led_…", ts, ts_epoch, event_type, order_id, prev_hash, payload, entry_hash}`. Each trade's `payload.trade` carries every field the owner's section 7 requires: `order_id, idempotency_key, broker_ticket, strategy_id, agent_id, decision_id, symbol, timestamps, execution_status, order_type, entry, sl, tp, volume, filled_volume, actual_fill_price, exit_price, realized_pnl, magic (20261224), source_mode (SIMULATED / PAPER / LIVE), chart_visible_status, last_broker_confirmed_status, confirmed_sl, confirmed_tp, open_volume, unrealized_pnl, mark_price, initial_risk_amount, realized_pnl_r, bar_timestamp, block_reasons, reject_reason, exit_reason, transition_log, features`. Every PAPER record is labelled (`source_mode "PAPER"`, `is_simulated true` in the API views). |
| `paper.engine.json` | the simulated broker's own state (`PaperSimulatedBrokerAdapter`: open positions, pending orders, deals, balance) — the broker side that `reconcile_with_broker()` reads |
| `paper.json` | PAPER display state (positions, orders, closed trades, mark-to-market equity curve) |
| `control_audit.jsonl` | every control-plane attempt (section 5) |
| `control_limits.json` | risk limits set through the control plane (`{"limits", "set_by"}`) |
| `loop_state.json` | `loop.state`, `loop.reason`, `updated_at` |
| `chart_objects.json`, `chart_activity.json`, `chart_viewport.json` | chart objects (max 500), activity feed (max 200), viewport |
| `live_audit.jsonl` | LIVE execution audit (only when LIVE execution is enabled; off by default) |
| `council/decisions.jsonl`, `outcomes.jsonl`, `events.jsonl`, `council/evolution_lessons.jsonl` | council decisions, outcomes, memory events, lessons |
| `auto_config.json`, `latest_verdicts.json`, `evolution.json`, `evolution_history.jsonl`, `live_auto_state.json`, `live_day_state.json`, `live_performance.json`, `ask_history.jsonl`, `day_state.json`, `logs/app.log` | unchanged from Phase 2–4 |

## 8. Running the loop on PAPER

Short version (details, configuration and `RiskPolicyConfig` mapping: `trading_web/README.md`):

1. Start with an isolated state dir and a free port, on demo data if MT5 is not running:
   `python -m trading_web.server --port 20760 --state-dir .\.scratch\tw_paper --source demo`.
2. Enable the loop through the control plane:
   `POST /api/control/auto` with header `X-Control-Who`, body `{"confirm":"SET_AUTO","enabled":true,"interval_sec":60,"symbols":["XAUUSDc"]}`.
3. Watch: `GET /api/state` (`loop`, `auto`, `chart_workspace`, `positions`, `performance`),
   `GET /api/chart/activity?since_seq=…`, `GET /api/chart/objects`, `GET /api/council/status?job_id=…`.
4. Stop: `POST /api/control/pause {"confirm":"PAUSE","reason":"…"}` (keeps positions) or
   `{"confirm":"EMERGENCY_STOP","reason":"…","close_positions":true}` (closes PAPER positions through
   the engine); release with `resume` / `emergency_release`; switch off with
   `{"confirm":"SET_AUTO","enabled":false}`.

Tests: `python -m unittest discover -s trading_web/tests -p "test_*.py"` — 216 tests, no network, no
real model call, HTTP on port 0 (summary lines in `PHASE6A_REPORT.md`).
