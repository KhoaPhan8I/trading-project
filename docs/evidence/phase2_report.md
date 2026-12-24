# Phase 2 Report — AGI Trading Terminal v2.0.0 (branch `agi-webapp`)

## What was completed

### A. Autonomous PAPER loop (server-side, persistent)
- `app.py`: scheduler `_auto_tick()` runs council on interval 30–600s (default 60s) for `auto_cycle.symbols`
  (empty = currently watched symbol; supports multiple symbols). Dedupe/no-overlap, fail-closed WAIT on errors,
  exponential FCC backoff/cooldown (15s → 30s → … max 300s, persisted).
- `_process_verdict()`: AUTO BUY/SELL with `risk.approved && !veto` opens a PAPER position using verdict
  entry/SL/TP/lot; respects `max_positions`; blocks duplicate decision ids. AUTO `CLOSE`/`HOLD` closes open
  PAPER positions for the symbol (`COUNCIL_CLOSE` / `COUNCIL_HOLD`). SL/TP auto-close handled by `PaperBroker.mark`.
- `paper.py`: `close_symbol`, stats extended with `total_pnl_r`, `streak`, `avg_r`; duplicate decision guard;
  Vietnamese exit reasons.
- Atomic persistence: `paper.json`, `auto_config.json`, `latest_verdicts.json`, `council/decisions.jsonl`,
  `outcomes.jsonl`, `events.jsonl`, `logs/app.log` (under `data/trading_web`). Restored after restart.
- APIs: `POST /api/auto {enabled, interval_sec, symbols?, auto_execute?}`, `GET /api/auto`, existing
  `POST /api/council/run`, `GET /api/state` (adds `auto`, `live`, `account.live_orders`, `council.job`,
  `council.history` 50, journal stats).

### B. LIVE execution — capability built, DISABLED by default
- New `live_broker.py` (`LiveBroker`, `evaluate_live_order`, `LiveAuditLog`) + `mt5_trade.py` subprocess executor
  (account_info, positions, orders, quote, place_order, close_position, close_all).
- `safety.live_execution_enabled` default `false`; env `TRADING_WEB_LIVE_EXECUTION_ENABLED=1` overrides.
- Endpoints `/api/live/{status,positions,audit,arm,disarm,order,close,close_all}`. All execution endpoints return
  **403** when disabled, with no token, expired/wrong token, or not in LIVE mode. `/api/live/positions` is read-only
  and works when disabled. Arming needs 2 confirm flags + exact phrase `XAC NHAN LIVE` + LIVE mode; token TTL 600s,
  cleared on disarm / leaving LIVE / restart.
- Deterministic risk gates (`evaluate_live_order`): symbol whitelist, side valid, positive equity, volume cap/lot
  step, spread filter, max positions, daily loss stop (`live_day_state.json`), mandatory SL + SL/TP geometry,
  max risk %. Every attempt (including rejects) appended to `live_audit.jsonl`.
- `mt5_probe.py` extended read-only with live pending orders; UI "Live MT5" tab shows real positions + orders + PnL.
- UI panel "LIVE EXECUTION · MT5 (THẬT)": disabled button with tooltip `đang tắt để an toàn`, double-confirm +
  typed-phrase modal to arm, live order/close/close-all controls once armed, risk gates + audit tail.
- Tests never send real orders: they inject `MockBroker` / fake runner. Real `mt5_trade.py` is only reachable from
  gated endpoints when explicitly enabled.

### C. Decision transparency & memory
- `onchart_bridge/memory.py`: decision rows now persist full per-agent details (stance/confidence/uncertainty/
  rationale/key_factors/model/latency/ok/error), risk checks/veto/caps, execution block, FCC model, votes,
  `summary_vi`, `auto_cycle`; `update_decision`, `update_decision_outcome`, `decision_by_id`, `lessons`.
- History last 50 exposed via `/api/council/history` and `/api/decisions/<id>`; UI history rows expandable with
  plan/risk/model/execution/outcome/agents.
- Memory lessons panel shows outcomes/wins/losses/winrate/total PnL R/streak/PnL closed + dca `agi_memory.jsonl`/
  `agi_council_feed.jsonl` line counts; lessons are recalled into analyst prompts (`memory.recall` →
  `build_context_text`, verified by test).

### D. Existing systems aggregation
- dca-bot XAU/BTC telemetry/state/council feed/agi_memory counts, gold daemon heartbeat + sqlite read-only,
  FCC/Laya/bridge health (FCC health/latency/model now filled from last council model when /health omits it),
  `extract_feed_quote` works with adapter output shape.

### E. Polish & ops
- `run_server.py` + `start_server.bat` (path-independent, works from main workspace copy; state/logs under
  `data/trading_web`). `trading_web/config.json` documents new `auto_cycle` / `safety` / `live` keys; README
  Vietnamese updated. Responsive fixed for 1366×768 and 1920×1080; screenshots saved.

## Files changed / added
Modified: `trading_web/app.py`, `server.py`, `paper.py`, `existing_systems.py`, `market.py`, `mt5_probe.py`,
`onchart_bridge/memory.py`, `config.json`, `static/app.js`, `static/index.html`, `static/styles.css`, `README.md`.
Added: `trading_web/live_broker.py`, `trading_web/mt5_trade.py`, `trading_web/tests/test_phase2.py`,
`run_server.py`, `start_server.bat`, `docs/evidence/phase2_*`.

## Verification
- Tests: `python -m pytest trading_web/tests -v` → **41 passed, 2 skipped** (live smoke skipped); output in
  `docs/evidence/phase2_unit_tests.txt`. Covers AutoLoopTests (config bounds/persist, auto open, HOLD close,
  SL/TP outcome link, persistence restore, offline backoff, no-overlap), LiveDisabledTests (403s, env toggle),
  LiveEnabledTests (arm/token/mode, all risk gates, mock broker placement/close/close_all, audit), LiveBroker
  adapter protocol, memory transparency, existing systems counts, Phase2 HTTP endpoints.
- Demo on port 8789 (`python run_server.py --port 8789 --source demo`): AUTO enabled at 30s, two real-FCC cycles
  ran with `trigger=auto`, persisted; latest verdict **WAIT** explained (neutral/bear votes below threshold, weak
  ADX/RSI, price around EMA200) → `execution.note="WAIT — không có hành động PAPER"`, 0 positions; state/history/
  health captured in `phase2_demo_*.json`, summary in `phase2_demo_auto.txt`; live arm disabled → HTTP 403 captured.
  Test server stopped; port 8789 free.
- UI verified with Orca embedded browser + Edge headless screenshots at 1366×768 and 1920×1080; no horizontal
  overflow; live disabled badge/button/tooltip verified; decision detail expansion verified (3 agents).

## How to enable LIVE execution (disabled by default — own risk)
1. In `trading_web/config.json` set `"safety": {"live_execution_enabled": true}` **or** set env
   `TRADING_WEB_LIVE_EXECUTION_ENABLED=1` before starting server.
2. Optionally tighten `live.symbol_whitelist`, `live.max_risk_pct`, `live.daily_loss_stop_pct`,
   `live.max_positions`, `live.max_spread_points`, `live.max_volume`, `live.magic`.
3. Restart server, switch UI mode to LIVE (2-layer confirm, phrase `LIVE READ-ONLY`), click **BẬT LIVE EXECUTION**,
   tick both confirmations, type `XAC NHAN LIVE`, then **ARM LIVE EXECUTION**.
4. Submit orders (SL required) from the LIVE panel; every attempt is gated + audited in `live_audit.jsonl`.
   **Warning: this sends real orders to MT5. Never enable during development/tests.**

## Remaining blockers / notes
- No real LIVE order was executed during development/verification (by design). `mt5_trade.py` is unit-tested via
  injected runner/mock only; a real broker round-trip must be verified by the owner on a demo account first.
- Live demo AUTO cycle produced WAIT (market neutral); AUTO paper open/close lifecycle is proven by mock-FCC tests.
- onchart bridge `:8099` was offline during screenshots (card shows BRIDGE OFF); harmless.
- Existing old decision rows (pre-Phase 2) in worktree state lack `agents` detail; new rows include it.
