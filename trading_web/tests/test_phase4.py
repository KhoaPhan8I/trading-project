"""Phase 4 tests: unattended LIVE AUTO (mock broker only) + self-evolution engine.

Run:
    python -m unittest trading_web.tests.test_phase4 -v
"""
from __future__ import annotations

import copy
import json
import os
import random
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

from trading_web import evolution, live_auto  # noqa: E402
from trading_web.app import TradingWebApp, load_config  # noqa: E402
from trading_web.live_broker import evaluate_live_order  # noqa: E402
from trading_web.onchart_bridge import council, risk  # noqa: E402
from trading_web.onchart_bridge.memory import MemoryStore  # noqa: E402
from trading_web.server import make_server  # noqa: E402
from trading_web.tests.control_helpers import CONTROL_HEADERS, as_control  # noqa: E402
from trading_web.tests.test_phase2 import MockBroker, Phase2FCC  # noqa: E402
from trading_web.tests.test_trading_web import FakeExisting  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
MAGIC = 20261224


class LiveAutoMockBroker(MockBroker):
    """MockBroker with sequential tickets, failure injection and deal history."""

    def __init__(self, equity=10000.0, balance=10000.0):
        super().__init__(equity=equity, balance=balance)
        self.next_ticket = 5001
        self.fail_place = False
        self.fail_close = False
        self.auto_add_position = False
        self.deals = []
        self.closed_calls = []

    def place_order(self, symbol, side, volume, sl=0.0, tp=0.0, comment="agi-webapp", magic=0):
        self.calls.append({"method": "place_order", "symbol": symbol, "side": side, "volume": volume,
                           "sl": sl, "tp": tp, "comment": comment, "magic": magic})
        if self.fail_place:
            return {"ok": False, "error": "mock broker reject", "retcode": 10004}
        ticket = self.next_ticket
        self.next_ticket += 1
        q = self.quotes.get(symbol) or {}
        price = float(q.get("ask" if side == "BUY" else "bid") or 3600.0)
        res = {"ok": True, "ticket": ticket, "order": ticket, "deal": ticket + 100000,
               "retcode": 10009, "price": price, "error": None}
        if self.auto_add_position:
            self.positions_list.append({
                "ticket": ticket, "symbol": symbol, "side": side, "lot": volume,
                "volume": volume, "entry": price, "price": price, "sl": sl, "tp": tp,
                "profit": 0.0, "magic": magic, "comment": comment})
        return res

    def close_position(self, ticket, magic=0, comment="agi-webapp close"):
        self.calls.append({"method": "close_position", "ticket": ticket, "magic": magic})
        self.closed_calls.append({"ticket": ticket, "magic": magic})
        if self.fail_close:
            return {"ok": False, "error": "mock close reject"}
        self.positions_list = [p for p in self.positions_list if int(p.get("ticket") or 0) != int(ticket)]
        return {"ok": True, "ticket": ticket, "retcode": 10009, "price": 3600.0}

    def history(self, since_ts, magic=0):
        rows = [d for d in self.deals if int(d.get("magic") or 0) == int(magic)]
        return {"ok": True, "deals": rows, "error": None}


class ReflectionFCC(Phase2FCC):
    """FakeFCC that returns reflection JSON for the evolution prompt."""

    def __init__(self, lessons=None, suggestions=None, healthy=True, fail=False):
        super().__init__(scenario="buy_approve", healthy=healthy)
        self.reflection_lessons = lessons if lessons is not None else ["Tránh vào lệnh khi spread giãn rộng."]
        self.reflection_suggestions = suggestions if suggestions is not None else {"min_confidence": 0.62}
        self.reflection_fail = fail
        self.reflection_calls = []

    def complete_json(self, models, system, user, max_tokens=700, timeout=None, temperature=0.2):
        if "tự tiến hóa" in system or "BỘ PHẬN TỰ TIẾN HÓA" in system.upper():
            self.reflection_calls.append({"models": list(models or []), "system": system, "user": user})
            if self.reflection_fail:
                return {"ok": False, "data": None, "model_used": "", "latency_ms": 1, "attempts": [], "error": "mock reflection error"}
            return {"ok": True, "data": {"lessons": self.reflection_lessons,
                                         "suggestions": self.reflection_suggestions,
                                         "summary_vi": "Tổng kết reflection."},
                    "model_used": "mock/reflection-model", "latency_ms": 9,
                    "attempts": [{"model": "mock/reflection-model", "ok": True}], "error": None}
        return super().complete_json(models, system, user, max_tokens, timeout, temperature)


class LiveAutoBase(unittest.TestCase):
    enable_live = True
    scenario = "buy_approve"
    live_overrides: dict = {}
    evolution_overrides: dict = {}

    def setUp(self):
        self._old_source = os.environ.get("TRADING_WEB_SOURCE")
        self._old_live = os.environ.get("TRADING_WEB_LIVE_EXECUTION_ENABLED")
        self._old_evo = os.environ.get("TRADING_WEB_EVOLUTION_ENABLED")
        os.environ["TRADING_WEB_SOURCE"] = "demo"
        os.environ.pop("TRADING_WEB_LIVE_EXECUTION_ENABLED", None)
        os.environ.pop("TRADING_WEB_EVOLUTION_ENABLED", None)
        self.tmp = tempfile.mkdtemp(prefix="trading_web_p4_")
        self.now = [1710000000.0]
        self.cfg = load_config()
        if self.enable_live:
            self.cfg["safety"] = {**(self.cfg.get("safety") or {}), "live_execution_enabled": True}
        if self.live_overrides:
            self.cfg["live"] = {**(self.cfg.get("live") or {}), **self.live_overrides}
        if self.evolution_overrides:
            self.cfg["evolution"] = {**(self.cfg.get("evolution") or {}), **self.evolution_overrides}
        self.broker = LiveAutoMockBroker()
        self.client = Phase2FCC(scenario=self.scenario, healthy=True)
        self.app = self.make_app()

    def make_app(self, client=None, broker=None, cfg=None, start_scheduler=False):
        return TradingWebApp(cfg or self.cfg, state_dir=self.tmp, existing=FakeExisting(),
                             client=client or self.client, clock=lambda: self.now[0],
                             start_scheduler=start_scheduler, broker=broker or self.broker)

    def tearDown(self):
        try:
            self.app.shutdown()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)
            for key, old in (("TRADING_WEB_SOURCE", self._old_source),
                             ("TRADING_WEB_LIVE_EXECUTION_ENABLED", self._old_live),
                             ("TRADING_WEB_EVOLUTION_ENABLED", self._old_evo)):
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old

    def enter_live(self, app=None):
        app = app or self.app
        code, res = app.set_mode({"mode": "LIVE", "confirm_live": True, "confirm_risk": True,
                                  "confirm_phrase": "LIVE READ-ONLY"})
        self.assertEqual(code, 200, res)
        self.assertEqual(app.mode, "LIVE")

    def arm_auto(self, app=None, **extra):
        app = app or self.app
        self.enter_live(app)
        payload = {"confirm_auto_risk": True, "confirm_phrase": "XAC NHAN LIVE", **extra}
        code, res = app.arm_live_auto(payload)
        self.assertEqual(code, 200, res)
        self.assertTrue(res["ok"])
        return res

    def wait_all_jobs(self, app=None, timeout=10.0):
        app = app or self.app
        deadline = time.time() + timeout
        while time.time() < deadline:
            with app._lock:
                js = list(app._jobs.values())
            if js and all(j.get("status") != "running" for j in js):
                return js[-1]
            time.sleep(0.02)
        with app._lock:
            js = list(app._jobs.values())
        return js[-1] if js else None

    def run_auto_cycle(self, app=None, advance=61):
        app = app or self.app
        app.set_auto({"enabled": True, "interval_sec": 60, "symbols": ["XAUUSDc"]})
        self.now[0] += advance
        r = app._auto_tick(self.now[0])
        self.assertTrue(r["ran"], r)
        job = self.wait_all_jobs(app)
        self.assertIsNotNone(job)
        self.assertEqual(job.get("status"), "done", job.get("error"))
        return job["result"]


# ------------------------------------------------------------------ arming
class LiveAutoArmTests(LiveAutoBase):
    enable_live = False

    def test_arm_disabled_returns_403_and_audits(self):
        code, res = self.app.arm_live_auto({"confirm_auto_risk": True, "confirm_phrase": "XAC NHAN LIVE"})
        self.assertEqual(code, 403, res)
        self.assertFalse(res["ok"])
        events = [e["event"] for e in self.app.live_audit.tail(20)]
        self.assertIn("live_auto_arm_rejected_disabled", events)
        st = self.app.live_auto_status()
        self.assertFalse(st["enabled"])
        self.assertFalse(st["armed"])
        self.assertEqual(st["status_label"], "TẮT")
        self.assertEqual(self.broker.calls, [])

    def test_arm_persistence_disarm_and_phrase(self):
        self.app.live_execution_enabled = True
        self.app.cfg["safety"]["live_execution_enabled"] = True
        # mode PAPER -> 403 with audit
        code, res = self.app.arm_live_auto({"confirm_auto_risk": True, "confirm_phrase": "XAC NHAN LIVE"})
        self.assertEqual(code, 403, res)
        self.assertIn("live_auto_arm_rejected_mode", [e["event"] for e in self.app.live_audit.tail(20)])
        self.enter_live()
        # wrong phrase / missing confirm_auto_risk -> 400
        code, res = self.app.arm_live_auto({"confirm_auto_risk": True, "confirm_phrase": "SAI"})
        self.assertEqual(code, 400, res)
        code, res = self.app.arm_live_auto({"confirm_phrase": "XAC NHAN LIVE"})
        self.assertEqual(code, 400, res)
        self.assertIn("live_auto_arm_rejected_confirm", [e["event"] for e in self.app.live_audit.tail(20)])
        # valid (case-insensitive phrase), note records file fields
        code, res = self.app.arm_live_auto({"confirm_auto_risk": True, "confirm_live": True,
                                            "confirm_phrase": "xac nhan live", "note": "test arm"})
        self.assertEqual(code, 200, res)
        self.assertTrue(res["armed"])
        self.assertEqual(res["ttl_sec"], 604800)
        state_path = os.path.join(self.tmp, "live_auto_state.json")
        self.assertTrue(os.path.isfile(state_path))
        with open(state_path, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertTrue(saved["armed"])
        self.assertIsNotNone(saved["armed_at"])
        self.assertIsNotNone(saved["expires_at"])
        self.assertEqual(saved["note"], "test arm")
        self.assertIn("armed_by", saved)
        st = self.app.live_auto_status()
        self.assertTrue(st["armed"])
        self.assertTrue(st["active"])
        self.assertTrue(st["expires_at_iso"])
        self.assertIn("live_auto_armed", [e["event"] for e in self.app.live_audit.tail(30)])
        # disarm
        code, res = self.app.disarm_live_auto({"reason": "test"})
        self.assertEqual(code, 200, res)
        self.assertFalse(self.app.live_auto_status()["armed"])
        self.assertIn("live_auto_disarmed", [e["event"] for e in self.app.live_audit.tail(30)])

    def test_arm_persists_across_restart_and_expires(self):
        self.app.live_execution_enabled = True
        self.app.cfg["safety"]["live_execution_enabled"] = True
        self.arm_auto()
        app2 = self.make_app()
        try:
            st2 = app2.live_auto_status()
            self.assertTrue(st2["armed"])
            self.assertFalse(st2["active"])  # mode resets PAPER on restart (safety default)
            self.enter_live(app2)
            self.assertTrue(app2.live_auto_status()["active"])
            # expire by advancing clock beyond TTL
            self.now[0] += 604801
            st3 = app2.live_auto_status()
            self.assertFalse(st3["armed"])
            self.assertFalse(st3["active"])
            self.assertIn("live_auto_expired", [e["event"] for e in app2.live_audit.tail(40)])
            app3 = self.make_app()
            try:
                self.assertFalse(app3.live_auto_status()["armed"])
            finally:
                app3.shutdown()
        finally:
            app2.shutdown()

    def test_circuit_breaker_blocks_arm_and_resets(self):
        self.app.live_execution_enabled = True
        self.app.cfg["safety"]["live_execution_enabled"] = True
        self.enter_live()
        today = live_auto.day_str(self.now[0])
        with open(os.path.join(self.tmp, "live_performance.json"), "w", encoding="utf-8") as fh:
            json.dump({"open": [], "closed": [], "day": {
                "date": today, "trades": 1, "realized_pnl": -10.0,
                "consecutive_losses": 2, "errors": 0, "last_attempt_ts": {}}}, fh)
        app2 = self.make_app()
        try:
            app2.live_execution_enabled = True
            app2.cfg["safety"]["live_execution_enabled"] = True
            self.enter_live(app2)
            st = app2.live_auto_status()
            self.assertTrue(st["circuit_breaker"]["open"])
            self.assertEqual(st["status_label"], "KHÓA CIRCUIT BREAKER")
            self.assertEqual(st["circuit_breaker"]["reason"], "max_consecutive_losses")
            code, res = app2.arm_live_auto({"confirm_auto_risk": True, "confirm_phrase": "XAC NHAN LIVE"})
            self.assertEqual(code, 423, res)
            self.assertIn("live_auto_arm_rejected_circuit", [e["event"] for e in app2.live_audit.tail(30)])
            # manual reset clears the lock
            code, res = app2.disarm_live_auto({"reset_circuit": True})
            self.assertEqual(code, 200)
            self.assertFalse(app2.live_auto_status()["circuit_breaker"]["open"])
            code, res = app2.arm_live_auto({"confirm_auto_risk": True, "confirm_phrase": "XAC NHAN LIVE"})
            self.assertEqual(code, 200, res)
        finally:
            app2.shutdown()


# --------------------------------------------------------------- execution
class LiveAutoExecutionTests(LiveAutoBase):
    enable_live = True
    scenario = "buy_approve"

    def test_buy_opens_mock_live_order_with_own_magic_sl_tp(self):
        self.arm_auto()
        v = self.run_auto_cycle()
        self.assertEqual(v["action"], "BUY")
        ex = v["execution"]
        self.assertTrue(ex["opened"], ex)
        self.assertTrue(ex["live"])
        self.assertEqual(ex["magic"], MAGIC)
        place = [c for c in self.broker.calls if c["method"] == "place_order"]
        self.assertEqual(len(place), 1, self.broker.calls)
        call = place[0]
        self.assertEqual(call["symbol"], "XAUUSDc")
        self.assertEqual(call["side"], "BUY")
        self.assertEqual(call["magic"], MAGIC)
        self.assertGreater(call["sl"], 0)
        self.assertGreater(call["tp"], 0)
        self.assertGreater(call["volume"], 0)
        self.assertLessEqual(call["volume"], float(self.cfg["live"]["max_volume"]))
        self.assertEqual(call["comment"], "agi-web-auto")
        # PAPER untouched (no PAPER position opened in LIVE mode)
        self.assertEqual(self.app.paper.state["positions"], [])
        events = [e["event"] for e in self.app.live_audit.tail(50)]
        for ev in ("live_auto_armed", "live_auto_order_approved", "live_auto_order_result", "live_auto_trade_opened"):
            self.assertIn(ev, events)
        st = self.app.get_state()
        self.assertEqual(st["live_auto"]["performance"]["open"], 1)
        self.assertEqual(st["live_auto"]["armed"], True)
        self.assertEqual(st["safety"]["live_auto_armed"], True)
        self.assertEqual(st["live_auto"]["magic"], MAGIC)

    def test_risk_veto_blocks_entry_and_audits_reasons(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["live"] = {**cfg["live"], "max_volume": 0.001}
        app = self.make_app(cfg=cfg)
        try:
            self.arm_auto(app)
            v = self.run_auto_cycle(app)
            self.assertEqual(v["action"], "BUY")
            ex = v["execution"]
            self.assertFalse(ex["opened"])
            self.assertIn("BỊ CHẶN", ex["note"])
            self.assertEqual([c for c in self.broker.calls if c["method"] == "place_order"], [])
            blocked = [e for e in self.app.live_audit.tail(50) if e["event"] == "live_auto_blocked"]
            self.assertTrue(blocked)
            reasons = " ".join(blocked[-1]["data"].get("reasons") or [])
            self.assertIn("volume_cap", reasons)
            self.assertEqual(app.paper.state["positions"], [])
        finally:
            app.shutdown()

    def test_close_only_own_magic_never_touches_other_ea(self):
        self.broker.positions_list = [
            {"ticket": 900, "symbol": "XAUUSDc", "side": "SELL", "lot": 0.15, "entry": 3650.0,
             "price": 3640.0, "sl": 3660.0, "tp": 0.0, "profit": 50.0, "magic": 0},
            {"ticket": 901, "symbol": "XAUUSDc", "side": "SELL", "lot": 0.02, "entry": 3650.0,
             "price": 3640.0, "sl": 3660.0, "tp": 0.0, "profit": 6.0, "magic": MAGIC},
        ]
        close_client = Phase2FCC(scenario="close")
        self.app.client = close_client
        self.arm_auto()
        self.app.set_auto({"enabled": True, "interval_sec": 60, "symbols": ["XAUUSDc"]})
        self.now[0] += 61
        r = self.app._auto_tick(self.now[0])
        self.assertTrue(r["ran"], r)
        job = self.wait_all_jobs()
        v = job["result"]
        self.assertEqual(v["action"], "CLOSE")
        ex = v["execution"]
        self.assertFalse(ex["opened"])
        self.assertEqual(ex["closed"], [901])
        closes = [c for c in self.broker.calls if c["method"] == "close_position"]
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["ticket"], 901)
        self.assertEqual(closes[0]["magic"], MAGIC)
        # other EA position remains untouched
        self.assertTrue(any(int(p["ticket"]) == 900 for p in self.broker.positions_list))
        events = [e["event"] for e in self.app.live_audit.tail(50)]
        self.assertIn("live_auto_close_attempt", events)
        self.assertIn("live_auto_close_result", events)

    def test_dedupe_blocks_duplicate_same_symbol_entry(self):
        self.arm_auto()
        v1 = self.run_auto_cycle()
        self.assertTrue(v1["execution"]["opened"])
        # next cycle: council still BUY; own tracked open position must block duplicate
        self.now[0] += 61
        r = self.app._auto_tick(self.now[0])
        self.assertTrue(r["ran"], r)
        job = self.wait_all_jobs()
        v2 = job["result"]
        self.assertEqual(v2["action"], "BUY")
        self.assertFalse(v2["execution"]["opened"])
        self.assertIn("BỊ CHẶN", v2["execution"]["note"])
        self.assertEqual(len([c for c in self.broker.calls if c["method"] == "place_order"]), 1)
        blocked = [e for e in self.app.live_audit.tail(80) if e["event"] == "live_auto_blocked"]
        self.assertTrue(any("one_position_per_symbol" in " ".join(e["data"].get("reasons") or []) for e in blocked))

    def test_other_magic_position_does_not_block_or_get_closed(self):
        self.broker.positions_list = [
            {"ticket": 900, "symbol": "XAUUSDc", "side": "SELL", "lot": 0.15, "entry": 3650.0,
             "price": 3640.0, "sl": 3660.0, "tp": 0.0, "profit": 50.0, "magic": 0},
        ]
        self.arm_auto()
        v = self.run_auto_cycle()
        self.assertTrue(v["execution"]["opened"], v["execution"])
        self.assertEqual(len([c for c in self.broker.calls if c["method"] == "place_order"]), 1)
        self.assertEqual([c for c in self.broker.calls if c["method"] == "close_position"], [])
        self.assertTrue(any(int(p["ticket"]) == 900 for p in self.broker.positions_list))

    def test_daily_loss_circuit_breaker_locks_and_disarms(self):
        self.arm_auto()
        today = live_auto.day_str(self.now[0])
        with open(os.path.join(self.tmp, "live_day_state.json"), "w", encoding="utf-8") as fh:
            json.dump({"date": today, "start_equity": 12000.0, "peak_equity": 12000.0}, fh)
        v = self.run_auto_cycle()
        self.assertEqual(v["action"], "BUY")
        self.assertFalse(v["execution"]["opened"])
        self.assertEqual([c for c in self.broker.calls if c["method"] == "place_order"], [])
        st = self.app.live_auto_status()
        self.assertTrue(st["circuit_breaker"]["open"])
        self.assertEqual(st["circuit_breaker"]["reason"], "daily_loss_stop")
        self.assertFalse(st["armed"])
        self.assertEqual(st["status_label"], "KHÓA CIRCUIT BREAKER")
        events = [e["event"] for e in self.app.live_audit.tail(60)]
        self.assertIn("live_auto_circuit_breaker", events)
        code, res = self.app.arm_live_auto({"confirm_auto_risk": True, "confirm_phrase": "XAC NHAN LIVE"})
        self.assertEqual(code, 423)
        # subsequent cycle stays blocked without broker calls
        self.now[0] += 61
        self.app._auto_tick(self.now[0])
        self.wait_all_jobs()
        self.assertEqual([c for c in self.broker.calls if c["method"] == "place_order"], [])

    def _simulate_tracked_close(self, ticket, exit_quote, deal=None):
        # mark seen_open (ticket echoed by broker) then remove from broker positions
        self.broker.positions_list = [{
            "ticket": ticket, "symbol": "XAUUSDc", "side": "BUY", "lot": 0.01,
            "entry": 3600.2, "price": 3600.2, "sl": 3588.0, "tp": 3623.0,
            "profit": 0.0, "magic": MAGIC}]
        self.app._sync_live_performance(snap=self.broker.snapshot(force=True), now=self.now[0], force=True)
        self.broker.positions_list = []
        q = self.broker.quotes["XAUUSDc"]
        orig_bid, orig_ask = q["bid"], q["ask"]
        q["bid"], q["ask"] = exit_quote
        if deal is not None:
            self.broker.deals = [deal]
        try:
            self.app._sync_live_performance(snap=self.broker.snapshot(force=True), now=self.now[0], force=True)
        finally:
            q["bid"], q["ask"] = orig_bid, orig_ask

    def test_consecutive_losses_circuit_breaker_stops(self):
        self.arm_auto()
        v1 = self.run_auto_cycle()
        self.assertTrue(v1["execution"]["opened"], v1["execution"])
        t1 = v1["execution"]["ticket"]
        # force a losing fallback close (quote below SL)
        self._simulate_tracked_close(t1, (3500.0, 3500.2))
        perf = self.app.live_auto_status()["performance"]
        self.assertEqual(perf["closed"], 1)
        self.assertEqual(perf["losses"], 1)
        self.assertEqual(perf["consecutive_losses"], 1)
        self.assertFalse(self.app.live_auto_status()["circuit_breaker"]["open"])
        # second cycle -> second loss via broker deal history
        self.now[0] += 61
        r = self.app._auto_tick(self.now[0])
        self.assertTrue(r["ran"], r)
        job = self.wait_all_jobs()
        self.assertTrue(job["result"]["execution"]["opened"], job["result"]["execution"])
        t2 = job["result"]["execution"]["ticket"]
        deal = {"ticket": 777, "position_id": t2, "entry": 1, "type": 1, "price": 3500.0,
                "volume": 0.01, "profit": -100.0, "swap": 0.0, "commission": 0.0, "fee": 0.0,
                "time": int(self.now[0]), "magic": MAGIC}
        self._simulate_tracked_close(t2, (3500.0, 3500.2), deal=deal)
        st = self.app.live_auto_status()
        self.assertTrue(st["circuit_breaker"]["open"])
        self.assertEqual(st["circuit_breaker"]["reason"], "max_consecutive_losses")
        self.assertFalse(st["armed"])
        self.assertEqual(st["status_label"], "KHÓA CIRCUIT BREAKER")
        perf = st["performance"]
        self.assertEqual(perf["losses"], 2)
        self.assertEqual(perf["winrate"], 0.0)
        self.assertLess(perf["expectancy_r"], 0)
        self.assertLess(perf["today_pnl"], 0)
        self.assertIn("live_auto_trade_closed", [e["event"] for e in self.app.live_audit.tail(80)])
        self.assertIn("live_auto_circuit_breaker", [e["event"] for e in self.app.live_audit.tail(80)])
        # arm is blocked while circuit open
        code, _ = self.app.arm_live_auto({"confirm_auto_risk": True, "confirm_phrase": "XAC NHAN LIVE"})
        self.assertEqual(code, 423)

    def test_live_performance_win_and_deal_history(self):
        self.arm_auto()
        v1 = self.run_auto_cycle()
        t1 = v1["execution"]["ticket"]
        deal = {"ticket": 888, "position_id": t1, "entry": 1, "type": 1, "price": 3623.0,
                "volume": 0.01, "profit": 250.0, "swap": -1.0, "commission": -0.5, "fee": 0.0,
                "time": int(self.now[0]), "magic": MAGIC}
        self._simulate_tracked_close(t1, (3623.0, 3623.2), deal=deal)
        perf = self.app.live_auto_status()["performance"]
        self.assertEqual(perf["closed"], 1)
        self.assertEqual(perf["wins"], 1)
        self.assertEqual(perf["winrate"], 1.0)
        self.assertAlmostEqual(perf["total_pnl"], 248.5, places=2)
        self.assertGreater(perf["expectancy_r"], 0)
        self.assertGreater(perf["today_pnl"], 0)
        self.assertEqual(perf["today_trades"], 1)
        self.assertEqual(self.app.live_auto_status()["circuit_breaker"]["open"], False)

    def test_fcc_offline_blocks_live_auto_order(self):
        self.arm_auto()
        self.app.set_auto({"enabled": True, "interval_sec": 60, "symbols": ["XAUUSDc"]})
        self.client.healthy = False
        self.app._fcc_health_at = 0.0
        self.app._refresh_fcc_health(force=True)
        verdict = {
            "id": "dec_offline_test", "symbol": "XAUUSDc", "action": "BUY", "side": "BUY",
            "entry": 3600.2, "sl": 3588.0, "tp": 3623.0, "lot": 0.01, "confidence": 0.82,
            "uncertainty": 0.18, "regime": "TREND_UP",
            "votes": {"bull": 1.0, "bear": 0.0, "neutral": 0.0},
            "risk": {"approved": True, "veto": False, "veto_reasons": [], "rr": 2.0},
            "fcc": {"healthy": True},
        }
        ex = self.app._process_live_auto_verdict(verdict, None)
        self.assertFalse(ex["opened"])
        self.assertIn("FCC OFFLINE", ex["note"])
        self.assertEqual(self.broker.calls, [])
        blocked = [e for e in self.app.live_audit.tail(30) if e["event"] == "live_auto_blocked"]
        self.assertTrue(blocked)
        self.assertIn("fcc_offline", blocked[-1]["data"].get("reason"))

    def test_retry_cooldown_prevents_tight_loop(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["live"] = {**cfg["live"], "order_retry_cooldown_sec": 120.0}
        self.broker.fail_place = True
        app = self.make_app(cfg=cfg)
        try:
            self.arm_auto(app)
            v1 = self.run_auto_cycle(app)
            self.assertFalse(v1["execution"]["opened"])
            self.assertIn("từ chối", v1["execution"]["note"])
            self.assertEqual(len([c for c in self.broker.calls if c["method"] == "place_order"]), 1)
            # next cycle 61s later is within 120s cooldown -> blocked without broker call
            self.now[0] += 61
            r = app._auto_tick(self.now[0])
            self.assertTrue(r["ran"], r)
            job = self.wait_all_jobs(app)
            self.assertIn("tạm hoãn retry", job["result"]["execution"]["note"])
            self.assertEqual(len([c for c in self.broker.calls if c["method"] == "place_order"]), 1)
            blocked = [e for e in app.live_audit.tail(60) if e["event"] == "live_auto_blocked"]
            self.assertTrue(any("retry_cooldown" in str(e["data"].get("reason")) for e in blocked))
        finally:
            app.shutdown()

    def test_too_many_errors_trips_circuit_breaker(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["live"] = {**cfg["live"], "max_errors": 1}
        self.broker.fail_place = True
        app = self.make_app(cfg=cfg)
        try:
            self.arm_auto(app)
            v = self.run_auto_cycle(app)
            self.assertFalse(v["execution"]["opened"])
            st = app.live_auto_status()
            self.assertTrue(st["circuit_breaker"]["open"])
            self.assertEqual(st["circuit_breaker"]["reason"], "too_many_errors")
            self.assertEqual(st["status_label"], "KHÓA CIRCUIT BREAKER")
        finally:
            app.shutdown()

    def test_disarm_and_expiry_stop_orders(self):
        self.arm_auto()
        self.app.disarm_live_auto({"reason": "test_stop"})
        v1 = self.run_auto_cycle()
        self.assertFalse(v1["execution"]["opened"])
        self.assertEqual([c for c in self.broker.calls if c["method"] == "place_order"], [])
        self.assertTrue(any("live_auto_not_armed" in str(e["data"].get("reason"))
                            for e in self.app.live_audit.tail(50) if e["event"] == "live_auto_blocked"))
        # re-arm then expire
        self.arm_auto()
        self.now[0] += 604801
        self.now[0] += 61
        r = self.app._auto_tick(self.now[0])
        self.assertTrue(r["ran"], r)
        job = self.wait_all_jobs()
        self.assertFalse(job["result"]["execution"]["opened"])
        self.assertEqual([c for c in self.broker.calls if c["method"] == "place_order"], [])
        self.assertFalse(self.app.live_auto_status()["armed"])
        self.assertIn("live_auto_expired", [e["event"] for e in self.app.live_audit.tail(80)])

    def test_paper_mode_still_opens_paper_not_live(self):
        self.arm_auto()
        # switch back to PAPER: live auto persisted arm but execution requires mode LIVE
        code, _ = self.app.set_mode({"mode": "PAPER"})
        self.assertEqual(code, 200)
        v = self.run_auto_cycle()
        self.assertEqual(v["action"], "BUY")
        self.assertTrue(v["execution"]["opened"], v["execution"])
        self.assertIn("PAPER", v["execution"]["note"])
        self.assertEqual([c for c in self.broker.calls if c["method"] == "place_order"], [])
        self.assertEqual(len(self.app.paper.state["positions"]), 1)
        self.assertNotIn("live_auto_order_approved", [e["event"] for e in self.app.live_audit.tail(50)])

    def test_evaluate_live_auto_entry_and_hard_risk_cap(self):
        verdict = {
            "symbol": "XAUUSDc", "action": "BUY", "sl": 3595.0, "tp": 3610.0, "lot": 0.05,
            "confidence": 0.82, "uncertainty": 0.18, "regime": "TREND_UP",
            "votes": {"bull": 1.0, "bear": 0.0, "neutral": 0.0},
            "risk": {"approved": True, "veto": False, "rr": 1.0},
        }
        quote = self.broker.quotes["XAUUSDc"]
        acct = {"equity": 10000.0, "balance": 10000.0}
        live_cfg = {"symbol_whitelist": ["XAUUSDc"], "max_risk_pct": 5.0, "daily_loss_stop_pct": 3.0,
                    "max_positions": 2, "max_positions_per_symbol": 1, "max_spread_points": 350,
                    "max_volume": 1.0, "max_daily_trades": 5, "hard_max_risk_pct": 1.0}
        limits = {"min_confidence": 0.55, "max_uncertainty": 0.6, "min_rr": 1.5,
                  "max_risk_pct": 0.5, "vote_min_alignment": 0.5}
        day_state = {"start_equity": 10000.0}
        g = live_auto.evaluate_live_auto_entry(
            verdict, account=acct, positions_own=[], quote=quote, day_state=day_state,
            live_cfg=live_cfg, risk_limits=limits, fcc_healthy=True,
            symbol_cfg=self.app.symbols["XAUUSDc"], perf_day={"trades": 0})
        self.assertFalse(g["approved"])
        reasons = " ".join(g["reasons"])
        self.assertIn("min_rr", reasons)
        # low confidence / fcc offline / duplicate symbol / tp missing
        v2 = {**verdict, "confidence": 0.5, "uncertainty": 0.2, "risk": {"approved": True, "veto": False, "rr": 2.0}}
        g2 = live_auto.evaluate_live_auto_entry(
            v2, account=acct, positions_own=[], quote=quote, day_state=day_state,
            live_cfg={**live_cfg, "max_risk_pct": 0.5}, risk_limits=limits, fcc_healthy=False,
            symbol_cfg=self.app.symbols["XAUUSDc"], perf_day={"trades": 0})
        reasons2 = " ".join(g2["reasons"])
        self.assertIn("fcc_online", reasons2)
        self.assertIn("confidence", reasons2)
        v3 = {**verdict, "confidence": 0.82, "uncertainty": 0.18, "tp": 0.0,
              "risk": {"approved": True, "veto": False, "rr": 2.0}}
        g3 = live_auto.evaluate_live_auto_entry(
            v3, account=acct, positions_own=[], quote=quote, day_state=day_state,
            live_cfg={**live_cfg, "max_risk_pct": 0.5}, risk_limits=limits, fcc_healthy=True,
            symbol_cfg=self.app.symbols["XAUUSDc"], perf_day={"trades": 0})
        self.assertIn("tp_required", " ".join(g3["reasons"]))
        g4 = live_auto.evaluate_live_auto_entry(
            {**verdict, "confidence": 0.82, "uncertainty": 0.18, "risk": {"approved": True, "veto": False, "rr": 2.0}},
            account=acct, positions_own=[{"ticket": 1, "symbol": "XAUUSDc", "magic": MAGIC}],
            quote=quote, day_state=day_state, live_cfg={**live_cfg, "max_risk_pct": 0.5},
            risk_limits=limits, fcc_healthy=True, symbol_cfg=self.app.symbols["XAUUSDc"], perf_day={"trades": 0})
        self.assertIn("one_position_per_symbol", " ".join(g4["reasons"]))
        # hard cap: even if live.max_risk_pct=5, evaluate_live_order caps at 1%
        order = {"symbol": "XAUUSDc", "side": "BUY", "volume": 0.5, "sl": 3595.0, "tp": 3610.0}
        g5 = evaluate_live_order(order, account=acct, positions=[], quote=quote, day_state=day_state,
                                 live_cfg={**live_cfg, "max_risk_pct": 5.0})
        self.assertFalse(g5["approved"])
        self.assertTrue(any("max_risk_pct" in r for r in g5["reasons"]))


# ------------------------------------------------------- LIVE AUTO HTTP
class LiveAutoHttpTests(LiveAutoBase):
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
                self.assertEqual(r.status, expect, f"{method} {path}: {txt[:300]}")
                return json.loads(txt)
        except urllib.error.HTTPError as exc:
            txt = exc.read().decode("utf-8", errors="replace")
            self.assertEqual(exc.code, expect, f"{method} {path}: {txt[:300]}")
            return json.loads(txt)

    def test_live_auto_and_evolution_endpoints(self):
        st = self._req("GET", "/api/live/auto")
        self.assertFalse(st["enabled"])
        self.assertFalse(st["armed"])
        arm = self._req("POST", "/api/live/auto/arm", {"confirm_auto_risk": True,
                                                      "confirm_phrase": "XAC NHAN LIVE"}, expect=403)
        self.assertFalse(arm["ok"])
        self.assertIn("live_auto_arm_rejected_disabled", [e["event"] for e in self.app.live_audit.tail(20)])
        status = self._req("GET", "/api/live/status")
        self.assertIn("auto", status)
        self.assertEqual(status["auto"]["status_label"], "TẮT")
        dis = self._req("POST", "/api/live/auto/disarm", {"reason": "http_test"})
        self.assertTrue(dis["ok"])
        state = self._req("GET", "/api/state")
        for key in ("live_auto", "live_performance", "evolution"):
            self.assertIn(key, state)
        self.assertIn("live_auto_circuit_open", state["safety"])
        evo = self._req("GET", "/api/evolution")
        self.assertTrue(evo["ok"])
        self.assertIn("active_genome", evo)
        self.assertIn("bounds", evo)
        self.assertEqual(evo["generation"], 0)
        cyc = self._req("POST", "/api/evolution/cycle", {})
        self.assertTrue(cyc["ok"])
        self.assertIn("min_samples", cyc["reason"])


# --------------------------------------------------------------- evolution
class EvolutionUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tw_evo_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _samples(self, n=20, start=0.55, steps=0.25, pnl_fn=None):
        out = []
        for i in range(n):
            pnl = pnl_fn(i) if pnl_fn else (1.5 if i % 2 == 0 else -0.5)
            out.append({
                "confidence": start + i * steps / max(1, n - 1) if n > 1 else start,
                "uncertainty": 0.25, "rr": 2.0, "vote_alignment": 0.9,
                "regime": "TREND_UP" if i % 2 == 0 else "RANGE",
                "symbol": "XAUUSDc" if i % 3 else "BTCUSDc",
                "pnl_r": pnl, "win": pnl > 0,
            })
        return out

    def test_genome_bounds_validation_and_overrides(self):
        g = evolution.default_genome(load_config())
        self.assertTrue(evolution.validate_genome(g)["valid"])
        bad = evolution.validate_genome({"min_confidence": 0.99, "max_uncertainty": 0.1,
                                         "min_rr": 5.0, "default_sl_atr": 0.2,
                                         "risk_pct": 3.0, "vote_min_alignment": 2.0})
        self.assertFalse(bad["valid"])
        self.assertEqual(len(bad["errors"]), 6)
        clamped = evolution.bound_genome({"min_confidence": 0.99, "max_uncertainty": 0.1,
                                          "min_rr": 5.0, "default_sl_atr": 0.2,
                                          "risk_pct": 3.0, "vote_min_alignment": 2.0},
                                         hard_max_risk_pct=0.8)
        self.assertEqual(clamped["min_confidence"], 0.80)
        self.assertEqual(clamped["max_uncertainty"], 0.40)
        self.assertEqual(clamped["min_rr"], 3.0)
        self.assertEqual(clamped["default_sl_atr"], 1.0)
        self.assertEqual(clamped["risk_pct"], 0.8)  # handwritten cap 0.8 <= 1.0
        self.assertEqual(clamped["vote_min_alignment"], 1.0)
        clamped2 = evolution.bound_genome({"risk_pct": 0.95}, hard_max_risk_pct=0.6)
        self.assertEqual(clamped2["risk_pct"], 0.6)
        # invalid types ignored, base kept
        b = evolution.bound_genome({"min_confidence": True, "min_rr": "x"}, base=g)
        self.assertEqual(b["min_confidence"], g["min_confidence"])
        self.assertEqual(b["min_rr"], g["min_rr"])
        ov = evolution.genome_to_risk_overrides(clamped, hard_max_risk_pct=0.8)
        for key in ("min_confidence", "max_uncertainty", "min_rr", "default_sl_atr",
                    "max_risk_pct", "vote_min_alignment"):
            self.assertIn(key, ov)
        self.assertLessEqual(ov["max_risk_pct"], 0.8)
        self.assertGreaterEqual(ov["min_confidence"], 0.50)

    def test_mutation_is_bounded_and_deterministic(self):
        base = {"min_confidence": 0.65, "max_uncertainty": 0.55, "min_rr": 2.0,
                "default_sl_atr": 2.0, "risk_pct": 0.5, "vote_min_alignment": 0.7}
        m1 = evolution.mutate_genome(base, random.Random(123), hard_max_risk_pct=1.0)
        m2 = evolution.mutate_genome(base, random.Random(123), hard_max_risk_pct=1.0)
        self.assertEqual(m1, m2)
        self.assertNotEqual(m1, base)
        self.assertTrue(evolution.validate_genome(m1)["valid"], m1)
        for _ in range(30):
            m = evolution.mutate_genome(base, random.Random(random.randint(0, 99999)), hard_max_risk_pct=0.75)
            for k, (lo, hi) in evolution.GENOME_BOUNDS.items():
                hi2 = min(hi, 0.75) if k == "risk_pct" else hi
                self.assertGreaterEqual(m[k], lo - 1e-9)
                self.assertLessEqual(m[k], hi2 + 1e-9)

    def test_evaluator_replay_recency_and_min_sample_guard(self):
        samples = self._samples(n=20, pnl_fn=lambda i: (2.0 if i >= 10 else -1.0))
        tight = {"min_confidence": 0.60, "max_uncertainty": 0.75, "min_rr": 1.2,
                 "default_sl_atr": 1.5, "risk_pct": 0.5, "vote_min_alignment": 0.5}
        res = evolution.replay_genome(tight, samples, recency_decay=0.97)
        self.assertEqual(res["n_total"], 20)
        self.assertGreater(res["n"], 0)
        self.assertGreater(res["score"], 0)
        self.assertGreater(res["expectancy_r"], 0)
        self.assertGreater(res["winrate"], 0)
        self.assertGreater(res["profit_factor"], 0)
        # recency weighting: recent winners must score better than recency=1? decay makes recent count more
        samples_recent_wins = self._samples(n=20, pnl_fn=lambda i: (1.0 if i >= 10 else -1.0))
        weighted = evolution.replay_genome(tight, samples_recent_wins, recency_decay=0.8)
        flat = evolution.replay_genome(tight, samples_recent_wins, recency_decay=1.0)
        self.assertGreater(weighted["expectancy_r"], flat["expectancy_r"])
        # confidence filter excludes low-confidence samples
        high_conf = {**tight, "min_confidence": 0.75}
        filtered = evolution.replay_genome(high_conf, samples)
        self.assertLess(filtered["n"], res["n"])
        # summary per symbol/regime
        st = evolution.summary_stats(samples)
        self.assertEqual(st["total"], 20)
        self.assertIn("XAUUSDc", st["per_symbol"])
        self.assertIn("TREND_UP", st["per_regime"])
        self.assertIn("max_drawdown_r", st)
        # min-sample guard
        engine = evolution.EvolutionEngine({"risk": {"hard_max_risk_pct": 1.0},
                                            "evolution": {"min_samples": 20}},
                                           self.tmp, memory=None, client=None, clock=lambda: 1000.0)
        try:
            before = engine.active_genome()
            r = engine.run_cycle(now=1000.0, samples=samples[:19],
                                 candidates=[{**before, "min_confidence": 0.50}])
            self.assertFalse(r["promoted"])
            self.assertEqual(r["reason"], "min_samples_not_met")
            self.assertEqual(engine.state["generation"], 0)
            self.assertEqual(engine.active_genome(), before)
            # same 19 history logged with params/score/n/reason
            hist = os.path.join(self.tmp, "evolution_history.jsonl")
            self.assertTrue(os.path.isfile(hist))
            row = json.loads(open(hist, "r", encoding="utf-8").read().splitlines()[-1])
            for k in ("generation", "params_before", "params_after", "score_before", "n", "reason"):
                self.assertIn(k, row)
        finally:
            engine.shutdown()

    def test_cycle_promotes_better_mutant_and_persists(self):
        cfg = {"risk": {"hard_max_risk_pct": 1.0, "min_confidence": 0.80, "max_uncertainty": 0.60,
                        "min_rr": 1.5, "default_sl_atr": 1.5, "max_risk_pct": 0.5},
               "evolution": {"min_samples": 20, "promotion_margin": 0.05, "seed": 7}}
        samples = self._samples(n=24, start=0.55, steps=0.05, pnl_fn=lambda i: 1.5)  # conf 0.55..0.60 all wins
        engine = evolution.EvolutionEngine(cfg, self.tmp, memory=None, client=None, clock=lambda: 1000.0)
        try:
            self.assertEqual(engine.active_genome()["min_confidence"], 0.80)
            # active genome rejects all samples (n=0); a looser candidate captures winners.
            cand = {"min_confidence": 0.50, "max_uncertainty": 0.60, "min_rr": 1.5,
                    "default_sl_atr": 1.5, "risk_pct": 0.5, "vote_min_alignment": 0.5}
            res = engine.run_cycle(now=1000.0, samples=samples, candidates=[cand])
            self.assertTrue(res["promoted"], res)
            self.assertEqual(res["reason"], "promoted")
            self.assertEqual(res["generation"], 1)
            self.assertEqual(engine.active_genome()["min_confidence"], 0.50)
            self.assertGreater(res["score_after"], res["score_before"])
            self.assertEqual(res["n"], 24)
            self.assertEqual(res["params_before"]["min_confidence"], 0.80)
            self.assertEqual(res["params_after"]["min_confidence"], 0.50)
            # persistence + restore
            engine2 = evolution.EvolutionEngine(cfg, self.tmp, memory=None, client=None, clock=lambda: 1000.0)
            try:
                self.assertEqual(engine2.state["generation"], 1)
                self.assertEqual(engine2.active_genome()["min_confidence"], 0.50)
                self.assertEqual(engine2.risk_overrides()["min_confidence"], 0.50)
                self.assertTrue(engine2.recent_history(5))
            finally:
                engine2.shutdown()
            # worse candidate is NOT promoted, generation still increments
            worse = {**engine.active_genome(), "default_sl_atr": 2.5}
            res2 = engine.run_cycle(now=2000.0, samples=samples, candidates=[worse])
            self.assertFalse(res2["promoted"])
            self.assertIn("no_improvement", res2["reason"])
            self.assertEqual(res2["generation"], 2)
            self.assertEqual(engine.active_genome()["min_confidence"], 0.50)
        finally:
            engine.shutdown()

    def test_generated_mutants_respect_bounds_seeded(self):
        cfg = {"risk": {"hard_max_risk_pct": 1.0}, "evolution": {"min_samples": 5, "population_size": 3, "seed": 42}}
        samples = self._samples(n=10, start=0.55, steps=0.24)
        e1 = evolution.EvolutionEngine(cfg, self.tmp, memory=None, client=None, clock=lambda: 5.0)
        e2 = evolution.EvolutionEngine({"risk": {"hard_max_risk_pct": 1.0},
                                        "evolution": {"min_samples": 5, "population_size": 3, "seed": 42, "cycle_interval_sec": 1800}},
                                       self.tmp + "_b", memory=None, client=None, clock=lambda: 5.0)
        try:
            m1 = e1._generate_mutants(e1.active_genome(), 0)
            m2 = e2._generate_mutants(e2.active_genome(), 0)
            self.assertEqual(m1, m2)
            self.assertEqual(len(m1), 3)
            for m in m1:
                self.assertTrue(evolution.validate_genome(m)["valid"], m)
            r = e1.run_cycle(now=10.0, samples=samples)
            self.assertIn("promoted", r)
            self.assertEqual(r["generation"], 1)
            self.assertEqual(len(r["candidates"]), len(m1))
        finally:
            e1.shutdown()
            e2.shutdown()
            shutil.rmtree(self.tmp + "_b", ignore_errors=True)

    def test_reflection_mocked_fcc_parsing_bounds_memory_and_fail_closed(self):
        mem = MemoryStore(os.path.join(self.tmp, "council"), {"memory": {}})
        cfg = load_config()
        cfg["evolution"] = {**cfg.get("evolution", {}), "min_samples": 20}
        client = ReflectionFCC(
            lessons=["Không mua khi RSI quá mua.", "Giảm size khi spread rộng."],
            suggestions={"min_confidence": 0.99, "max_uncertainty": 0.10, "min_rr": 0.1,
                         "risk_pct": 5.0, "default_sl_atr": 9.0, "vote_min_alignment": 2.0})
        engine = evolution.EvolutionEngine(cfg, self.tmp, memory=mem, client=client, clock=lambda: 1000.0)
        try:
            res = engine.reflect_once(now=1000.0, force=True)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["lessons"], ["Không mua khi RSI quá mua.", "Giảm size khi spread rộng."])
            self.assertTrue(client.reflection_calls)
            self.assertIn("BOUNDS", client.reflection_calls[0]["system"])
            bounded = res["suggestions_bounded"]
            self.assertEqual(bounded["min_confidence"], 0.80)
            self.assertEqual(bounded["max_uncertainty"], 0.40)
            self.assertEqual(bounded["min_rr"], 1.2)
            self.assertEqual(bounded["risk_pct"], 1.0)
            self.assertEqual(bounded["default_sl_atr"], 3.0)
            self.assertEqual(bounded["vote_min_alignment"], 1.0)
            self.assertEqual(len(res["clamped"]), 6)
            # lessons saved into memory + engine state + history
            self.assertEqual(engine.state["generation"], 0)  # never promoted by reflection
            mem_lessons = mem.evolution_lessons(5)
            self.assertTrue(any("RSI" in l["lesson"] for l in mem_lessons))
            self.assertTrue(engine.lessons())
            hist = [json.loads(l) for l in open(os.path.join(self.tmp, "evolution_history.jsonl"),
                                                encoding="utf-8").read().splitlines() if l.strip()]
            self.assertTrue(any(r.get("kind") == "reflection" and r.get("ok") for r in hist))
            # lessons appear in analyst prompt context
            ctx = council.build_context_text(
                {"symbol": "XAUUSDc", "timeframe": "M5"},
                {"trend": "TREND_UP"}, [], cfg.get("risk", {}),
                evolution_lessons=mem.evolution_lessons(5))
            self.assertIn("EVOLUTION_LESSONS", ctx)
            self.assertIn("Không mua khi RSI quá mua.", ctx)
            # pending suggestions only promote through evaluator + min samples
            cfg_hi = copy.deepcopy(cfg)
            cfg_hi["risk"] = {**cfg_hi["risk"], "min_confidence": 0.80}
            mem2 = MemoryStore(os.path.join(self.tmp, "council2"), {"memory": {}})
            e2 = evolution.EvolutionEngine(cfg_hi, self.tmp + "_p", memory=mem2, client=client, clock=lambda: 1000.0)
            try:
                e2.reflect_once(now=1000.0, force=True)
                self.assertEqual(e2.state["pending_suggestions"]["min_confidence"], 0.80)
                samples = [{"confidence": 0.55, "uncertainty": 0.3, "rr": 2.0, "vote_alignment": 0.9,
                            "regime": "TREND_UP", "symbol": "XAUUSDc", "pnl_r": 1.5, "win": True}] * 25
                r_small = e2.run_cycle(now=1000.0, samples=samples[:5])
                self.assertFalse(r_small["promoted"])
                r = e2.run_cycle(now=1001.0, samples=samples)
                # pending suggestion clamps to min_confidence=0.80 (same as active in this cfg); make a better case
            finally:
                e2.shutdown()
                shutil.rmtree(self.tmp + "_p", ignore_errors=True)
        finally:
            engine.shutdown()

    def test_pending_suggestion_promoted_only_by_evaluator(self):
        cfg = {"risk": {"hard_max_risk_pct": 1.0, "min_confidence": 0.80},
               "evolution": {"min_samples": 20, "seed": 5}}
        client = ReflectionFCC(lessons=["Bài học."], suggestions={"min_confidence": 0.05})  # clamps to 0.50
        engine = evolution.EvolutionEngine(cfg, self.tmp, memory=None, client=client, clock=lambda: 1000.0)
        try:
            res = engine.reflect_once(now=1000.0, force=True)
            self.assertTrue(res["ok"], res)
            self.assertEqual(engine.state["pending_suggestions"]["min_confidence"], 0.50)
            self.assertEqual(engine.active_genome()["min_confidence"], 0.80)
            samples = [{"confidence": 0.55, "uncertainty": 0.30, "rr": 2.0, "vote_alignment": 0.9,
                        "regime": "TREND_UP", "symbol": "XAUUSDc", "pnl_r": 1.5, "win": True}] * 21
            cycle = engine.run_cycle(now=1000.0, samples=samples)
            self.assertTrue(cycle["promoted"], cycle)
            self.assertEqual(engine.active_genome()["min_confidence"], 0.50)
            self.assertEqual(engine.state["pending_suggestions"], {})
        finally:
            engine.shutdown()

    def test_reflection_fail_closed_when_offline_or_error(self):
        mem = MemoryStore(os.path.join(self.tmp, "council"), {"memory": {}})
        cfg = load_config()
        offline = ReflectionFCC(healthy=False)
        engine = evolution.EvolutionEngine(cfg, self.tmp, memory=mem, client=offline, clock=lambda: 1000.0)
        try:
            res = engine.reflect_once(now=1000.0, force=True)
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("skipped"))
            self.assertEqual(res.get("reason"), "fcc_offline")
            self.assertFalse(mem.evolution_lessons(5))
            failing = ReflectionFCC(fail=True)
            engine.client = failing
            res2 = engine.reflect_once(now=1005.0, force=True)
            self.assertFalse(res2["ok"])
            self.assertEqual(res2.get("reason"), "fcc_error")
            self.assertFalse(mem.evolution_lessons(5))
            self.assertEqual(engine.state["generation"], 0)
        finally:
            engine.shutdown()


class EvolutionAppTests(LiveAutoBase):
    enable_live = True
    scenario = "buy_approve"

    def test_overrides_applied_to_risk_limits_and_council_verdict(self):
        genome = {"min_confidence": 0.78, "max_uncertainty": 0.45, "min_rr": 2.4,
                  "default_sl_atr": 2.0, "risk_pct": 0.8, "vote_min_alignment": 0.9}
        with open(os.path.join(self.tmp, "evolution.json"), "w", encoding="utf-8") as fh:
            json.dump({"active_genome": genome, "generation": 3, "lessons": []}, fh)
        app2 = self.make_app()
        try:
            limits = app2.risk_limits("XAUUSDc")
            for k, v in genome.items():
                if k == "risk_pct":
                    self.assertEqual(limits["max_risk_pct"], v)
                else:
                    self.assertEqual(limits[k], v, k)
            self.assertEqual(app2.get_state()["evolution"]["generation"], 3)
            # deterministic risk gate actually uses the genome overrides
            scfg = app2.symbols["XAUUSDc"]
            bars = __import__("trading_web.market", fromlist=["generate_demo_bars"]).generate_demo_bars(
                scfg, "M5", 300, 3600.0, 1798000000)
            feats = __import__("trading_web.onchart_bridge.indicators", fromlist=["compute_features"]).compute_features(
                bars, scfg["point"], scfg["digits"])
            snapshot = {
                "symbol": "XAUUSDc", "timeframe": "M5", "mode": "PAPER", "point": scfg["point"], "digits": scfg["digits"],
                "market": {"bid": 3600.0, "ask": 3600.2, "spread_points": 200, "point": scfg["point"], "digits": scfg["digits"]},
                "account": {"equity": 10000.0, "balance": 10000.0, "currency": "USD", "tick_size": scfg["tick_size"],
                            "tick_value": scfg["tick_value"], "contract_size": scfg["contract_size"],
                            "lot_min": 0.01, "lot_step": 0.01, "lot_max": 50.0},
                "symbol_info": {"tick_size": scfg["tick_size"], "tick_value": scfg["tick_value"]},
                "bar_time": bars[-1]["t"],
            }
            prop = {"action": "BUY", "side": "BUY", "entry": 0.0, "sl": 0.0, "tp": 0.0, "risk_pct": 2.0,
                    "confidence": 0.70, "uncertainty": 0.50, "abstain": False, "rationale": "test"}
            votes = {"bull": 0.6, "bear": 0.3, "neutral": 0.1}
            rep = risk.evaluate_risk(prop, snapshot, feats, limits, votes=votes)
            self.assertTrue(rep["veto"])
            reasons = " ".join(rep["veto_reasons"])
            self.assertIn("low_confidence", reasons)
            self.assertIn("high_uncertainty", reasons)
            self.assertIn("low_vote_alignment", reasons)
            # pass thresholds but risk_pct > genome max -> clamped to 0.8 and hard-capped
            prop2 = {"action": "BUY", "side": "BUY", "entry": 0.0, "sl": 0.0, "tp": 0.0, "risk_pct": 0.8,
                     "confidence": 0.82, "uncertainty": 0.18, "abstain": False, "rationale": "test"}
            rep2 = risk.evaluate_risk(prop2, snapshot, feats, limits, votes={"bull": 0.95, "bear": 0.0, "neutral": 0.05})
            self.assertFalse(rep2["veto"], rep2["veto_reasons"])
            self.assertLessEqual(rep2["risk_pct"], 0.8 + 1e-9)
            self.assertGreaterEqual(rep2["rr"], 2.4 - 1e-6)
            self.assertLessEqual(rep2["effective_risk_pct"], limits["hard_max_risk_pct"] + 1e-6)
        finally:
            app2.shutdown()

    def test_autonomous_evolution_tick_async_reflection_and_toggle(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["evolution"] = {**cfg.get("evolution", {}), "reflection_every_outcomes": 3,
                            "reflection_interval_sec": 100000, "cycle_interval_sec": 100000,
                            "min_samples": 20}
        client = ReflectionFCC(lessons=["Bài học tự động từ tick."], suggestions={"min_rr": 1.8})
        app2 = self.make_app(client=client, cfg=cfg)
        try:
            # seed 3 closed outcomes via memory decisions + outcomes
            for i in range(3):
                vid = f"dec_evo_{i}"
                app2.memory.record_decision({
                    "id": vid, "symbol": "XAUUSDc", "timeframe": "M5", "action": "BUY", "side": "BUY",
                    "entry": 3600.0, "sl": 3590.0, "tp": 3620.0, "lot": 0.01, "risk_pct": 0.5,
                    "confidence": 0.8, "uncertainty": 0.2, "regime": "TREND_UP", "abstain": False,
                    "rationale": "x", "summary_vi": "x", "latency_ms": 1, "proposed": {},
                    "votes": {"bull": 0.9, "bear": 0.0, "neutral": 0.1}, "council": [],
                    "risk": {"approved": True, "veto": False, "veto_reasons": [], "checks": [], "rr": 2.0},
                    "fcc": {"healthy": True, "model_used": "mock"},
                    "outcome": {"outcome": "WIN", "pnl_r": 1.5, "pnl": 15.0, "exit_reason": "TP_HIT"},
                })
            r = app2._evolution_tick(self.now[0])
            self.assertTrue(r["reflection_scheduled"], r)
            deadline = time.time() + 5
            while time.time() < deadline and not app2.memory.evolution_lessons(5):
                time.sleep(0.02)
            self.assertTrue(app2.memory.evolution_lessons(5))
            self.assertIn("Bài học tự động từ tick.", app2.memory.evolution_lessons(5)[0]["lesson"])
            self.assertEqual(app2.live_audit.tail(50), [])  # evolution has zero live side effects
            self.assertEqual(self.broker.calls, [])
            evo = app2.get_state()["evolution"]
            self.assertTrue(evo["ok"])
            self.assertTrue(any(l.get("lesson") for l in evo["lessons"]))
            # toggle off via config/env
            cfg_off = copy.deepcopy(cfg)
            cfg_off["evolution"] = {**cfg_off["evolution"], "enabled": False}
            app_off = self.make_app(client=client, cfg=cfg_off)
            try:
                app_off.memory.record_decision({
                    "id": "dec_off", "symbol": "XAUUSDc", "action": "BUY", "side": "BUY",
                    "confidence": 0.8, "uncertainty": 0.2, "regime": "TREND_UP",
                    "risk": {"rr": 2.0}, "votes": {"bull": 0.9, "bear": 0.0},
                    "fcc": {"healthy": True}, "outcome": {"outcome": "WIN", "pnl_r": 1.0},
                })
                r_off = app_off._evolution_tick(self.now[0] + 999999)
                self.assertFalse(r_off["enabled"])
                self.assertFalse(r_off["reflection_scheduled"])
            finally:
                app_off.shutdown()
        finally:
            app2.shutdown()

    def test_evolution_timer_cycle_runs_with_enough_samples(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["evolution"] = {**cfg.get("evolution", {}), "min_samples": 20, "cycle_interval_sec": 100.0,
                            "cycle_every_outcomes": 1000, "reflection_every_outcomes": 1000,
                            "reflection_interval_sec": 100000}
        app2 = self.make_app(cfg=cfg)
        try:
            for i in range(24):
                app2.memory.record_decision({
                    "id": f"dec_t_{i}", "symbol": "XAUUSDc", "timeframe": "M5", "action": "BUY", "side": "BUY",
                    "entry": 3600.0, "sl": 3590.0, "tp": 3620.0, "lot": 0.01, "risk_pct": 0.5,
                    "confidence": 0.55 + (i % 5) * 0.05, "uncertainty": 0.2 + (i % 3) * 0.1,
                    "regime": "TREND_UP" if i % 2 else "RANGE", "abstain": False,
                    "rationale": "x", "summary_vi": "x", "latency_ms": 1, "proposed": {},
                    "votes": {"bull": 0.9, "bear": 0.0, "neutral": 0.1}, "council": [],
                    "risk": {"approved": True, "veto": False, "veto_reasons": [], "checks": [], "rr": 1.6 + (i % 4) * 0.2},
                    "fcc": {"healthy": True, "model_used": "mock"},
                    "outcome": {"outcome": "WIN" if i % 3 else "LOSS", "pnl_r": 1.6 if i % 3 else -1.0,
                                "exit_reason": "TP_HIT" if i % 3 else "SL_HIT"},
                })
            before_gen = app2.evolution.state["generation"]
            r = app2._evolution_tick(self.now[0] + 101)
            self.assertTrue(r["cycle_ran"], r)
            self.assertGreater(app2.evolution.state["generation"], before_gen)
            lc = app2.evolution.status()["last_cycle"]
            for k in ("generation", "promoted", "reason", "n", "score_before", "score_after"):
                self.assertIn(k, lc)
            self.assertEqual(self.broker.calls, [])
        finally:
            app2.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
