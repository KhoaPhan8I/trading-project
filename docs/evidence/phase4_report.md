# Phase 4 Report — Unattended LIVE AUTO + Self-Evolution (AGI Trading Terminal)

Worktree: `C:/Users/khoa phan/orca/workspaces/trading-agents/agi-webapp` · branch `agi-webapp`
Test/smoke port: **8789** (stopped after verification). Main workspace copy on **8788** was NOT touched (still HTTP 200). dca-bot read-only, untouched.
Safety during dev/test/smoke: **no real order was ever sent**. All LIVE tests use injected `LiveAutoMockBroker`; live smoke ran with default `live_execution_enabled=false` and only read MT5 via read-only snapshot + called FCC. PAPER default and existing endpoints remain backward compatible.

## 1. Files changed / added

Backend:
- `trading_web/live_auto.py` (new) — persistent LIVE AUTO state load/save/expiry (`live_auto_state.json`), live-only performance state (`live_performance.json`), deterministic `size_live_volume` (re-uses `risk.calc_lot` on real broker equity), `evaluate_live_auto_entry` (combines existing `evaluate_live_order` gates + FCC online, verdict risk approval, confidence/uncertainty/min RR/vote alignment from active genome, TP required, dedupe 1 position/symbol, max daily trades, hard cap ≤1%), `vote_alignment`, MT5 deal history aggregation `summarize_deals_for_position`.
- `trading_web/evolution.py` (new) — bounded strategy genome (`min_confidence` 0.50–0.80, `max_uncertainty` 0.40–0.75, `min_rr` 1.2–3.0, `default_sl_atr` 1.0–3.0, `risk_pct` 0.25–1.0 ≤ `hard_max_risk_pct`, `vote_min_alignment` 0.50–1.0); `validate_genome`, `bound_genome`, `genome_to_risk_overrides`, seeded bounded `mutate_genome`; `collect_samples` from decision journal/outcomes; `replay_genome`/`evaluate_genome` with recency weighting + score + min-sample guard; `EvolutionEngine` persistence (`evolution.json`, `evolution_history.jsonl`), generation counter, promotion margin, async FCC reflection with lesson saving into memory + bounded suggestions, scheduler `tick` (timer + outcome counter), fail-closed.
- `trading_web/app.py` — LIVE AUTO integration in `_process_verdict` (mode LIVE → `_process_live_auto_verdict`, mode PAPER path untouched); arm/disarm/status methods (`arm_live_auto`, `disarm_live_auto`, `live_auto_status`, `_process_live_auto_verdict`, `_sync_live_performance`, `_check_live_circuit_breakers`, `_trip_live_auto_circuit`); persistent expiry + day-scoped circuit breaker; only manages positions with `live.magic` (default 20261224), closes own ticket only, reverse closes own opposite first, never calls other EA positions/orders; cooldown after broker failure; live performance separate from PAPER; evolution engine wiring in `risk_limits` (applies genome overrides to PAPER + LIVE), council job, state (`live_auto`, `live_performance`, `evolution`, `safety.live_auto_*`), scheduler `_evolution_tick`, `evolution_view`/`run_evolution_cycle`/`trigger_evolution_reflection`, shutdown; env `TRADING_WEB_EVOLUTION_ENABLED`; `_record_paper_trade` attaches decision features for evaluator.
- `trading_web/live_broker.py` — hard risk cap ≤1% enforced in `evaluate_live_order` (min of configured `max_risk_pct`, `hard_max_risk_pct` ≤1.0); read-only `LiveBroker.history(since, magic)` for MT5 deal history.
- `trading_web/mt5_trade.py` — new read-only `history` action (`mt5.history_deals_get`, filtered to our magic) to sync closed live trades; `close_position` guard rejects `magic_mismatch` (never close another EA's position when a magic scope is given).
- `trading_web/onchart_bridge/risk.py` — optional `vote_min_alignment` gate (veto `low_vote_alignment`) used by genome override; existing deterministic gates unchanged.
- `trading_web/onchart_bridge/memory.py` — decision rows log `features` (confidence/uncertainty/rr/regime/vote_alignment/symbol); persistent `evolution_lessons.jsonl` methods `add_evolution_lessons` / `evolution_lessons`.
- `trading_web/onchart_bridge/council.py` — injects evolution lessons into analyst context (`EVOLUTION_LESSONS` section in `build_context_text`); backward compatible.
- `trading_web/server.py` — routes: GET `/api/live/auto` (+ `/api/live/auto/status`, `/api/live/auto-status`), POST `/api/live/auto/arm` (+ alias `/api/live/auto-arm`), POST `/api/live/auto/disarm` (+ alias `/api/live/auto-disarm`), GET `/api/evolution`, POST `/api/evolution/cycle`, POST `/api/evolution/reflect`; existing `/api/live/status` includes `auto` + performance.
- `trading_web/config.json` — new `live.*` knobs (`auto_arm_ttl_sec` 604800, `hard_max_risk_pct` 1.0, `max_positions_per_symbol` 1, `max_daily_trades` 5, `max_consecutive_losses` 2, `max_errors` 5, `order_retry_cooldown_sec` 60) and `evolution` block (enabled true, min_samples 20, population_size 4, promotion_margin 0.05, reflection_every_outcomes 10, reflection_interval_sec 14400, cycle_interval_sec 1800, cycle_every_outcomes 20, history_limit 500, lessons_limit 20, recency_decay 0.97, seed 20261224, max_tokens 700, timeout_sec 30).

Frontend:
- `trading_web/static/index.html` — dashboard **LIVE AUTO · TỰ ĐỘNG THẬT** panel (badge, ARM/DISARM/MỞ KHOÁ CIRCUIT buttons, body); nav tab **🧬 Tiến hóa & LIVE AUTO** with LIVE AUTO + Evolution panels.
- `trading_web/static/app.js` — dashboard LIVE AUTO renderer (`renderLiveAutoDashboard`): status `ĐANG TẮT ĐỂ AN TOÀN / TẮT / ĐÃ ARM (hết hạn …) / KHÓA CIRCUIT BREAKER`, risk gates, **PAPER vs LIVE performance cards** (wins/losses/winrate/PnL/expectancy/today PnL+trades/open/streak), audit tail, disabled reason + tooltip; Arm modal (`openLiveAutoModal`) with 2 confirmations + risk acknowledgement + typed `XAC NHAN LIVE`; Disarm / reset circuit; alert banner in `renderBanners` for circuit breaker / LIVE AUTO disarmed in LIVE mode / armed but mode not LIVE; live MT5 positions & orders tables distinguish **CỦA APP (magic)** vs **HỆ THỐNG KHÁC · read-only** and only show real close button for own magic; Evolution view renderer enhanced with generation, bounded genome cards, winrate/expectancy/max drawdown/score, lessons, genome change history, per-symbol/per-regime stats; state sync via SSE `live_auto`/`evolution` + fetch on tab; existing buttons preserved.
- `trading_web/static/styles.css` — phase 4 styles for LIVE AUTO/evolution panels, genome cards, metrics, ownership tags; existing responsive layout preserved (verified 1366/1920 overflow 0).

Docs/tests:
- `trading_web/tests/test_phase4.py` (new) — 30 tests (LIVE AUTO mock execution/guards/circuit/audit/HTTP + evolution bounds/evaluator/promotion/reflection/overrides/scheduler).
- `trading_web/README.md` — Vietnamese update: Phase 4 intro, config table new knobs, UI features, section **5B LIVE AUTO arm flow/risk guards/circuit breaker/arm persistent/API examples/recommended conservative config/risk math**, section **5C evolution mechanism**, API endpoints table, tests/evidence, file structure, state files.
- `docs/evidence/phase4_*` — evidence bundle below.

## 2. New / updated endpoints (backward compatible)

- `GET /api/live/auto` (aliases `/api/live/auto/status`, `/api/live/auto-status`) → `{enabled, mode, armed, active, armed_at, expires_at(_iso), remaining_sec, ttl_sec, armed_by, note, status_label, circuit_breaker{open,reason,date,tripped_at,locked_for_day}, can_arm, arm_blocked_reason, magic, confirm_phrase_required, requires_confirm_auto_risk, risk_gates{...}, performance{closed,trades,wins,losses,be,winrate,total_pnl,total_pnl_r,total_r,expectancy_r,expectancy,profit_factor,max_drawdown_r,consecutive_losses,errors,today{trades,pnl},open,...}, audit_tail[]}`.
- `POST /api/live/auto/arm` (alias `/api/live/auto-arm`) → body `{confirm_auto_risk:true, confirm_phrase:"XAC NHAN LIVE", confirm_live?:true, note?}`; **403** when `live_execution_enabled=false` or mode != LIVE; **423** when circuit breaker locked for today; **400** when missing `confirm_auto_risk=true` / wrong phrase / `confirm_live:false`; **200** persists `live_auto_state.json` + audit `live_auto_armed`.
- `POST /api/live/auto/disarm` (alias `/api/live/auto-disarm`) → `{reason?, reset_circuit?:true}`; audit `live_auto_disarmed`; `reset_circuit:true` clears circuit + streak/errors + daily-loss baseline.
- `GET /api/evolution` → `{ok, enabled, generation, active_genome, bounds, min_samples, population_size, promotion_margin, last_cycle, last_reflection, lessons, pending_suggestions, recent_changes, stats{total,wins,losses,winrate,expectancy_r,total_r,max_drawdown_r,per_symbol,per_regime}, active_metrics, samples, risk_overrides}`.
- `POST /api/evolution/cycle` → run evaluator cycle (min-sample guard included).
- `POST /api/evolution/reflect` → synchronous FCC reflection (fail-closed `{ok:false, reason}` when offline/error).
- `/api/live/status` adds `auto`, `live_auto`, `live_auto_armed`, `live_auto_active`, `live_auto_expires_at(_iso)`, `circuit_breaker`, `performance`; `/api/state` adds `live_auto`, `live_performance`, `evolution`, `safety.live_auto_*`; SSE `/api/stream` carries these.

## 3. Tests

`docs/evidence/phase4_unit_tests.txt`:
- **86 passed, 2 skipped** (`python -m pytest trading_web/tests -v`; Phase 1/2/3 regression + 30 Phase 4 tests; live-smoke tests skipped by env flag).
- Full repository suite `docs/evidence/phase4_full_suite.txt`: **304 passed** (`python -m pytest -q`).
- Phase 4 coverage: 403 auto-arm disabled; 403 arm in PAPER; 400 missing confirm/wrong phrase; arm persistence `live_auto_state.json` fields + TTL default 604800; persistence across restart; expiry auto-disarm + audit `live_auto_expired`; circuit breaker blocks arm (423) and manual reset; auto BUY in LIVE+armed places mock LIVE order with magic 20261224, SL/TP mandatory, volume within cap, no PAPER position; risk veto (volume cap) blocks + audit reasons; dedupe 1 position/symbol; never touches/closes magic-0 other-EA positions; CLOSE closes only own ticket; reverse/close audit; daily-loss circuit auto-disarm/lock + audit + arm rejected; consecutive-losses (2) circuit via fallback quote and deal history; live performance tracking wins/losses/winrate/PnL/expectancy/today/circuit separate from PAPER; FCC offline no order; retry cooldown prevents tight-loop; too many errors trip circuit; disarm/expiry stops orders; PAPER mode still opens PAPER only; hard risk cap ≤1%; HTTP routes/state; evolution genome bounds/validation/clamp/`risk_pct ≤ hard_max`; deterministic seeded mutation; evaluator replay filtering + recency weighting + per-symbol/regime + max drawdown + min-sample guard; promotion only on margin + history log + persistence/restore; mocked FCC reflection parsing + suggestions clamped + lessons saved memory + `EVOLUTION_LESSONS` in analyst prompt + fail-closed offline/error; pending suggestions promoted only by evaluator; genome overrides actually applied to `risk_limits`/`evaluate_risk`/LIVE gates; autonomous tick async reflection + timer cycle + `evolution.enabled=false` toggle; evolution zero broker/live-audit side effects.

## 4. Live smoke (port 8789, real MT5 read-only + FCC :8082, NO orders)

From `docs/evidence/phase4_http_smoke.txt` + `phase4_smoke_*.json`:
- `/api/health` 200 v2.1.0, mode PAPER, `live_execution_enabled=false`, FCC healthy (`anthropic/opencode_zen/deepseek-v4.1-flash-free`), market `MT5_LIVE`.
- `/api/state` 200 keys=32; `live_auto.status_label="TẮT"` enabled false armed false; `evolution.active_genome` all 6 bounded keys; `live_performance` present.
- `/api/live/auto` 200: `enabled=false`, `armed=false`, `can_arm=false`, magic 20261224, TTL 604800, 13 risk_gates keys, performance keys present.
- `POST /api/live/auto/arm` → **HTTP 403** (`live_execution_enabled=false`) + audit `live_auto_arm_rejected_disabled`.
- `/api/live/positions` 200 read-only real MT5: account currency USC equity 532.8, 1 position magic `[0]` (other system, read-only), 9 pending orders, quotes XAUUSDc/BTCUSDc; no orders sent.
- `/api/live/audit` 9 events incl. arm rejected; `/api/live/order|close|close_all` all **HTTP 403**.
- `/api/evolution` 200: generation 0, samples 0, min_samples 20, bounds all 6, lessons 3 (after first reflection). `POST /api/evolution/cycle` 200 → `promoted=false reason=min_samples_not_met generation=0 n=0`.
- **Real FCC reflection** `POST /api/evolution/reflect` 200 in 6.8s, model `deepseek-v4.1-flash-free`, 3 Vietnamese lessons saved, suggestions bounded `{}`, `last_reflection.ok=true`; lessons persisted to `council/evolution_lessons.jsonl` and evolution history.
- `/api/stream?once=1` 200 data_len=107099, payload includes `live_auto` and `evolution`.

Browser verification (`docs/evidence/phase4_ui_verify.txt`, headless Chromium, 1366×900 & 1920×1080):
- Dashboard LIVE AUTO panel: badge `ĐANG TẮT ĐỂ AN TOÀN`, ARM button disabled with tooltip `LIVE EXECUTION đang tắt để an toàn...`, PAPER vs LIVE cards present, overflow 0px.
- Evolution tab: generation 0, 6 bounded genome cards, 6 reflection lesson cards, per-symbol/per-regime tables + MAX DRAWDOWN present, overflow 0px.
- Live MT5 positions tab: ownership label `HỆ THỐNG KHÁC · read-only` shown for magic-0 position; no real close button.
- Console errors 0 at both viewports.
- Screenshots: `phase4_live_auto_1366.png`, `phase4_live_auto_1920.png`, `phase4_evolution_1366.png`, `phase4_evolution_1920.png`.
- Server 8789 stopped (`8789_http=000`); main 8788 still HTTP 200.

## 5. Exact config + API calls for coordinator to enable LIVE AUTO safely on the real account

Observed real account (read-only smoke): currency **USC**, equity ~**532.8 USC** (owner note ~488 USC ≈ **$4.88–5.32 equivalent**), XAUUSDc min lot **0.01**, point 0.001, tick_size 0.001, tick_value 0.1 (USC), so ~100 USC per $1 move per 1 lot → **0.01 lot ≈ 1 USC per $1 adverse move**. XAU ATR ~3.4; SL 1.5×ATR (~5.1) at 0.01 lot ≈ 5.1 USC ≈ **~0.96–1.05% equity** (hits/violates ≤1% hard cap); SL 1.0×ATR (~3.4) ≈ 3.4 USC ≈ **0.64–0.70% equity**. With `max_risk_pct=0.75`, entries need SL ≲ ~3.8 USC; with 1.0% cap SL ≲ ~5.0 USC. BTCUSDc has spread ~640 pts and much higher notional; exclude for this tiny account.

Recommended conservative edit to `trading_web/config.json` (main copy 8788 after review; restart server):
```json
"safety": {"live_execution_enabled": true, "live_confirm_phrase": "LIVE READ-ONLY", "live_execution_confirm_phrase": "XAC NHAN LIVE", "paper_default": true},
"risk": {"max_risk_pct": 0.75, "hard_max_risk_pct": 1.0, "daily_loss_stop_pct": 2.0, "max_positions": 1, "max_daily_trades": 3, "min_confidence": 0.62, "max_uncertainty": 0.55, "min_rr": 1.8, "default_sl_atr": 1.2, "min_sl_atr": 1.0, "max_sl_atr": 3.0, "max_lot": 0.01},
"live": {
  "symbol_whitelist": ["XAUUSDc"],
  "max_risk_pct": 0.75,
  "hard_max_risk_pct": 1.0,
  "daily_loss_stop_pct": 2.0,
  "max_positions": 1,
  "max_positions_per_symbol": 1,
  "max_daily_trades": 3,
  "max_spread_points": 250,
  "max_spread_points_by_symbol": {"XAUUSDc": 250},
  "max_volume": 0.01,
  "magic": 20261224,
  "auto_arm_ttl_sec": 604800,
  "max_consecutive_losses": 2,
  "max_errors": 3,
  "order_retry_cooldown_sec": 120.0,
  "deviation": 20
},
"evolution": {"enabled": true, "min_samples": 20, "population_size": 4, "promotion_margin": 0.05,
  "reflection_every_outcomes": 10, "reflection_interval_sec": 14400,
  "cycle_interval_sec": 1800, "cycle_every_outcomes": 20, "history_limit": 500,
  "lessons_limit": 20, "recency_decay": 0.97, "seed": 20261224, "max_tokens": 700, "timeout_sec": 30}
```
(Alternatively set env `TRADING_WEB_LIVE_EXECUTION_ENABLED=1` before start; keep `TRADING_WEB_EVOLUTION_ENABLED` unset/1. Existing `risk_by_symbol` spread overrides may override max_spread; keep XAUUSDc 250.)

Exact API calls:
```powershell
# after restarting main server on 8788 with live_execution_enabled=true
# 1) LIVE mode (2-layer confirm)
curl.exe -s -X POST http://127.0.0.1:8788/api/mode -H "Content-Type: application/json" -d '{"mode":"LIVE","confirm_live":true,"confirm_risk":true,"confirm_phrase":"LIVE READ-ONLY"}'
# 2) Arm LIVE AUTO (persists live_auto_state.json for live.auto_arm_ttl_sec; phrase + risk confirm)
curl.exe -s -X POST http://127.0.0.1:8788/api/live/auto/arm -H "Content-Type: application/json" -d '{"confirm_auto_risk":true,"confirm_live":true,"confirm_phrase":"XAC NHAN LIVE","note":"owner unattended"}'
# 3) Enable AUTO loop for XAUUSDc (30..600s)
curl.exe -s -X POST http://127.0.0.1:8788/api/auto -H "Content-Type: application/json" -d '{"enabled":true,"interval_sec":60,"symbols":["XAUUSDc"]}'
# 4) Verify
curl.exe -s http://127.0.0.1:8788/api/live/auto
curl.exe -s http://127.0.0.1:8788/api/live/status
curl.exe -s http://127.0.0.1:8788/api/live/audit?limit=50
curl.exe -s http://127.0.0.1:8788/api/evolution
# Emergency stop
curl.exe -s -X POST http://127.0.0.1:8788/api/live/auto/disarm -H "Content-Type: application/json" -d '{"reason":"emergency"}'
curl.exe -s -X POST http://127.0.0.1:8788/api/mode -H "Content-Type: application/json" -d '{"mode":"PAPER"}'
```
Note: server restart resets app mode to PAPER (safety default) while LIVE AUTO arm persists in `live_auto_state.json`; after a restart you must call `/api/mode` LIVE again for LIVE AUTO to become active (`armed=true`, `active=false` until then; UI banner warns). If you want immediate unarmed after restart, call `/api/live/auto/disarm`.

## 6. Risks / blockers / notes

- **Tiny account vs min lot (main blocker for live profitability):** ~488–533 USC equity (~$4.9–5.3) with XAUUSDc min lot 0.01 and ~1 USC/$1 move means any SL wider than ~3.8–5.0 USD risks 0.75–1.0% of equity; 1.5×ATR (~5.1) is at/over the ≤1% hard cap. LIVE AUTO can legitimately veto with `lot_sizing: min_lot_exceeds_hard_risk_cap` before adaptive genome lowers `default_sl_atr` or equity is topped up. Recommendation: top up to ≥ ~$20–50 (2000–5000 USC) or run demo first; do NOT raise hard cap above 1%.
- **Real-money risk:** unattended LIVE AUTO can lose money; circuit breaker limits (daily loss 2%, max 2 consecutive losses, max 3 errors) can still hit gaps/slippage. Commands above are provided for coordinator; not executed during this task.
- **MT5 sync limitations:** broker-side SL/TP closes are detected on next auto cycle/status sync via snapshot disappearance + MT5 deal history (`history_deals_get`; read-only) with quote-based fallback if history unavailable. If the terminal is offline when a position closes, sync waits until reconnect; PnL may be estimated from last quote only when history is unavailable.
- **Mode reset on restart:** persisted arm survives restart but mode resets PAPER by design; unattended operation after a reboot requires re-entering LIVE mode (safety tradeoff). Mentioned above.
- **Existing other-EA positions/orders:** observed real account had magic-0 position/orders during smoke; app reads them read-only and never modifies/closes them; auto only counts/manages magic 20261224.
- **Evolution:** reflection produced 3 generic lessons when 0 closed samples; evaluations/promotion are gated by ≥20 closed outcomes so genome stays at defaults until enough outcomes exist. `evolution.json`/`live_performance.json` live under `data/trading_web/` (gitignored) as required; no hardcoded worktree paths added; start scripts unchanged (`run_server.py` started 8789 successfully).
- **Smoke note:** port 8789 state dir was the repo `data/trading_web/` (existing old decisions had 0 closed outcomes → samples 0); real FCC reflection added lessons to worktree state. Main 8788 process and dca-bot untouched; 8789 stopped.
