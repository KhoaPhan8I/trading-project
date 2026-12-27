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

## D2 — Page calls against the route table

Removed, with the UI that sent it and the tests that pinned it:

| Call removed | Why the route table refuses it | UI removed |
|---|---|---|
| `POST /api/ask` | 403 `viewer_read_only` (legacy route) | AGI chat panel (`#ask-panel`, form, input, suggestion chips) |
| `GET /api/ask/status`, `GET /api/ask/history` | allowed, but only served the removed chat box | same |
| `POST /api/config` (symbol / timeframe switch) | 403 `viewer_read_only`; the workspace is the Agent's | `#symbol-select`, `.tf-pills`, `watch-symbol` click, `/` shortcut, `setSelection` |

Symbol and timeframe are now read-only indicators in the chart toolbar (`#ws-symbol`, `#ws-timeframe`, fed from `/api/state.watched`). `api()` in `app.js` takes a path only and sends GET without a body.

Final table after D2 (route, method, caller in the page, purpose, permission):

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
