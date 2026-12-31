# SuperChart AGI v3.2.0 — Owner Acceptance Tests 1–9 Report

- **Branch:** `superchart-x10-live`
- **Tested Commit SHA:** `04298933266c7434311e9f12dcadba4e7a277a0d` (2026-12-30 04:58:37 +0700)
- **Date (UTC):** `2026-12-30`
- **Owner Master Prompt Reference:** `C:\Users\khoa phan\AppData\Roaming\orca\chat-scratch\581ea570d98dff59cb91a898f71b4176\owner_master_prompt.md` (§12 Acceptance Criteria Tests 1–9, §14 Status Taxonomy)
- **Code Changes Under `trading_web/`:** **None** (bugs discovered during acceptance are documented below and NOT patched)
- **Isolation Proof:** Ephemeral PAPER/DEMO server bound to free port `35000` with isolated temp `TRADING_WEB_STATE_DIR` (`.scratch/accept_v320_state_20261230_111119`), `--source demo --no-scheduler`, cleanly stopped (`port_closed=true`). Production `127.0.0.1:8788` was accessed **strictly via read-only GET** (zero clicks, zero POSTs, zero `/api/control/*` calls) with `mask_account.js` verified `leftover=0` before capturing the optional masked screenshot. Port `8789`, `C:\Users\khoa phan\.zcode\workspace\trading-agents`, `TradingWeb_Watchdog_8788`, and `~/.fcc` were untouched.

> **Executive Verdict:** **Backend/API, Risk Guards, Only-View Enforcement, Control Plane, and Unit Suite (261 tests, 0 failures, 2 skipped live-smoke) PASS.** **Frontend Runtime ACCEPTANCE FAILS on merge regressions introduced in `b8939ec` (`merge: superchart-phase7 into superchart-rc`)**, causing `#chart-fallback` error overlays (`fetchChartObjects is not defined`), continuous `HTTP 400 invalid since_seq` console errors, empty `#sc-feed` / `#sc-activity` panels, suppressed LIVE `order_marker` rendering, and two live status display bugs (`LIVE · READ-ONLY` and `USD` instead of `USC`).

---

## 1. Critical & Minor Regressions Found in `0429893` (Reported, Not Modified)

Merge commit `b8939ec360ad2594fb7a3a931b1f1b5aedd9fa84` (2026-12-29 20:32:17 +0700) left the following confirmed defects in `trading_web/static/`:

| ID | Severity | Location | Defect & Runtime Impact | Minimal Recommended Fix |
| --- | --- | --- | --- | --- |
| **BUG-1** | **Critical** | `trading_web/static/app.js:302` | `fetchCandles()` calls `fetchChartObjects()`, which was deleted in `b8939ec`. Every candle fetch throws `ReferenceError: fetchChartObjects is not defined`, caught at `app.js:304–306`, calling `SuperChart.error("Không tải được dữ liệu nến: fetchChartObjects is not defined")` and displaying `#chart-fallback` over the chart. **Directly visible in `superchart_live_8788_masked_1600x900.png`** (`hiddenClass: false`, `rect: {l:611,t:367,r:989,b:408}`); in demo captures the text is present in `#chart-fallback` and flickers hidden when `fetchRegistry()` re-runs `renderSuper()`. | Remove `fetchChartObjects();` at `app.js:302` (`fetchRegistry()` at `app.js:2197` polls `/api/chart/objects`). |
| **BUG-2** | **Critical** | `trading_web/static/app.js:351` | `fetchActivity()` requests `/api/chart/activity?since_seq=${S.activitySeq}`, but `S.activitySeq` was removed in `b8939ec` (replaced by `S.activity.lastSeq`). Every 2 s the browser sends `?since_seq=undefined` → `server.py:317–320` returns `HTTP 400 {"ok": false, "error": "invalid since_seq"}`. Causes **2 console errors / 5.5 s** on demo pages and leaves `#sc-feed` (`Chưa có hành động nào.`) and `#sc-activity-list` (`0`) permanently empty even though the backend persisted 20 events (`seq 1..20`). | Replace `S.activitySeq` with `Number(S.activity.lastSeq) || 0` (or `ChartModel.activityDeltaPath(S.activity.lastSeq)`) and drop the duplicate `/api/chart/objects` fetch inside `fetchActivity()`. |
| **BUG-3** | **High** | `trading_web/static/app.js:41` + `trading_web/static/superchart.js:299` | Because BUG-2 aborts `fetchActivity()` before `S.chartObjects` is populated (`app.js:363`), `S.chartObjects` stays `[]`. In JS, `[]` is truthy, so `ctx.objects \|\| (ctx.registry && ctx.registry.objects) \|\| []` (`superchart.js:299`) short-circuits on `[]` and never falls back to `ctx.registry.objects`. LIVE `order_marker` objects (`magic 20261224`) never render (`stats.orderMarkers = 0` on all 3 captures). | Change `superchart.js:299` to check `.length` before trusting `ctx.objects`, and populate `S.chartObjects` inside `fetchRegistry()`. |
| **BUG-4** | **Medium** | `trading_web/static/superchart.js:433` vs `trading_web/app.py:3274` | `renderStatus()` checks `!st.live_execution_enabled` at the top level of `/api/state`, whereas `app.py:3274` nests it under `st.safety.live_execution_enabled`. On **`superchart_live_8788_masked_1600x900.png`**, the status chip incorrectly reads **`LIVE · READ-ONLY`** even though `/api/health` reports `live_execution_enabled: true`, `live_auto.armed: true`, `live_auto.active: true`, and the drawer footer reads `LIVE execution ĐANG ARM`. | Check `!((st.safety \|\| {}).live_execution_enabled)` (matching `liveModeEnabled(st)` at `app.js:151`). |
| **BUG-5** | **Medium** | `trading_web/static/superchart.js:434` | Live `/api/health` returns `live_auto.performance.currency: ""` (empty string). `superchart.js:434` falls back to `"USD"`, displaying **`+157.70 USD`** on **`superchart_live_8788_masked_1600x900.png`** even though the live MT5 cent account denominator is `USC` (`157.70 USC ≈ $1.58 USD`). | Populate `performance.currency` from MT5 account/spec metadata and avoid silent `"USD"` fallback on cent accounts. |
| **Minor-1** | Low | `trading_web/static/app.js:321` | `fetchViewport()` calls `fetchCandles()` every 2 s (redundant with `setInterval(fetchCandles, 6000)` at `app.js:2195`). | Only re-fetch candles on workspace change. |
| **Minor-2** | Low | `trading_web/static/index.html:36,41` | Duplicate feed containers (`#sc-feed` top-right AND `#sc-activity` bottom-right) are mounted simultaneously. | Consolidate to one feed panel or clearly separate stage log vs action stream. |
| **Minor-3** | Low | `trading_web/static/index.html:310` | Drawer footer still reads `AGI Trading Terminal v2.1.0` instead of `v3.2.0`. | Bind version string from `/api/state.app.version` or update literal. |
| **Minor-4** | Low | `trading_web/static/styles.css:355,602,623` | `#sc-note` (`top: 0`) is partially overlapped by `#sc-feed` (`top: 8px`) across all 3 screenshots. On demo captures, stacked `.toast-root` notifications (`Hội đồng hoàn tất: WAIT ·`) cover the bottom-right Volume/RSI price axis and `TV` logo (on live `8788` with no toasts, the `TV` logo is clear). Dense registry text labels overlap each other and sit beneath `#sc-legend-0` on the demo capture. | Move `#sc-note` left of `#sc-feed` (adjust `maxWidth` calc), raise `.toast-root` above the chart bottom lane or cap to 1 compact toast, and cull overlapping text labels on zoomed-out ranges. |

Note on `live_8788` initial render timing: in the 4.5 s load window of `superchart_live_8788_masked_1600x900.png`, `request_counts` recorded `GET /api/state: 1`, `GET /api/candles: 2`, `GET /api/chart/viewport: 1`, `GET /api/stream: 1`, and zero `/api/chart/objects`, `/api/chart/activity`, or `/api/control/status` requests yet, because `setInterval` polls (`app.js:2196–2199`) start only after `await fetchState()` and `await fetchCandles()` resolve (`app.js:2190–2191`). That explains why `VÒNG LẶP —` and `VÙNG 0 / CẤU TRÚC 0 / TÍN HIỆU 0` appeared and why `console_error_count` happened to be `0` in that snapshot window.

---

## 2. Acceptance Tests 1–9 Evaluation

All status labels strictly follow Owner Master Prompt §14: **`Implemented`** / **`Tested`** / **`Simulated`** / **`Connected`** / **`Production Ready`**.

### 2A. Task Spec Acceptance Matrix (Items 1–9)

| # | Acceptance Criterion | Result | Honest Status Label | Evidence & Notes |
| --- | --- | --- | --- | --- |
| **1** | Full-window SuperChart layout (`1600×900` & `1366×768`) | **PARTIAL PASS** | `Implemented` / `Tested` / `Simulated` | Chart fills viewport cleanly at both `1600×900` and `1366×768`. `SuperChart.layout()`: `legend` `l=8,t=52,r=696,b=120,h=68`; `logo` `1600×900=(1447..1482,849..868)`, `1366×768=(1213..1248,717..736)`; `overlap=false`. Gaps: **BUG-1** fallback overlay flicker (visible on `8788`), `#sc-note`/`#sc-feed` overlap, demo `.toast-root` over bottom-right axis/`TV` logo, footer says `v2.1.0`. |
| **2** | OHLCV + indicators / SMC layers | **PASS** (with label density caveat) | `Implemented` / `Tested` / `Simulated` (demo) · `Connected` (8788 candles) | Candles, EMA20, EMA50, ATR14 band (`286` pts), ADX14 (`23.70` demo / `8.08` live), Volume, RSI14 (`49.06` demo / `47.59` live), and demo registry SMC layers (OB, FVG, liquidity zone, sweep, BOS, CHoCH, S&R) all render. Minor: dense registry text overlaps on demo; **BUG-1** flickers `#chart-fallback`. |
| **3** | AI cursor + live action feed | **FAIL (Feed: BUG-2)** · Cursor: **PASS** | Backend: `Tested` · Cursor UI: `Tested` / `Simulated` (demo) · `Connected` (8788) · Feed UI: `Implemented` (broken by BUG-2) | `#sc-ai` cursor renders at exact bar/price on both demo (`AI EXECUTE ORDER_FILLED · Filled BUY 0.01 lot @ 3600 · M5`) and live `8788` (`AI ANALYZE OBSERVING_ZONE · Watching EQL (SSL) · 74% · M5`). `#sc-feed` and `#sc-activity` stay empty (`0`) in browser due to **BUG-2** (`since_seq=undefined` → HTTP 400), while backend API returned 18 ordered events after council (`seq 1..18`) and persisted 20 total (`seq 19 ORDER_FILLED`, `seq 20 CLOSING_POSITION`). |
| **4** | Chart object registry IDs / states / source | **PASS** | `Tested` / `Simulated` | `GET /api/chart/objects?symbol=XAUUSDc` returned `only_view: true`, `104` objects, `104` unique `id`s, `has_all_required_fields: true` (`id`, `kind`, `state`, `source`). Kinds: `fvg=48, order_block=14, bos_choch=12, liquidity_zone=12, liquidity_sweep=10, support_resistance=8`. States: `active=58, mitigated=40, consumed=6`. Sources: `smc_detector=57, mtf_confluence=47`. `test_phase6b_sync.py` (1/1) and `Item47ObjectSyncTests` passed. |
| **5** | Only-View `403 viewer_read_only` on browser write routes | **PASS** | `Tested` / `Production Ready` | `GET /api/state?symbol=XAUUSDc` → `403 viewer_read_only`; all 9 legacy `POST` routes → `403 viewer_read_only`; `POST/PUT/PATCH/DELETE /api/chart/objects` → `403 only_view_enforced`. Browser emitted **0 non-GET requests** on all 3 captures, `forms_count=0`, only 5 journal filter inputs inside closed `#drawer`. |
| **6** | Loopback `/api/control/*` confirmation gating | **PASS** | `Tested` / `Production Ready` | Missing `X-Control-Who` → `400 who_required`; wrong `confirm` → `403 confirmation_required`; non-loopback `Host` → `403 control plane answers loopback clients only`; `pause`→`PAUSED` (`200`), `resume`→`RUNNING` (`200`), `emergency_stop`→`EMERGENCY_STOP` (`200`), `paper/order` during stop→`400 RISK_REJECTED: emergency_stop_and_circuit_breaker`, `emergency_release`→`RUNNING` (`200`). Audit returned all `7` attempts with `confirm_redacted: true`. |
| **7** | Trade state machine + broker reconciliation + no duplicate orders + `magic 20261224` isolation | **PASS (Backend)** · UI bugs on markers/labels | Backend: `Tested` / `Simulated` (paper) · `Connected` (8788 `magic 20261224` history) · UI markers: `Implemented` (blocked by BUG-3/4/5) | `test_phase6_execution_engine.py` (11/11), `test_phase6_exits.py` (11/11), and `test_x10_upgrade.py` (18/18) pass. Ephemeral PAPER order (`ord_5807898405ec`, ticket `10001`, `BUY 0.01 @ 3600.0`, `SL 3594.0`, `TP 3612.0`) transitioned to `POSITION_OPEN`, rendered on chart (`lines=3`, `PAPER +0.00 USD`, `MUA 0.01`), and closed (`open=0, closed=1`, seq 20 `CLOSING_POSITION`). Live `8788` `/api/health` confirms `magic: 20261224`, 8 closed live trades (`5W/3L`, `winrate=0.625`, `total_pnl=157.7`, `total_pnl_r=3.7743`). UI gaps: **BUG-3** blocks live `order_marker` rendering, **BUG-4** shows `LIVE · READ-ONLY`, **BUG-5** labels `USD` instead of `USC`. |
| **8** | `quant_hybrid` + v3.2.0 `one_entry_per_bar` / BE pyramid / `min_balance_equity` / ADX28 / EMA2.0 guards | **PASS (Logic & Gates)** | `Implemented` / `Tested` / `Connected` (profile active on 8788; edge modest, **not** `Production Ready` for profitability) | `test_v320_edge.py` (12/12) and `test_x10_upgrade.py` (18/18) pass. Live `8788` `/api/health` confirms `one_entry_per_signal_bar: true`, `pyramid_requires_breakeven: true`, `sizing_equity_basis: "min_balance_equity"`, `magic: 20261224`, `daily_loss_stop_pct: 35.0`, `max_risk_pct: 12.0`, `hard_max_risk_pct: 32.0`, `min_target_lot: 0.15`, `max_volume: 3.0`. Per `docs/evidence/v320_backtest.md`, `G_v320_adx28_ema2.0` shows modest expectancy (`+0.0044R` full, `+0.0190R` OOS, `58.95R` MaxDD); `12%` risk remains above Kelly fraction. |
| **9** | Zero console errors & data-to-series bar match | **FAIL (Console errors: BUG-2)** · Bar match: **PASS** | Bar match: `Tested` · Console cleanliness: **FAIL** | Bar match (`O/H/L/C` `#sc-ohlc` vs fresh `GET /api/candles` last bar): `demo_1600x900` = `{o:true,h:true,l:true,c:true}`, `demo_1366x768` = `{o:true,h:true,l:true,c:true}`, `live_8788_masked_1600x900` = `{o:true,h:true,l:true,c:true}`. Console errors: `demo_1600x900` = **2** (`400 Bad Request` on `/api/chart/activity?since_seq=undefined`), `demo_1366x768` = **2** (same), `live_8788_masked_1600x900` = **0** (captured before first 2 s `fetchActivity` interval fired). |

### 2B. Owner Master Prompt §12 Cross-Reference (Tests 1–9)

| Owner §12 Test | Status Label | Verdict & Summary |
| --- | --- | --- |
| **Test 1 — Signal Detection** | `Tested` / `Simulated` | **PASS (Backend & Chart Boxes)** / **FAIL (Feed UI)**: Council generated 104 SMC registry objects & `ANALYSIS_FOCUS` / `OBSERVING_ZONE` / `LIQUIDITY_SWEEP_DETECTED` events (`seq 1..18`); feed empty in UI due to **BUG-2**. |
| **Test 2 — Chart Manipulation** | `Tested` / `Simulated` | **PASS (Backend Sync)** / **PARTIAL (UI Flicker)**: `test_phase6b_sync.py` & `Item47ObjectSyncTests` verify create/update/delete sync through `ChartObjectRegistry` → `chart_model.js`; UI flickers `#chart-fallback` due to **BUG-1**. |
| **Test 3 — Trade Preparation** | `Tested` / `Simulated` | **PASS**: Entry, SL, TP, lot, and R/R box/lines draw cleanly (`MUA 0.01`, `PAPER SL 3594.00`, `PAPER TP 3612.00`, `PAPER +0.00 USD`). |
| **Test 4 — Trade Execution** | `Tested` / `Simulated` (Paper) · `Connected` (8788 health) | **PASS (Paper API & UI)** / **FAIL (Live marker UI)**: Paper fill (`ord_5807898405ec`, ticket `10001`) emitted `ORDER_FILLED` (`seq 19`) and updated `ai_cursor`. Live `order_marker` code is unit-tested, **not** shown on chart due to **BUG-3**. |
| **Test 5 — Position Management** | `Tested` / `Simulated` | **PASS (Backend Tests)**: `test_phase6_exits.py` (11/11) and `test_x10_upgrade.py` trailing BE `+1.0R` / ATR `+1.8R` + `magic 20261224` scope tests pass. |
| **Test 6 — Closing** | `Tested` / `Simulated` | **PASS**: `POST /api/control/paper/close` → `200`, open positions `0`, closed trades `1`. Verified persisted `chart_activity.json` emitted `seq 20 CLOSING_POSITION Closed BUY @ 3600 (+0.00) · MANUAL_CLOSE` (note: automated harness filter searched `"CLOSE"` instead of `"CLOSING"`, so `closing_events` appeared empty in JSON summary and was confirmed directly in `chart_activity.json`). |
| **Test 7 — Only View** | `Tested` / `Production Ready` | **PASS**: All viewer GETs succeed, all legacy writes return `403 viewer_read_only`, all chart mutations return `403 only_view_enforced`, zero non-GET requests from browser. |
| **Test 8 — Failure Recovery** | `Tested` / `Simulated` | **PASS**: `test_phase6_failure_safety.py` (9/9) and `test_phase6_freshness.py` (4/4) pass; live probe confirmed `emergency_stop` blocks `paper/order` (`400 RISK_REJECTED: emergency_stop_and_circuit_breaker`). |
| **Test 9 — Visual Clarity** | `Implemented` (Needs UI fixes) | **PARTIAL / FAIL**: Core chart clarity is strong (`TV` logo & legend non-overlapping, crisp candles/indicators/AI cursor), but **BUG-1** fallback overlay, **BUG-2** empty feeds, **BUG-3** missing live order markers, **BUG-4/5** misleading live status/currency labels, `#sc-note`/`#sc-feed` overlap, and toast overlap prevent passing Test 9 until fixed. |

---

## 3. Layer-to-Chart Mapping Table

| Visual Layer | Backend Source | `chart_model.js` | `superchart.js` | Eye Toggle | Status Label | Runtime Observation |
| --- | --- | --- | --- | --- | --- | --- |
| Candlesticks (OHLC) | `GET /api/candles` (`bars`) | `candles()` | `SERIES.candles` (pane 0) | — | `Tested` / `Simulated` (demo) · `Connected` (8788) | Exact O/H/L/C match on all 3 captures. |
| EMA20 / EMA50 | `indicators.ema20`, `ema50` | `line()` | `SERIES.ema20`, `ema50` (pane 0) | `ema20`, `ema50` | `Tested` / `Simulated` · `Connected` | Drawn cleanly on demo & live 8788. |
| ATR14 Band (2×) | `indicators.ema20` + `atr14_series` | `atrBand()` | Overlay primitive `bottom` | `atrb` | `Tested` / `Simulated` · `Connected` | `286` band points on all 3 captures. |
| ADX14 (Legend) | `indicators.adx14` | — | `renderLegend()` | `adx` | `Tested` / `Simulated` · `Connected` | `23.70` (demo), `8.08` (8788). |
| Volume Histogram | `bars[].v` | `volume()` | `SERIES.vol` (pane 1) | `volume` | `Tested` / `Simulated` · `Connected` | `5.34K` (demo), `206` (8788). |
| RSI14 | `indicators.rsi14_series` | `line()` | `SERIES.rsi` (pane 2, lines 30/50/70) | `rsi` | `Tested` / `Simulated` · `Connected` | `49.06` (demo), `47.59` (8788). |
| Registry Zones (OB, FVG, Liquidity, Price Zone, S&R, Focus) | `GET /api/chart/objects` | `registryDrawables()`, `registryBoxes()` | Overlay primitive `bottom` | `zones` | `Tested` / `Simulated` | `28` boxes drawn on demo (`zones: 28`, legend `VÙNG 39`); `0` on 8788 at 4.5 s (poll hadn't fired). |
| Registry Events (BOS/CHOCH, Trendline, H-Line) | `GET /api/chart/objects` | `registryDrawables()`, `registryMarkers()`, `registryTags()` | `createSeriesMarkers` + `ov.tags` | `events` | `Tested` / `Simulated` | `12` events on demo (`CẤU TRÚC 12`). |
| Entry Plan | `GET /api/chart/objects` (`entry_plan`) / `candles.levels` | `registryPlans()`, `plan()` | Dashed Entry/SL/TP + R/R box | `levels` | `Tested` / `Simulated` | None active (`plan: null`) on these snapshots (`WAIT` council verdict). |
| Signal / Sweep / Bias Markers | `GET /api/chart/objects` | `registryMarkers()` | `createSeriesMarkers` | `signals` | `Tested` / `Simulated` | `marks: 23` on demo (legend `TÍN HIỆU 11`). |
| Paper/Live Open Positions & SL/TP | `GET /api/state` (`positions`, `live_positions`) | `positions()` | `renderTrades()` lines + R/R box + tags | `live` | `Tested` / `Simulated` | Demo shows `MUA 0.01`, `PAPER SL 3594.00`, `PAPER TP 3612.00`, `PAPER +0.00 USD`, `lines: 3`. |
| Closed Paper Trade Markers | `GET /api/state` (`closed_trades`) | `tradeMarkers()` | `createSeriesMarkers` | `markers` | `Tested` / `Simulated` | `closed: 0` during open demo shot; `closed: 13` in state on 8788 (PAPER history). |
| LIVE Order Markers (`magic 20261224`) | `GET /api/chart/objects` (`kind=order_marker`) | `orderMarkers()` | `renderTrades()` (`superchart.js:299`) | `live` | `Implemented` / `Tested` (unit only) | **`orderMarkers: 0` on all 3 captures** — **BUG-3** short-circuits on truthy `S.chartObjects = []`. |
| AI Cursor | `GET /api/chart/viewport` (`ai_cursor`) | `cursorAnchor()`, `aiCursor()`, `aiCursorText()` | `drawCursor()` (`#sc-ai` + reticle) | `ai` | `Tested` / `Simulated` · `Connected` | Visible on all 3 captures (`ORDER_FILLED` on demo, `OBSERVING_ZONE · Watching EQL (SSL) · 74% · M5` on 8788). |
| Live Action Feed & Activity List | `GET /api/chart/activity?since_seq=` | `activityMerge()` | `renderFeed()` (`#sc-feed`) & `renderRegistryFeed()` (`#sc-activity`) | — | `Implemented` (**Broken by BUG-2**) | Permanently empty (`Chưa có hành động nào.`, `0`) in browser due to `S.activitySeq` → HTTP 400. |

---

## 4. Browser Verification, Geometry & Screenshot Index

| Capture | Viewport | File | Bytes | Console Errors | HTTP ≥400 | Non-GET | Bar Match (`O/H/L/C`) | Legend/Logo Overlap | PII Mask |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- | --- | --- |
| Demo `1600×900` | `1600×900` | [superchart_1600x900.png](file:///C:/Users/khoa%20phan/orca/workspaces/trading-agents/superchart-x10-live/docs/evidence/acceptance_v320/superchart_1600x900.png) | `267,191` | **2** (`400 invalid since_seq`) | **2** | `0` | `true/true/true/true` (`3605.491 / 3606.056 / 3596.038 / 3600.000`) | `false` (`logo 1447..1482,849..868`) | N/A (DEMO) |
| Demo `1366×768` | `1366×768` | [superchart_1366x768.png](file:///C:/Users/khoa%20phan/orca/workspaces/trading-agents/superchart-x10-live/docs/evidence/acceptance_v320/superchart_1366x768.png) | `249,419` | **2** (`400 invalid since_seq`) | **2** | `0` | `true/true/true/true` (`3605.491 / 3606.056 / 3596.038 / 3600.000`) | `false` (`logo 1213..1248,717..736`) | N/A (DEMO) |
| Live `8788` Masked (read-only) | `1600×900` | [superchart_live_8788_masked_1600x900.png](file:///C:/Users/khoa%20phan/orca/workspaces/trading-agents/superchart-x10-live/docs/evidence/acceptance_v320/superchart_live_8788_masked_1600x900.png) | `197,555` | `0` (pre-poll window) | `0` | `0` | `true/true/true/true` (`3548.699 / 3550.565 / 3548.654 / 3550.243`) | `false` (`logo 1493..1528,849..868`) | **`leftover=0`**, secondary regex=`0`, visual check clean |

### Exact `SuperChart.stats()` Snapshot
- **`demo_1600x900`:** `draws=68, band=286, zones=28, marks=23, ai={i:299,price:3600,action:"ORDER_FILLED"}, positions=1, lines=3, drawables=108, orderMarkers=0, activity=0, feed=0, sc_ai_rect={l:1090,t:361,r:1428,b:385}`.
- **`demo_1366x768`:** `draws=72, band=286, zones=28, marks=23, ai={i:299,price:3600,action:"ORDER_FILLED"}, positions=1, lines=3, drawables=108, orderMarkers=0, activity=0, feed=0, sc_ai_rect={l:868,t:310,r:1206,b:334}`.
- **`live_8788_masked_1600x900`:** `draws=18, band=286, zones=0, marks=0, ai={i:298,price:3547.7615,action:"OBSERVING_ZONE"}, positions=0, closed=13, lines=0, drawables=0, orderMarkers=0, activity=0, feed=0, sc_ai_rect={l:1105,t:371,r:1459,b:395}`, `chart_fallback={hiddenClass:false, text:"Không tải được dữ liệu nến: fetchChartObjects is not defined", rect:{l:611,t:367,r:989,b:408}}`.

### Mask Verification (Live `8788`)
- Executed `C:\Users\khoa phan\.orca\bots\trading-3\skills\trading-web-ops\mask_account.js` verbatim before capture: returned `"mask on, leftover=0"`.
- Secondary JS regex `/Exness-|MT5(Real|T|Demo)\d*|\d{5,}@/gi` returned `0` matches both after `350 ms` and immediately prior to `page.screenshot()`.
- Visual inspection of `superchart_live_8788_masked_1600x900.png` confirmed header chip shows `MT5 LIVE · [broker-server]` with **zero** login digits or broker server names anywhere on screen.

---

## 5. HTTP Probe Results (Ephemeral Server `http://127.0.0.1:35000`)

| Group | Request | Expected | Actual |
| --- | --- | --- | --- |
| Viewer GETs | `/`, `/api/health`, `/api/state`, `/api/candles`, `/api/chart/objects`, `/api/chart/activity?since_seq=0&limit=50`, `/api/chart/viewport`, `/api/control/status`, `/api/control/risk_limits`, `/api/control/audit`, `/api/systems`, `/api/journal`, `/api/evolution`, `/api/live/auto`, `/api/stream?once=1` | `200` | All **`200`** |
| Viewer GET | `/favicon.ico` | `204` | **`204`** |
| Only-View | `GET /api/state?symbol=XAUUSDc` | `403 viewer_read_only` | **`403 viewer_read_only`** |
| Only-View | `POST /api/{mode,config,auto,council/run,ask,paper/order,paper/close,live/arm,live/auto/arm}` | `403 viewer_read_only` | All **`403 viewer_read_only`** |
| Only-View | `{POST,PUT,PATCH,DELETE} /api/chart/objects` | `403 only_view_enforced` | All **`403 only_view_enforced`** |
| Control Plane | `POST /api/control/pause` (no `X-Control-Who`) | `400 who_required` | **`400 who_required`** |
| Control Plane | `POST /api/control/pause` (wrong `confirm`) | `403 confirmation_required` | **`403 confirmation_required`** |
| Control Plane | `POST /api/control/pause` (`Host: evil.example:35000`) | `403` loopback only | **`403 control plane answers loopback clients only`** |
| Control Plane | `POST /api/control/pause` (valid) | `200 PAUSED` | **`200 PAUSED`** |
| Control Plane | `POST /api/control/resume` (valid) | `200 RUNNING` | **`200 RUNNING`** |
| Control Plane | `POST /api/control/emergency_stop` (valid) | `200 EMERGENCY_STOP` | **`200 EMERGENCY_STOP`** |
| Control Plane | `POST /api/control/paper/order` during stop | Rejected | **`400 RISK_REJECTED: emergency_stop_and_circuit_breaker`** |
| Control Plane | `POST /api/control/emergency_release` (valid) | `200 RUNNING` | **`200 RUNNING`** |
| Control Plane | `GET /api/control/audit?limit=50` | `200`, redacted `confirm` | **`200`, `count=7`, `confirm_redacted=true`** |
| Bug 2 Repro | `GET /api/chart/activity?since_seq=undefined` | `400 invalid since_seq` | **`400 invalid since_seq`** |
| Lifecycle | `POST /api/control/council/run` (`source=demo`) | `202` async job | **`202`** (`job_598e8c6491`, 104 objects, 18 events) |
| Lifecycle | `POST /api/control/paper/order` (`BUY 0.01 @ 3600.0`) | `200 POSITION_OPEN` | **`200`** (`ord_5807898405ec`, ticket `10001`, `seq 19 ORDER_FILLED`) |
| Lifecycle | `POST /api/control/paper/close` | `200`, `open=0, closed=1` | **`200`** (`open=0, closed=1`, `seq 20 CLOSING_POSITION`) |

---

## 6. Automated Codebase Test Results

- **Full Suite:** `Ran 261 tests in 64.115s` — **`OK (skipped=2)`**, **`FAIL_LINES: 0`**.
  - Skipped (2, expected with `TRADING_WEB_LIVE_SMOKE` unset): `LiveSmokeTests.test_live_fcc_council_smoke`, `LiveSmokeTests.test_market_source_live_or_labelled_fallback`.
- **Node JS Syntax Checks:** `chart_model.js`, `superchart.js`, `app.js` → `JS_CHECK_EXIT=0,0,0` (syntactically valid; merge bugs BUG-1..3 are runtime reference/logic errors).
- **Per-Module Breakdown (261 total):**
  - `test_v320_edge`: 12 | `test_x10_upgrade`: 18 | `test_chart_model`: 2 | `test_chart_series`: 3
  - `test_phase6_control_plane`: 11 | `test_phase6_execution_engine`: 11 | `test_phase6_exits`: 11 | `test_phase6_failure_safety`: 9
  - `test_phase6_chart_analysis`: 6 | `test_phase6_freshness`: 4 | `test_phase6_loop_stages`: 7 | `test_phase6_performance`: 2
  - `test_phase6b_sync`: 1 | `test_phase7_activity`: 9
  - `test_phase4`: 30 | `test_phase4_chart_interaction`: 10 | `test_phase4_followup`: 24 | `test_phase5_execution`: 32
  - `test_phase2`: 20 | `test_phase3`: 15 | `test_trading_web`: 24 (incl. 2 skipped)

---

## 7. Exact Commands Run

```powershell
# Static JS checks
node --check trading_web/static/chart_model.js; node --check trading_web/static/superchart.js; node --check trading_web/static/app.js

# Full unittest suite (TRADING_WEB_LIVE_SMOKE unset; ephemeral port 0)
Remove-Item Env:TRADING_WEB_LIVE_SMOKE -ErrorAction SilentlyContinue
python -X utf8 -m unittest discover -s trading_web/tests -t . -v > .scratch\v320_full_suite.log 2>&1

# Ephemeral acceptance server (port 35000, PAPER, --source demo) + Playwright captures + read-only masked 8788 capture
python -X utf8 .scratch\run_acceptance_v320.py
```

Raw untracked outputs remain under `.scratch/` (`v320_full_suite.log`, `accept_v320_results.json`, `accept_v320_server.log`, `run_acceptance_v320.py`).
