# Phase 3 Report — "hoàn thiện hơn nữa" (AGI Trading Terminal v2.1.0)

Worktree: `C:/Users/khoa phan/orca/workspaces/trading-agents/agi-webapp` · branch `agi-webapp`
Test port: **8789** (main copy on 8788 untouched; test server stopped after verification).
Safety: PAPER default, `live_execution_enabled=false`, ask is read-only advisory, never trades.

## 1. Files changed / added

Backend:
- `trading_web/structure.py` (new) — swings HH/HL/LH/LL, BOS/CHoCH, supply/demand zones, ATR/volatility context from **closed candles only** (drops forming bar, no lookahead).
- `trading_web/performance.py` (new) — decisions, paper trades, winrate, total PnL, avg R, profit factor, max drawdown (abs/% from equity curve), streak/best/worst, per-symbol breakdown.
- `trading_web/systems_view.py` (new) — aggregate status cards, unified exposure (PAPER vs real), feeds (council feed + memory latest), accounts, defensive on missing files.
- `trading_web/advisor.py` (new) — grounded Vietnamese prompt builder for "Hỏi AGI" (price, indicators, structure, latest verdict/agents, positions, risk, lessons; explicitly read-only).
- `trading_web/app.py` — structure in candles/state, `/api/structure`, watchlist cache, SSE-ready state (`structure`, `watchlist`, `performance`, `ask`), `/api/ask` async jobs + history + rate-limit + fail-closed FCC call via existing client, journal filters/search/pagination, `/api/journal.csv`, aggregated `/api/systems`; version 2.1.0; ask executor shutdown.
- `trading_web/server.py` — routes: `/api/structure`, `/api/watchlist`, `/api/stream` (SSE), `/api/ask`, `/api/ask/status`, `/api/ask/history`, `/api/journal.csv`; `/api/journal` passes filters.
- `trading_web/existing_systems.py` — exposes `council_feed_recent` (last 10) and memory recent (last 10) for feeds; backward compatible.
- `trading_web/paper.py` — `all_closed()` + `all_equity_curve()` for analytics.
- `trading_web/config.json` — `watchlist`, `stream`, `ask` blocks (defaults: 1 ask/10s, history 100).

Frontend:
- `trading_web/static/index.html` — view tabs (Bảng điều khiển / Hệ thống / Nhật ký & Hiệu suất), watchlist sidebar, chart layer buttons, structure/volatility readouts, Hỏi AGI panel, systems view, journal/analytics view, footer v2.1.0.
- `trading_web/static/styles.css` — 3-column responsive layout (1366×768, 1920×1080, ≤1180/≤860 single column), watchlist, layer buttons, chat, systems exposure/cards, journal/perf cards, skeletons.
- `trading_web/static/app.js` — SSE `/api/stream` with polling fallback; localStorage layer toggles; chart overlays (zones, swings, BOS/CHoCH, risk box Entry→SL red / Entry→TP green, signal arrow, PAPER markers, MT5 live read-only markers); watchlist sparklines + click switch; ask chat with loading/error/history; systems view auto-refresh 5s; journal view with filters/search/pagination/expand, CSV link, enhanced equity curve with drawdown shading, lessons; `/` focuses ask; fixed existing `levels` dict/list mismatch that would throw when a verdict existed.

Docs/tests:
- `trading_web/tests/test_phase3.py` (new) — 15 tests (structure/no-lookahead, performance, systems aggregation, HTTP structure/watchlist/systems/ask/journal/CSV/SSE, safety).
- `trading_web/README.md` — Vietnamese update: features, config `watchlist`/`stream`/`ask`, new endpoints, tests/evidence, file structure, state `ask_history.jsonl`.
- `docs/evidence/phase3_*` — evidence bundle below.

## 2. New / updated endpoints (backward compatible)

- `GET /api/structure?symbol=&timeframe=&limit=300&source=auto` → `structure {swings, events(BOS/CHoCH), zones(SUPPLY/DEMAND), atr14, atr_pct, volatility, trend, bos, summary_vi, lookahead:false}`.
- `GET /api/candles` → adds `structure` + `level_lines[]` (existing `levels` dict, `markers`, `indicators`, `bars` unchanged).
- `GET /api/watchlist` → `items[]` with bid/ask/spread/spread_points/change_pct/sparkline[]/source/active.
- `GET /api/stream?interval=2&once=0` → SSE `event: state`, `{type:"state", ts, state}`; `once=1` for tests.
- `POST /api/ask {question, symbol?, timeframe?}` → 202 `{job_id, status:"running", read_only:true}`; 429 rate-limit (`retry_after_sec`); 400 validation.
- `GET /api/ask/status?job_id=` → `running|done|error`, `answer`, `model`, `latency_ms`, `elapsed_ms`, `error`.
- `GET /api/ask/history?limit=20` → saved Q/A list (newest first).
- `GET /api/journal?symbol=&action=&outcome=&q=&page=&limit=` → existing fields + `performance`, filtered `decisions`, `total/page/pages/limit/filters`.
- `GET /api/journal.csv?...` → UTF-8 BOM CSV attachment honoring filters.
- `GET /api/systems` → existing raw blocks + `cards[]`, `exposure{paper,real,combined,accounts,by_symbol}`, `feeds{council_feed,memory}`, `warnings[]`.
- `GET /api/state` → adds `structure`, `watchlist`, `performance`, `ask`.

## 3. Tests

`docs/evidence/phase3_unit_tests.txt`:
- **56 passed, 2 skipped** (`python -m pytest trading_web/tests -v`; 41 existing phase1/2 + 15 phase3; live-smoke tests skipped by env flag).
- Covers structure calc + no-lookahead + closed-bar handling, performance stats/drawdown/profit factor, systems aggregation + missing-file defense, watchlist/state shape, SSE once, ask with mocked FCC (202+poll, grounded prompt, history, 429 rate limit, offline fail-closed, no paper/live/broker/audit side effects), journal filter/search/pagination/outcome link, CSV export, safety (LIVE disabled default + `/api/live/*` 403).

## 4. Live smoke (port 8789, real MT5 read-only + FCC :8082)

From `docs/evidence/phase3_http_smoke.txt`, `phase3_smoke_*.json`, `phase3_ask_live.txt`:
- `/api/health` 200 v2.1.0, mode PAPER, `live_execution_enabled=false`, FCC healthy, market `MT5_LIVE`.
- `/api/state` 200: 29 keys, structure from 299 closed bars (37 swings, 14 events, 8 zones), watchlist XAUUSDc/BTCUSDc, performance analytics present.
- `/api/structure` 200: `TREND_UP`, `CHoCH BEAR`, ATR14 3.424 (0.0937% · NORMAL), supply 3653.086–3661.765, demand 3601.181–3609.824, `lookahead=false`.
- `/api/watchlist` 200: XAUUSDc bid 3652.727 / ask 3652.927 / 200 pts / +1.24% / 30-point sparkline; BTCUSDc 48169.83 / 48176.23 / 640 pts / +2.20%.
- `/api/systems` 200: 8 cards (`paper ok`, dca XAU/BTC warn stale, gold_daemon warn stale, fcc ok, laya ok, onchart bad timeout, mt5 ok); exposure real 1–2 positions/0.15–0.30 lot; feeds 10 + 10 latest entries; `errors=['onchart: URLError timed out']` (onchart bridge offline during smoke — defensive).
- `/api/journal` 200: 7 decisions, pagination 1/3; `/api/journal.csv` 200 `text/csv`, attachment header, 8 lines (header + 7).
- `/api/stream?once=1` 200 `text/event-stream`, `event: state` with 90KB state payload.
- **Live `/api/ask`**: 202 → polled `status=done`, model `anthropic/opencode_zen/deepseek-v4.1-flash-free`, latency 16,133ms, Vietnamese grounded answer referencing mid 3652.62, EMA20/50, RSI 44.71, ADX 34.37, CHoCH BEAR, WAIT; history persisted; read-only.
- Safety live: `/api/live/status` disabled/unarmed; POST `/api/live/{order,close,close_all,arm}` all HTTP 403.
- Browser verification (`phase3_ui_verify.txt`, headless Chromium): 1366×768 & 1920×1080 dashboard (2 watchlist items, chart canvas, 6 layers on, overflow 0px), systems view (8 cards, 3 exposure cards, 2 feed boxes, overflow 0px), journal view (8 perf cards, 7 rows, overflow 0px), filter interaction, layer toggle persisted in `localStorage` (`{"swings":false,...}`), watchlist click switched chart to BTCUSDc, **0 console errors**.

Screenshots in `docs/evidence/`:
- `phase3_ui_1366.png`, `phase3_ui_1920.png`, `phase3_ask_1920.png`, `phase3_systems_1366.png`, `phase3_systems_1920.png`, `phase3_journal_1366.png`, `phase3_journal_1920.png`, `phase3_journal_table_1366.png`.

## 5. Remaining blockers / notes

- onchart bridge `:8099` was offline/timeout during live smoke → shown as `OFFLINE` card with error; collection stays defensive and does not crash.
- Yahoo/external news not wired (out of scope); ask prompt uses local snapshot only.
- Live FCC free lane latency for `/api/ask` ~16s during smoke; UI polls up to 75s with loading state; timeout configurable via `ask.timeout_sec`.
- Existing `data/trading_web/` in this worktree held older phase2 decisions/telemetry timestamps (dca/gold warnings "cũ/hết hạn") — stale source data, not app errors.
- Main copy on 8788 / dca-bot were not modified; test server 8789 stopped after verification.
