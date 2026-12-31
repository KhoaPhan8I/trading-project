"""Phase 6a — Deliverable 2: the analysis is drawn on the chart.

Run:
    python -m unittest trading_web.tests.test_phase6_chart_analysis -v

Covers: every cycle publishes the market analysis as registry objects with stable dedup keys
(structure, FVG, order blocks, liquidity, S/R, current bias, watched zones, signal, entry plan) on
the working timeframe and on the H1 confluence timeframe; N cycles update the same keys in place
with a bounded active set and no duplicates; objects the registry already closed are never revived;
objects the latest analysis no longer shows expire; GET /api/chart/objects and the /api/state
chart_workspace reflect the latest cycle. Simulated data only; no network, no real model call.
"""
from __future__ import annotations

import json
import math
import os
import random
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from trading_web import smc_detectors, structure  # noqa: E402
from trading_web.agent_activity import (  # noqa: E402
    ANALYSIS_KINDS, BIAS_KEY, WATCHED_ZONE_LIMIT, WATCH_KEY_PREFIX, AgentActivityFeed, AgentChartController,
)
from trading_web.app import TradingWebApp  # noqa: E402
from trading_web.chart_registry import ChartObjectRegistry, VALID_KINDS  # noqa: E402
from trading_web.server import make_server  # noqa: E402
from trading_web.tests import test_phase6_loop_stages as loop_tests  # noqa: E402
from trading_web.tests.test_trading_web import FakeExisting  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
SYMBOL = "XAUUSDc"
# Fixed wall clock: the demo series is seeded by the bar bucket of "now", so a pinned clock makes
# the bars, the detectors' output and this test deterministic.
PINNED_NOW = 1_793_000_100.0
DETECTOR_CAPS = {"bos_choch": 6, "fvg": 24, "order_block": 16, "liquidity_zone": 12,
                 "liquidity_sweep": 12, "support_resistance": 8}


def _walk_bars(n, seed=1, start=1_700_000_000, step=300, p0=2000.0):
    """Deterministic synthetic M5 bars (random walk with a slow sine drift)."""
    rnd = random.Random(seed)
    bars, t, p = [], start, p0
    for i in range(n):
        o = p
        c = o + math.sin(i / 17.0) * 1.2 + rnd.uniform(-4, 4)
        bars.append({"t": t, "o": o, "h": max(o, c) + rnd.uniform(0, 2.5),
                     "l": min(o, c) - rnd.uniform(0, 2.5), "c": c})
        t += step
        p = c
    return bars


def _to_h1(bars, step=3600):
    out = []
    for b in bars:
        t = (b["t"] // step) * step
        if not out or out[-1]["t"] != t:
            out.append({"t": t, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]})
        else:
            o = out[-1]
            o["h"], o["l"], o["c"] = max(o["h"], b["h"]), min(o["l"], b["l"]), b["c"]
    return out


def _active(reg, **filters):
    return reg.list_objects(state="active", **filters)


def _by_kind(objs):
    out = {}
    for o in objs:
        out[o["kind"]] = out.get(o["kind"], 0) + 1
    return out


def _verdict(i, px):
    return {"id": f"d{i}", "action": "BUY", "entry": px, "sl": px - 6, "tp": px + 12, "lot": 0.01,
            "confidence": 0.7, "uncertainty": 0.3, "risk_pct": 0.5, "regime": "TREND_UP", "risk": {"rr": 2.0}}


def _check_bounded(test, reg, bias_id, cycle):
    """Invariants that must hold after every analysis cycle."""
    active = _active(reg, symbol=SYMBOL)
    per = {}
    for o in active:
        per[(o["timeframe"], o["kind"])] = per.get((o["timeframe"], o["kind"]), 0) + 1
    for kind, cap in DETECTOR_CAPS.items():
        for tf in ("M5", "H1"):
            test.assertLessEqual(per.get((tf, kind), 0), cap, f"cycle {cycle}: {tf} {kind} above detector cap")
    markers = [o for o in active if o["kind"] == "bias_marker"]
    test.assertEqual([o["id"] for o in markers], [bias_id], f"cycle {cycle}: bias marker must be updated in place")
    watches = [o for o in active if o["kind"] == "focus_region" and o["dedup_key"].startswith(WATCH_KEY_PREFIX)]
    test.assertLessEqual(len(watches), WATCHED_ZONE_LIMIT, f"cycle {cycle}: too many watched zones")
    for kind in ("signal_marker", "entry_plan"):
        test.assertLessEqual(per.get(("M5", kind), 0), 1, f"cycle {cycle}: more than one active {kind}")
    test.assertTrue(all(o["kind"] in VALID_KINDS for o in active))


class BoundedChartAnalysisTests(unittest.TestCase):
    """Controller level: N sliding-window analysis cycles on deterministic synthetic bars."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tw_p6_chart_")
        self.reg = ChartObjectRegistry(self.tmp)
        self.ctl = AgentChartController(self.reg, self.tmp, activity=AgentActivityFeed(self.tmp))
        self.bars = _walk_bars(1400)
        self.results = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _sync(self, i):
        win = self.bars[i:i + 300]
        h1 = _to_h1(self.bars[max(0, i - 3000):i + 300])[-200:]
        verdict = _verdict(i, win[-1]["c"]) if i % 2 == 0 else None
        res = self.ctl.sync_market_analysis(SYMBOL, "M5", win, mtf_bars={"H1": h1}, verdict=verdict,
                                            point=0.01, digits=2)
        self.results.append(res)
        return res

    def test_active_objects_stay_bounded_and_keys_are_stable_over_many_cycles(self):
        first = self._sync(0)
        base_active = len(_active(self.reg, symbol=SYMBOL))
        self.assertTrue(base_active > 0)
        bias_id = first["bias_object_id"]
        for i in range(1, 40):
            self._sync(i)
            active = _active(self.reg, symbol=SYMBOL)
            self.assertLessEqual(len(active), base_active + 8, f"cycle {i}: active set grew")
            _check_bounded(self, self.reg, bias_id, i)
        # Same keys updated, never duplicated: later cycles mostly update, few objects are created.
        later_created = sum(r["created_count"] for r in self.results[1:])
        self.assertLessEqual(later_created, 40, "sliding the window must update existing keys, not add objects")
        # The registry mirrors the latest analysis exactly: same kinds per timeframe as the detectors.
        active = _active(self.reg, symbol=SYMBOL)
        per = {(o["timeframe"], o["kind"]) for o in active}
        for kind in ANALYSIS_KINDS:
            self.assertIn(("M5", kind), per, f"M5 {kind} missing after 40 cycles")
        win = self.bars[39:339]
        h1 = _to_h1(self.bars[:339])[-200:]
        latest = smc_detectors.analyze_mtf_confluence(SYMBOL, "M5", structure._norm_bars(win), mtf_bars={"H1": h1},
                                                      point=0.01, digits=2)
        self.assertEqual({(o["timeframe"], o["kind"]) for o in active if o["kind"] in ANALYSIS_KINDS},
                         {(o["timeframe"], o["kind"]) for o in latest["registry_objects"]})
        h1_objs = [o for o in active if o["timeframe"] == "H1"]
        self.assertTrue(h1_objs and all(o["meta"].get("is_htf_projection") for o in h1_objs))
        self.assertTrue(all(o["meta"].get("source_timeframe") == "H1" for o in h1_objs))
        self.assertTrue(any(o["meta"].get("htf_confluence") for o in active if o["timeframe"] == "M5"))

    def test_identical_bars_update_in_place_without_creating_objects(self):
        first = self._sync(0)
        self.assertGreater(first["created_count"], 0)
        again = self._sync(0)
        self.assertEqual(again["created_count"], 0)
        self.assertEqual(again["expired_ids"], [])
        self.assertEqual(again["bias_object_id"], first["bias_object_id"])
        before = {o["id"]: o["state"] for o in self.reg.list_objects(symbol=SYMBOL)}
        self._sync(0)
        self.assertEqual({o["id"]: o["state"] for o in self.reg.list_objects(symbol=SYMBOL)}, before)

    def test_latest_decision_supersedes_earlier_unfilled_signal_and_plan(self):
        one = self._sync(0)
        plans = _active(self.reg, symbol=SYMBOL, timeframe="M5", kind="entry_plan")
        self.assertEqual(len(plans), 1)
        plan = plans[0]
        self.assertEqual(one["projected_plan"]["id"], plan["id"])
        self.assertEqual(plan["dedup_key"], "entry_plan:d0")
        for field in ("entry", "sl", "tp", "position_size", "rr"):
            self.assertIn(field, plan["meta"], field)
        self.assertEqual(plan["coords"]["price"], plan["meta"]["entry"])
        self.assertLess(plan["meta"]["sl"], plan["meta"]["entry"])
        self.assertGreater(plan["meta"]["tp"], plan["meta"]["entry"])
        self.assertAlmostEqual(plan["meta"]["rr"], 2.0, places=6)
        signal = _active(self.reg, symbol=SYMBOL, timeframe="M5", kind="signal_marker")
        self.assertEqual(len(signal), 1)
        self.assertEqual(signal[0]["source"]["decision_id"], "d0")
        self.assertEqual(plan["source"]["decision_id"], "d0")
        self._sync(2)
        old_plan = self.reg.get(plan["id"])
        self.assertEqual(old_plan["state"], "cancelled")
        self.assertEqual(old_plan["meta"]["transition_reason"], "superseded_by_newer_decision")
        self.assertEqual(old_plan["meta"]["superseded_by"], "d2")
        _check_bounded(self, self.reg, one["bias_object_id"], 2)

    def test_registry_lifecycle_is_authoritative_and_absent_objects_expire(self):
        self._sync(0)
        # An FVG the registry already closed stays closed: the detector may not revive it.
        fvg = _active(self.reg, symbol=SYMBOL, timeframe="M5", kind="fvg")[0]
        self.reg.update(fvg["id"], state="mitigated")
        res = self._sync(0)
        self.assertEqual(self.reg.get(fvg["id"])["state"], "mitigated")
        self.assertNotIn(fvg["id"], res["created_ids"] + res["updated_ids"])
        # A detector object the latest analysis no longer shows expires with a machine-readable reason.
        sweep = _active(self.reg, symbol=SYMBOL, timeframe="M5", kind="liquidity_sweep")[0]
        gone = self.reg.expire_unreferenced(SYMBOL, "M5", ("liquidity_sweep",), (), "not_in_latest_analysis")
        self.assertIn(sweep["id"], [o["id"] for o in gone])
        self.assertEqual(self.reg.get(sweep["id"])["state"], "expired")
        self.assertEqual(self.reg.get(sweep["id"])["meta"]["transition_reason"], "not_in_latest_analysis")
        # expire_unreferenced keeps referenced keys, terminal objects and other symbols untouched.
        self._sync(1)
        keep = _active(self.reg, symbol=SYMBOL, timeframe="M5", kind="fvg")
        other = self.reg.upsert({
            "kind": "fvg", "symbol": "BTCUSDc", "timeframe": "M5", "dedup_key": "fvg:other",
            "coords": {"t0": 1, "t1": 2, "p0": 10.0, "p1": 11.0}, "bias": "BULLISH"})
        moved = self.reg.expire_unreferenced(SYMBOL, "M5", ("fvg",), [o["dedup_key"] for o in keep], "not_in_latest_analysis")
        self.assertEqual(moved, [])
        self.assertEqual(self.reg.get(other["id"])["state"], "active")
        self.assertEqual(self.reg.get(fvg["id"])["state"], "mitigated")
        # expire_unreferenced only expires unreferenced *active* objects of the given kinds.
        orphans = self.reg.expire_unreferenced(SYMBOL, "M5", ("fvg",), (), "not_in_latest_analysis")
        self.assertEqual(sorted(o["id"] for o in orphans), sorted(o["id"] for o in keep))
        # Re-syncing the identical bars does not resurrect the expired sweep (terminal stays terminal).
        self._sync(1)
        self.assertEqual(self.reg.get(sweep["id"])["state"], "expired")


class ChartAnalysisLoopTests(loop_tests.LoopStageBase):
    """One autonomous cycle through the real loop and HTTP routes on a pinned clock."""

    def make_app(self, client=None, start_scheduler=False):
        return TradingWebApp(self.cfg, state_dir=self.tmp, existing=FakeExisting(),
                             client=client or self.client, start_scheduler=start_scheduler,
                             broker=self.broker, clock=lambda: PINNED_NOW)

    def setUp(self):
        super().setUp()
        self.server = make_server(self.app, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def _get(self, path):
        with _OPENER.open(f"http://127.0.0.1:{self.port}{path}", timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_cycle_publishes_analysis_and_views_reflect_latest_cycle(self):
        res = self._run()
        self.assertEqual(res["stages"]["OBSERVE"], "ok")
        self.assertEqual(res["stages"]["ANALYZE"], "ok")
        reg = self.app.chart_registry
        active = _active(reg, symbol=SYMBOL)
        per = {(o["timeframe"], o["kind"]) for o in active}
        for tf in ("M5", "H1"):
            for kind in ANALYSIS_KINDS:
                self.assertIn((tf, kind), per, f"{tf} {kind} not published by the cycle")
        self.assertIn(("M5", "bias_marker"), per)
        self.assertIn(("M5", "focus_region"), per)
        h1_objs = [o for o in active if o["timeframe"] == "H1"]
        self.assertTrue(all(o["meta"].get("is_htf_projection") and o["meta"].get("source_timeframe") == "H1"
                            for o in h1_objs))
        self.assertTrue(any(o["meta"].get("htf_confluence") for o in active if o["timeframe"] == "M5"))
        marker = reg.find_by_dedup(SYMBOL, "M5", "bias_marker", BIAS_KEY)
        self.assertEqual(marker["source"]["origin"], "agent_controller")
        watches = [o for o in active if o["kind"] == "focus_region" and o["dedup_key"].startswith(WATCH_KEY_PREFIX)]
        self.assertEqual(len(watches), WATCHED_ZONE_LIMIT)
        for wz in watches:
            src = reg.get(wz["meta"]["source_object_id"])
            self.assertIsNotNone(src, wz["label"])
            self.assertEqual(src["state"], "active")
            self.assertEqual(src["kind"], wz["meta"]["source_kind"])
        an_meta = res["stage_meta"]["ANALYZE"]
        self.assertEqual(an_meta["htf_timeframes"], ["H1"])
        self.assertEqual(an_meta["watched_zone_count"], len(watches))
        self.assertEqual(an_meta["active_by_kind"]["bias_marker"], 1)

        code, objs = self._get(f"/api/chart/objects?symbol={SYMBOL}&state=active")
        self.assertEqual(code, 200)
        self.assertTrue(objs["only_view"])
        self.assertEqual(sorted(o["id"] for o in objs["objects"]), sorted(o["id"] for o in active))
        self.assertEqual({(o["timeframe"], o["kind"]) for o in objs["objects"]}, per)

        code, state = self._get("/api/state")
        self.assertEqual(code, 200)
        ws = state["chart_workspace"]
        self.assertTrue(ws["only_view"])
        self.assertEqual(ws["viewport"]["timeframe"], "M5")
        self.assertEqual(ws["bias"]["object_id"], marker["id"])
        self.assertEqual(ws["bias"]["bias"], marker["bias"])
        self.assertEqual(ws["bias"]["htf_biases"], marker["meta"]["htf_biases"])
        self.assertEqual(ws["active_object_count"], len(active))
        self.assertEqual(sum(ws["active_by_kind"].values()), len(active))
        self.assertEqual(sorted(z["id"] for z in ws["watched_zones"]), sorted(w["id"] for w in watches))
        for z in ws["watched_zones"]:
            self.assertEqual(reg.get(z["source_object_id"])["kind"], z["source_kind"])
            self.assertLessEqual(z["low"], z["high"])

        code, act = self._get(f"/api/chart/activity?symbol={SYMBOL}&limit=200")
        self.assertEqual(code, 200)
        analyze = [e for e in act["events"] if e["type"] == "LOOP_STAGE" and e["stage"] == "ANALYZE"]
        self.assertEqual(len(analyze), 1)
        self.assertEqual(analyze[0]["meta"]["htf_timeframes"], ["H1"])
        self.assertEqual(analyze[0]["meta"]["watched_zone_count"], len(watches))
        self.assertEqual(analyze[0]["outcome"], "ok")

    def test_second_cycle_on_same_bars_creates_no_objects(self):
        one = self._run()
        reg = self.app.chart_registry
        marker_id = reg.find_by_dedup(SYMBOL, "M5", "bias_marker", BIAS_KEY)["id"]
        known_ids = {o["id"] for o in reg.list_objects(symbol=SYMBOL)}
        two = self._run()
        self.assertEqual(two["stages"]["ANALYZE"], "ok")
        self.assertEqual(two["stage_meta"]["ANALYZE"]["created_count"], 0, two["stage_meta"]["ANALYZE"])
        self.assertEqual(reg.find_by_dedup(SYMBOL, "M5", "bias_marker", BIAS_KEY)["id"], marker_id)
        # Only the new decision's own signal and plan may appear; analysis objects are reused.
        new_objs = [o for o in reg.list_objects(symbol=SYMBOL) if o["id"] not in known_ids]
        self.assertTrue(all(o["kind"] in ("signal_marker", "entry_plan") for o in new_objs), new_objs)
        self.assertGreaterEqual(two["stage_meta"]["ANALYZE"]["updated_count"], one["stage_meta"]["ANALYZE"]["updated_count"])
        _check_bounded(self, reg, marker_id, 2)


if __name__ == "__main__":
    unittest.main()
