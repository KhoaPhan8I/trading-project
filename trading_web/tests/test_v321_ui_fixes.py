"""Regression tests for SuperChart AGI v3.2.1 UI merge fixes and order marker backfill.

Covers:
- JS syntax checks + static guards for BUG-1 (fetchChartObjects), BUG-2 (S.activitySeq),
  Minor-1 (redundant fetchCandles in fetchViewport), Minor-2 (merged activity panel),
  Minor-3 (footer v3.2.1 + dynamic version binding).
- Node vm execution of real chart_model.js + superchart.js proving:
  - BUG-3: empty ctx.objects = [] does not short-circuit ctx.registry.objects order_markers
    (magic 20261224 rendered; magic 0 ignored).
  - BUG-4: renderStatus outputs LIVE AUTO · ĐÃ ARM / LIVE · CHƯA ARM / LIVE · READ-ONLY
    from st.safety.live_execution_enabled.
  - BUG-5: renderStatus outputs USC (never USD) for XAUUSDc when performance.currency is "".
  - SuperChart.stats().feed > 0 and SuperChart.stats().activity > 0 with priced activity items.
- Python unit tests:
  - APP_VERSION == "3.2.1".
  - live_auto.compute_perf_summary & TradingWebApp.live_auto_status currency resolution.
  - TradingWebApp.reconcile_live_order_markers() startup/reconcile backfill for open & closed
    magic 20261224 trades, strictly ignoring magic 0 and idempotent on repeat calls.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from trading_web import live_auto
from trading_web.app import APP_VERSION, TradingWebApp, load_config
from trading_web.tests.test_phase4 import LiveAutoBase, MAGIC

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATIC = os.path.join(ROOT, "trading_web", "static")
CHART_MODEL = os.path.join(STATIC, "chart_model.js")
SUPERCHART = os.path.join(STATIC, "superchart.js")
APP_JS = os.path.join(STATIC, "app.js")
INDEX_HTML = os.path.join(STATIC, "index.html")
STYLES_CSS = os.path.join(STATIC, "styles.css")

NODE_BEHAVIOR_SCRIPT = r"""
const fs = require("fs");
const vm = require("vm");

const modelPath = process.argv[1];
const scPath = process.argv[2];

function makeClassList() {
  const s = new Set();
  return {
    add: (...ks) => ks.forEach((k) => s.add(k)),
    remove: (...ks) => ks.forEach((k) => s.delete(k)),
    toggle: (k, force) => {
      if (force === undefined) { if (s.has(k)) { s.delete(k); return false; } s.add(k); return true; }
      if (force) s.add(k); else s.delete(k);
      return !!force;
    },
    contains: (k) => s.has(k),
  };
}
const els = new Map();
function makeEl(id) {
  return {
    id, innerHTML: "", textContent: "", className: "",
    style: {}, clientWidth: 1200, clientHeight: 800, offsetWidth: 240, offsetHeight: 28,
    classList: makeClassList(),
    getBoundingClientRect: () => ({ left: 8, top: 52, right: 696, bottom: 120, width: 688, height: 68 }),
    querySelectorAll: () => [],
  };
}
function getEl(id) {
  if (!els.has(id)) els.set(id, makeEl(id));
  return els.get(id);
}

const mkPane = () => ({
  setStretchFactor() {},
  getHTMLElement: () => ({ getBoundingClientRect: () => ({ left: 0, top: 46, right: 1600, bottom: 580, width: 1600, height: 534 }) }),
});
const panes = [mkPane(), mkPane(), mkPane()];
const mkSeries = () => ({
  setData() {}, update() {}, applyOptions() {}, attachPrimitive() {},
  createPriceLine(o) { return o; }, removePriceLine() {},
  priceScale: () => ({ applyOptions() {} }),
  priceToCoordinate: () => 200,
});
const lwcStub = {
  CrosshairMode: { Normal: 0 },
  LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
  CandlestickSeries: "Candlestick",
  LineSeries: "Line",
  HistogramSeries: "Histogram",
  createSeriesMarkers: () => ({ setMarkers() {} }),
  createChart: () => ({
    addSeries: () => mkSeries(),
    panes: () => panes,
    subscribeCrosshairMove() {},
    timeScale: () => ({
      getVisibleLogicalRange: () => ({ from: 0, to: 49 }),
      setVisibleLogicalRange() {},
      logicalToCoordinate: (i) => 100 + i * 5,
      timeToCoordinate: () => 400,
      width: () => 1500,
    }),
    priceScale: () => ({ width: () => 72, applyOptions() {} }),
    applyOptions() {},
  }),
};

const sandbox = {
  console,
  Math, Date, Number, String, Array, Object, Boolean, RegExp, Set, Map, JSON, isFinite, isNaN, parseFloat, parseInt,
  ChartModel: require(modelPath),
  LightweightCharts: lwcStub,
  document: { getElementById: getEl },
  ResizeObserver: class { observe() {} },
  requestAnimationFrame: () => 0,
  getComputedStyle: () => ({ display: "block", visibility: "visible" }),
  innerWidth: 1600,
  innerHeight: 900,
};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;
vm.runInNewContext(fs.readFileSync(scPath, "utf8"), sandbox, { filename: "superchart.js" });

const SC = sandbox.SuperChart;
SC.init({ price: (v, d) => Number(v).toFixed(d || 2), num: (v) => Number(v), fmtTime: () => "12:00:00", ageStr: () => "1s", mono: "monospace" });

const t0 = 1790000000;
const bars = Array.from({ length: 50 }, (_, i) => ({ t: t0 + i * 300, o: 3600, h: 3602, l: 3598, c: 3600.5, v: 100 }));
const candles = { symbol: "XAUUSDc", timeframe: "M5", digits: 3, bars, indicators: { ema20: bars.map(() => 3600), ema50: bars.map(() => 3599), atr14_series: bars.map(() => 2), rsi14_series: bars.map(() => 50), ema20_last: 3600, ema50_last: 3599, atr14: 2, adx14: 25, rsi14: 50, trend: "TREND_UP" }, structure: {} };

const regObjs = [
  { id: "mk_own", kind: "order_marker", symbol: "XAUUSDc", timeframe: "M5", state: "consumed", coords: { t0: t0 + 300, t1: t0 + 600, p0: 3594, p1: 3612, price: 3600 }, meta: { ticket: 90020261, side: "BUY", lot: 0.15, entry: 3600, sl: 3594, tp: 3612, status: "closed", magic: 20261224, live: true, pnl: 85.5 } },
  { id: "mk_other", kind: "order_marker", symbol: "XAUUSDc", timeframe: "M5", state: "active", coords: { t0: t0 + 300, price: 3595 }, meta: { ticket: 90000001, side: "SELL", lot: 1.0, entry: 3595, status: "filled", magic: 0, live: true } },
];
const actItems = [
  { seq: 1, type: "OBSERVING_ZONE", symbol: "XAUUSDc", timeframe: "M5", label: "Watch SSL", t: t0 + 600, price: 3599.5, bias: "BULLISH", created_at: "2026-12-30T04:00:00+00:00" },
  { seq: 2, type: "ORDER_FILLED", symbol: "XAUUSDc", timeframe: "M5", label: "Filled BUY", t: t0 + 900, price: 3600.0, bias: "BULLISH", created_at: "2026-12-30T04:05:00+00:00" },
];

// Case 1: armed LIVE with nested safety.live_execution_enabled=true and empty performance.currency
SC.render({
  c: candles,
  state: {
    mode: "LIVE",
    watched: { symbol: "XAUUSDc", timeframe: "M5" },
    safety: { live_execution_enabled: true, live_auto_magic: 20261224 },
    account: { currency: "USD" },
    live_auto: { armed: true, magic: 20261224, circuit_breaker: { open: false }, performance: { total_pnl: 157.7, total_pnl_r: 3.77, currency: "", winrate: 0.625, today_trades: 8, consecutive_losses: 1 }, risk_gates: { max_daily_trades: 25, max_consecutive_losses: 4 } },
    positions: [], closed_trades: [], council: { history: [] }, evolution: { generation: 0 },
  },
  layers: {},
  objects: [],  // BUG-3: empty [] must NOT short-circuit registry.objects
  registry: { objects: regObjs, events: actItems, latest_seq: 2 },
  activity: { items: actItems, events: actItems, lastSeq: 2 },
  viewport: { viewport: { symbol: "XAUUSDc", timeframe: "M5", ai_cursor: { t: t0 + 900, price: 3600, action: "ORDER_FILLED", label: "Filled BUY", stage: "EXECUTE" } } },
});
const armedStatus = getEl("sc-status").innerHTML;
const feedHtml = getEl("sc-feed").innerHTML;
const stats = SC.stats();

// Case 2: enabled but disarmed -> LIVE · CHƯA ARM
SC.render({
  state: {
    mode: "LIVE",
    watched: { symbol: "XAUUSDc", timeframe: "M5" },
    safety: { live_execution_enabled: true, live_auto_magic: 20261224 },
    account: { currency: "USD" },
    live_auto: { armed: false, magic: 20261224, circuit_breaker: { open: false }, performance: { total_pnl: 10, currency: "" }, risk_gates: {} },
    positions: [], closed_trades: [], council: { history: [] }, evolution: { generation: 0 },
  },
});
const disarmedStatus = getEl("sc-status").innerHTML;

// Case 3: live_execution_enabled=false -> LIVE · READ-ONLY
SC.render({
  state: {
    mode: "LIVE",
    watched: { symbol: "XAUUSDc", timeframe: "M5" },
    safety: { live_execution_enabled: false, live_auto_magic: 20261224 },
    account: { currency: "USD" },
    live_auto: { armed: false, magic: 20261224, circuit_breaker: { open: false }, performance: { total_pnl: 0, currency: "" }, risk_gates: {} },
    positions: [], closed_trades: [], council: { history: [] }, evolution: { generation: 0 },
  },
});
const readonlyStatus = getEl("sc-status").innerHTML;

console.log(JSON.stringify({ stats, armedStatus, disarmedStatus, readonlyStatus, feedHtml }));
"""


class V321StaticAndJsTests(unittest.TestCase):
    def test_js_syntax_and_static_regression_guards(self):
        if shutil.which("node"):
            for path in (CHART_MODEL, SUPERCHART, APP_JS):
                proc = subprocess.run(["node", "--check", path], capture_output=True, encoding="utf-8", timeout=30)
                self.assertEqual(proc.returncode, 0, f"{path}: {proc.stderr}")

        app_js = open(APP_JS, encoding="utf-8").read()
        index_html = open(INDEX_HTML, encoding="utf-8").read()
        styles_css = open(STYLES_CSS, encoding="utf-8").read()

        # BUG-1 & BUG-2
        self.assertNotIn("fetchChartObjects(", app_js)
        self.assertNotIn("S.activitySeq", app_js)
        self.assertIn("Promise.allSettled([fetchViewport(), fetchRegistry(), fetchActivity(), fetchControl()])", app_js)
        # Minor-1
        self.assertIn("const wsChanged =", app_js)
        # Minor-2
        self.assertIn("sc-activity-merged", index_html)
        self.assertIn(".sc-activity.sc-activity-merged { display: none; }", styles_css)
        # Minor-3
        self.assertIn('id="footer-version">v3.2.1</span>', index_html)
        self.assertNotIn("v2.1.0", index_html)
        self.assertIn('$("footer-version")', app_js)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_superchart_order_markers_status_currency_and_feed_stats(self):
        proc = subprocess.run(
            ["node", "-e", NODE_BEHAVIOR_SCRIPT, CHART_MODEL, SUPERCHART],
            capture_output=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        stats = out["stats"]
        self.assertEqual(stats["orderMarkers"], 1, f"expected only magic 20261224 marker, got {stats}")
        self.assertEqual(stats["feed"], 2)
        self.assertEqual(stats["activity"], 2)
        self.assertIn("Watch SSL", out["feedHtml"])
        self.assertIn("Filled BUY", out["feedHtml"])

        self.assertIn("LIVE AUTO · ĐÃ ARM", out["armedStatus"])
        self.assertNotIn("LIVE · READ-ONLY", out["armedStatus"])
        self.assertIn("USC", out["armedStatus"])
        self.assertNotIn("USD", out["armedStatus"])

        self.assertIn("LIVE · CHƯA ARM", out["disarmedStatus"])
        self.assertIn("LIVE · READ-ONLY", out["readonlyStatus"])


class V321BackendTests(LiveAutoBase):
    enable_live = True
    scenario = "buy_approve"

    def test_version_and_live_currency_resolution(self):
        self.assertEqual(APP_VERSION, "3.2.1")
        # Pure helper: XAUUSDc with empty currency -> USC
        s_usc = live_auto.compute_perf_summary({"closed": [{"symbol": "XAUUSDc", "pnl": 15.0, "pnl_r": 0.5, "outcome": "WIN"}]})
        self.assertEqual(s_usc["currency"], "USC")
        # Explicit currency always wins
        s_eur = live_auto.compute_perf_summary({"currency": "EUR", "closed": [{"symbol": "XAUUSDc", "pnl": 15.0, "pnl_r": 0.5, "outcome": "WIN"}]})
        self.assertEqual(s_eur["currency"], "EUR")
        # App live_auto_status reports USC for XAUUSDc when broker snapshot has no currency
        cfg = load_config(profile="xauusd_x10_live")
        app = self.make_app(cfg=cfg)
        try:
            st = app.live_auto_status()
            self.assertEqual(st["performance"]["currency"], "USC")
        finally:
            app.shutdown()

    def test_reconcile_live_order_markers_backfills_magic_20261224_and_skips_magic_0(self):
        with tempfile.TemporaryDirectory(prefix="tw_v321_mk_") as td:
            perf_data = {
                "currency": "",
                "open": [
                    {"ticket": 8801, "symbol": "XAUUSDc", "timeframe": "M5", "side": "BUY", "lot": 0.15,
                     "entry": 3600.0, "sl": 3594.0, "tp": 3612.0, "magic": MAGIC, "opened_ts": 1790000300.0, "seen_open": True},
                    {"ticket": 8802, "symbol": "XAUUSDc", "timeframe": "M5", "side": "SELL", "lot": 1.0,
                     "entry": 3590.0, "sl": 3600.0, "tp": 3580.0, "magic": 0, "opened_ts": 1790000300.0, "seen_open": True},
                ],
                "closed": [
                    {"ticket": 8803, "symbol": "XAUUSDc", "timeframe": "M5", "side": "BUY", "lot": 0.19,
                     "entry": 3598.5, "exit": 3604.2, "sl": 3593.0, "tp": 3610.0, "pnl": 85.5,
                     "exit_reason": "TP_HIT", "magic": MAGIC, "opened_ts": 1790000000.0, "closed_ts": 1790000600.0},
                    {"ticket": 8804, "symbol": "XAUUSDc", "timeframe": "M5", "side": "BUY", "lot": 0.50,
                     "entry": 3599.0, "exit": 3595.0, "sl": 3595.0, "tp": 3610.0, "pnl": -200.0,
                     "exit_reason": "SL_HIT", "magic": 0, "opened_ts": 1790000000.0, "closed_ts": 1790000600.0},
                ],
                "day": {"date": "2026-12-30", "trades": 1, "realized_pnl": 85.5, "consecutive_losses": 0, "errors": 0},
            }
            with open(os.path.join(td, "live_performance.json"), "w", encoding="utf-8") as fh:
                json.dump(perf_data, fh)

            cfg = load_config()
            app = TradingWebApp(cfg, state_dir=td, start_scheduler=False)
            try:
                objs = app.chart_registry.list_objects(kind="order_marker")
                tickets = sorted(int(o["meta"]["ticket"]) for o in objs)
                self.assertEqual(tickets, [8801, 8803], f"expected only magic {MAGIC} tickets, got {tickets}")
                by_t = {int(o["meta"]["ticket"]): o for o in objs}
                self.assertEqual((by_t[8801]["state"], by_t[8801]["meta"]["status"]), ("active", "filled"))
                self.assertEqual((by_t[8803]["state"], by_t[8803]["meta"]["status"], by_t[8803]["meta"]["pnl"]),
                                 ("consumed", "closed", 85.5))
                # Idempotent: calling again creates/updates 0 markers
                self.assertEqual(app.reconcile_live_order_markers(), 0)
            finally:
                app.shutdown()


if __name__ == "__main__":
    unittest.main()
