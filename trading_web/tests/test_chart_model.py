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


if __name__ == "__main__":
    unittest.main()
