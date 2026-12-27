"""Phase 6a — Deliverable 1: loop stages as chart activity.

Run:
    python -m unittest trading_web.tests.test_phase6_loop_stages -v

Covers: eleven LOOP_STAGE events per cycle in order with monotonic seq, machine-readable
stage/outcome fields, AI-cursor + view events, HTTP readability (since_seq polling, /api/state
loop block), the stale-data pause, the fail-closed SAFE_LOCK on an in-cycle exception, and the
operator PAUSED state. PAPER / simulated data only; no network, no real model call.
"""
from __future__ import annotations

import copy
import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request

from trading_web.agent_loop import LOOP_STAGES
from trading_web.server import make_server
from trading_web.tests.test_phase2 import Phase2Base

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class LoopStageBase(Phase2Base):
    def _run(self, symbol="XAUUSDc", tf="M5", auto_run=True):
        return self.app.loop.run_cycle(symbol, tf, "auto", auto_run=auto_run)

    def _stage_events(self, cycle_id):
        evs = self.app.chart_controller.activity.list_events(limit=500)
        return [e for e in evs if e["type"] == "LOOP_STAGE" and e.get("cycle_id") == cycle_id]

    def _make_market_stale(self, app, bars_back=20, tf="M5", symbol="XAUUSDc"):
        md = app.market.get_market(symbol, tf, 120, source="auto")
        stale = copy.deepcopy(md)
        shift = bars_back * 300
        for b in stale.get("bars", []):
            b["t"] = int(b.get("t") or 0) - shift
        stale["forming_last"] = False

        def fake_get_market(sym=symbol, timeframe=tf, limit=120, source="auto", force=False):
            m = copy.deepcopy(stale)
            m["symbol"] = sym
            m["timeframe"] = timeframe
            return m

        app.market.get_market = fake_get_market
        return stale


class LoopStageTests(LoopStageBase):
    def test_cycle_emits_eleven_stage_events_in_order_with_monotonic_seq(self):
        before = self.app.chart_controller.activity.latest_seq()
        res = self._run()
        evs = self._stage_events(res["cycle_id"])
        self.assertEqual([e["stage"] for e in evs], list(LOOP_STAGES))
        seqs = [e["seq"] for e in evs]
        self.assertEqual(len(set(seqs)), 11)
        self.assertEqual(seqs, sorted(seqs))
        self.assertTrue(all(s > before for s in seqs))
        for e in evs:
            self.assertEqual(e["symbol"], "XAUUSDc")
            self.assertEqual(e["timeframe"], "M5")
            self.assertTrue(e["outcome"], e)
            self.assertTrue(e["label"].startswith(f"{e['stage']}: {e['outcome']}"), e["label"])
            self.assertIn("meta", e)
        # outcomes are machine-readable and mirror the cycle result
        outcomes = {e["stage"]: e["outcome"] for e in evs}
        self.assertEqual(outcomes, res["stages"])
        self.assertEqual(outcomes["OBSERVE"], "ok")
        self.assertEqual(outcomes["ANALYZE"], "ok")
        self.assertIn(outcomes["FORM_HYPOTHESIS"], ("ok", "no_action"))
        self.assertEqual(outcomes["VALIDATE"], "ok")
        self.assertEqual(outcomes["RISK_CHECK"], "ok")
        self.assertEqual(outcomes["EXECUTE"], "filled")
        self.assertEqual(outcomes["MONITOR"], "ok")
        self.assertEqual(outcomes["CLOSE"], "no_action")
        self.assertEqual(outcomes["EVALUATE"], "no_action")
        self.assertEqual(outcomes["LEARN"], "no_action")
        # the EXECUTE event carries the paper fill the broker confirmed
        ex = res["execution"]
        self.assertTrue(ex["opened"], ex)
        fill = evs[LOOP_STAGES.index("EXECUTE")]["meta"]
        self.assertEqual(fill["position_id"], ex["position_id"])
        self.assertEqual(fill["side"], "BUY")
        self.assertAlmostEqual(fill["entry"], ex["entry"])
        self.assertAlmostEqual(fill["sl"], ex["sl"])
        self.assertAlmostEqual(fill["tp"], ex["tp"])
        # ANALYZE meta exposes the structural read used for the hypothesis
        an = evs[LOOP_STAGES.index("ANALYZE")]["meta"]
        self.assertIn(an.get("bias"), ("BULLISH", "BEARISH", "NEUTRAL"))
        self.assertIn("confluence_score", an)
        self.assertIn("active_object_count", an)
        self.assertEqual(res["verdict"]["risk"]["approved"], True)
        self.assertEqual(self.app.loop.state()["state"], "RUNNING")

    def test_cycle_publishes_ai_cursor_and_view_events(self):
        ctl = self.app.chart_controller
        res = self._run()
        evs = ctl.activity.list_events(limit=500)
        win = [e for e in evs if e["seq"] <= self._stage_events(res["cycle_id"])[-1]["seq"]]
        # take everything after the first stage event of this cycle plus its OBSERVE view events
        first_stage_seq = self._stage_events(res["cycle_id"])[0]["seq"]
        lo = max([e["seq"] for e in win if e["type"] == "LOOP_STAGE" and e["seq"] < first_stage_seq] or [0])
        cycle_events = [e for e in win if e["seq"] > lo]
        types = [e["type"] for e in cycle_events]
        self.assertIn("OBSERVING_ZONE", types)
        self.assertIn("SWITCHING_TIMEFRAME", types)
        # timeframe switch: out to H1 for confluence and back to the working timeframe
        switches = [e for e in cycle_events if e["type"] == "SWITCHING_TIMEFRAME"]
        self.assertTrue(any(e["timeframe"] == "H1" and e["meta"].get("previous_timeframe") == "M5" for e in switches), switches)
        self.assertTrue(any(e["timeframe"] == "M5" and e["meta"].get("previous_timeframe") == "H1" for e in switches), switches)
        # price-zone focus event and the AI cursor landed on the working symbol/timeframe
        zones = [e for e in cycle_events if e["type"] == "OBSERVING_ZONE" and "Focus zone" in e["label"]]
        self.assertTrue(zones, types)
        self.assertIsNotNone(zones[0]["price"])
        self.assertEqual(zones[0]["symbol"], "XAUUSDc")
        self.assertEqual(zones[0]["timeframe"], "M5")
        ws = ctl.workspace_summary()
        self.assertEqual(ws["viewport"]["symbol"], "XAUUSDc")
        self.assertEqual(ws["viewport"]["timeframe"], "M5")
        self.assertIsNotNone(ws["ai_cursor"]["price"])
        self.assertIn(ws["ai_cursor"]["action"], ("ORDER_FILLED", "OBSERVING_ZONE", "CLOSING_POSITION"))
        self.assertTrue(ws["ai_cursor"]["label"])
        # the broker-confirmed fill is mirrored to the chart inside EXECUTE: after RISK_CHECK, before the EXECUTE stage event
        fills = [e for e in cycle_events if e["type"] == "ORDER_FILLED"]
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["meta"].get("decision_id"), res["verdict"]["id"])
        self.assertEqual(fills[0]["meta"].get("side"), "BUY")
        self.assertTrue(fills[0]["meta"].get("ticket"))
        stage_seqs = [e["seq"] for e in self._stage_events(res["cycle_id"])]
        self.assertGreater(fills[0]["seq"], stage_seqs[LOOP_STAGES.index("RISK_CHECK")])
        self.assertLessEqual(fills[0]["seq"], stage_seqs[LOOP_STAGES.index("EXECUTE")])
        # no chart event claims a submission that the engine did not confirm as filled
        self.assertEqual([e for e in cycle_events if e["type"] in ("SUBMITTING_ORDER", "ORDER_REJECTED")], [])

    def test_stale_auto_cycle_pauses_after_observe_and_skips_the_rest(self):
        self._make_market_stale(self.app)
        calls = len(self.client.calls)
        res = self._run()
        evs = self._stage_events(res["cycle_id"])
        self.assertEqual([e["outcome"] for e in evs],
                         ["stale_data"] + ["skipped"] * (len(LOOP_STAGES) - 1))
        observe = evs[0]
        self.assertEqual(observe["meta"]["stale_symbol"], "XAUUSDc")
        self.assertIsNotNone(observe["meta"]["last_bar_time"])
        for e in evs[1:]:
            self.assertEqual(e["meta"]["reason"], "cycle_paused:stale_data")
        self.assertEqual(res["paused"], "stale_data")
        self.assertEqual(len(self.client.calls), calls)  # zero model calls
        self.assertEqual(self.app.paper.state["positions"], [])
        self.assertFalse(res["execution"]["opened"])

    def test_manual_cycle_on_stale_market_still_validates_but_never_executes(self):
        self._make_market_stale(self.app)
        res = self._run(auto_run=False)
        outcomes = res["stages"]
        self.assertEqual(outcomes["OBSERVE"], "stale_data")
        self.assertEqual(outcomes["VALIDATE"], "ok")
        self.assertEqual(outcomes["RISK_CHECK"], "no_action")
        self.assertEqual(outcomes["EXECUTE"], "no_action")
        self.assertTrue(res["verdict"]["stale_data"])
        self.assertFalse(res["execution"]["opened"])
        self.assertEqual(self.app.paper.state["positions"], [])

    def test_exception_inside_cycle_fails_closed_into_safe_lock_then_recovers(self):
        ctl = self.app.chart_controller
        real_sync = ctl.sync_market_analysis
        calls = len(self.client.calls)

        def boom(*a, **k):
            raise RuntimeError("chart analysis exploded")

        ctl.sync_market_analysis = boom
        try:
            res = self._run()
        finally:
            ctl.sync_market_analysis = real_sync
        evs = self._stage_events(res["cycle_id"])
        self.assertEqual(evs[1]["stage"], "ANALYZE")
        self.assertEqual(evs[1]["outcome"], "error")
        self.assertIn("chart analysis exploded", evs[1]["meta"]["error"])
        self.assertTrue(all(e["outcome"] == "skipped" and e["meta"]["reason"] == "cycle_paused:analyze_error"
                            for e in evs[2:]), evs)
        self.assertEqual(len(self.client.calls), calls)  # council never ran
        self.assertEqual(self.app.paper.state["positions"], [])
        self.assertEqual(self.app.loop.state()["state"], "SAFE_LOCK")
        self.assertEqual(self.app.get_state()["loop"]["state"], "SAFE_LOCK")
        # next cycle: broker maintenance succeeds -> lock clears -> normal flow resumes
        res2 = self._run()
        self.assertEqual(res2["stages"]["EXECUTE"], "filled")
        self.assertEqual(self.app.loop.state()["state"], "RUNNING")
        self.assertEqual(len(self.app.paper.state["positions"]), 1)

    def test_paused_loop_blocks_every_new_order_and_survives_restart(self):
        self.app.loop.set_state("PAUSED", "operator pause")
        calls = len(self.client.calls)
        res = self._run()
        evs = self._stage_events(res["cycle_id"])
        # PAUSED is the control plane's hold (Deliverable 7): no stage runs, no model call, no order.
        self.assertEqual({e["outcome"] for e in evs}, {"skipped"})
        self.assertTrue(all(e["meta"]["reason"] == "cycle_paused:paused" for e in evs), evs)
        self.assertEqual(res["paused"], "paused")
        self.assertEqual(len(self.client.calls), calls)  # zero model calls
        self.assertIsNone(res["verdict"])
        self.assertEqual(self.app.paper.state["positions"], [])
        self.assertFalse(res["execution"]["opened"])
        self.assertEqual(self.app.get_state()["loop"]["state"], "PAUSED")
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "loop_state.json")))
        app2 = self.make_app()
        try:
            self.assertEqual(app2.loop.state()["state"], "PAUSED")
            self.assertEqual(app2.loop.state()["reason"], "operator pause")
            with self.assertRaises(ValueError):
                app2.loop.set_state("YOLO")
        finally:
            app2.shutdown()
        self.app.loop.set_state("RUNNING", "operator resume")
        self.assertEqual(self._run()["stages"]["EXECUTE"], "filled")


class LoopStageHttpTests(LoopStageBase):
    def setUp(self):
        super().setUp()
        self.server = make_server(self.app, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def _get(self, path):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        try:
            with _OPENER.open(req, timeout=10) as r:
                self.assertEqual(r.status, 200, f"GET {path}")
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            self.fail(f"GET {path} -> {exc.code}: {exc.read()[:200]!r}")

    def test_stage_events_readable_over_http_with_since_seq_and_state_block(self):
        code, res = self.app.run_council_async("XAUUSDc", "M5", "auto", auto_run=True)
        self.assertEqual(code, 202, res)
        deadline = time.time() + 10
        job = None
        while time.time() < deadline:
            _c, job = self.app.council_status(res["job_id"])
            if job.get("status") != "running":
                break
            time.sleep(0.02)
        self.assertEqual(job["status"], "done", job.get("error"))
        v = job["result"]
        self.assertEqual(list(v["loop"]["stages"].keys()), list(LOOP_STAGES))
        self.assertEqual(v["loop"]["stages"]["EXECUTE"], "filled")
        self.assertTrue(v["execution"]["opened"])
        cycle_id = v["loop"]["cycle_id"]
        act = self._get("/api/chart/activity?limit=200")
        stages = [e for e in act["events"] if e["type"] == "LOOP_STAGE" and e.get("cycle_id") == cycle_id]
        self.assertEqual([e["stage"] for e in stages], list(LOOP_STAGES))
        self.assertEqual(stages[0]["outcome"], "ok")
        self.assertEqual(stages[5]["outcome"], "filled")
        # incremental polling: everything after the last event of the cycle is empty,
        # everything after the event before its first stage event contains all eleven stages.
        last_seq = stages[-1]["seq"]
        self.assertEqual(self._get(f"/api/chart/activity?since_seq={last_seq}&limit=50")["events"], [])
        since = stages[0]["seq"] - 1
        delta = self._get(f"/api/chart/activity?since_seq={since}&limit=200")["events"]
        self.assertTrue(all(e["seq"] > since for e in delta))
        self.assertEqual([e["stage"] for e in delta if e["type"] == "LOOP_STAGE"], list(LOOP_STAGES))
        st = self._get("/api/state")
        self.assertEqual(st["loop"]["state"], "RUNNING")
        self.assertEqual(st["loop"]["stages"], list(LOOP_STAGES))
        self.assertEqual(st["loop"]["cycles_completed"], 1)
        self.assertEqual(len(st["positions"]), 1)
        self.assertEqual(st["positions"][0]["source"], "AUTO")
        self.assertEqual(st["chart_workspace"]["viewport"]["timeframe"], "M5")


if __name__ == "__main__":
    unittest.main()
