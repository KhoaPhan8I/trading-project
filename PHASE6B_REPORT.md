# Phase 6b Report — SuperChart Renderer on the Phase 6 Backend (Paper/Simulated Only)

- **Branch:** `superchart-phase6` (worktree `superchart-phase6`), commits only; no push, no PR.
- **Isolation:** paper/simulated only; `live_trading_armed` stays `False`; ports 8788 / 8789 and the production folder untouched; `.fcc` and `settings.json` untouched; no new dependency (`lightweight-charts` 5.4.0 stays vendored).
- Product rule kept: one TradingView-style SuperChart is the whole app; the page has no trading control (every backend call is a GET on the viewer rows of `docs/PHASE6_LOOP.md` §4); emergency and risk operations stay in `/api/control/*`; simulated data is labelled PAPER on the page.

## D0 — Test helper clock race (commit `572815a`)

- `ExitBase._open_one` (tests only) froze the demo market after the first cycle; `generate_demo_bars` reseeds at every 5-minute boundary, so a wall clock that crossed a boundary between the first fill and the freeze made the second order land in the first order's bar (`duplicate_order` from `same_symbol_side_bar`). The helper now freezes before the entry cycle; the product guard and the assertions are unchanged. `trading_web/tests/test_phase6_exits.py | 55 ++, 51 insertions(+), 4 deletions(-)`.
- Proof: `HelperClockRaceTests` pins the clock 110 s before a boundary and jumps it over the boundary right after the first fill. Old helper: `FAILED`, `'block_reasons': ['duplicate_order']`; fixed helper: `OK`.
- Summary lines: `test_phase6_exits` three runs — `Ran 11 tests in 96.821s` / `OK`, `Ran 11 tests in 96.331s` / `OK`, `Ran 11 tests in 98.025s` / `OK`; whole suite — `Ran 217 tests in 388.357s` / `OK (skipped=2)`.

## D1 — Merge of the renderer and the backend phases (commits `f3cd295`, `40133ed`)

- `f3cd295` merges `agi-webapp` (`7f202c2`) into `superchart-phase6`: `trading_web/static/app.js`, `index.html`, `styles.css`, `superchart.js`, `tests/test_phase4_followup.py` — 5 files, 100 insertions(+), 879 deletions(-).
- `40133ed` merges `superchart-arch` (`9de9797`): `docs/SUPERCHART_AGI_ARCHITECTURE.md` only — 1 file, 897 insertions(+).
- Conflict hunks: **none** in either merge (`git merge` wrote both with the `ort` strategy, no `CONFLICT` line, no conflict markers in the tree). `trading_web/tests/test_phase4_followup.py` was changed by both sides in non-overlapping regions and was auto-merged; the whole file was re-read after the merge and its 6 tests pass.
- Merge fixes: **none needed**, so no behaviour change to justify.
- Full suite on the merged tree `40133ed` (`python -X utf8 -m unittest discover -s trading_web/tests -t .`):
  ```
  Ran 218 tests in 395.533s

  OK (skipped=2)
  ```
  `skipped=2` are the pre-existing live-smoke tests (`TRADING_WEB_LIVE_SMOKE` unset). 218 = 217 (pre-merge) + 1: `agi-webapp` replaced one test by two in `LiveWordingAndViewOnlyTests`. The only traceback in the log is the pre-existing `decisions.jsonl.tmp` `FileNotFoundError` of a background council job (D11).

## Commits and diff stat (D0-D11)

| Deliverable | Commit | Message | Files / stat |
|---|---|---|---|
| D0 | `572815a` | test(trading-web): Phase 6b D0 exits helper freezes the market before the entry cycle | `test_phase6_exits.py` (55 lines; 51+, 4-) |
| D1 | `f3cd295` | Merge branch 'agi-webapp' into superchart-phase6 | 5 files, +100/-879 |
| D1 | `40133ed` | Merge branch 'superchart-arch' into superchart-phase6 | 1 file, +897 |
| D2 | `bbc5d4f` | feat(trading-web): Phase 6b D2 page calls only the viewer route table | 6 files, +102/-264 (`app.js`, `index.html`, `styles.css`, `docs/PHASE6_LOOP.md`, test, report) |
| D3 | `7e7da4a` | feat(trading-web): Phase 6b D3 chart follows the Agent's workspace | 3 files, +58/-13 (`app.js`, `superchart.js`, test) |
| D4 | `167b56c` | feat(trading-web): Phase 6b D4-D5 registry objects and Agent activity on the chart | 6 files, +378/-66 (`app.js`, `chart_model.js`, `index.html`, `styles.css`, `superchart.js`, test) |
| D5 | `4177334` | feat(trading-web): Phase 6b D5 AI cursor drawn from the viewport ai_cursor | 4 files, +80/-4 (`chart_model.js`, `superchart.js`, `test_chart_model.py`, test) |
| D7 | `a2f336b` | feat(trading-web): Phase 6b D7 compact legend and attribution logo clear of it | 16 files, +66/-8 (12 PNG evidence, `styles.css`, `superchart.js`, test, report) |
| D7 | `0f1489d` | feat(trading-web): Phase 6b D7 activity panel inside the price pane and chart resize | 3 files, +37/-3 (`styles.css`, `superchart.js`, test) |
| D8 | `21efb7b` | feat(trading-web): Phase 6b D8 Agent State <-> Visual Engine sync test | 2 files, +244 (`test_phase6b_sync.py`, `d8_sync_test_output.txt`) |
| D11 | `6cbf21a` | fix(trading-web): Phase 6b D11 wait for in-flight council jobs on shutdown | `app.py`, +4/-2 (`wait=True` on both executors) |
| — | `033eea0` | feat(trading-web): Phase 6b gold-only watchlist and journal symbol filter (pre-existing on the branch, not a Phase 6b deliverable) | 4 files, +6/-4 (`app.py`, `index.html`, `test_phase3.py`, `test_phase4_followup.py`) |
| D10+D11 | `8b82379` | docs(trading-web): Phase 6b D10-D11 architecture doc against merged code, report, evidence | 12 files, +13,856/-67 (`PHASE6B_REPORT.md`, `docs/SUPERCHART_AGI_ARCHITECTURE.md`, `superchart.js` stats line, 9 evidence files) |

## D2 — Page calls only the viewer route table

- **Changed.** `app.js`: removed the AGI chat box wiring (`ask-form`, `ask-input`, `ask-suggest`, `/api/ask`, `/api/ask/status`, `/api/ask/history`) and the symbol/timeframe picker (`symbol-select`, `tf-pills`, `POST /api/config`); `api()` takes a path only and sends GET with no body; `#ws-symbol` / `#ws-timeframe` are read-only chips fed from `/api/state.watched`. `index.html` / `styles.css`: removed the chat panel and picker markup/styles. `docs/PHASE6_LOOP.md` §4 closing paragraph updated.
- **Proof.** `test_phase4_followup.LiveWordingAndViewOnlyTests.test_page_has_no_trading_control` pins the page's call set to the 13 viewer GETs; the focused file passes (`Ran 8 tests in 0.017s` / `OK` at D7, current tree `Ran 26 tests in 13.641s` / `OK` for the three focused files).

## D3 — Chart follows the Agent's workspace

- **Changed.** `fetchCandles()` requests the Agent's `watched` symbol/timeframe; changes to `chart_workspace` in `/api/state` or `/api/stream` re-fetch candles and re-render; `superchart.js` keeps the workspace in its header. `GET /api/state?symbol=…` or `?timeframe=…` is refused `403 viewer_read_only` (`server.py:209-218`).
- **Proof.** `test_phase4_followup` pins the workspace fetch path; D3 commit message records `Ran 20 tests` / `OK`.

## D4 — Registry objects and Agent activity on the chart

- **Changed.** `chart_model.js`: `REGISTRY_LAYER` maps registry kinds to eye-toggle layers (`zones`: order_block, fvg, liquidity_zone, price_zone, support_resistance, focus_region; `events`: bos_choch, trendline, horizontal_line; `levels`: entry_plan; `signals`: signal_marker, liquidity_sweep, bias_marker), `registryDrawables` builds one drawable per non-terminal registry object of the shown symbol (`chart_model.js:122`), `registryBoxes` / `registryMarkers` / `registryTags` / `registryPlans` produce the primitives, `activityMerge` is the append-only feed merge. `superchart.js`: one overlay primitive on the candle series draws the ATR band, registry boxes and drill box (`superchart.js:118-146`), `LWC.createSeriesMarkers` draws marks (`:43`, `:304`), price lines/tags draw levels; legacy `structure.py` layers (`zones`, `swings`, `events`) are no longer drawn. `app.js`: `fetchRegistry()` polls `/api/chart/objects` every 2 s; `fetchActivity()` polls `/api/chart/activity?since_seq=…` every 2 s and appends new `<li>` rows (never rebuilds existing nodes); `fetchControl()` polls `/api/control/status` for the loop chip. `index.html` / `styles.css`: `#sc-activity` panel (`HOẠT ĐỘNG AGENT`, count, list).
- **Duplicate-layer table (one concept, one layer).**

| Concept | Registry layer (drawn) | Legacy source no longer drawn | Eye toggle |
|---|---|---|---|
| Order block, FVG, liquidity zone, price zone, S/R, focus region | `zones` → primitive boxes (`registryBoxes`) | `structure.py` zones | `zones` |
| BOS/CHOCH, trendline, horizontal line | `events` → marks / price-axis tags | `structure.py` events / swings | `events` |
| Entry plan | `levels` → plan lines / tags (`registryTags`, `registryPlans`) | `structure.py` plan | `levels` |
| Signal marker, liquidity sweep, bias marker | `signals` → series markers (`createSeriesMarkers`) | `structure.py` signals | `signals` |
| ATR band | `atrb` → primitive band (`M.atrBand`) | none | `atrb` |
| AI cursor | `ai` → dashed cross + dot + label (`M.aiCursor`) | none (new D5) | `ai` |
| Volume / RSI14 | series on pane 1 / pane 2 | none | `volume`, `rsi` |

- **Proof.** `test_chart_model.py`, `test_phase4_followup.LiveWordingAndViewOnlyTests.test_phase6b_activity_feed_and_ai_cursor_are_wired`; the D9 HAR shows `/api/chart/objects` and `/api/chart/activity` each polled 30 times in 60 s next to `/api/state` + `/api/stream`.

## D5 — AI cursor drawn from the viewport `ai_cursor`

- **Changed.** `chart_model.js`: `aiCursor()` / `aiCursorText()` map `{t, price, action, label}` (top-level `ai_cursor` or `viewport.ai_cursor`) to a bar index at `t`; `superchart.js`: dashed cross + dot + label in the price pane plus an `AI` row in the legend; `app.js` `fetchViewport()` polls `/api/chart/viewport` every 2 s into `S.viewport`.
- **Proof.** `test_chart_model` pins the helper; `test_phase4_followup` pins the wiring; `d9_final_mapping.json` shows the page `ai` read-out `{i:130, price:3601.284, action:OBSERVING_ZONE}` matching `/api/chart/viewport.ai_cursor` (`price 3601.284`, `action OBSERVING_ZONE`).

## D7 — Attribution logo over the wrapped legend line (fixed)

- **Reproduced.** The reference shots the spec names, `superchart_before_1600x900.png` / `superchart_before_1366x768.png` (in `chat-scratch/581ea570d98dff59cb91a898f71b4176/`), show the legacy page where the fourth legend row (`GIAO DỊCH`) sits at the bottom-left of the price pane and the TradingView logo covers it. On this branch the same defect appears in the merged SuperChart: the D4 legend rendered four rows of four metrics plus the regime row, and the logo sat in the bottom-left of the RSI pane, over the fourth row (`GIAO DỊCH` at 12 px font, 16 px row height) and the RSI line.
- **Fix (CSS only, data and legend rows unchanged).** `styles.css`: `.sc-rows` uses five columns (`repeat(5, max-content)`, 16 px gap) so the ten metrics form two rows instead of three; `.sc-title` is 20 px and `.sc-row, .sc-regime` are 14 px high, 11 px font, 4 px gap, so the whole price-pane legend is 68 px high (`t 52..b 120`) instead of 92 px; `a#tv-attr-logo { left: auto !important; right: 12px !important; bottom: 4px !important; }` moves the vendor-inserted logo to the bottom-right corner of the time-axis lane, where its box is `(1553..1588, 849..868)` at 1600x900 and `(1319..1354, 717..736)` at 1366x768; `.sc-activity` stays 58 px above the bottom so the logo and `HOẠT ĐỘNG AGENT` do not overlap. `superchart.js` keeps `attributionLogo: true`, adds `SuperChart.layout()` which reports the measured legend/rows/logo boxes, and the comment now matches the bottom-right placement. `index.html` unchanged.
- **Measured geometry** (`SuperChart.layout()` in the Orca browser, demo server, port 46123, state dir `.scratch/state_d7b`): 1600x900 — legend `l 8, t 52, r 626, b 120, h 68`; 1366x768 — same (`.sc-rows` media query at `max-width: 1250px` is not hit at 1366). Logo overlap with the legend and every `.sc-row`: **false** at both sizes. No collision logo/activity, activity/status, legend/activity.
- **Proof.** `test_phase4_followup.LiveWordingAndViewOnlyTests.test_phase6b_d7_legend_and_attribution_lane` pins the compact CSS and `attributionLogo: true`; `LiveWordingAndViewOnlyTests` `Ran 8 tests in 0.017s` / `OK`. Evidence in `docs/evidence/phase6b/`: `d7_before_{1600x900,1366x768}.png`, `d7_after_{1600x900,1366x768}.png`, `d7_crop_{before,after}_{1600x900,1366x768}_{legend,logo}.png` (12 PNGs; sizes in D11).
- **Left as-is:** the DEMO watermark and the DEMO toast over the chart (required labelling of simulated data), and the D4 right-axis paper tags near the last price (out of D7's scope; the reference shots do not show them).

## D6 — Page calls against the Phase 6a route table (satisfied by D2, commit `bbc5d4f`)

D6's work was done in the D2 commit. Verified again on the current tree: every `api(...)` / `EventSource(...)` / `href` call in `app.js` and `index.html` is a GET on a viewer route of the Phase 6a route table (`docs/PHASE6_LOOP.md` §4, `server.py do_GET`), and `test_phase4_followup.LiveWordingAndViewOnlyTests.test_page_has_no_trading_control` pins the exact call set. No call in the page can change trading state; the non-GET routes (`POST /api/control/<action>`, any `POST /api/chart/*`) are never referenced in `app.js` / `index.html` (`api()` sets no `method`, the test asserts `"method:" not in js`).

| Route | Method | Caller in the page | Purpose | Permission |
|---|---|---|---|---|
| `/api/state` | GET | `fetchState()` (also SSE payload) | full state every 2 s: workspace, brain, positions, orders, closed trades, risk, `chart_workspace` | viewer, read-only; `?symbol`/`?timeframe` → 403 `viewer_read_only` (`server.py:209-218`) |
| `/api/stream?interval=2` | GET (SSE) | `connectStream()` | live state push every 2 s | viewer |
| `/api/candles?symbol&timeframe&limit=300&source=auto` | GET | `fetchCandles()` | bars + indicators for the Agent's workspace | viewer |
| `/api/chart/objects` | GET | `fetchRegistry()` | registry objects the Agent drew (D4) | viewer, `only_view`; any mutation 403 `only_view_enforced` |
| `/api/chart/activity?since_seq=` | GET | `fetchActivity()` | append-only activity feed and on-chart event marks (D4) | viewer |
| `/api/chart/viewport` | GET | `fetchViewport()` | Agent viewport + `ai_cursor` (D5) | viewer |
| `/api/control/status` | GET | `fetchControl()` | read-only loop chip (`RUNNING`/`PAUSED`/…) | viewer (read side of the control plane) |
| `/api/council/status?job_id=` | GET | `pollJob()` | completion of a council job started from the control plane | viewer (404 unknown job) |
| `/api/systems` | GET | `fetchSystems()` | drawer systems view | viewer |
| `/api/journal?…`, `/api/journal.csv` | GET | `fetchJournal()`, link `#journal-csv-btn` | drawer journal view / CSV download (gold-only symbol filter, `033eea0`) | viewer |
| `/api/evolution` | GET | `fetchEvolution()` | drawer evolution view | viewer |
| `/api/live/auto` | GET | `fetchLiveAuto()` | LIVE AUTO dashboard, read-only | viewer |

Not called by the page: all `POST` routes in `LEGACY_POST_ROUTES` (`/api/ask`, `/api/config`, `/api/council/run`, `/api/auto`, `/api/mode`, `/api/live/*`, `/api/paper/*`, `/api/evolution/*` → 403 `viewer_read_only`, `server.py:361-365`), `POST /api/chart/*` (403 `only_view_enforced`, `server.py:357-360`), `POST /api/control/<action>` (operator only, loopback, `X-Control-Who` + confirm phrase, `server.py:370-388`).

## D7 (continued) — Activity panel inside the price pane and chart resize (commit `0f1489d`)

- **Reproduced.** At a true 1366×768 CSS viewport the chart canvas stayed at its old width after the viewport change (Lightweight Charts was never told to resize), and the activity panel at `right: 12px; bottom: 58px; width: min(320px, 34vw)` covered the right price axis / RSI pane; at 1600×900 it covered the right-axis price labels and extended over the RSI pane.
- **Fix.** `styles.css`: `.sc-activity` base moves to `right: 22px; bottom: 8px; width: min(320px, 24vw)`. `superchart.js`: `fitChart()` calls `chart.applyOptions({width, height})` from the existing `ResizeObserver`, and `placeActivity()` measures pane 0 and places the panel inside the price pane, left of the price axis and above the status line, with `max-height` bounded (min 96 px).
- **Measured / evidence** (demo server port 31647, state dir `.scratch/state_d9_final`, PAPER; true 1600×900 and 1366×768 PNGs): `d7b_after_1600x900.png` (1600×900, SAFE_LOCK: legend 3 compact rows, logo at the bottom-right of the time-axis lane, panel inside the price pane left of the price-axis labels, its bottom at the status-line top; the list scrolls, shown as a scrollbar on the right edge); `d7b_after_1366x768.png` (1366×768, SAFE_LOCK: same geometry, chart fitted to the window); `d9_final_1600x900.png`, `d9_final_1366x768.png` (RUNNING, after reload: same geometry). Trade-off stated plainly: inside the price pane the panel covers the last ~1/4 of the chart's right-hand bars while open (semi-opaque background), so it does not cover the price axis, the RSI pane, the legend, the status line or the attribution logo.
- **Test.** `test_phase4_followup.LiveWordingAndViewOnlyTests.test_phase6b_d7_legend_and_attribution_lane` pins `.sc-activity` right/bottom CSS, `function placeActivity()` and its call in `place()`; focused run on the current tree `Ran 26 tests in 13.641s` / `OK` (`.scratch/focused_now.log`, copied to `docs/evidence/phase6b/d11_focused_log.txt`).

## D8 — Agent State ↔ Visual Engine sync test (commit `21efb7b`)

- **Test.** `trading_web/tests/test_phase6b_sync.py` (235 lines, `SyncHarness.test_drawn_set_follows_registry_through_create_update_delete`) feeds the real `ChartObjectRegistry` create / update / delete / cancel for every object kind the backend accepts across two workspaces (`XAUUSDc|M5`, `EURUSDc|M15`) and, after every mutation, passes `reg.list_objects(symbol, timeframe)` (what `GET /api/chart/objects` serves) through the page model (`chart_model.js` in Node) and compares the drawn set with the registry set by id, kind, layer and coordinates. It also checks a fresh registry reloaded from disk serves the same set, and that three deliberately broken models (`stale`, `duplicate`, `ignore-updates`) fail the same assertions.
- **Output** (`docs/evidence/phase6b/d8_sync_test_output.txt`, 617 B): `Ran 1 test in 0.699s` / `OK`; broken models: `stale -> AssertionError: 'o_entry_plan' unexpectedly found in {'o_entry_plan'} : a terminal object still draws an entry-plan box`; `duplicate -> AssertionError: 7 != 6 : object drawn twice`; `ignore-updates -> AssertionError: 1 != 102.0 : o_price_zone p0`.

## D9 — Evidence on a free port (31647), true viewports

- **Server.** `run_server.py --port 31647 --source demo --no-scheduler --state-dir .scratch/state_d9_final` (PID 65900; banner in `.scratch/d9_final_server.log`: `http://127.0.0.1:31647`, `Chế độ mặc định: PAPER`, `State dir: .scratch/state_d9_final`); 31647 was free and is not 8788/8789 (8788 is the production server and was not touched; 31646 was the earlier run, now closed). `/api/health`: `mode PAPER`, `paper_only true`, `live_execution_enabled false`, `live_execution_active false`, `market.source DEMO`; `/api/state`: `mode PAPER`, `safety.live_execution_enabled false`, `live.armed false`, `watched {XAUUSDc, M5}`.
- **Screenshots.** `docs/evidence/phase6b/d9_final_1600x900.png` (1600×900, RUNNING, as_of 12:55:49, legend `XAUUSDc M5 O 3597.646 H 3602.837 L 3596.798 C 3600.000 +0.07% KL 3.52K`, HUD `QUYẾT ĐỊNH 22:57:12 · CHỜ · 0%`, RSI14 67.65 / TÍN HIỆU 25, panel 20 items ending `VALIDATE: agent_error (circuit_open…)`, `RISK_CHECK: skipped`); `d9_final_1366x768.png` (1366×768, RUNNING, as_of 12:56:04, same OHLC, RSI14 67.65 / TÍN HIỆU 25). Both show the chart fitted to the viewport, the activity panel inside the price pane, the logo clear of the legend.
- **Mapping (API ↔ chart, simultaneous poll at 13:01:35 VN).** `docs/evidence/phase6b/d9_final_mapping.json`: API `/api/candles` last bar `t 1798524000, o 3599.193, h 3601.028, l 3598.919, c 3600.0, v 670.53`, `source DEMO`, `as_of 2026-12-29T06:01:35+00:00`; page read-out at the same moment `vp [1600, 900, 1]`, `O3599.193 H3601.028 L3598.919 C3600.000 +0.02% KL671`, `ws XAUUSDc`, `tf M5`, loop `VÒNG LẶP RUNNING`; `match {o:true, h:true, l:true, c:true}`; page stats `draws 220, zones 10, marks 37, ai {i:130, price:3601.284, action:OBSERVING_ZONE}` (the `ai` price matches `/api/chart/viewport.ai_cursor.price 3601.284`).
- **Network.** `docs/evidence/phase6b/d9_final_31647_har.har` (5,665,054 B, 141 entries, 2026-12-29T05:59:55Z..06:00:57Z, all HTTP 200, GET only): `/` ×1, `/static/app.js|chart_model.js|styles.css|superchart.js|vendor/lightweight-charts/…` ×1 each, `/api/state` ×1, `/api/stream` ×1, `/api/candles` ×12, `/api/chart/objects` ×30, `/api/chart/activity` ×30, `/api/chart/viewport` ×31, `/api/control/status` ×30.
- **Console.** `orca browser` capture on the page for `http://127.0.0.1:31647/`, one reload, then console read after 8 s and 3 s: `No console entries` (`docs/evidence/phase6b/d9_console_after_reload.txt`, 19 B; source `.scratch/d9_console_after_reload.txt`).
- **Not committed (intermediate shots, not final evidence):** `d9_1366x768.png`, `d9_1366x768_safe_lock.png`, `d9_1600x900.png`, `d9_1600x900_safe_lock.png`, `d9_after_1600x900.png`, `d9_net_31646_reload.har` (earlier 31646 run; PNGs of those are not exact 1366×768 / 1600×900 viewports).

## D10 — Architecture doc against the merged code (D10+D11 commit)

- `docs/SUPERCHART_AGI_ARCHITECTURE.md` §2.3 rewritten: the page loads vendored lightweight-charts 5.4.0 + `chart_model.js` + `superchart.js` + `app.js` (`index.html:316-319`), chart created by `LWC.createChart` (`superchart.js:17`), series on panes 0/1/2 (`:33-40`), registry layers drawn by the custom primitive (`:118-146`), the hand-written `drawChart()` is gone from the page, the manual order/chat UI is gone.
- §2.4 HTTP API table refreshed against `trading_web/server.py` (`do_GET` :160-351, `do_POST` :354-388; all line numbers re-checked against the file: `/api/chart/objects` :300, `/api/chart/activity` :309, `/api/chart/viewport` :327, `/api/control/*` :331-337, legacy writes refused `:361-365` → `_reject_viewer_write` :106, `/api/chart/*` refused `:357-360` → `_reject_chart_mutation` :99, `/api/control/<action>` :370-388).
- §2.12 corrected: removed "advisor chat" from real code (the page no longer calls it) and the stale "canvas chart redraws" bottleneck (lightweight-charts renders; the 2 s full re-render remains the cost); noted the registry replaced the legacy `structure.py` layers.
- New §12.3 records the Phase 6b update on `superchart-phase6` (commits `bbc5d4f`..`033eea0`) with the measured test summaries.

## D11 — Tests, clean log

- **Shutdown race fixed (commit `6cbf21a`).** `TradingWebApp.shutdown` now calls `_executor.shutdown(wait=True, cancel_futures=True)` and `_ask_executor.shutdown(wait=True, cancel_futures=True)` (`app.py:3353-3364`); before, `wait=False` let a council job started by the auto tick outlive the test's `tearDown`, which deletes the temp state dir, and then write `decisions.jsonl.tmp` → `FileNotFoundError` traceback after the tests passed. With `wait=True` the job finishes before `shutdown` returns.
- **Focused (2026-12-29, tree `033eea0` plus the uncommitted `stats()` line and doc edits).** `python -X utf8 -m unittest trading_web.tests.test_phase6b_sync trading_web.tests.test_chart_model trading_web.tests.test_phase4_followup` → `Ran 26 tests in 13.641s` / `OK` (`.scratch/focused_now.log`, copied to `docs/evidence/phase6b/d11_focused_log.txt`).
- **Whole suite (2026-12-29 13:52-13:57, tree `033eea0`).** `python -X utf8 -m unittest discover -s trading_web/tests -t .` → `Ran 221 tests in 359.762s` / `OK (skipped=2)` (`.scratch/full_suite_final.log`, copied to `docs/evidence/phase6b/d11_full_suite_log.txt`, 38.7 KB). `skipped=2` are the pre-existing live-smoke tests (`TRADING_WEB_LIVE_SMOKE` unset). `FAIL:` 0, `ERROR:` 0; `FileNotFoundError` 0, `decisions.jsonl.tmp` 0. The only two tracebacks are intentional simulated failures raised inside tests (`test_phase6_failure_safety.py:421 RuntimeError: simulated analysis failure`, `test_phase6_loop_stages.py:176 RuntimeError: chart analysis exploded`). Note: the working tree changed after this run by one line in `superchart.js` (`stats()` reads `ov.data.boxes` / `ov.data.marks`, fields the renderer actually sets since D4) and the doc/report edits; the suite was not re-run after that line (see "Final tree" below).
- **Evidence files** (`docs/evidence/phase6b/`, all committed in this commit): D7 12 PNGs (`d7_before/after_*`, `d7_crop_*`); `d7b_after_1600x900.png` (1600×900), `d7b_after_1366x768.png` (1366×768); `d8_sync_test_output.txt`; `d9_final_1600x900.png` (1600×900), `d9_final_1366x768.png` (1366×768), `d9_final_mapping.json`, `d9_final_31647_har.har`, `d9_console_after_reload.txt`; `d11_full_suite_log.txt`, `d11_focused_log.txt`.
- **Isolation check.** `git status` after the commits: only `.scratch/` (ignored scratch: state dirs, logs, helper scripts) untracked; the pre-existing non-deliverable `033eea0` stays in history; no change under the production folder, ports 8788/8789, `.fcc` or `settings.json`; no push, no PR; `live_trading_armed` stays `False`; the demo server started by this task ran on 31647 (`.scratch/state_d9_final`, PID 65900) and was stopped after the evidence capture; 31646 is closed, 46123 still listens (not started or modified by this task); 8788 (production) and 8789 were never touched (8788 listens as before, 8789 is closed).

## Final tree

- After this commit: `git status` clean except `.scratch/`.
- The one-line `superchart.js` `stats()` fix in this commit is read only by the test/debug probe `SuperChart.stats()` (no caller in `app.js` / `index.html`); it fixes a runtime `TypeError` on `ov.data.zones.length` — `render()` sets `ov.data.boxes` / `ov.data.marks`, not `zones`/`swings`/`events`. Checked by `.scratch/check_stats.py` (`stats() fix OK`) and `node --check trading_web/static/superchart.js` (OK). After this line the focused run on the final tree was `Ran 26 tests in 13.301s` / `OK` (`.scratch/focused_final.log`, copied to `docs/evidence/phase6b/d11_focused_log.txt`); the full suite was not re-run after this line (its last run is the `Ran 221 tests in 359.762s` / `OK (skipped=2)` on the tree before it); the line only touches a debug accessor.
- The D9 demo server (PID 65900) was stopped after the evidence capture; ports 31646 and 31647 are closed. 46123 is still listening: it is not 8788/8789 and was not started or modified by this task, so it is left alone (an earlier note in this report wrongly listed it as closed).
