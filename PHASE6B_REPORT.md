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

## D7 — Attribution logo over the wrapped legend line (fixed)

- **Reproduced.** The reference shots the spec names, `superchart_before_1600x900.png` / `superchart_before_1366x768.png` (in `chat-scratch/581ea570d98dff59cb91a898f71b4176/`), show the legacy page where the fourth legend row (`GIAO DỊCH`) sits at the bottom-left of the price pane and the TradingView logo covers it. On this branch the same defect appears in the merged SuperChart: the D4 legend rendered four rows of four metrics plus the regime row, and the logo sat in the bottom-left of the RSI pane, over the fourth row (`GIAO DỊCH` at 12 px font, 16 px row height) and the RSI line.
- **Fix (CSS only, data and legend rows unchanged).** `styles.css`: `.sc-rows` uses five columns (`repeat(5, max-content)`, 16 px gap) so the ten metrics form two rows instead of three; `.sc-title` is 20 px and `.sc-row, .sc-regime` are 14 px high, 11 px font, 4 px gap, so the whole price-pane legend is 68 px high (`t 52..b 120`) instead of 92 px; `a#tv-attr-logo { left: auto !important; right: 12px !important; bottom: 4px !important; }` moves the vendor-inserted logo to the bottom-right corner of the time-axis lane, where its box is `(1553..1588, 849..868)` at 1600x900 and `(1319..1354, 717..736)` at 1366x768; `.sc-activity` stays 58 px above the bottom so the logo and `HOẠT ĐỘNG AGENT` do not overlap. `superchart.js` keeps `attributionLogo: true`, adds `SuperChart.layout()` which reports the measured legend/rows/logo boxes, and the comment now matches the bottom-right placement. `index.html` unchanged.
- **Measured geometry** (`SuperChart.layout()` in the Orca browser, demo server, port 46123, state dir `.scratch/state_d7b`): 1600x900 — legend `l 8, t 52, r 626, b 120, h 68`; 1366x768 — same (`.sc-rows` media query at `max-width: 1250px` is not hit at 1366). Logo overlap with the legend and every `.sc-row`: **false** at both sizes. No collision logo/activity, activity/status, legend/activity.
- **Proof.** `test_phase4_followup.LiveWordingAndViewOnlyTests.test_phase6b_d7_legend_and_attribution_lane` pins the compact CSS and `attributionLogo: true`; `LiveWordingAndViewOnlyTests` `Ran 8 tests in 0.017s` / `OK`. Evidence in `docs/evidence/phase6b/`: `d7_before_{1600x900,1366x768}.png`, `d7_after_{1600x900,1366x768}.png`, `d7_crop_{before,after}_{1600x900,1366x768}_{legend,logo}.png` (12 PNGs; sizes in D11).
- **Left as-is:** the DEMO watermark and the DEMO toast over the chart (required labelling of simulated data), and the D4 right-axis paper tags near the last price (out of D7's scope; the reference shots do not show them).

## D6 — Page calls against the Phase 6a route table (satisfied by D2, commit `bbc5d4f`)

D6's work was done in the D2 commit. Verified again on the current tree: every `api(...)`/`EventSource(...)`/`href` call in `app.js` and `index.html` is a GET on a viewer route of `PHASE6A_REPORT.md` §Route / permission table (`server.py` lines 300-333 for the Phase 6b endpoints, 242-299 for the rest), and `test_phase4_followup.LiveWordingAndViewOnlyTests.test_page_has_no_trading_control` pins the exact call set. No call in the page can change trading state; the only non-GET routes (`POST /api/control/<action>`, `POST /api/chart*`) are never referenced.

Final table after D2-D5 (route, method, caller in the page, purpose, permission):

| Route | Method | Caller in the page | Purpose | Permission |
|---|---|---|---|---|
| `/api/state` | GET, SSE `/api/stream?interval=2` | `fetchState()`; `connectStream()` | full state every 2 s: workspace, brain, positions, orders, closed trades, risk, `chart_workspace` | viewer, read-only (403 `viewer_read_only` with a `symbol`/`timeframe` query) |
| `/api/candles?symbol&timeframe&limit=300&source=auto` | GET | `fetchCandles()` | bars + indicators for the Agent's workspace (D3) | viewer |
| `/api/chart/objects` | GET | `fetchRegistry()` | registry objects the Agent drew (D2/D4) | viewer, `only_view` 200; any mutation is 403 |
| `/api/chart/activity?since_seq=` | GET | `fetchActivity()` | append-only activity feed and on-chart event marks (D4) | viewer |
| `/api/chart/viewport` | GET | `fetchViewport()` | AI cursor `{t, price, action, label}` drawn on the chart (D5) and workspace viewport | viewer |
| `/api/control/status` | GET | `fetchControl()` | read-only loop state chip (`RUNNING`/`PAUSED`/…) | viewer (read side of the control plane) |
| `/api/council/status?job_id=` | GET | `pollJob()` | completion of a council job started from the control plane | viewer (404 unknown job) |
| `/api/systems`, `/api/journal?…`, `/api/journal.csv`, `/api/evolution`, `/api/live/auto` | GET | `fetchSystems()`, `fetchJournal()`, link `#journal-csv-btn`, `fetchEvolution()`, `fetchLiveAuto()` | drawer views | viewer |

Proof: `test_phase4_followup.LiveWordingAndViewOnlyTests` now pins the page's call set as an exact set (`test_page_has_no_trading_control`, 13 routes) and gains `test_phase6b_activity_feed_and_ai_cursor_are_wired`. On the pre-D2 static files it fails — `Ran 1 test in 0.003s` / `FAILED (failures=1)`, "Items in the first set but not the second: 'set-tf' 'ask-suggest' 'watch-symbol'" — and on the current tree `Ran 8 tests in 0.111s` / `OK`. Backend tests of the refused routes (`test_phase3.py`, `test_trading_web.py`) are unchanged and still pass. `docs/PHASE6_LOOP.md` §4 closing paragraph updated (it said the static UI still sends the refused calls).

Removed in the D2 commit (`bbc5d4f`), with the UI that sent it and the tests that pinned it:

| Call removed | Why the route table refuses it | UI removed |
|---|---|---|
| `POST /api/ask` | 403 `viewer_read_only` (legacy route) | AGI chat panel (`#ask-panel`, form, input, suggestion chips) |
| `GET /api/ask/status`, `GET /api/ask/history` | allowed, but only served the removed chat box | same |
| `POST /api/config` (symbol / timeframe switch) | 403 `viewer_read_only`; the workspace is the Agent's | `#symbol-select`, `.tf-pills`, `watch-symbol` click, `/` shortcut, `setSelection` |

Symbol and timeframe are now read-only indicators in the chart toolbar (`#ws-symbol`, `#ws-timeframe`, fed from `/api/state.watched`). `api()` in `app.js` takes a path only and sends GET without a body.

Table at D2 (superseded by the final table above):

| Route | Method | Caller in the page | Purpose | Permission |
|---|---|---|---|---|
| `/api/state` | GET | `fetchState()`; the SSE handler `applyState()` takes the same payload | full state: watched symbol / timeframe, brain, positions, orders, closed trades, risk, `chart_workspace` | viewer, read-only (403 `viewer_read_only` with a `symbol` / `timeframe` query) |
| `/api/stream?interval=2` | GET (SSE) | `connectStream()` | state push every 2 s | viewer |
| `/api/candles?symbol&timeframe&limit=300&source=auto` | GET | `fetchCandles()` | bars, indicators, legacy structure for the chart window | viewer |
| `/api/council/status?job_id=` | GET | `pollJob()` | completion of a council job started from the control plane | viewer (404 unknown job) |
| `/api/systems` | GET | `fetchSystems()` | systems view | viewer |
| `/api/journal?…` | GET | `fetchJournal()` | journal view | viewer |
| `/api/journal.csv` | GET | link `#journal-csv-btn` | CSV download | viewer |
| `/api/evolution` | GET | `fetchEvolution()` | evolution view | viewer |
| `/api/live/auto` | GET | `fetchLiveAuto()` | LIVE AUTO dashboard, read-only | viewer |

Proof: `test_phase4_followup.LiveWordingAndViewOnlyTests` now pins the page's call set as an exact set (`test_page_has_no_trading_control`). On the pre-D2 static files it fails — `Ran 1 test in 0.003s` / `FAILED (failures=1)`, "Items in the first set but not the second: 'set-tf' 'ask-suggest' 'watch-symbol'" — and on the D2 tree `Ran 6 tests in 0.020s` / `OK`. Backend tests of the refused routes (`test_phase3.py`, `test_trading_web.py`) are unchanged and still pass. `docs/PHASE6_LOOP.md` §4 closing paragraph updated (it said the static UI still sends the refused calls).
