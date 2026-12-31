"""Phase 7 — P7-5: Agent action stream and AI cursor state on the SuperChart (PAPER only).

Run:
    python -X utf8 -m unittest trading_web.tests.test_phase7_activity -v

Covers P7-1 (ordered activity events persisted to disk, paged with since_seq, emitted by the
real paper order path and the LIVE magic 20261224 marker lifecycle), P7-2 (AI cursor on the
viewport state served by GET /api/chart/viewport) and the GET-only viewer contract for the
three Phase 7 rows (objects / activity / viewport).
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from trading_web.agent_activity import AgentActivityFeed, AgentChartController, AgentViewportState
from trading_web.chart_registry import ChartObjectRegistry
from trading_web.tests.test_phase6_control_plane import GET_ROUTES, WHO, _Http
from trading_web.tests.test_phase6_execution_engine import EngineBase, _quote

SYMBOL = "XAUUSDc"
MAGIC = 20261224


class _Clock:
    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        self.t += 1.0
        return self.t


class ActivityFeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.clock = _Clock()

    def tearDown(self):
        self.tmp.cleanup()

    def test_events_are_ordered_persisted_and_paged_by_since_seq(self):
        feed = AgentActivityFeed(self.dir, clock=self.clock)
        a = feed.emit("ANALYSIS_FOCUS", SYMBOL, "M5", "focus", price=2300.0, t=100.0)
        b = feed.emit("OBJECT_DRAWN", SYMBOL, "M5", "OB", object_id="obj_1")
        c = feed.emit("ORDER_FILLED", SYMBOL, "M5", "Filled BUY 0.01", price=2301.0, meta={"ticket": 7})
        self.assertEqual([a["seq"], b["seq"], c["seq"]], [1, 2, 3])
        for ev in (a, b, c):
            for key in ("seq", "created_at", "type", "symbol", "timeframe", "label", "meta"):
                self.assertIn(key, ev)
        self.assertEqual(feed.list_events(since_seq=1), [b, c])
        self.assertEqual(feed.list_events(since_seq=2, limit=1), [c])
        with self.assertRaises(ValueError):
            feed.emit("NOT_A_TYPE", SYMBOL, "M5", "bad")

        # reload from disk: same seq, same events, next seq continues
        again = AgentActivityFeed(self.dir, clock=self.clock)
        self.assertEqual((again.latest_seq(), [e["seq"] for e in again.list_events(limit=10)]), (3, [1, 2, 3]))
        d = again.emit("ORDER_CLOSED", SYMBOL, "M5", "Closed")
        self.assertEqual(d["seq"], 4)
        with open(os.path.join(self.dir, "chart_activity.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["last_seq"], 4)

    def test_viewport_cursor_update_is_persisted(self):
        vp = AgentViewportState(self.dir, clock=self.clock)
        self.assertEqual(vp.to_dict()["ai_cursor"]["action"], "OBSERVING_ZONE")
        vp.update(cursor_t=123.0, cursor_price=2300.5, cursor_action="OBSERVING_ZONE",
                  cursor_label="Watching OB", cursor_stage="ANALYZE", cursor_confidence=0.72)
        cur = AgentViewportState(self.dir, clock=self.clock).to_dict()["ai_cursor"]
        self.assertEqual((cur["t"], cur["price"], cur["action"], cur["label"], cur["stage"],
                          cur["symbol"], cur["timeframe"]), (123.0, 2300.5, "OBSERVING_ZONE", "Watching OB", "ANALYZE", SYMBOL, "M5"))
        self.assertAlmostEqual(cur["confidence"], 0.72)

    def test_object_crud_emits_drawn_updated_removed(self):
        reg = ChartObjectRegistry(self.dir)
        ctl = AgentChartController(reg, self.dir, clock=self.clock)
        obj = ctl.draw_horizontal_line(2300.0, label="S/R", symbol=SYMBOL, timeframe="M5")
        ctl.update_object(obj["id"], {"label": "S/R v2"})
        ctl.delete_object(obj["id"])
        evs = ctl.activity.list_events(limit=20)
        self.assertEqual([e["meta"].get("object_event") for e in evs],
                         ["OBJECT_DRAWN", "OBJECT_UPDATED", "OBJECT_REMOVED"])
        self.assertEqual({e["object_id"] for e in evs}, {obj["id"]})
        self.assertEqual([e["type"] for e in evs], ["OBJECT_DRAWN", "OBJECT_UPDATED", "OBJECT_REMOVED"])
        self.assertEqual([e["meta"]["action_type"] for e in evs[:2]], ["OBSERVING_ZONE", "OBSERVING_ZONE"])
        self.assertEqual(evs[2]["meta"]["kind"], "horizontal_line")

    def test_live_magic_marker_lifecycle_emits_events(self):
        reg = ChartObjectRegistry(self.dir)
        ctl = AgentChartController(reg, self.dir, clock=self.clock)
        ctl.set_live_magic(MAGIC)
        opened = ctl.notify_live_order_opened("BUY", 2300.0, 0.01, sl=2290.0, tp=2320.0, ticket=555,
                                              symbol=SYMBOL, timeframe="M5", decision_id="dec_1", t=100.0)
        marker = ctl.live_marker_for_ticket(555)
        self.assertIsNotNone(marker)
        self.assertEqual(marker["kind"], "order_marker")
        self.assertEqual((marker["meta"]["magic"], marker["meta"]["status"], marker["state"]), (MAGIC, "filled", "active"))
        rej = ctl.notify_live_rejected("SELL", 2305.0, 0.01, reason="margin", symbol=SYMBOL, timeframe="M5", t=101.0)
        closed = ctl.notify_live_marker_closed(555, 2320.0, reason="TP_HIT", pnl=0.20, t=102.0)
        self.assertEqual(opened["type"], "ORDER_FILLED")
        self.assertEqual(rej["type"], "LIVE_REJECTED")
        self.assertEqual(closed["type"], "CLOSING_POSITION")
        after = ctl.live_marker_for_ticket(555)
        self.assertEqual((after["state"], after["meta"]["status"]), ("consumed", "closed"))
        self.assertTrue(ctl.activity.list_events(limit=10, since_seq=opened["seq"])[-1]["meta"]["live"])


class PaperOrderActivityTests(_Http, EngineBase):
    def test_paper_cycle_emits_focus_object_and_fill_events(self):
        res = self._run()
        self.assertTrue(res["execution"]["opened"], res["stage_meta"])
        evs = self._events()
        types = [e["type"] for e in evs]
        seqs = [e["seq"] for e in evs]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(seqs), len(set(seqs)))
        self.assertIn("ORDER_FILLED", types)
        self.assertIn("ANALYSIS_FOCUS", types)
        # the analysis pass stamps the object vocabulary: drawn/updated objects carry an object_event meta
        self.assertTrue(any(e["meta"].get("object_event") in ("OBJECT_DRAWN", "OBJECT_UPDATED") for e in evs), types)
        self.assertTrue({"OBSERVING_ZONE", "MARKING_ORDER_BLOCK", "MARKING_FVG"} & set(types), types)
        filled = next(e for e in evs if e["type"] == "ORDER_FILLED")
        self.assertEqual((filled["symbol"], filled["meta"]["side"]), (SYMBOL, "BUY"))
        self.assertIsInstance(filled["meta"]["position_size"], float)

        # the viewer API serves the same stream through since_seq (events emitted after the fill
        # arrive too; nothing at or below since_seq does), and the cursor is on the viewport
        page = self._http("GET", f"/api/chart/activity?since_seq={filled['seq'] - 1}&limit=200")
        seqs = [e["seq"] for e in page["events"]]
        self.assertEqual(seqs[0], filled["seq"])
        self.assertTrue(all(q >= filled["seq"] for q in seqs), seqs)
        self.assertEqual(page["count"], len(seqs))
        # list_events returns the newest page; since_seq=0 with no limit returns the latest block
        head = self._http("GET", "/api/chart/activity?since_seq=0&limit=200")
        self.assertEqual([e["seq"] for e in head["events"]], list(range(1, head["latest_seq"] + 1)))
        tail = self._http("GET", f"/api/chart/activity?since_seq={head['latest_seq']}")
        self.assertEqual(tail["events"], [])
        self.assertTrue(page["only_view"])
        vp = self._http("GET", "/api/chart/viewport")
        self.assertTrue(vp["only_view"])
        cur = vp["ai_cursor"]
        self.assertEqual((cur["symbol"], cur["timeframe"], cur["action"], cur["stage"]), (SYMBOL, "M5", "ORDER_FILLED", "EXECUTE"))
        self.assertEqual(cur, vp["viewport"]["ai_cursor"])
        # the registry has the order marker / plan objects the chart draws
        objs = self._http("GET", f"/api/chart/objects?symbol={SYMBOL}")["objects"]
        self.assertTrue(any(o["symbol"] == SYMBOL for o in objs))

    def test_order_rejected_and_close_emit_events(self):
        pos = None
        res = self._run()
        self.assertTrue(res["execution"]["opened"], res["stage_meta"])
        pos = self.app.paper.view({})["positions"][0]
        # rejected: same symbol/side in the same bar hits the duplicate guard
        code, bad = self.app.open_paper_order({
            "symbol": SYMBOL, "side": "BUY", "lot": 0.01, "entry": pos["entry"], "sl": pos["sl"], "tp": pos["tp"]})
        self.assertEqual(code, 400, bad)
        self.assertTrue(any(e["type"] == "ORDER_REJECTED" for e in self._events()))
        rej = [e for e in self._events(["ORDER_REJECTED"])][-1]
        self.assertTrue(rej["meta"]["block_reasons"])
        # close: paper close goes through notify_position_closed
        code, closed = self.app.close_paper_position({"id": pos["id"]})
        self.assertEqual(code, 200, closed)
        closes = self._events(["CLOSING_POSITION"])
        self.assertTrue(closes)
        self.assertEqual(closes[-1]["symbol"], SYMBOL)
        self.assertEqual(closes[-1]["meta"]["side"], "BUY")

    def test_restart_keeps_activity_and_cursor_on_disk(self):
        self._run()
        seq = self.app.chart_controller.activity.latest_seq()
        self.assertGreater(seq, 0)
        app2 = self.make_app()
        try:
            feed2 = app2.chart_controller.activity
            self.assertGreaterEqual(feed2.latest_seq(), seq)
            self.assertEqual(feed2.list_events(limit=5, since_seq=seq - 1)[-1]["seq"], seq)
            cur = app2.chart_controller.viewport.to_dict()["ai_cursor"]
            self.assertEqual((cur["symbol"], cur["timeframe"]), (SYMBOL, "M5"))
            self.assertIn(cur["action"], ("ORDER_FILLED", "OBSERVING_ZONE", "CLOSING_POSITION"))
        finally:
            app2.shutdown()

    def test_viewer_routes_stay_get_only(self):
        for _method, path, expect in GET_ROUTES:
            if path.startswith("/api/chart/"):
                self.assertEqual(expect, 200, path)
        before = self.app.chart_controller.activity.latest_seq()
        for path in ("/api/chart/objects", "/api/chart/activity", "/api/chart/viewport"):
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                res = self._http(method, path, {"confirm": "PAUSE"} if method != "DELETE" else None,
                                 expect=403, headers=WHO)
                self.assertEqual(res["error"], "only_view_enforced", f"{method} {path}")
        self.assertEqual(self.app.chart_controller.activity.latest_seq(), before)
        self.assertFalse(self.app._live_session_armed())


if __name__ == "__main__":
    unittest.main()


class Item47ObjectSyncTests(_Http, EngineBase):
    """Item 47 evidence: create / update / delete a chart object through the agent chart
    controller and the registry, and the viewer object view + the activity stream follow."""

    def test_controller_crud_reaches_the_viewer_object_view_and_event_stream(self):
        ctl = self.app.chart_controller
        objs0 = self._http("GET", f"/api/chart/objects?symbol={SYMBOL}&timeframe=M5")["objects"]
        act0 = self._http("GET", "/api/chart/activity?since_seq=0&limit=200")
        mark0 = act0["latest_seq"]

        obj = ctl.draw_horizontal_line(2300.0, label="Item47 S/R", symbol=SYMBOL, timeframe="M5")
        oid = obj["id"]
        view = self._http("GET", f"/api/chart/objects?symbol={SYMBOL}&timeframe=M5")
        self.assertEqual(view["count"], len(objs0) + 1)
        self.assertTrue(view["only_view"])
        row = next(o for o in view["objects"] if o["id"] == oid)
        self.assertEqual((row["label"], row["state"]), ("Item47 S/R", "active"))
        self.assertEqual(row, self.app.chart_registry.list_objects(symbol=SYMBOL, kind="horizontal_line")[-1])

        ctl.update_object(oid, {"label": "Item47 S/R v2"})
        row = next(o for o in self._http("GET", f"/api/chart/objects?symbol={SYMBOL}&timeframe=M5")["objects"] if o["id"] == oid)
        self.assertEqual(row["label"], "Item47 S/R v2")

        ctl.delete_object(oid)
        after = self._http("GET", f"/api/chart/objects?symbol={SYMBOL}&timeframe=M5")["objects"]
        self.assertFalse(any(o["id"] == oid for o in after))  # a deleted object is gone from the view
        self.assertEqual(len(after), len(objs0))
        # the ledger-style soft delete keeps the object but cancels it, and the view drops it from active
        obj2 = ctl.draw_horizontal_line(2310.0, label="Item47 soft", symbol=SYMBOL, timeframe="M5")
        ctl.delete_object(obj2["id"], soft=True)
        soft_view = self._http("GET", f"/api/chart/objects?symbol={SYMBOL}&timeframe=M5&state=active")["objects"]
        self.assertFalse(any(o["id"] == obj2["id"] for o in soft_view))

        page = self._http("GET", f"/api/chart/activity?since_seq={mark0}&limit=200")
        mine = [e for e in page["events"] if e.get("object_id") == oid]
        self.assertEqual([e["meta"].get("object_event") for e in mine],
                         ["OBJECT_DRAWN", "OBJECT_UPDATED", "OBJECT_REMOVED"])
        self.assertEqual([e["type"] for e in mine],
                         ["OBJECT_DRAWN", "OBJECT_UPDATED", "OBJECT_REMOVED"])
        self.assertTrue(all(e["seq"] > mark0 for e in mine))

        # the viewport cursor followed the last controller action (viewer GET, read-only)
        cur = self._http("GET", "/api/chart/viewport")["ai_cursor"]
        self.assertEqual((cur["symbol"], cur["timeframe"]), (SYMBOL, "M5"))
