# Phase 7 Report — SuperChart AGI: the Agent works on the chart (AI cursor + action stream + live orders)

- **Branch:** `superchart-phase7` (worktree `superchart-phase7`), commits only; no push, no PR.
- **Isolation:** paper/demo only. `live_trading_armed` stays `False`; `live_execution_enabled` stays `false`. No live broker call, no order placed on the Exness account, ports 8788 / 8789 untouched, production folder untouched.
- **Owner requirement (2026-12-27):** the trading Agent visibly works on the SuperChart like pen.dev / Cursor — an AI cursor moves to the bar/price being analysed, draws and edits levels (entry, SL, TP), its real orders (magic `20261224`) appear on the chart the moment they happen, with a live action feed. Human stays **Only View**: the page only GETs, there is no trading button or POST input.
- **Baseline:** `7e7da4a feat(trading-web): Phase 6b D3 chart follows the Agent's workspace`.
- **Suite baseline (full, `7e7da4a`):** `Ran 218 tests, OK (skipped=2)`.
- **Suite at HEAD:** `Ran 228 tests in 362.556s, OK (skipped=2)` — fresh rerun in `.scratch/p7_rerun_full.txt`; the stored `docs/evidence/phase7/phase7_full_suite.txt` was captured before the item-47 test was added (it shows `Ran 227 tests`).

## Commits (hash + theme)

| Commit | Theme |
|---|---|
| `f7f44b8` | P7-1 / P7-2 backend: ordered activity stream, order lifecycle wiring, `ai_cursor` on the viewport state |
| `bf05450` | P7-4 `chart_model.js`: `cursorAnchor`, `activityMerge`, `activityDeltaPath`, `registryDrawables`, `orderMarkers` + Node checks |
| `8cf8d1c` | P7-3 SuperChart: AI cursor overlay, live action feed, LIVE order markers and registry drawables (display only) |
| `b640ab9` | P7-1 / P7-5: analysis focus + object events, `test_phase7_activity.py` |
| `a3ce046` | P7-3: explicit GET viewer paths for objects/activity, view-only route table test |
| `355e295` | P7-3 fix: AI cursor card flips left near the price axis (no longer under the feed / price scale) |
| `9181195` | P7-5 / P7-6: item-47 controller↔registry object sync test + `docs/evidence/phase7/` |

`git diff --stat 7e7da4a..HEAD`:

```
 docs/evidence/phase7/phase7_activity.json          |  757 +++
 docs/evidence/phase7/phase7_activity_tests.txt     |   39 +
 docs/evidence/phase7/phase7_chart_model_node.txt   |    7 +
 docs/evidence/phase7/phase7_focus_tests.txt        |  282 +
 docs/evidence/phase7/phase7_full_suite.txt         |  485 +
 docs/evidence/phase7/phase7_objects.json           | 5382 ++++++++++++++++++++
 .../phase7/phase7_superchart_live_action.png       |  Bin 0 -> 1042755 bytes
 docs/evidence/phase7/phase7_viewport.json          |   36 +
 trading_web/agent_activity.py                      |  426 +-
 trading_web/app.py                                 |   93 +
 trading_web/chart_registry.py                      |    1 +
 trading_web/static/app.js                          |   38 +-
 trading_web/static/chart_model.js                  |   80 +-
 trading_web/static/index.html                      |    2 +
 trading_web/static/styles.css                      |   20 +
 trading_web/static/superchart.js                   |  168 +-
 trading_web/tests/test_chart_model.py              |   54 +
 trading_web/tests/test_phase4_followup.py          |    3 +-
 trading_web/tests/test_phase7_activity.py          |  247 +
 19 files changed, 8085 insertions(+), 35 deletions(-)
```

## P7-1 — Backend action stream

- `trading_web/agent_activity.py`:
  - `AgentActivityFeed.emit` (`agent_activity.py:311`) appends one ordered frame `{seq, id, type, symbol, timeframe, label, price, t, object_id, bias, meta, created_at, cursor}`; the `cursor` snapshot is the viewport's `ai_cursor` at emission time. Persisted to `<state_dir>/chart_activity.json`, reloaded on start (`reload`, `:264`), paged with `list_events(limit, since_seq)` (`:361`).
  - Object vocabulary: `OBJECT_DRAWN` / `OBJECT_UPDATED` / `OBJECT_REMOVED` are stamped on `meta.object_event` of the existing object frames (`_stamp_object_event`, `:439`; `_emit_object_event`, `:478`), so the feed records every created, updated, expired or removed registry object while older tests still see one frame per action.
  - Order lifecycle: `notify_order_submitted` (`:1039`), `notify_sl_tp_modified` (`:1056`), `notify_position_closed` (`:1085`), `notify_order_filled` (`:1117`), `notify_order_rejected` (`:1143`), `notify_live_rejected` (`:1168`), `notify_live_order_opened` (`:1222`), `notify_live_marker_filled` (`:1272`), `notify_live_marker_closed` (`:1292`), `restore_live_markers` (`:1320`).
  - LIVE markers are `order_marker` registry objects for magic `20261224` only; magic `0` orders are never touched (`_live_magic` guard in `notify_live_*`). Marker status follows the broker echo: filled / closed / modified / rejected.
  - Analysis pass `sync_market_analysis` (`:1354`) emits `ANALYSIS_FOCUS` (bar time + price), `OBSERVING_ZONE`, `MARKING_ORDER_BLOCK`, `MARKING_FVG`, `LIQUIDITY_SWEEP_DETECTED`, `BIAS_CHANGED`, `SWITCHING_TIMEFRAME`, `LOOP_STAGE`.
- `trading_web/app.py`: `_wire_chart_activity` (`:244`) wires the feed callback to `_mirror_order_event_to_marker` (`:264`); order paths call the controller at `:1947` (live_auto approved order, before the broker call), `:2644` (rejected), `:2657` (filled). GET routes `get_chart_objects` (`:3403`), `get_chart_activity` (`:3422`), `get_chart_viewport` (`:3437`) are on the viewer route table and return `only_view: true`.

## P7-2 — AI cursor state

- `AgentViewportState` (`agent_activity.py:74`) holds `ai_cursor = {t, price, action, label, symbol, timeframe, stage, confidence, updated_at}`; updated by activation, analysis navigation (`sync_market_analysis`), object CRUD and trade actions. Persisted in the viewport JSON with the rest of the state.
- Served by `GET /api/chart/viewport` (read-only). No new browser-reachable write route; the GET-only route table is covered by `trading_web/tests/test_phase6_control_plane.py` `GET_ROUTES` and by `test_viewer_routes_stay_get_only` in `test_phase7_activity.py`.

## P7-3 — SuperChart AI cursor + action feed (display only)

- `trading_web/static/chart_model.js` (P7-4, pure, no DOM): `cursorAnchor` (`:112`), `activityMerge` (`:132`, append-only, only `seq > lastSeq`, dedup, bounded by `ACTIVITY_MAX`), `activityDeltaPath`, `registryDrawables` (`:149`), `orderMarkers` (`:168`, magic `20261224` only). Exported at `:187`.
- `trading_web/static/superchart.js`: `renderDrawables` (`:299`), `drawCursor` (`:316` — DOM cursor + canvas reticle/tail, animates `left/top` via CSS transition), `drawDrawables` (`:361` — zones / FVG / OB boxes pop-in when first seen, line levels, and LIVE order markers entry/SL/TP with status chip), `renderFeed` (`:425` — newest 7 rows from the merged activity). Cursor card flips to the left of the cursor when within 300 px of the price axis (`superchart.js:328-329` + `.sc-ai.left` in `styles.css`).
- `trading_web/static/app.js`: polls `GET /api/chart/viewport` (`:308`), `GET /api/chart/objects` and `GET /api/chart/activity?since_seq=<lastSeq>` (`:327-328`), merges with `ChartModel.activityMerge` (`:331`) and passes `viewport`, `ai_cursor`, `objects`, `activity` to `SuperChart.render` (`:578-579`).
- `trading_web/static/index.html`: `#sc-ai` (`:34`), `#sc-feed` (`:35`).
- No trading button, no input, no POST from the page; the viewer remains Only View.

## P7-4 — chart_model.js Node check

`python -X utf8 -m unittest trading_web.tests.test_chart_model -v` — `Ran 2 tests in 0.201s, OK` (`docs/evidence/phase7/phase7_chart_model_node.txt`). The Phase 7 test `test_phase7_cursor_activity_and_registry_drawables` covers cursor anchor from viewport + `ai_cursor`, activity merge only above `lastSeq` with dedup and cap, registry drawables normalised low/high, and LIVE order markers filtered to magic `20261224` on the loaded symbol.

## P7-5 — Tests

- `trading_web/tests/test_phase7_activity.py` — 9 tests, all pass (`docs/evidence/phase7/phase7_activity_tests.txt`, `Ran 9 tests in 8.162s, OK`):
  - `ActivityFeedTests`: events ordered / persisted / paged by `since_seq`; cursor update persisted; object CRUD emits `OBJECT_DRAWN` / `OBJECT_UPDATED` / `OBJECT_REMOVED`; LIVE magic marker lifecycle emits events.
  - `PaperOrderActivityTests`: real PAPER cycle emits `ORDER_FILLED`, `ANALYSIS_FOCUS` and object events → `ORDER_FILLED` seq found via `since_seq` paging; `ORDER_REJECTED` + close; restart keeps activity and cursor on disk; viewer routes stay GET-only.
  - `Item47ObjectSyncTests` (see P7-6).
- Full suite: `python -X utf8 -m unittest discover -s trading_web/tests -t .` → `Ran 228 tests in 362.556s, OK (skipped=2)` (`.scratch/p7_rerun_full.txt`; stored `docs/evidence/phase7/phase7_full_suite.txt` predates the 9th test and shows 227). Focused rerun after the cursor-card tweak: `Ran 43 tests in 29.097s, OK` (`docs/evidence/phase7/phase7_focus_tests.txt`).

## P7-6 — Evidence on a free port (demo, temp state dir)

Server: `python run_server.py --port 8797 --source demo --no-scheduler --state-dir <temp>` (port 8797, not 8788/8789; temp state dir).

1. `POST /api/control/council/run` (control plane, `X-Control-Who: p7-evidence`, confirm `RUN_COUNCIL`) → job `job_b73d300ce3`, finished `done` (21 activity events, types: `ANALYSIS_FOCUS`, `BIAS_CHANGED`, `LIQUIDITY_SWEEP_DETECTED`, `LOOP_STAGE`, `MARKING_FVG`, `MARKING_ORDER_BLOCK`, `OBSERVING_ZONE`, `SWITCHING_TIMEFRAME`).
2. `POST /api/control/paper/order` (confirm `PAPER_ORDER`, `XAUUSDc BUY 0.01 entry 3600 SL 3594 TP 3612`) → `status FILLED`, `ticket 10001`; activity seq 22 `ORDER_FILLED` "Filled BUY 0.01 lot @ 3600" → `docs/evidence/phase7/phase7_activity.json` (`count 22, latest_seq 22`).
3. `GET /api/chart/viewport` → `ai_cursor = {action: ORDER_FILLED, stage: EXECUTE, price: 3600.0, symbol: XAUUSDc, timeframe: M5, label: "Filled BUY 0.01 lot @ 3600"}`, `only_view: true` → `docs/evidence/phase7/phase7_viewport.json`.
4. `GET /api/chart/objects?symbol=XAUUSDc` → 133 registry objects (fvg, bos_choch, zones, order markers) → `docs/evidence/phase7/phase7_objects.json`.
5. Orca embedded browser (isolated profile `trading`), page `http://127.0.0.1:8797/` — DOM check: `#sc-ai` visible with text `AI EXECUTE ORDER_FILLED · Filled BUY 0.01 lot @ 3600 · M5`, `#sc-feed` shows 7 rows headed `ORDER_FILLED`; rect `left 954, top 417, right 1292, w 338` (inside the chart, no longer under the feed / price scale).
6. Screenshot: `docs/evidence/phase7/phase7_superchart_live_action.png` (1481×1041; paper fill at 3600 → AI reticle and card at the fill bar, feed top-right, PAPER SL/TP + PAPER position marker on the right axis, registry drawables).

### Item 47 evidence test

`Item47ObjectSyncTests.test_controller_crud_reaches_the_viewer_object_view_and_event_stream` (`trading_web/tests/test_phase7_activity.py:204`):

- creates a `horizontal_line` through `app.chart_controller.draw_horizontal_line` → GET `/api/chart/objects` count +1, the object equals the registry's `list_objects` row;
- `update_object` label change → GET view shows the new label;
- `delete_object` (hard) → GET view no longer lists it and count is back; `delete_object(soft=True)` → GET `state=active` drops it;
- GET `/api/chart/activity?since_seq=<mark0>` → `meta.object_event` = `OBJECT_DRAWN, OBJECT_UPDATED, OBJECT_REMOVED`, types = `OBJECT_DRAWN, OBJECT_UPDATED, OBJECT_REMOVED`, seqs above the mark;
- GET `/api/chart/viewport` → `ai_cursor` on `XAUUSDc M5`.
Result: `Ran 9 tests ... OK` (the class test is in `docs/evidence/phase7/phase7_activity_tests.txt`). This closes the Phase 4 item-47 gap (Agent State ↔ Visual Engine sync) with real evidence.

## P7-7 — What remains / not verified

- **A real LIVE order shown live on the chart:** not tested on the live broker. `notify_live_order_opened` / `notify_live_marker_filled` / `notify_live_marker_closed` / `notify_live_rejected` are covered only by the fake-broker unit test (`test_live_magic_marker_lifecycle_emits_events`). To see it on the real account the LIVE AUTO path must be armed (`live/auto/arm`) with a verdict that passes the risk gates; `live_trading_armed` stays `False` per instructions, and the demo cycle returned `WAIT` so no auto order fired. The chart path itself (LIVE markers from registry objects + `orderMarkers`) is implemented and covered for magic `20261224` only.
- The live demo run used the DEMO bars and the FCC gateway at `127.0.0.1:8082`; the first council run paused at `LEARN: skipped (cycle_paused:agent_error)` after the later stages — the WAIT verdict came from that fail-closed fallback, not from a green cycle. This was not investigated further because Phase 7 does not change the loop, but it explains the `LOOP_STAGE ... skipped` rows in the feed screenshot.
