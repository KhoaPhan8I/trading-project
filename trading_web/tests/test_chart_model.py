"""Data -> chart mapping of the Superchart front-end model (trading_web/static/chart_model.js), run through Node.

Run:
    python -m unittest trading_web.tests.test_chart_model -v
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODEL = os.path.join(ROOT, "trading_web", "static", "chart_model.js")

SCRIPT = r"""
const m = require(process.argv[1]);
const t0 = 1700000000;
const c = { symbol: "XAUUSDc", bars: Array.from({ length: 50 }, (_, i) => ({ t: t0 + 300 * i, o: 1, h: 2, l: 0.5, c: 1.5, v: 1 })) };
const levels = { action: "BUY", side: "BUY", entry: 3597, sl: 3591, tp: 3609, lot: 0.02, confidence: 0.6, from: "COUNCIL", id: "d9" };
const st = {
  live_auto: { magic: 20261224 },
  positions: [{ id: "p1", symbol: "XAUUSDc", side: "BUY", lot: 0.01, entry: 3600, sl: 3594, tp: 3610, pnl: 1.5, opened_ts: t0 + 300 * 10 + 5, decision_id: "d1" }],
  account: { currency: "USD", live_positions: [
    { ticket: 1, symbol: "XAUUSDc", side: "SELL", lot: 0.02, entry: 3601, sl: 3605, tp: 3593, profit: -2, time: t0 + 300 * 20, magic: 20261224 },
    { ticket: 2, symbol: "XAUUSDc", side: "SELL", lot: 5, entry: 3601, sl: 3605, tp: 3593, profit: -2, time: t0 + 300 * 20, magic: 1 },
    { ticket: 3, symbol: "EURUSDc", side: "SELL", lot: 0.02, entry: 1.1, sl: 1.2, tp: 1.0, profit: -2, time: t0 + 300 * 20, magic: 20261224 },
  ], live_orders: [
    { symbol: "XAUUSDc", side: "BUY", type: 4, volume_current: 0.03, price_open: 3620, magic: 20261224 },
    { symbol: "XAUUSDc", side: "SELL", type: 3, volume_current: 0.03, price_open: 3580, magic: 99 },
  ] },
  closed_trades: [
    { symbol: "XAUUSDc", side: "SELL", lot: 0.02, entry: 3600, exit: 3595, pnl: 5, pnl_r: 1.1, opened_ts: t0 + 300 * 30, closed_ts: t0 + 300 * 33 + 10 },
    { symbol: "XAUUSDc", side: "BUY", lot: 0.01, entry: 3600, exit: 3598, pnl: -2, pnl_r: -0.9, opened_ts: t0 - 5000, closed_ts: t0 + 300 * 12 },
  ],
};
const last = c.bars[49].t + m.shift(c);
const plan = (lv) => m.plan(Object.assign({}, c, { levels: lv }), st);
console.log(JSON.stringify({
  lastCandle: m.candles(c).at(-1),
  lastBar: { time: last, open: 1, high: 2, low: 0.5, close: 1.5 },
  idx: [m.barIndexAt(c, t0), m.barIndexAt(c, t0 + 300 * 7 + 299), m.barIndexAt(c, t0 + 300 * 8), m.barIndexAt(c, t0 - 1), m.barIndexAt(c, t0 + 300 * 999)],
  poss: m.positions(c, st).map((p) => p.id + " " + p.source + " " + p.side + " " + p.lot),
  orders: m.pendingOrders(c, st).map((o) => o.side + " " + o.kind + " " + o.lot + "@" + o.price),
  plan: plan(levels),
  planVeto: plan(Object.assign({}, levels, { id: "d8", veto: true })),
  planTraded: plan(Object.assign({}, levels, { id: "d1" })),
  marks: m.tradeMarkers(c, st).map((k) => (49 + (k.time - last) / 300) + " " + k.position + " " + k.shape + " " + k.text),
  ai: [
    m.aiCursor(c, { viewport: { symbol: "XAUUSDc", timeframe: "M5", ai_cursor: { t: t0 + 300 * 3 + 5, price: 3600, action: "CALCULATING_ENTRY", label: "Entry", updated_at: "x" } } }),
    m.aiCursor(c, { viewport: { ai_cursor: { t: null, price: 3600, action: "OBSERVING_ZONE", label: "L" } } }),
    m.aiCursor(c, { viewport: { symbol: "XAUUSDc", timeframe: "M5", ai_cursor: { t: t0 - 100, price: 3600 } } }),
    m.aiCursor(c, { viewport: { ai_cursor: { t: t0, price: null } } }),
    m.aiCursor(c, {}),
  ],
  aiText: [m.aiCursorText({ action: "CALCULATING_ENTRY", label: "Entry" }), m.aiCursorText(null)],
}));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ChartModelTests(unittest.TestCase):
    def test_mapping(self):
        proc = subprocess.run(["node", "-e", SCRIPT, MODEL], capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["lastCandle"], out["lastBar"])
        self.assertEqual(out["idx"], [0, 7, 8, None, 49])
        self.assertEqual(out["poss"], ["paper:p1 PAPER BUY 0.01", "live:1 LIVE SELL 0.02"])
        self.assertEqual(out["orders"], ["BUY BUY STOP 0.03@3620"])
        self.assertEqual((out["plan"]["side"], out["plan"]["entry"], out["plan"]["sl"], out["plan"]["tp"]), ("BUY", 3597, 3591, 3609))
        self.assertIsNone(out["planVeto"])
        self.assertIsNone(out["planTraded"])
        self.assertEqual(out["marks"], ["12 inBar circle -0.90R", "30 aboveBar arrowDown BÁN 0.02", "33 inBar circle +1.10R"])
        ai = out["ai"]
        self.assertEqual((ai[0]["i"], ai[0]["price"], ai[0]["action"], ai[0]["symbol"], ai[0]["timeframe"]), (3, 3600, "CALCULATING_ENTRY", "XAUUSDc", "M5"))
        self.assertEqual((ai[1]["i"], ai[1]["price"]), (49, 3600))
        self.assertEqual(ai[2:], [None, None, None])
        self.assertEqual(out["aiText"], ["AI · CALCULATING_ENTRY · Entry", ""])

    def test_phase7_cursor_activity_and_registry_drawables(self):
        script = r"""
const m = require(process.argv[1]);
const t0 = 1700000000;
const c = { symbol: "XAUUSDc", bars: Array.from({ length: 50 }, (_, i) => ({ t: t0 + 300 * i, o: 1, h: 2, l: 0.5, c: 1.5, v: 1 })) };
const vp = { viewport: { symbol: "XAUUSDc" }, ai_cursor: { t: t0 + 300 * 12 + 5, price: 3600.5, action: "ORDER_FILLED", label: "Filled BUY", stage: "EXECUTE", confidence: 0.72, symbol: "XAUUSDc", timeframe: "M5" } };
const anchor = m.cursorAnchor(c, vp);
const shifted = t0 + 300 * 12 + m.shift(c);
const objs = [
  { id: "o1", kind: "order_block", symbol: "XAUUSDc", timeframe: "M5", coords: { t0: t0 + 300, t1: t0 + 900, p0: 3602, p1: 3598, price: 3600 }, state: "active", bias: "BULLISH", label: "Bull OB", probability: 0.72 },
  { id: "o2", kind: "fvg", symbol: "BTCUSDc", timeframe: "M5", coords: { p0: 1, p1: 2 } },
  { id: "mk1", kind: "order_marker", symbol: "XAUUSDc", timeframe: "M5", coords: { t0: t0 + 300 * 10, p0: 3594, p1: 3610, price: 3600 }, state: "active", label: "Filled BUY 0.01 @ 3600 (LIVE)", meta: { ticket: 77, side: "BUY", entry: 3600, sl: 3594, tp: 3610, lot: 0.01, status: "filled", magic: 20261224, live: true } },
  { id: "mk2", kind: "order_marker", symbol: "XAUUSDc", timeframe: "M5", coords: { t0: t0 + 300 * 11, price: 3601 }, state: "active", label: "Other EA", meta: { ticket: 78, side: "SELL", entry: 3601, magic: 1, live: true, status: "filled" } },
  { id: "mk3", kind: "order_marker", symbol: "XAUUSDc", timeframe: "M5", coords: { t0: t0 + 300 * 12, price: 3603 }, state: "consumed", label: "Closed LIVE", meta: { ticket: 79, side: "BUY", entry: 3603, sl: 3597, tp: 3615, lot: 0.02, status: "closed", magic: 20261224, live: true, pnl: 4.2 } },
];
const st = { live_auto: { magic: 20261224 } };
let feed = m.activityMerge(null, { events: [{ seq: 3, type: "B" }, { seq: 1, type: "A" }, { seq: 2, type: "A2" }] });
feed = m.activityMerge(feed, { events: [{ seq: 2, type: "DUP" }, { seq: 4, type: "C" }, { seq: 5, type: "D" }] });
feed = m.activityMerge(feed, { events: [{ seq: 5, type: "DUP2" }, { seq: 6, type: "E" }] });
const big = m.activityMerge(feed, { events: Array.from({ length: 120 }, (_, i) => ({ seq: 6 + i + 1 })) });
console.log(JSON.stringify({
  anchor: anchor && { idx: anchor.idx, time: anchor.time, shifted, price: anchor.price, action: anchor.action, stage: anchor.stage, conf: anchor.confidence, t: anchor.t },
  clamped: m.cursorAnchor(c, { ai_cursor: { t: t0 + 99999, price: 1, action: "X" } }).idx,
  before: m.cursorAnchor(c, { ai_cursor: { t: t0 - 1, price: 1 } }),
  none: m.cursorAnchor(c, {}) === null && m.cursorAnchor(c, null) === null,
  feed: feed.items.map((e) => e.seq + ":" + e.type).join(","),
  lastSeq: feed.lastSeq,
  bigLen: big.items.length,
  bigLast: big.lastSeq,
  path: m.activityDeltaPath(7),
  draw: m.registryDrawables(c, objs).map((d) => d.id + ":" + d.low + "-" + d.high + ":" + d.price),
  mk: m.orderMarkers(c, objs, st).map((k) => k.id + ":" + k.status + ":" + k.entry + ":" + k.sl + ":" + k.tp + ":" + k.ticket),
  mkOtherMagic: m.orderMarkers(c, objs, { live_auto: { magic: 99 } }).map((k) => k.ticket),
}));
"""
        proc = subprocess.run(["node", "-e", script, MODEL], capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["anchor"]["idx"], 12)
        self.assertEqual(out["anchor"]["time"], out["anchor"]["shifted"])
        self.assertEqual((out["anchor"]["price"], out["anchor"]["action"], out["anchor"]["stage"]), (3600.5, "ORDER_FILLED", "EXECUTE"))
        self.assertAlmostEqual(out["anchor"]["conf"], 0.72)
        self.assertEqual(out["anchor"]["t"], 1700003605)
        self.assertEqual(out["clamped"], 49)
        self.assertIsNone(out["before"])
        self.assertTrue(out["none"])
        self.assertEqual(out["feed"], "1:A,2:A2,3:B,4:C,5:D,6:E")
        self.assertEqual(out["lastSeq"], 6)
        self.assertEqual((out["bigLen"], out["bigLast"]), (80, 126))
        self.assertEqual(out["path"], "/api/chart/activity?since_seq=7&limit=200")
        self.assertEqual(out["draw"], ["o1:3598-3602:3600"])
        self.assertEqual(out["mk"], ["mk1:filled:3600:3594:3610:77", "mk3:closed:3603:3597:3615:79"])
        self.assertEqual(out["mkOtherMagic"], [])


if __name__ == "__main__":
    unittest.main()
