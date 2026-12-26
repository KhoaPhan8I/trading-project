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

## 4.1 Follow-up (2026-12-26) — production defects fixed

Scope: only `trading_web/evolution.py`, `app.py`, `live_auto.py`, `onchart_bridge/*.py`, `static/app.js`, `config.json` (new `data.max_stale_bars` key only), `tests/test_phase4_followup.py`, and this report. Production copy / port 8788 / dca-bot untouched; only read production `outcomes.jsonl` and `decisions.jsonl` to build fixtures/report error texts; no account-identifying data committed; no real orders sent (all order tests use `LiveAutoMockBroker`).

### Root causes + fixes (file:line)

1. **Evaluator stats diverged** (`trading_web/evolution.py`): in `8edb106`, `summary_stats` computed totals (`total/wins/losses/winrate/expectancy_r/total_r`) directly from raw rows, while `max_drawdown_r` and `per_symbol`/`per_regime` buckets called `replay_genome(_PERMISSIVE_GENOME, rows)`. Legacy rows lack features, so the old `_extract_sample` filled `confidence=0.0, uncertainty=1.0, rr=0.0`; `replay_genome` filtered every legacy row out (n=0), returning `max_drawdown_r=0.0` and zero buckets while totals used the real `pnl_r` values.
   - Fixed once in shared helper `_metrics_from_rows` (`evolution.py:395`) computing winrate/expectancy/total_r/profit_factor/max_drawdown from the same rows; used by totals and every bucket (`summary_stats`, `evolution.py:505`, bucket at `518`) and by `replay_genome` (`452`).
   - Legacy rows are explicitly marked `scored: False` / `legacy: True` by `_extract_sample` / `_is_scored_sample` (`evolution.py:219`), still counted in totals/buckets and surfaced as `unscored`/`unscored_count`/`legacy`/`legacy_count` (+ `scored`), and excluded from genome scoring (`evolution.py:466`); `run_cycle` min-sample guard counts scored rows only and logs `unscored`; reflection prompt includes `UNSCORED_LEGACY_OUTCOMES: N/total` (`evolution.py:845`); UI evolution metrics show `UNSCORED (LEGACY)`.
2. **Outcomes lost decision features** (`trading_web/app.py`, `onchart_bridge/memory.py`, `onchart_bridge/risk.py`): `_record_paper_trade` only looked up `memory.decision_by_id()`, but decisions are capped at 200 and evicted long before close; positions/outcomes didn't persist features; risk report didn't expose `sl_atr`; LIVE AUTO closes never wrote an outcome row.
   - Added `sl_atr` to deterministic risk report (`risk.py:328`) and decision `features` (`memory.py:147`).
   - Added `_decision_features()` (`app.py:537`) and persistent feature map `position_features.json` via `_remember_position_features()` (`app.py:583`), also attached onto open PAPER position state; PAPER open (auto + manual from verdict) remembers features, `_record_paper_trade()` (`app.py:629`) writes nested `features` + flattened `confidence/uncertainty/rr/vote_alignment/sl_atr/symbol/regime` onto outcome rows even after decision eviction.
   - LIVE AUTO tracked trades carry `features`; `_record_live_closed_trade()` (`app.py:1242`) now writes an outcome row to the same `MemoryStore` marked `action="LIVE"`, `source="LIVE_AUTO"`, `mode="LIVE"`, `is_live=True` with the same feature fields (PAPER rows marked `source/mode="PAPER"`), so one dataset serves both.
3. **Frozen market burned cycles and evicted decisions** (`trading_web/app.py`, `live_auto.py`, `static/app.js`, `config.json`): `_auto_tick` launched the full council every due cycle regardless of latest closed bar timestamp.
   - Added `data.max_stale_bars` (default 10, `config.json`, works when key/config block missing), `_max_stale_bars()` + `_market_stale_info()` (`app.py:338`) using latest closed bar from `closed_bars_from_market(md)`; stale if `now - last_bar > max_stale_bars * TF_SECONDS`.
   - `_auto_tick` (`app.py:2352`, stale loop at `2392`) now checks symbols before FCC/council; if all stale: `ran=False`, `skipped="market_stale …"`, `market_stale=True`, no `run_council_async`, zero LLM calls, zero decision rows, reschedules next cycle; mixed fresh/stale launches only fresh symbols.
   - Surfaced in `/api/health` and `/api/state` (`market_stale`, `last_bar_time`, `last_bar_time_iso`, `stale_sec`, `stale_limit_sec`, `stale_bars`, plus `auto.market_stale/auto_paused/paused_reason/last_bar_time/stale_sec/max_stale_bars`); UI shows Vietnamese banner “THỊ TRƯỜNG ĐÓNG CỬA / DỮ LIỆU ĐÔNG CỨNG … Auto cycle tạm dừng”.
   - Manual decide-now still runs but `_run_council_job` labels verdict and recorded decision `stale_data=true` (+ `stale_sec`, `last_bar_time`); stale verdict does not auto-execute PAPER (`app.py:1026`).
   - LIVE AUTO: arm stays; `live_auto_status` exposes `stale_data`, `can_trade=false`, `trade_block_reason/cannot_trade_reason/block_reason="stale_data"` (`app.py:1511`); `_process_live_auto_verdict` vetoes any attempt before broker snapshot/order, writes audit `live_auto_blocked` reason `stale_data` (`app.py:1724`); pure gate `evaluate_live_auto_entry(..., market_stale=True)` adds `stale_data` check (`live_auto.py:346`); UI LIVE AUTO panel/banner shows `stale_data` cannot-trade while armed.

### Tests (exact commands + counts)

- `C:/Python314/python.exe -m pytest trading_web/tests -q` → **95 passed, 2 skipped** (includes 9 new tests in `trading_web/tests/test_phase4_followup.py`; live-smoke tests skipped by env flag).
- `C:/Python314/python.exe -m pytest -q` → **304 passed** (top-level `tests/` suite per `pytest.ini testpaths=tests`).
- `C:/Python314/python.exe -m pytest trading_web/tests tests -q` → **399 passed, 2 skipped in 213.37s** (combined both suites in one command).
- New `test_phase4_followup.py` covers: (a) production-shaped 11 legacy rows → totals `total=11 wins=7 losses=4 winrate=0.6364 expectancy_r=0.1076 total_r=1.1835 max_drawdown_r=0.4963` with `per_symbol.XAUUSDc == per_regime.TREND_DOWN == totals`; (b) mixed symbols/regimes buckets sum to totals (`n/wins/losses/total_r/scored/unscored`) and share drawdown; (c) known R `[+1,-0.5,-0.5,+2]` → `max_drawdown_r=1.0` (summary + replay + helper); (d) PAPER outcome retains `features` after decision row evicted from bounded memory (position carries features; outcome top-level + nested scored sample); LIVE AUTO closed trade writes `LIVE` outcome row with features and same store totals; (e) 11 legacy rows `scored=0/unscored=11`, replay excludes them (`n_total=0`, score `-999`, not zeros), run_cycle `min_samples_not_met` with `n=0,n_total=11,unscored=11`, reflection prompt includes `UNSCORED_LEGACY_OUTCOMES: 11/11` + stats unscored; (f) stale market (config without `data` key): auto tick `ran=false`, zero LLM `complete_json` calls, zero decision rows/jobs, state/health flags set (`market_stale=true`, `last_bar_time`, `stale_sec>3000`), manual decide-now labelled `stale_data=true` on verdict+decision, LIVE AUTO armed status `can_trade=false` reason `stale_data` + arm stays + direct attempt vetoed/audited `stale_data` with zero mock broker calls, pure gate stale check; (g) fresh market behaviour unchanged (auto launches, 1 decision, PAPER opens, `stale_data=false`, `market_stale=false`).

### Evaluator run on copy of production `outcomes.jsonl` (read-only source, temp copy, not committed)

```
TOTALS {"total": 11, "wins": 7, "losses": 4, "be": 0, "winrate": 0.6364, "expectancy_r": 0.1076, "total_r": 1.1835, "max_drawdown_r": 0.4963, "scored": 0, "unscored": 11, "legacy": 11}
PER_SYMBOL {"XAUUSDc": {"n": 11, "wins": 7, "losses": 4, "be": 0, "winrate": 0.6364, "expectancy_r": 0.1076, "profit_factor": 2.4872, "total_r": 1.1835, "max_drawdown_r": 0.4963, "scored": 0, "unscored": 11, "legacy": 11}}
PER_REGIME {"TREND_DOWN": {"n": 11, "wins": 7, "losses": 4, "be": 0, "winrate": 0.6364, "expectancy_r": 0.1076, "profit_factor": 2.4872, "total_r": 1.1835, "max_drawdown_r": 0.4963, "scored": 0, "unscored": 11, "legacy": 11}}
```
All 11 legacy rows are counted in totals/buckets and honestly reported `unscored=11/scored=0` (genome scoring ignores them; needs 20 scored outcomes to promote).

### Task 4 — error fallback texts on production decisions copy (read-only; NOT modified)

Measured on the current copy of `C:\Users\khoa phan\.zcode\workspace\trading-agents\data\trading_web\council\decisions.jsonl` (200 rows; 31 fallback rows now vs 28 at initial report: 16 `Toàn bộ analyst lỗi — fallback WAIT`, 15 `Execution Trader không phản hồi hợp lệ — fallback WAIT`):

- `agents[].error` on fallback rows: `circuit_open` ×29; `TimeoutError: timed out` ×25; `reply is not valid JSON object` ×9; `HTTP 429: {"type":"error","error":{"type":"rate_limit_error","message":"OpenCode Zen anonymous free quota is exhausted upstream; retry once the quota resets: ...` ×1.
- `fcc.error` on fallback rows: `TimeoutError: timed out` ×11; `TimeoutError: timed out; circuit_open; circuit_open` ×6; `TimeoutError: timed out; circuit_open; reply is not valid JSON object` ×4; `circuit_open; circuit_open; circuit_open` ×2; `TimeoutError: timed out; TimeoutError: timed out; circuit_open` ×2; `SchemaError: judge reply missing 'action'` ×1; `URLError: <urlopen error [WinError 10061] No connection could be made because the target machine actively refused it>` ×1; `circuit_open; HTTP 429: ... quota is exhausted ...; circuit_open` ×1; `circuit_open; TimeoutError: timed out; circuit_open` ×1.
- All 200 rows: `circuit_open` ×34, `TimeoutError: timed out` ×30, `reply is not valid JSON object` ×9, `HTTP 429 free quota exhausted` ×1 (same fcc.error mix basically).
- **Not changed (reported only per instruction):** dominant causes are upstream free-lane timeouts/quota exhaustion + circuit-breaker cooldown; no raw model text is stored for the 9 JSON parse failures so a safe JSON-repair patch cannot be validated, and timeout/concurrency tuning is not a small clear defect (the stale-market guard now stops the real holiday/weekend burn). `SchemaError: judge reply missing 'action'` ×1 is a single model/schema edge; reported only.

### Not done / notes

- Did not modify production copy, its data folder, or process; did not send real orders; did not commit any account-identifying data.
- Error-fallback code paths left unchanged (report-only above).
- New tests file is `trading_web/tests/test_phase4_followup.py`; existing state files without `position_features.json`/new fields load cleanly (empty feature map; legacy outcome rows stay unscored & counted in totals).

## 4.2 UI wording follow-up (2026-12-26, same commit series)

Scope: `trading_web/static/app.js`, `trading_web/static/index.html`, `trading_web/tests/test_phase4_followup.py`, this report. No backend/API contract changes; typed confirm phrase remains `LIVE READ-ONLY`; production copy/ports untouched; test servers ran only on 8791/8792 with temp configs/state dirs (`--source demo`) and were stopped (`8791=000`, `8792=000`, main 8788 still 200).

### A. LIVE mode modal wording now depends on `safety.live_execution_enabled`

Added pure helpers in `static/app.js`: `liveModeEnabled(st)`, `liveAccountLabel(st)` (login@server from `st.account.live_readonly` when available), `liveAutoGateFacts(st)` / `liveAutoGatesHtml(st)` (reads current `live_auto.risk_gates`: risk %, hard cap, max lot, max trades/day, max positions, daily loss stop, magic, whitelist).

Changed places:
- `openModeModal()` PAPER→LIVE step 1: when enabled, plainly says LIVE connects the real MT5 account (login@server), and after arming **LIVE EXECUTION** (`XAC NHAN LIVE`) or **LIVE AUTO**, the app **WILL send real orders**; lists current LIVE AUTO risk gates; checkbox becomes “Tôi hiểu LIVE có thể gửi lệnh THẬT tới `<login@server>` sau khi arm LIVE EXECUTION hoặc LIVE AUTO.” Disabled branch keeps existing read-only wording verbatim.
- `showModalStep2()`: enabled branch says typing `LIVE READ-ONLY` (contract unchanged) switches LIVE on the real account and that arming LIVE EXECUTION/LIVE AUTO will send real orders; lists risk gates; checkbox “Tôi hiểu LIVE có thể gửi lệnh THẬT sau khi arm — tôi xác nhận chuyển sang chế độ LIVE.”; button “XÁC NHẬN LIVE” (disabled branch keeps “XÁC NHẬN LIVE (READ-ONLY)”).
- `openModeModal()` when already LIVE (“live-info”): enabled branch heading “🔓 Chế độ LIVE đang bật — có thể gửi lệnh THẬT”, real-account + arm wording + gates; disabled branch unchanged.
- Header PAPER/LIVE pill: enabled LIVE pill shows `LIVE · LỆNH THẬT` with tooltip “sau khi arm LIVE EXECUTION hoặc LIVE AUTO, app SẼ gửi lệnh THẬT tới `<login@server>`”; PAPER tooltip warns when enabled; disabled keeps `LIVE · READ-ONLY`.
- `renderBanners()` LIVE banner: disabled → read-only banner; enabled but un-armed → warning “LIVE EXECUTION ĐANG BẬT” on real account, explains arm will send real orders; enabled + LIVE AUTO armed → danger arm banner with account.
- LIVE EXECUTION arm modal (`openLiveExecModal` / step 2): states real-money trading on `<login@server>`, that LIVE AUTO can also auto-send real orders, lists LIVE AUTO gates, acknowledges real orders on the account.
- Other repeated “LIVE read-only” promises: `index.html` mode-badge static title changed to “Đổi chế độ PAPER / LIVE”; account strip shows `MT5 live:` (not read-only) when execution enabled; paper CTA/labels/toasts in LIVE say “LIVE — khoá lệnh PAPER” instead of “LIVE read-only” when enabled; positions “Live MT5” note says “chưa arm … bảng chỉ đọc tới khi arm (LIVE EXECUTION/LIVE AUTO)”; confirmLive toast differs for enabled (“Chưa gửi lệnh nào — chỉ sau khi arm … mới gửi lệnh THẬT”). Disabled branches retain original read-only wording.

### B. Evolution view polish (`renderEvolutionView`)

- Added `evoScoreValue(v)` / `evoScoreText(am, stats)`: `SCORE ACTIVE` now shows `chưa chấm` when score is null/undefined/≤ -900 sentinel or `stats.scored === 0` (never `-999`/`null`); cycle/changes score pairs also render `—` for sentinel.
- Cycle/history line now uses “Đã xử lý” (`Đã xử lý: gen …` and changes rows `Đã xử lý: <reason>`); no “xuất chi” string exists in `app.js` (regression test asserts it).

### C. Browser evidence (headless Chromium, test ports 8791 disabled / 8792 enabled, temp demo configs, synthetic state login 111@Mock-Demo injected only for display proof, 0 console errors)

`live_execution_enabled=false` (port 8791):
- Mode badge: `PAPER`, title “Chế độ PAPER mô phỏng. Bấm để xem chuyển sang LIVE (cần xác nhận kép).”
- PAPER→LIVE step1: “Chế độ LIVE hiển thị dữ liệu broker MT5 thật ở dạng CHỈ ĐỌC… Ứng dụng không gửi lệnh thật — không có API đặt lệnh MT5 nào được gọi. Mọi lệnh tạo trong app đều là PAPER; ở LIVE, nút đặt lệnh bị khoá hoàn toàn…” checkbox “Tôi hiểu LIVE là chế độ chỉ đọc và không thực hiện giao dịch thật.”
- step2: h3 “Xác nhận lần 2 — LIVE (read-only)”, checkbox “Tôi xác nhận chuyển sang LIVE (chỉ đọc) — không có lệnh thật nào được gửi.”, button `XÁC NHẬN LIVE (READ-ONLY)`.
- LIVE info modal: h3 “Chế độ LIVE (read-only) đang bật”; arm button disabled (`arm_btn_disabled=True`).

`live_execution_enabled=true` (port 8792):
- Mode badge PAPER title: “Chế độ PAPER mô phỏng. Bấm để chuyển sang LIVE (live_execution_enabled=true: LIVE + arm có thể gửi lệnh THẬT).”
- PAPER→LIVE step1 body: “Chế độ LIVE kết nối **111@Mock-Demo**. Vì `live_execution_enabled=true`, sau khi arm **LIVE EXECUTION** (cụm từ `XAC NHAN LIVE`) hoặc arm **LIVE AUTO**, ứng dụng **SẼ gửi lệnh THẬT** lên tài khoản thật này. Đây là thao tác yêu cầu xác nhận 2 lớp. Chưa arm thì chưa gửi lệnh thật; ở LIVE, nút đặt lệnh PAPER bị khoá hoàn toàn. **LIVE AUTO** khi đã arm + bật auto-cycle sẽ TỰ ĐỘNG mở/đóng lệnh THẬT bằng magic của app… Giới hạn LIVE AUTO hiện tại: rủi ro/lệnh ≤ **0.5%** (hard cap ≤ **1%**), KL tối đa **1 lot**, tối đa **5 lệnh/ngày**, tối đa **2 vị thế**, dừng lỗ ngày **3%**, magic **20261224**, whitelist **XAUUSDc, BTCUSDc**.” checkbox “Tôi hiểu LIVE có thể gửi lệnh THẬT tới 111@Mock-Demo sau khi arm LIVE EXECUTION hoặc LIVE AUTO.”
- step2 body: “Nhập chính xác cụm từ `LIVE READ-ONLY` và tích xác nhận để bật chế độ LIVE trên **111@Mock-Demo**. Sau bước này, việc arm **LIVE EXECUTION** hoặc **LIVE AUTO** bằng cụm từ `XAC NHAN LIVE` **sẽ gửi lệnh THẬT** lên tài khoản thật này. Giới hạn LIVE AUTO hiện tại: …” checkbox “Tôi hiểu LIVE có thể gửi lệnh THẬT sau khi arm — tôi xác nhận chuyển sang chế độ LIVE.”, button `XÁC NHẬN LIVE`.
- LIVE info modal: h3 “🔓 Chế độ LIVE đang bật — có thể gửi lệnh THẬT”; body mentions 111@Mock-Demo, `live_execution_enabled=true`, arm LIVE EXECUTION/LIVE AUTO with `XAC NHAN LIVE` → “SẼ gửi lệnh THẬT”, gates 0.5%/hard cap 1%/1 lot/5 lệnh/ngày/2 vị thế/3% daily/20261224.
- LIVE mode badge: `LIVE · LỆNH THẬT`, title “Chế độ LIVE: sau khi arm LIVE EXECUTION hoặc LIVE AUTO, app SẼ gửi lệnh THẬT tới 111@Mock-Demo. Bấm để xem/quay về PAPER.”
- LIVE EXECUTION arm modal: h3 “🔥 Bật LIVE EXECUTION (giao dịch THẬT)”, body “Đây là **giao dịch tiền thật** trên **111@Mock-Demo** qua MetaTrader 5. Sau khi arm, **LIVE EXECUTION** sẽ gửi lệnh THẬT từ form lệnh; **LIVE AUTO** cũng có thể tự động gửi lệnh THẬT nếu được arm riêng… Giới hạn LIVE AUTO hiện tại: …”.
- Evolution view on both configs: `SCORE ACTIVE chưa chấm` (metrics text contains no `-999`); `console_errors=0`.

### Tests after UI wording follow-up

- `C:/Python314/python.exe -m pytest trading_web/tests/test_phase4_followup.py -q` → **11 passed** (added `LiveModalWordingTests`: dynamic enabled/disabled wording, account login/server, risk-gate fields, phrase contract `LIVE READ-ONLY`, no false promise removal of disabled branch, header/banner/arm modal markers, `SCORE ACTIVE` sentinel handling, `Đã xử lý`, no `xuất chi`).
- `C:/Python314/python.exe -m pytest trading_web/tests -q` → **97 passed, 2 skipped in 14.66s**.
- `C:/Python314/python.exe -m pytest trading_web/tests tests -q` → **401 passed, 2 skipped in 210.41s** (full combined suite).
