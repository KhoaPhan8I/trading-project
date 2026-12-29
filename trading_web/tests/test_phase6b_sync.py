"""Phase 6b D8 — Agent State <-> Visual Engine sync test.

The real backend registry (:class:`trading_web.chart_registry.ChartObjectRegistry`) is fed create / update /
delete / cancel for every object kind the backend accepts across two workspaces (symbol + timeframe). After
every registry mutation the registry's list (what ``GET /api/chart/objects`` serves) is passed into the page
model (``trading_web/static/chart_model.js``, the same functions the Superchart render path calls) and the
drawn set is compared with the registry set by id, type, layer and coordinates. Any disagreement — an object
drawn twice, an object missing, a stale drawable after delete/cancel, or coordinates that drifted — fails.

Run:
    python -m unittest trading_web.tests.test_phase6b_sync -v
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from trading_web.chart_registry import VALID_KINDS, ZONE_KINDS, TERMINAL_STATES, ChartObjectRegistry  # noqa: E402

MODEL = os.path.join(ROOT, "trading_web", "static", "chart_model.js")

# The page-side mapping: registry list -> the drawables the chart draws, plus the slices the renderer
# consumes (boxes on the candle primitive, markers on the candle series, axis tags, entry-plan boxes).
# ``cases[].broken`` is the deliberately broken model used by test_broken_model_is_caught: it drops the
# terminal objects' flag (so a cancelled object would still be drawn) and duplicates the first drawable.
SCRIPT = r"""
const m = require(process.argv[1]);
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
const out = {};
input.cases.forEach((c) => {
  let drawables = m.registryDrawables(c.c, c.objects);
  if (c.broken === "stale") drawables = drawables.map((d) => Object.assign({}, d, { terminal: false, state: "active" }));
  if (c.broken === "duplicate") drawables = drawables.concat(drawables.slice(0, 1));
  if (c.broken === "ignore-updates") drawables = drawables.map((d) => Object.assign({}, d, { coords: JSON.parse(c.staleCoords || "{}")[d.id] || d.coords }));
  const boxes = m.registryBoxes(c.c, drawables);
  const marks = m.registryMarkers(c.c, drawables);
  const tags = m.registryTags(c.c, drawables);
  const plans = m.registryPlans(c.c, drawables);
  const noZones = m.registryBoxes(c.c, drawables, { zones: false });
  const orderMarkers = m.orderMarkers(c.c, c.objects, { live_auto: { magic: 20261224 } });
  out[c.key] = { drawables, boxes, marks, tags, plans, noZones, orderMarkers };
});
out.layerMap = m.REGISTRY_LAYER;
process.stdout.write(JSON.stringify(out));
"""


def _bars(n, t0):
    return [{"t": t0 + 300 * i, "o": 100 + i, "h": 101 + i, "l": 99 + i, "c": 100.5 + i, "v": 10} for i in range(n)]


class SyncHarness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="phase6b_sync_")
        cls.reg = ChartObjectRegistry(cls.tmp, filename="chart_objects.json", clock=lambda: 1_700_000_000.0)
        cls.t0 = 1_700_000_000
        cls.tf = 300
        cls.workspaces = {
            ("XAUUSDc", "M5"): {"c": {"symbol": "XAUUSDc", "timeframe": "M5", "bars": _bars(80, cls.t0)}},
            ("EURUSDc", "M15"): {"c": {"symbol": "EURUSDc", "timeframe": "M15", "bars": _bars(80, cls.t0)}},
        }

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _page(self, broken=None, stale_coords=None):
        """Every workspace's registry list fed through the page model in one Node call."""
        cases = []
        for (sym, tf), ws in self.workspaces.items():
            objs = self.reg.list_objects(symbol=sym, timeframe=tf)
            case = {"key": f"{sym}|{tf}", "c": ws["c"], "objects": objs}
            if broken:
                case["broken"] = broken
            if stale_coords is not None:
                case["staleCoords"] = json.dumps(stale_coords)
            cases.append(case)
        proc = subprocess.run(["node", "-e", SCRIPT, MODEL], input=json.dumps({"cases": cases}),
                              capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        parsed = json.loads(proc.stdout)
        self.layer_map = parsed["layerMap"]
        parsed.pop("layerMap", None)
        return parsed

    def _assert_sync(self, registry_objs, drawn, c):
        """Invariant: what the chart draws equals the registry of this workspace, by id, type, layer, coords."""
        reg_by_id = {o["id"]: o for o in registry_objs}
        # order_marker kind is drawn only by orderMarkers(); the rest by registryDrawables().
        non_order = {o["id"] for o in registry_objs if o["kind"] != "order_marker"}
        self.assertEqual({d["id"] for d in drawn["drawables"]}, non_order, "drawables differ from the non-order registry set")
        all_ids = [d["id"] for d in drawn["drawables"]] + [k["id"] for k in drawn["orderMarkers"]]
        self.assertEqual(len(all_ids), len(set(all_ids)), f"object drawn twice: {all_ids}")
        self.assertEqual(set(all_ids), set(reg_by_id), "drawn set differs from the registry set")
        for d in drawn["drawables"]:
            o = reg_by_id[d["id"]]
            self.assertEqual((d["kind"], d["layer"], d["symbol"]), (o["kind"], self.layer_map[o["kind"]], o["symbol"]))
            self.assertEqual(o["symbol"], c["symbol"])
            self.assertEqual(o["timeframe"], c["timeframe"])
            # The page converts registry times to the chart's local time base; prices are untouched.
            for k in ("p0", "p1", "price"):
                self.assertEqual(d["coords"][k], o["coords"][k], f"{d['id']} {k}")
            # Every registry object of this workspace is drawn by this workspace and no other one.
        # Terminal objects (registry state mitigated/expired/cancelled/consumed): the registry keeps them
        # listed but the chart must not draw any geometry for them. The check is against the backend state,
        # not the page's own flag, so a model that forgets to propagate `terminal` fails here.
        dead = {o["id"] for o in registry_objs if o["state"] in TERMINAL_STATES}
        for p in drawn["plans"]:
            self.assertNotIn(p["id"], dead, "a terminal object still draws an entry-plan box")
        for t in drawn["tags"]:
            self.assertNotIn(t["id"], dead, "a terminal object still draws an axis tag")
        for b in drawn["boxes"]:
            self.assertNotIn(b["id"], dead, "a terminal object still draws a zone box")
        for m in drawn["marks"]:
            if not m.get("terminal"):
                self.assertNotIn(m["id"], dead, "a terminal object still draws a live marker")
        # The renderer consumes exactly these slices:
        live = [d for d in drawn["drawables"] if not d["terminal"]]
        want_boxes = {d["id"] for d in live if d["kind"] in ZONE_KINDS
                      and d["coords"]["p0"] is not None and d["coords"]["p1"] is not None
                      and d["coords"]["p1"] > d["coords"]["p0"]}
        self.assertEqual({b["id"] for b in drawn["boxes"]}, want_boxes, "zone boxes differ from the registry")
        want_plans = {d["id"] for d in live if d["kind"] == "entry_plan"
                      and (d["coords"]["price"] if d["coords"]["price"] is not None else d["coords"]["p1"]) is not None}
        self.assertEqual({p["id"] for p in drawn["plans"]}, want_plans, "entry plans differ from the registry")
        want_tags = {d["id"] for d in live if d["kind"] in ("horizontal_line", "entry_plan")
                     and (d["coords"]["price"] if d["kind"] == "entry_plan" else
                          (d["coords"]["price"] if d["coords"]["price"] is not None else d["coords"]["p0"])) is not None}
        self.assertEqual({t["id"] for t in drawn["tags"]}, want_tags, "tags differ from the registry")
        want_marks = {d["id"] for d in drawn["marks"] if not d["terminal"]}
        # registryMarkers is the only marker source here (tradeMarkers/activity are not in this harness),
        # so the marker set is the terminal-flagged subset of the live non-zone, non-order_marker drawables.
        # order_marker objects are drawn by orderMarkers() (Phase 7), never by registryMarkers().
        expect_marks = {d["id"] for d in live if d["kind"] not in ZONE_KINDS and d["kind"] != "order_marker"}
        for d in live:
            if d["kind"] in ZONE_KINDS:
                continue
            p = d["coords"]["price"] if d["coords"]["price"] is not None else (
                d["coords"]["p1"] if d["coords"]["p1"] is not None else d["coords"]["p0"])
            t = (d["times"]["t0"] if d["kind"] == "bos_choch" and d["times"] and d["times"]["t0"] is not None
                 else (d["times"]["t1"] if d["times"] and d["times"]["t1"] is not None
                       else (d["times"]["t0"] if d["times"] else None)))
            if p is None or t is None:
                expect_marks.discard(d["id"])
        self.assertEqual(want_marks, expect_marks, "markers differ from the registry")
        # LIVE order markers are drawn by orderMarkers() (one per magic/order_marker object), and the
        # integration of both single-source renderers represents every live registry object exactly once.
        want_orders = {o["id"] for o in registry_objs
                       if o["kind"] == "order_marker" and o["state"] not in TERMINAL_STATES}
        self.assertEqual({k["id"] for k in drawn["orderMarkers"]}, want_orders, "order markers differ from the registry")
        represented = ({b["id"] for b in drawn["boxes"]} | {p["id"] for p in drawn["plans"]}
                       | {t["id"] for t in drawn["tags"]} | want_marks | want_orders)
        want_live = {o["id"] for o in registry_objs if o["state"] not in TERMINAL_STATES}
        self.assertEqual(represented, want_live, "some registry object has no drawn representation")
        self.assertEqual(drawn["noZones"], [], "hiding the zones layer still draws zone boxes")

    def _check_all(self, view):
        for (sym, tf), ws in self.workspaces.items():
            self._assert_sync(self.reg.list_objects(symbol=sym, timeframe=tf), view[f"{sym}|{tf}"], ws["c"])

    def test_drawn_set_follows_registry_through_create_update_delete(self):
        # Every kind the backend registry accepts, spread across the two workspaces.
        specs = []
        for i, kind in enumerate(VALID_KINDS):
            ws = ("XAUUSDc", "M5") if i % 2 == 0 else ("EURUSDc", "M15")
            q = {"t0": self.t0 + self.tf * (5 + i), "t1": self.t0 + self.tf * (10 + i),
                 "p0": 100.0 + i, "p1": 102.0 + i, "price": None}
            if kind not in ZONE_KINDS:
                q = {"t0": self.t0 + self.tf * (5 + i), "t1": None, "p0": None, "p1": 101.5 + i, "price": 101.5 + i}
            spec = {"id": f"o_{kind}", "kind": kind, "symbol": ws[0], "timeframe": ws[1],
                    "coords": q, "label": f"L {kind}", "bias": "BULLISH" if i % 2 else "BEARISH"}
            if kind == "order_marker":
                spec["meta"] = {"magic": 20261224, "ticket": 1, "side": "BUY", "lot": 0.15, "status": "filled"}
            specs.append(spec)
        for s in specs:
            self.reg.upsert(s)

        # 1) created: the page draws exactly the registry's set per workspace.
        view = self._page()
        self._check_all(view)
        self.assertEqual(sum(len(view[k]["drawables"]) + len(view[k]["orderMarkers"]) for k in view), len(VALID_KINDS))

        # 2) updated: move one zone and relabel one marker; the drawn coords follow the registry.
        z = next(s for s in specs if s["id"] == "o_price_zone")
        upd = self.reg.update("o_price_zone", {"coords": {"t0": z["coords"]["t0"], "t1": z["coords"]["t1"],
                                                         "p0": 90.5, "p1": 95.25}, "label": "zone moved"})
        self.reg.update("o_signal_marker", {"label": "SIGNAL moved", "coords": {
            "t0": self.t0 + self.tf * 22, "p1": 88.125, "price": 88.125}})
        view = self._page()
        drawn_zone = next(d for d in view["XAUUSDc|M5"]["drawables"] if d["id"] == "o_price_zone")
        self.assertEqual((drawn_zone["coords"]["p0"], drawn_zone["coords"]["p1"], drawn_zone["label"]),
                         (upd["coords"]["p0"], upd["coords"]["p1"], "zone moved"))
        self.assertEqual(drawn_zone["coords"]["p0"], 90.5)
        box = next(b for b in view["XAUUSDc|M5"]["boxes"] if b["id"] == "o_price_zone")
        self.assertEqual((box["top"], box["bottom"]), (95.25, 90.5))
        self.assertEqual(next(d for d in view["XAUUSDc|M5"]["drawables"] if d["id"] == "o_signal_marker")["label"],
                         "SIGNAL moved")
        self._check_all(view)

        # 3) deleted: the deleted objects are drawn by neither workspace; the rest still equals the registry.
        self.assertTrue(self.reg.delete("o_fvg"))
        self.assertTrue(self.reg.delete("o_bias_marker"))
        view = self._page()
        all_ids = {d["id"] for k in view for d in view[k]["drawables"]}
        self.assertNotIn("o_fvg", all_ids)
        self.assertNotIn("o_bias_marker", all_ids)
        self._check_all(view)

        # 4) cancelled (terminal): stays in the registry list, the drawn set still matches, the plan box and
        # tag are gone.
        self.assertTrue(self.reg.cancel("o_entry_plan", reason="test"))
        view = self._page()
        self.assertEqual(view["EURUSDc|M15"]["plans"], [])
        self.assertNotIn("o_entry_plan", {t["id"] for t in view["EURUSDc|M15"]["tags"]})
        self._check_all(view)
        # Workspace isolation: each workspace draws only its own objects (ids disjoint across the two lists).
        ids_x = {d["id"] for d in view["XAUUSDc|M5"]["drawables"]}
        ids_e = {d["id"] for d in view["EURUSDc|M15"]["drawables"]}
        self.assertEqual(ids_x & ids_e, set())

        # 5) a fresh registry loaded from disk serves the same set the page draws after a restart.
        reg2 = ChartObjectRegistry(self.tmp, filename="chart_objects.json", clock=lambda: 1_700_000_000.0)
        view = self._page()
        for (sym, tf), ws in self.workspaces.items():
            self.assertEqual([o["id"] for o in reg2.list_objects(symbol=sym, timeframe=tf)],
                             [o["id"] for o in self.reg.list_objects(symbol=sym, timeframe=tf)])
            self._assert_sync(reg2.list_objects(symbol=sym, timeframe=tf), view[f"{sym}|{tf}"], ws["c"])

        # D8 proof: three deliberately broken page models fail the same assertions on this populated state.
        for kind in ("stale", "duplicate", "ignore-updates"):
            broken = self._page(broken=kind, stale_coords={"o_price_zone": {"p0": 1.0, "p1": 2.0, "price": None}})
            with self.subTest(kind=kind):
                with self.assertRaises(AssertionError):
                    self._check_all(broken)


if __name__ == "__main__":
    unittest.main()
