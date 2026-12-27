"""Phase 2 tests: autonomous PAPER loop, gated LIVE execution, transparency, adapters.

Run:
    python -m unittest trading_web.tests.test_phase2 -v
"""
from __future__ import annotations

import copy
import copy
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from trading_web.app import TradingWebApp, load_config  # noqa: E402
from trading_web.existing_systems import collect_existing_systems  # noqa: E402
from trading_web.live_broker import LiveAuditLog, LiveBroker, evaluate_live_order  # noqa: E402
from trading_web.onchart_bridge import council  # noqa: E402
from trading_web.onchart_bridge.memory import MemoryStore  # noqa: E402
from trading_web.server import make_server  # noqa: E402
from trading_web.tests.control_helpers import CONTROL_HEADERS, as_control  # noqa: E402
from trading_web.tests.test_trading_web import FakeExisting, FakeFCC  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Phase2FCC(FakeFCC):
    """FakeFCC with extra HOLD / CLOSE scenarios and optional latency."""

    def __init__(self, scenario="buy_approve", healthy=True, delay=0.0):
        super().__init__(scenario=scenario, healthy=healthy)
        self.delay = delay

    def complete_json(self, models, system, user, max_tokens=700, timeout=None, temperature=0.2):
        if self.delay:
            time.sleep(self.delay)
        if self.scenario in ("hold", "close") and "Thực thi" in system:
            with self._lock:
                self.calls.append({"models": list(models or []), "system": system[:80], "user": user[:120]})
            action = "HOLD" if self.scenario == "hold" else "CLOSE"
            return {"ok": True, "data": {"action": action, "regime": "TREND_UP", "confidence": 0.8,
                                         "uncertainty": 0.2, "abstain": False, "entry": 0, "sl": 0, "tp": 0,
                                         "risk_pct": 0.5, "rationale": f"Hội đồng khuyến nghị {action}."},
                    "model_used": "mock/model-test", "latency_ms": 7,
                    "attempts": [{"model": "mock/model-test", "ok": True, "latency_ms": 7}], "error": None}
        return super().complete_json(models, system, user, max_tokens, timeout, temperature)


class MockBroker:
    """In-memory broker standing in for MT5 in tests (never sends real orders)."""

    def __init__(self, equity=10000.0, balance=10000.0):
        self.account = {"login": 111, "server": "Mock-Demo", "currency": "USD", "equity": equity,
                        "balance": balance, "margin_free": equity, "is_demo": True}
        self.positions_list = []
        self.orders_list = []
        self.quotes = {
            "XAUUSDc": {"symbol": "XAUUSDc", "bid": 3600.0, "ask": 3600.2, "point": 0.001, "digits": 3,
                        "spread_points": 200.0, "tick_size": 0.001, "tick_value": 0.1, "contract_size": 1.0,
                        "lot_min": 0.01, "lot_step": 0.01, "lot_max": 50.0},
            "BTCUSDc": {"symbol": "BTCUSDc", "bid": 46900.0, "ask": 46905.0, "point": 0.01, "digits": 2,
                        "spread_points": 500.0, "tick_size": 0.01, "tick_value": 0.01, "contract_size": 0.01,
                        "lot_min": 0.01, "lot_step": 0.01, "lot_max": 50.0},
        }
        self.calls = []
        self.snapshot_calls = 0

    def snapshot(self, force=False):
        self.snapshot_calls += 1
        return {"ok": True, "read_only": True, "error": None, "account": copy.deepcopy(self.account),
                "positions": copy.deepcopy(self.positions_list), "orders": copy.deepcopy(self.orders_list),
                "quotes": copy.deepcopy(self.quotes), "terminal": {"connected": True}}

    def read_snapshot(self):
        return self.snapshot(force=False)

    def place_order(self, symbol, side, volume, sl=0.0, tp=0.0, comment="agi-webapp", magic=0):
        self.calls.append({"method": "place_order", "symbol": symbol, "side": side, "volume": volume,
                           "sl": sl, "tp": tp, "comment": comment, "magic": magic})
        return {"ok": True, "ticket": 5001, "retcode": 10009, "price": 3600.2 if side == "BUY" else 3600.0,
                "error": None}

    def close_position(self, ticket, magic=0, comment="agi-webapp close"):
        self.calls.append({"method": "close_position", "ticket": ticket, "magic": magic})
        return {"ok": True, "ticket": ticket, "retcode": 10009}

    def close_all(self, symbol="", magic=0):
        self.calls.append({"method": "close_all", "symbol": symbol, "magic": magic})
        return {"ok": True, "closed": [{"ticket": 5001, "ok": True}], "errors": [], "count": 1}


class Phase2Base(unittest.TestCase):
    scenario = "buy_approve"
    healthy = True
    enable_live = False

    def setUp(self):
        self._old_source = os.environ.get("TRADING_WEB_SOURCE")
        self._old_live = os.environ.get("TRADING_WEB_LIVE_EXECUTION_ENABLED")
        os.environ["TRADING_WEB_SOURCE"] = "demo"
        os.environ.pop("TRADING_WEB_LIVE_EXECUTION_ENABLED", None)
        self.tmp = tempfile.mkdtemp(prefix="trading_web_p2_")
        self.cfg = load_config()
        if self.enable_live:
            self.cfg["safety"] = {**(self.cfg.get("safety") or {}), "live_execution_enabled": True}
        self.broker = MockBroker()
        self.client = Phase2FCC(scenario=self.scenario, healthy=self.healthy)
        self.app = self.make_app()

    def make_app(self, client=None, start_scheduler=False):
        return TradingWebApp(self.cfg, state_dir=self.tmp, existing=FakeExisting(),
                             client=client or self.client, start_scheduler=start_scheduler,
                             broker=self.broker)

    def tearDown(self):
        try:
            self.app.shutdown()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)
            if self._old_source is None:
                os.environ.pop("TRADING_WEB_SOURCE", None)
            else:
                os.environ["TRADING_WEB_SOURCE"] = self._old_source
            if self._old_live is None:
                os.environ.pop("TRADING_WEB_LIVE_EXECUTION_ENABLED", None)
            else:
                os.environ["TRADING_WEB_LIVE_EXECUTION_ENABLED"] = self._old_live

    def wait_job(self, job_id, timeout=10.0):
        deadline = time.time() + timeout
        st = None
        while time.time() < deadline:
            _c, st = self.app.council_status(job_id)
            if st.get("status") != "running":
                return st
            time.sleep(0.02)
        return st


class AutoLoopTests(Phase2Base):
    def test_auto_config_bounds_and_persistence(self):
        code, res = self.app.set_auto({"enabled": True, "interval_sec": 30})
        self.assertEqual(code, 200, res)
        self.assertTrue(res["auto"]["enabled"])
        self.assertEqual(res["auto"]["interval_sec"], 30)
        self.assertIsNotNone(res["auto"]["next_cycle_at"])
        for bad in (29, 601, "abc"):
            code, res = self.app.set_auto({"enabled": True, "interval_sec": bad})
            self.assertEqual(code, 400, (bad, res))
        code, res = self.app.set_auto({"enabled": True, "interval_sec": 600, "symbols": ["XAUUSDc"]})
        self.assertEqual(code, 200, res)
        self.assertEqual(res["auto"]["symbols"], ["XAUUSDc"])
        code, res = self.app.set_auto({"symbols": ["NOPE"]})
        self.assertEqual(code, 400)
        # persisted to state dir; a brand-new app instance restores it.
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "auto_config.json")))
        app2 = self.make_app()
        try:
            self.assertTrue(app2.auto_cycle["enabled"])
            self.assertEqual(app2.auto_cycle["interval_sec"], 600)
            self.assertEqual(app2.auto_cycle["symbols"], ["XAUUSDc"])
            self.assertIsNotNone(app2.auto_cycle["next_cycle_at"])
            st = app2.get_state()
            self.assertTrue(st["auto"]["enabled"])
            self.assertEqual(st["council"]["auto_cycle"]["interval_sec"], 600)
        finally:
            app2.shutdown()

    def test_auto_tick_opens_paper_position_and_exposes_state(self):
        self.app.set_auto({"enabled": True, "interval_sec": 60})
        now = self.app.clock()
        # Not due yet -> nothing happens.
        r0 = self.app._auto_tick(now)
        self.assertFalse(r0["ran"])
        r1 = self.app._auto_tick(now + 61)
        self.assertTrue(r1["ran"], r1)
        self.assertEqual(r1["launched"], ["XAUUSDc"])
        deadline = time.time() + 10
        job = None
        while time.time() < deadline:
            with self.app._lock:
                running = [j for j in self.app._jobs.values() if j.get("symbol") == "XAUUSDc"]
            if running:
                job = running[-1]
                if job.get("status") != "running":
                    break
            time.sleep(0.02)
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "done", job.get("error"))
        v = job["result"]
        self.assertTrue(v["auto_cycle"])
        self.assertEqual(v["action"], "BUY")
        ex = v["execution"]
        self.assertTrue(ex["opened"], ex)
        self.assertEqual(ex["note"], f"đã tự động mở PAPER BUY {v['lot']} lot XAUUSDc @ {v['entry']}")
        st = self.app.get_state()
        self.assertEqual(len(st["positions"]), 1)
        pos = st["positions"][0]
        self.assertEqual(pos["source"], "AUTO")
        self.assertEqual(pos["decision_id"], v["id"])
        # the broker confirms prices at the symbol's precision (XAUUSDc: 3 digits), not the raw verdict mid
        self.assertAlmostEqual(pos["entry"], v["entry"], places=3)
        self.assertAlmostEqual(pos["sl"], v["sl"], places=3)
        self.assertAlmostEqual(pos["tp"], v["tp"], places=3)
        self.assertAlmostEqual(pos["lot"], v["lot"])
        self.assertEqual(st["orders"][0]["mode"], "PAPER")
        # state exposes auto status + countdown + history with execution detail
        self.assertTrue(st["auto"]["enabled"])
        self.assertIsNotNone(st["auto"]["remaining_sec"])
        self.assertGreaterEqual(st["council"]["history_limit"], 50)
        row = next(d for d in st["council"]["history"] if d["id"] == v["id"])
        self.assertEqual(len(row["agents"]), 3)
        self.assertIn("rationale", row["agents"][0])
        self.assertIn("model", row["agents"][0])
        self.assertTrue(row["execution"]["opened"])
        self.assertTrue(row["auto_cycle"])
        self.assertIsNone(row["outcome"])
        # second cycle opens a 2nd position; third is blocked by max_positions/risk veto.
        for _ in range(2):
            r = self.app._auto_tick(self.app.clock() + 61)
            if not r["ran"]:
                break
            deadline = time.time() + 10
            while time.time() < deadline:
                with self.app._lock:
                    js = [j for j in self.app._jobs.values() if j.get("delete_me") is None]
                if all(j.get("status") != "running" for j in js):
                    break
                time.sleep(0.02)
        st2 = self.app.get_state()
        self.assertLessEqual(len(st2["positions"]), int(self.app.risk_limits("XAUUSDc")["max_positions"]))
        # no duplicate open position per decision id
        dids = [p["decision_id"] for p in st2["positions"]]
        self.assertEqual(len(dids), len(set(dids)))

    def _wait_jobs(self, app):
        """Wait until no council job of ``app`` is running; returns the last job."""
        deadline = time.time() + 10
        job = None
        while time.time() < deadline:
            with app._lock:
                js = list(app._jobs.values())
            running = [j for j in js if j.get("status") == "running"]
            if js and not running:
                return js[-1]
            time.sleep(0.02)
        return job

    def _council_cycle_on_open_position(self, scenario):
        """Open a position with a normal auto cycle, then run one auto cycle of ``scenario`` on it."""
        self.app.set_auto({"enabled": True, "interval_sec": 60})
        r = self.app._auto_tick(self.app.clock() + 61)
        self.assertTrue(r["ran"], r)
        job = self._wait_jobs(self.app)
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "done", job.get("error"))
        v1 = job["result"]
        self.assertTrue(v1["execution"]["opened"], v1["execution"])
        self.assertEqual(len(self.app.paper.state["positions"]), 1)
        # The demo series is reseeded every 5 minutes; the second cycle must see the bars the entry
        # analysed, or a new break of structure could close the position as STRUCTURE_INVALIDATION.
        seen = {tf: self.app.market.get_market("XAUUSDc", tf, n, source="auto", force=True)
                for tf, n in (("M5", 300), ("H1", 200))}

        def same_market(symbol="XAUUSDc", timeframe="M5", limit=300, source="auto", force=False):
            out = copy.deepcopy(seen.get(timeframe) or seen["M5"])
            out["symbol"], out["timeframe"] = symbol, timeframe
            return out

        app2 = self.make_app(client=Phase2FCC(scenario=scenario))
        app2.market.get_market = same_market
        # (same state dir: app2 restores the ledger + auto config from disk)
        r2 = app2._auto_tick(app2.clock() + 61)
        self.assertTrue(r2["ran"], r2)
        job2 = self._wait_jobs(app2)
        self.assertIsNotNone(job2)
        self.assertEqual(job2["status"], "done", job2.get("error"))
        return app2, v1, job2["result"]

    def test_auto_hold_keeps_the_position(self):
        # A council HOLD never closes: only the broker's SL/TP, a strategy rule or a risk gate does.
        app2, v1, v2 = self._council_cycle_on_open_position("hold")
        try:
            self.assertEqual(v2["action"], "HOLD")
            ex = v2["execution"]
            self.assertEqual(ex["closed"], [], ex)
            self.assertFalse(ex["opened"])
            self.assertEqual(len(app2.paper.state["positions"]), 1)
            self.assertEqual(app2.paper.state["closed"], [])
            self.assertEqual(app2.memory.recent_outcomes(5), [])
            self.assertIsNone(app2.memory.decision_by_id(v1["id"])["outcome"])
        finally:
            app2.shutdown()

    def test_auto_close_closes_positions_and_records_outcome(self):
        app2, v1, v2 = self._council_cycle_on_open_position("close")
        try:
            self.assertEqual(v2["action"], "CLOSE")
            self.assertEqual(len(v2["execution"]["closed"]), 1, v2["execution"])
            self.assertEqual(app2.paper.state["positions"], [])
            closed = app2.paper.state["closed"]
            self.assertEqual(len(closed), 1)
            self.assertEqual(closed[0]["exit_reason"], "COUNCIL_CLOSE")
            self.assertEqual(closed[0]["id"], v2["execution"]["closed"][0])
            # outcome recorded in memory + linked back to decision history + lesson derived
            outcomes = app2.memory.recent_outcomes(5)
            self.assertEqual(len(outcomes), 1)
            self.assertTrue(outcomes[0]["lesson"])
            self.assertEqual(outcomes[0]["exit_reason"], "COUNCIL_CLOSE")
            row2 = app2.memory.decision_by_id(v2["id"])
            self.assertEqual(row2["action"], "CLOSE")
            self.assertEqual(row2["execution"]["closed"], v2["execution"]["closed"])
            row1 = app2.memory.decision_by_id(v1["id"])
            self.assertIsNotNone(row1["outcome"])
            self.assertEqual(row1["outcome"]["exit_reason"], "COUNCIL_CLOSE")
            self.assertEqual(row1["outcome"]["trade_id"], closed[0]["id"])
            stats = app2.paper.view({})["stats"]
            self.assertIn("total_pnl_r", stats)
            self.assertIn("streak", stats)
            self.assertEqual(stats["total_closed"], 1)
            # lessons are fed into subsequent analyst prompts (recall -> build_context_text)
            lessons = app2.memory.recall("XAUUSDc", "BUY", "", k=4)
            self.assertTrue(lessons)
            self.assertTrue(all(l.get("lesson") for l in lessons))
            ctx = council.build_context_text({"symbol": "XAUUSDc", "timeframe": "M5"}, {"trend": "TREND_UP"}, lessons, {})
            self.assertIn("BÀI HỌC", ctx.upper())
            self.assertIn(lessons[0]["lesson"][:20], ctx)
        finally:
            app2.shutdown()

    def test_sl_tp_auto_close_links_decision_outcome(self):
        self.app.set_auto({"enabled": True, "interval_sec": 60})
        r = self.app._auto_tick(self.app.clock() + 61)
        self.assertTrue(r["ran"], r)
        deadline = time.time() + 10
        job = None
        while time.time() < deadline:
            with self.app._lock:
                js = list(self.app._jobs.values())
            if js:
                job = js[-1]
                if job.get("status") != "running":
                    break
            time.sleep(0.02)
        v = job["result"]
        self.assertTrue(v["execution"]["opened"])
        # Simulate price moving to TP and get_state-ish mark cycle
        p = self.app.paper.state["positions"][0]
        hit = {"XAUUSDc": {"symbol": "XAUUSDc", "bid": p["tp"] + 1.0, "ask": p["tp"] + 1.2}}
        closed = self.app.paper.mark(hit)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["exit_reason"], "TP_HIT")
        self.app._record_paper_trade(closed[0])
        row = self.app.memory.decision_by_id(v["id"])
        self.assertIsNotNone(row["outcome"])
        self.assertEqual(row["outcome"]["outcome"], "WIN")
        self.assertGreater(row["outcome"]["pnl_r"], 0)
        stats = self.app.paper.view({})["stats"]
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["winrate"], 1.0)
        self.assertEqual(stats["streak"], 1)
        self.assertGreater(stats["total_pnl_r"], 0)

    def test_persistence_restores_paper_positions_equity_verdict_and_memory(self):
        self.app.set_auto({"enabled": True, "interval_sec": 60, "symbols": ["XAUUSDc"]})
        r = self.app._auto_tick(self.app.clock() + 61)
        self.assertTrue(r["ran"], r)
        deadline = time.time() + 10
        job = None
        while time.time() < deadline:
            with self.app._lock:
                js = list(self.app._jobs.values())
            if js:
                job = js[-1]
                if job.get("status") != "running":
                    break
            time.sleep(0.02)
        v = job["result"]
        st_before = self.app.get_state()
        self.assertEqual(len(st_before["positions"]), 1)
        app2 = self.make_app()
        try:
            st2 = app2.get_state()
            self.assertEqual(len(st2["positions"]), 1)
            self.assertEqual(st2["positions"][0]["id"], st_before["positions"][0]["id"])
            self.assertEqual(len(st2["equity_curve"]), len(st_before["equity_curve"]))
            self.assertEqual(st2["paper_stats"]["open_positions"], 1)
            self.assertTrue(st2["auto"]["enabled"])
            self.assertEqual(st2["auto"]["interval_sec"], 60)
            lat = app2.council_latest("XAUUSDc", "M5")["verdict"]
            self.assertIsNotNone(lat)
            self.assertEqual(lat["id"], v["id"])
            self.assertEqual(app2.memory.decision_count(), self.app.memory.decision_count())
        finally:
            app2.shutdown()

    def test_offline_fcc_backoff_and_cooldown(self):
        offline = Phase2FCC(scenario="buy_approve", healthy=False)
        app = self.make_app(client=offline)
        try:
            app.set_auto({"enabled": True, "interval_sec": 30})
            now = app.clock()
            r = app._auto_tick(now + 31)
            self.assertFalse(r["ran"])
            self.assertIn("FCC offline", r["skipped"])
            self.assertEqual(app.auto_cycle["consecutive_failures"], 1)
            self.assertIsNotNone(app.auto_cycle["cooldown_until"])
            self.assertGreater(app._fcc_cooldown_until, now)
            # within cooldown -> skipped, no extra health hammering
            r2 = app._auto_tick(now + 32)
            self.assertFalse(r2["ran"])
            self.assertIn("cooldown", r2["skipped"])
            # after cooldown with FCC still offline -> failures increase, backoff grows
            first_cool = app._fcc_cooldown_until
            app._fcc_health_at = 0.0
            r3 = app._auto_tick(first_cool + 1)
            self.assertFalse(r3["ran"])
            self.assertEqual(app.auto_cycle["consecutive_failures"], 2)
            self.assertGreater(app._fcc_cooldown_until, first_cool)
            # and it never opened a paper position while offline
            self.assertEqual(app.paper.state["positions"], [])
            # recovery resets streak/cooldown
            app._note_fcc_result(ok=True, error=None)
            self.assertEqual(app.auto_cycle["consecutive_failures"], 0)
            self.assertIsNone(app.auto_cycle["cooldown_until"])
        finally:
            app.shutdown()

    def test_no_overlapping_council_runs(self):
        slow = Phase2FCC(scenario="buy_approve", delay=0.4)
        app = self.make_app(client=slow)
        try:
            app.set_auto({"enabled": True, "interval_sec": 30})
            r = app._auto_tick(app.clock() + 31)
            self.assertTrue(r["ran"])
            self.assertEqual(len(r["launched"]), 1)
            # council is still running -> second tick must not launch another cycle
            r2 = app._auto_tick(app.clock() + 120)
            self.assertFalse(r2["ran"])
            self.assertIn("đang chạy", r2["skipped"])
            # direct run for the same symbol is deduped
            code, res = app.run_council_async("XAUUSDc", "M5", "demo")
            self.assertEqual(code, 202)
            self.assertTrue(res.get("dedup"))
        finally:
            app.shutdown()


class LiveDisabledTests(Phase2Base):
    enable_live = False

    def test_disabled_endpoints_return_403(self):
        self.assertFalse(self.app.live_execution_enabled)
        code, res = self.app.arm_live_execution({"confirm_live": True, "confirm_risk": True,
                                                 "confirm_phrase": "XAC NHAN LIVE"})
        self.assertEqual(code, 403)
        self.assertFalse(res["ok"])
        self.assertIn("đang tắt để an toàn", res["error"])
        # even if LIVE mode + a forged token, execution stays 403
        code, _ = self.app.set_mode({"mode": "LIVE", "confirm_live": True, "confirm_risk": True,
                                     "confirm_phrase": "LIVE READ-ONLY"})
        self.assertEqual(code, 200)
        self.app._live_token = "lv_forged"
        self.app._live_token_expires = time.time() + 600
        for fn, payload in ((self.app.live_order, {"token": "lv_forged", "symbol": "XAUUSDc", "side": "BUY", "volume": 0.01, "sl": 3595.0}),
                            (self.app.live_close, {"token": "lv_forged", "ticket": 1}),
                            (self.app.live_close_all, {"token": "lv_forged", "confirm": True})):
            code, res = fn(payload)
            self.assertEqual(code, 403, res)
            self.assertFalse(res["ok"])
        self.assertEqual(self.broker.calls, [])
        st = self.app.get_state()
        self.assertFalse(st["safety"]["live_execution_enabled"])
        self.assertFalse(st["safety"]["live_execution_active"])
        self.assertIn("đang tắt để an toàn", st["safety"]["live_note"])
        self.assertFalse(self.app.health()["live_execution_enabled"])
        # read-only snapshot still allowed (no real orders)
        ro = self.app.live_readonly_positions()
        self.assertTrue(ro["ok"])
        self.assertFalse(ro["live_execution_enabled"])

    def test_env_enables_live_only_when_explicit(self):
        old = os.environ.get("TRADING_WEB_LIVE_EXECUTION_ENABLED")
        try:
            os.environ["TRADING_WEB_LIVE_EXECUTION_ENABLED"] = "1"
            self.assertTrue(load_config()["safety"]["live_execution_enabled"])
            os.environ["TRADING_WEB_LIVE_EXECUTION_ENABLED"] = "0"
            self.assertFalse(load_config()["safety"]["live_execution_enabled"])
            os.environ.pop("TRADING_WEB_LIVE_EXECUTION_ENABLED", None)
            self.assertFalse(load_config()["safety"]["live_execution_enabled"])
            self.assertFalse(self.app.live_execution_enabled)
        finally:
            if old is not None:
                os.environ["TRADING_WEB_LIVE_EXECUTION_ENABLED"] = old


class LiveEnabledTests(Phase2Base):
    enable_live = True

    def _enter_live_mode(self):
        code, res = self.app.set_mode({"mode": "LIVE", "confirm_live": True, "confirm_risk": True,
                                       "confirm_phrase": "LIVE READ-ONLY"})
        self.assertEqual(code, 200, res)
        self.assertEqual(self.app.mode, "LIVE")

    def _arm(self):
        self._enter_live_mode()
        code, res = self.app.arm_live_execution({"confirm_live": True, "confirm_risk": True,
                                                 "confirm_phrase": "XAC NHAN LIVE"})
        self.assertEqual(code, 200, res)
        self.assertTrue(res["ok"])
        return res["token"]

    def test_arm_requires_phrase_flags_and_live_mode(self):
        self.assertTrue(self.app.live_execution_enabled)
        # arm before LIVE mode -> 403
        code, res = self.app.arm_live_execution({"confirm_live": True, "confirm_risk": True,
                                                 "confirm_phrase": "XAC NHAN LIVE"})
        self.assertEqual(code, 403, res)
        self._enter_live_mode()
        code, res = self.app.arm_live_execution({"confirm_live": True, "confirm_risk": True, "confirm_phrase": "SAI"})
        self.assertEqual(code, 400)
        code, res = self.app.arm_live_execution({"confirm_live": True, "confirm_phrase": "XAC NHAN LIVE"})
        self.assertEqual(code, 400)
        code, res = self.app.arm_live_execution({"confirm_live": True, "confirm_risk": True,
                                                 "confirm_phrase": "xac nhan live"})
        self.assertEqual(code, 200, res)
        self.assertTrue(res["token"].startswith("lv_"))
        self.assertTrue(self.app._live_session_armed())
        # leaving LIVE mode disarms
        code, res = self.app.set_mode({"mode": "PAPER"})
        self.assertEqual(code, 200)
        self.assertFalse(self.app._live_session_armed())

    def test_token_and_mode_required_for_orders(self):
        token = self._arm()
        code, res = self.app.live_order({"token": "wrong", "symbol": "XAUUSDc", "side": "BUY", "volume": 0.01, "sl": 3595.0})
        self.assertEqual(code, 403)
        self.assertEqual(self.broker.calls, [])
        # expired token
        self.app._live_token_expires = time.time() - 1
        code, res = self.app.live_order({"token": token, "symbol": "XAUUSDc", "side": "BUY", "volume": 0.01, "sl": 3595.0})
        self.assertEqual(code, 403)
        self.assertEqual(self.broker.calls, [])

    def test_risk_gates_reject_and_mock_broker_executes(self):
        token = self._arm()
        base = {"token": token, "symbol": "XAUUSDc", "side": "BUY", "volume": 0.05, "sl": 3595.0, "tp": 3610.0}

        def post(overrides=None, broker_setup=None):
            if broker_setup:
                broker_setup()
            payload = {**base, **(overrides or {})}
            return self.app.live_order(payload)

        # symbol whitelist
        code, res = post({"symbol": "EURUSD"})
        self.assertEqual(code, 400, res)
        self.assertIn("symbol_whitelist", res["error"])
        # missing SL
        code, res = post({"sl": 0})
        self.assertEqual(code, 400)
        self.assertIn("sl_required", res["error"])
        # volume cap
        code, res = post({"volume": 2.0})
        self.assertEqual(code, 400)
        self.assertIn("volume_cap", res["error"])
        # SL geometry (BUY sl above entry)
        code, res = post({"sl": 3601.0})
        self.assertEqual(code, 400)
        self.assertIn("sl_tp_geometry", res["error"])
        # max risk %: distance 5.2 * 0.5 lot * 100 = $260 = 2.6% > 0.5%
        code, res = post({"volume": 0.5})
        self.assertEqual(code, 400)
        self.assertIn("max_risk_pct", res["error"])
        # spread filter
        def wide_spread():
            self.broker.quotes["XAUUSDc"]["spread_points"] = 999.0
        code, res = post(broker_setup=wide_spread)
        self.assertEqual(code, 400)
        self.assertIn("spread_filter", res["error"])
        self.broker.quotes["XAUUSDc"]["spread_points"] = 200.0
        # max positions
        self.broker.positions_list = [{"ticket": 1, "symbol": "XAUUSDc"}, {"ticket": 2, "symbol": "XAUUSDc"}]
        code, res = post()
        self.assertEqual(code, 400)
        self.assertIn("max_positions", res["error"])
        self.broker.positions_list = []
        # daily loss stop (day state file)
        from datetime import datetime
        today = datetime.now().strftime("%Y-%m-%d")
        with open(os.path.join(self.tmp, "live_day_state.json"), "w", encoding="utf-8") as fh:
            json.dump({"date": today, "start_equity": 12000.0, "peak_equity": 12000.0}, fh)
        code, res = post()
        self.assertEqual(code, 400)
        self.assertIn("daily_loss_stop", res["error"])
        os.remove(os.path.join(self.tmp, "live_day_state.json"))
        # still no broker call after all rejected attempts
        self.assertEqual(self.broker.calls, [])
        # approved order -> mock broker called exactly once, audit written
        code, res = post()
        self.assertEqual(code, 200, res)
        self.assertTrue(res["ok"])
        self.assertEqual(res["result"]["ticket"], 5001)
        self.assertTrue(res["gates"]["approved"])
        self.assertEqual(len(self.broker.calls), 1)
        call = self.broker.calls[0]
        self.assertEqual(call["method"], "place_order")
        self.assertEqual(call["symbol"], "XAUUSDc")
        self.assertEqual(call["side"], "BUY")
        self.assertAlmostEqual(call["volume"], 0.05)
        self.assertAlmostEqual(call["sl"], 3595.0)
        self.assertEqual(call["magic"], int(self.app.live_cfg.get("magic", 0)))
        events = [e["event"] for e in self.app.live_audit.tail(50)]
        for ev in ("session_armed", "order_rejected_gates", "order_approved", "order_result"):
            self.assertIn(ev, events)
        # close single position
        code, res = self.app.live_close({"token": token, "ticket": 5001})
        self.assertEqual(code, 200, res)
        self.assertEqual(self.broker.calls[-1], {"method": "close_position", "ticket": 5001,
                                                 "magic": int(self.app.live_cfg.get("magic", 0))})
        # close_all requires confirm
        code, res = self.app.live_close_all({"token": token, "symbol": "XAUUSDc"})
        self.assertEqual(code, 400)
        code, res = self.app.live_close_all({"token": token, "symbol": "XAUUSDc", "confirm": True})
        self.assertEqual(code, 200, res)
        self.assertEqual(self.broker.calls[-1]["method"], "close_all")
        events = [e["event"] for e in self.app.live_audit.tail(100)]
        for ev in ("close_attempt", "close_result", "close_all_attempt", "close_all_result"):
            self.assertIn(ev, events)
        # disarm
        code, res = self.app.disarm_live_execution({})
        self.assertEqual(code, 200)
        self.assertFalse(self.app._live_session_armed())
        code, res = self.app.live_order(base)
        self.assertEqual(code, 403)

    def test_readonly_snapshot_positions_and_orders(self):
        self.broker.positions_list = [{"ticket": 77, "symbol": "XAUUSDc", "side": "BUY", "lot": 0.02, "entry": 3600.0,
                                       "price": 3602.0, "sl": 3590.0, "tp": 3620.0, "profit": 4.0}]
        self.broker.orders_list = [{"ticket": 88, "symbol": "XAUUSDc", "side": "BUY", "price_open": 3590.0,
                                    "volume_current": 0.02, "sl": 0.0, "tp": 0.0}]
        snap = self.app.live_readonly_positions()
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["positions"][0]["ticket"], 77)
        self.assertEqual(snap["orders"][0]["ticket"], 88)
        self.assertEqual(self.broker.calls, [])


class LiveBrokerAdapterTests(unittest.TestCase):
    def _cfg(self):
        return load_config()

    def test_live_broker_wraps_mt5_subprocess_protocol(self):
        calls = []

        def runner(payload, timeout):
            calls.append(payload)
            action = payload.get("action")
            if action == "snapshot":
                return {"ok": True, "account": {"equity": 5000.0, "balance": 5000.0, "currency": "USD"},
                        "positions": [{"ticket": 11, "symbol": "XAUUSDc", "side": "BUY", "lot": 0.01, "entry": 3600.0,
                                       "price": 3601.0, "sl": 3590.0, "tp": 3620.0, "profit": 1.0}],
                        "orders": [{"ticket": 12, "symbol": "XAUUSDc", "side": "SELL", "price_open": 3630.0,
                                    "volume_current": 0.01}],
                        "quotes": {"XAUUSDc": {"symbol": "XAUUSDc", "bid": 3601.0, "ask": 3601.2, "spread_points": 200}}}
            if action == "place_order":
                return {"ok": True, "ticket": 901, "retcode": 10009, "price": 3601.2}
            if action == "close_position":
                return {"ok": True, "ticket": payload["ticket"], "retcode": 10009}
            if action == "close_all":
                return {"ok": True, "closed": [{"ticket": 11, "ok": True}], "errors": []}
            return {"ok": False, "error": "unknown"}

        b = LiveBroker(self._cfg(), runner=runner)
        acct = b.account_info(force=True)
        self.assertEqual(acct["equity"], 5000.0)
        pos = b.positions()
        self.assertEqual(pos[0]["ticket"], 11)
        self.assertEqual(pos[0]["side"], "BUY")
        self.assertEqual(b.orders()[0]["ticket"], 12)
        # cached snapshot avoids re-calling runner
        n = len(calls)
        b.read_snapshot()
        self.assertEqual(len(calls), n)
        res = b.place_order("XAUUSDc", "BUY", 0.01, 3590.0, 3620.0, comment="t", magic=42)
        self.assertTrue(res["ok"])
        self.assertEqual(calls[-1]["action"], "place_order")
        self.assertEqual(calls[-1]["magic"], 42)
        self.assertEqual(calls[-1]["volume"], 0.01)
        res = b.close_position(11, magic=42)
        self.assertTrue(res["ok"])
        self.assertEqual(calls[-1]["action"], "close_position")
        self.assertEqual(calls[-1]["ticket"], 11)
        res = b.close_all("XAUUSDc", 42)
        self.assertTrue(res["ok"])
        self.assertEqual(calls[-1]["action"], "close_all")
        self.assertEqual(calls[-1]["symbol"], "XAUUSDc")
        # snapshot error path is defensive
        b2 = LiveBroker(self._cfg(), runner=lambda p, t: {"ok": False, "error": "terminal offline"})
        snap = b2.snapshot(force=True)
        self.assertFalse(snap["ok"])
        self.assertEqual(snap["positions"], [])
        self.assertEqual(b2.positions(), [])

    def test_evaluate_live_order_is_deterministic(self):
        quote = {"bid": 3600.0, "ask": 3600.2, "spread_points": 200, "tick_size": 0.001, "tick_value": 0.1,
                 "contract_size": 1.0, "lot_min": 0.01, "lot_step": 0.01}
        live_cfg = {"symbol_whitelist": ["XAUUSDc"], "max_risk_pct": 0.5, "daily_loss_stop_pct": 3.0,
                    "max_positions": 2, "max_spread_points": 350, "max_volume": 1.0}
        ok = evaluate_live_order({"symbol": "XAUUSDc", "side": "BUY", "volume": 0.05, "sl": 3595.0, "tp": 3610.0},
                                 account={"equity": 10000.0, "balance": 10000.0}, positions=[], quote=quote,
                                 day_state={"start_equity": 10000.0}, live_cfg=live_cfg)
        self.assertTrue(ok["approved"], ok["reasons"])
        self.assertLessEqual(ok["risk_pct"], 0.5)
        bad = evaluate_live_order({"symbol": "XAUUSDc", "side": "SELL", "volume": 0.05, "sl": 3590.0, "tp": 3620.0},
                                  account={"equity": 10000.0}, positions=[], quote=quote,
                                  day_state={"start_equity": 10000.0}, live_cfg=live_cfg)
        self.assertFalse(bad["approved"])
        self.assertTrue(any("sl_tp_geometry" in r for r in bad["reasons"]))

    def test_live_audit_log_atomic_tail(self):
        tmp = tempfile.mkdtemp(prefix="tw_audit_")
        try:
            log = LiveAuditLog(os.path.join(tmp, "audit.jsonl"))
            for i in range(5):
                log.append("evt", {"i": i})
            rows = log.tail(3)
            self.assertEqual([r["data"]["i"] for r in rows], [2, 3, 4])
            with open(os.path.join(tmp, "audit.jsonl"), "r", encoding="utf-8") as fh:
                self.assertEqual(len(fh.read().splitlines()), 5)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TransparencyAndAdaptersTests(unittest.TestCase):
    def test_memory_full_decision_and_outcome_link(self):
        tmp = tempfile.mkdtemp(prefix="tw_mem_")
        try:
            mem = MemoryStore(tmp, {"memory": {"max_decisions": 200}})
            verdict = {
                "id": "dec_x", "symbol": "XAUUSDc", "timeframe": "M5", "action": "BUY", "side": "BUY",
                "entry": 3600.2, "sl": 3595.0, "tp": 3610.0, "lot": 0.05, "risk_pct": 0.26, "confidence": 0.8,
                "uncertainty": 0.2, "regime": "TREND_UP", "abstain": False, "rationale": "test rationale",
                "summary_vi": "BUY", "latency_ms": 123, "bar_time": 1, "proposed": {"action": "BUY"},
                "votes": {"bull": 0.8}, "council": [
                    {"role": "structure", "title": "Cấu trúc", "stance": "BULL", "confidence": 0.85,
                     "uncertainty": 0.15, "rationale": "BOS tăng", "key_factors": ["EMA20 > EMA50"],
                     "model": "mock/m1", "latency_ms": 5, "ok": True},
                    {"role": "momentum", "title": "Động lượng", "stance": "BULL", "confidence": 0.7,
                     "uncertainty": 0.3, "rationale": "RSI", "key_factors": [], "model": "mock/m2",
                     "latency_ms": 6, "ok": True},
                ],
                "risk": {"approved": True, "veto": False, "veto_reasons": [], "checks": [{"name": "spread_filter", "passed": True}],
                         "caps_applied": [], "rr": 2.0, "risk_amount": 10.0, "effective_risk_pct": 0.26},
                "fcc": {"healthy": True, "model_used": "mock/m1", "latency_ms": 123, "degraded": False, "error": None},
            }
            mem.record_decision(verdict)
            mem.record_decision({**verdict, "id": "dec_y"})
            row = mem.decision_by_id("dec_x")
            self.assertEqual(len(row["agents"]), 2)
            self.assertEqual(row["agents"][0]["model"], "mock/m1")
            self.assertEqual(row["agents"][0]["latency_ms"], 5)
            self.assertEqual(row["risk"]["checks"][0]["name"], "spread_filter")
            self.assertEqual(row["fcc"]["model_used"], "mock/m1")
            mem.update_decision("dec_x", {"execution": {"opened": True, "position_id": "pp_1"}})
            mem.update_decision_outcome("dec_x", {"id": "pt_1", "position_id": "pp_1", "outcome": "WIN",
                                                  "pnl": 9.5, "pnl_r": 1.9, "exit": 3610.0,
                                                  "exit_reason": "TP_HIT", "closed_at": "t", "symbol": "XAUUSDc",
                                                  "side": "BUY", "lot": 0.05})
            row = mem.decision_by_id("dec_x")
            self.assertTrue(row["execution"]["opened"])
            self.assertEqual(row["outcome"]["outcome"], "WIN")
            self.assertEqual(row["outcome"]["pnl_r"], 1.9)
            # history limit 50
            for i in range(60):
                mem.record_decision({**verdict, "id": f"dec_bulk_{i}"})
            self.assertEqual(len(mem.recent_decisions(50)), 50)
            self.assertEqual(mem.stats()["decisions"], 62)
            # lessons / outcome stats
            mem.record_outcome({"symbol": "XAUUSDc", "side": "BUY", "outcome": "WIN", "pnl_r": 1.5,
                                "exit_reason": "TP_HIT"})
            mem.record_outcome({"symbol": "XAUUSDc", "side": "BUY", "outcome": "LOSS", "pnl_r": -1.0,
                                "exit_reason": "SL_HIT"})
            st = mem.stats()
            self.assertEqual(st["wins"], 1)
            self.assertEqual(st["losses"], 1)
            self.assertEqual(st["winrate"], 0.5)
            self.assertEqual(st["total_pnl_r"], 0.5)
            lessons = mem.lessons(5)
            self.assertEqual(len(lessons), 2)
            self.assertTrue(all(l.get("lesson") for l in lessons))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_existing_systems_counts_agi_memory_and_feed_lines(self):
        tmp = tempfile.mkdtemp(prefix="tw_dca_count_")
        try:
            dca = os.path.join(tmp, "dca-bot")
            os.makedirs(dca)
            with open(os.path.join(dca, "agi_memory.jsonl"), "w", encoding="utf-8") as fh:
                for i in range(3):
                    fh.write(json.dumps({"ts": f"2026-12-2{i}T00:00:00+00:00", "symbol": "XAUUSDc",
                                         "side": "BUY", "lesson": f"lesson {i}", "pnl_usc": 1.0}) + "\n")
            with open(os.path.join(dca, "agi_council_feed.jsonl"), "w", encoding="utf-8") as fh:
                for i in range(2):
                    fh.write(json.dumps({"ts": f"2026-12-2{i}T01:00:00+00:00", "symbol": "BTCUSDc",
                                         "judge_decision": "CONFIRM", "side": "BUY"}) + "\n")
            cfg = load_config()
            cfg["sources"] = {**(cfg.get("sources") or {}), "dca_bot_dir": dca}
            out = collect_existing_systems(cfg)
            d = out["dca_bot"]
            self.assertTrue(d["available"])
            self.assertEqual(d["memory"]["count"], 3)
            self.assertEqual(len(d["memory"]["recent"]), 3)
            self.assertEqual(d["council_feed_lines"], 2)
            self.assertEqual(d["council_feed"]["total_lines"], 2)
            self.assertEqual(d["council_feed"]["last"]["symbol"], "BTCUSDc")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Phase2HttpTests(Phase2Base):
    enable_live = False

    def setUp(self):
        super().setUp()
        self.server = make_server(self.app, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        finally:
            super().tearDown()

    def _req(self, method, path, body=None, expect=200):
        path, body = as_control(path, body) if method == "POST" else (path, body)
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json", **CONTROL_HEADERS} if data is not None else {})
        try:
            with _OPENER.open(req, timeout=15) as r:
                txt = r.read().decode("utf-8", errors="replace")
                self.assertEqual(r.status, expect, f"{method} {path}: {txt[:200]}")
                return json.loads(txt)
        except urllib.error.HTTPError as exc:
            txt = exc.read().decode("utf-8", errors="replace")
            self.assertEqual(exc.code, expect, f"{method} {path}: {txt[:200]}")
            return json.loads(txt)

    def test_http_auto_live_gate_and_state(self):
        auto = self._req("POST", "/api/auto", {"enabled": True, "interval_sec": 30})
        self.assertTrue(auto["ok"])
        self.assertTrue(auto["auto"]["enabled"])
        bad = self._req("POST", "/api/auto", {"enabled": True, "interval_sec": 5}, expect=400)
        self.assertFalse(bad["ok"])
        st = self._req("GET", "/api/state")
        self.assertTrue(st["auto"]["enabled"])
        self.assertIn("next_cycle_at", st["auto"])
        # disabled live endpoints -> 403
        arm = self._req("POST", "/api/live/arm", {"confirm_live": True, "confirm_risk": True,
                                                  "confirm_phrase": "XAC NHAN LIVE"}, expect=403)
        self.assertFalse(arm["ok"])
        order = self._req("POST", "/api/live/order", {"symbol": "XAUUSDc", "side": "BUY", "volume": 0.01,
                                                      "sl": 3590.0}, expect=403)
        self.assertFalse(order["ok"])
        self._req("POST", "/api/live/close", {"ticket": 1}, expect=403)
        self._req("POST", "/api/live/close_all", {"confirm": True}, expect=403)
        status = self._req("GET", "/api/live/status")
        self.assertFalse(status["live_execution_enabled"])
        self.assertFalse(status["armed"])
        pos = self._req("GET", "/api/live/positions")
        self.assertTrue(pos["ok"])
        self.assertFalse(pos["live_execution_enabled"])
        hist = self._req("GET", "/api/council/history?limit=50")
        self.assertTrue(hist["ok"])
        audit = self._req("GET", "/api/live/audit")
        self.assertTrue(audit["ok"])
        self.assertTrue(any(e["event"] == "arm_rejected_disabled" for e in audit["events"]))
        # static UI mentions safety wording for disabled live execution
        html = urllib.request.urlopen(f"http://127.0.0.1:{self.port}/static/app.js", timeout=5).read().decode("utf-8")
        self.assertIn("đang tắt để an toàn", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
