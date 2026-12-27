"""Phase 6a — Deliverable 8: failure safety (the owner's Test 8).

Run:
    python -m unittest trading_web.tests.test_phase6_failure_safety -v

Covers: FCC offline at the scheduler tick, every analyst or the judge failing (LLM / agent error),
broker disconnect and both submit timeouts through the Phase 5 fault hooks, stale market data at the
tick, and an exception inside a cycle. Each puts the loop into a safe state (no new order) that is
visible in /api/state and as a stage outcome in the activity feed; retries are bounded (exponential
backoff, one model call per council seat) and idempotent (a timed-out order is never re-sent);
reconcile_with_broker() runs before any new order after recovery, and only its result tells the
chart what became of a timed-out order. An operator resume cannot bypass a broker lock: the next
OBSERVE locks again until reconciliation succeeds.
PAPER / simulated data only: no network (a loopback server on port 0 only), no real model call.
"""
from __future__ import annotations

import unittest

from trading_web.agent_loop import LOOP_STAGES
from trading_web.tests.test_phase2 import Phase2FCC
from trading_web.tests.test_phase6_control_plane import _Http
from trading_web.tests.test_phase6_execution_engine import EngineBase
from trading_web.tests.test_phase6_loop_stages import LoopStageBase
from trading_web.trade_ledger import TradeStatus

MODEL_ERROR = "simulated_model_error"


class _FailingFCC(Phase2FCC):
    """Answers every model call, or only those whose system prompt contains ``only``, with an error."""

    def __init__(self, only=None):
        super().__init__()
        self.only = only

    def complete_json(self, models, system, user, max_tokens=700, timeout=None, temperature=0.2):
        if self.only is not None and self.only not in system:
            return super().complete_json(models, system, user, max_tokens, timeout, temperature)
        with self._lock:
            self.calls.append({"models": list(models or []), "system": system[:80], "user": user[:120]})
        return {"ok": False, "data": None, "model_used": "", "latency_ms": 3,
                "attempts": [{"model": m, "ok": False, "error": MODEL_ERROR} for m in (models or [])],
                "error": MODEL_ERROR}


class FailureBase(EngineBase):
    def _enable_auto(self):
        code, _res = self.app.set_auto({"enabled": True, "interval_sec": 30})
        self.assertEqual(code, 200)

    def _last_stage(self, stage):
        return [e for e in self._events(("LOOP_STAGE",)) if e["stage"] == stage][-1]

    def _last_job(self):
        job_id = max(self.app._jobs, key=lambda j: self.app._jobs[j]["seq"])
        st = self.wait_job(job_id, timeout=60)
        self.assertEqual(st["status"], "done", st)
        return st["result"]

    def _wrap_engine(self, names):
        """Record the call order of the engine methods ``names``; recovery must reconcile first."""
        order, engine = [], self.app.paper.engine
        for name in names:
            real = getattr(engine, name)

            def wrapped(*a, _n=name, _real=real, **k):
                order.append(_n)
                return _real(*a, **k)

            setattr(engine, name, wrapped)
        return order


class FccOfflineTests(FailureBase):
    healthy = False

    def test_fcc_offline_at_the_tick_is_a_visible_safe_state_with_bounded_retries(self):
        app, offline = self.app, self.client
        t0 = app.clock()
        self._enable_auto()
        first = app._auto_tick(t0 + 31)
        self.assertFalse(first["ran"])
        self.assertIn("FCC offline", first["skipped"])
        loop = app.loop.state()
        self.assertEqual(loop["state"], "SAFE_LOCK")
        self.assertTrue(str(loop["reason"]).startswith("agent_error: FCC OFFLINE: "), loop)
        ev = self._last_stage("VALIDATE")
        self.assertEqual((ev["outcome"], ev["meta"]["reason"]), ("agent_error", "fcc_offline"))
        self.assertEqual((ev["symbol"], ev["timeframe"]), ("XAUUSDc", app.watched["timeframe"]))
        self.assertEqual((ev["meta"]["consecutive_failures"], ev["meta"]["backoff_sec"]), (1, 15))
        self.assertEqual(offline.calls, [], "no cycle ran, so no model call")
        st = app.get_state()
        self.assertEqual(st["loop"]["state"], "SAFE_LOCK")
        self.assertEqual(st["loop"]["reason"], loop["reason"])
        self.assertTrue(st["auto"]["safe_lock"])
        self.assertEqual(st["auto"]["paused_reason"], "safe_lock")
        self.assertEqual(st["auto"]["consecutive_failures"], 1)
        self.assertEqual(st["auto"]["last_error"], "FCC OFFLINE: connection refused (mock offline)")
        self.assertEqual(st["positions"], [])
        self.assertEqual(app.paper.ledger.all_trades(), [])
        # inside the cooldown nothing is retried and no second stage outcome appears
        n_events = len(self._events(("LOOP_STAGE",)))
        second = app._auto_tick(t0 + 40)
        self.assertFalse(second["ran"])
        self.assertIn("cooldown", second["skipped"])
        self.assertEqual(len(self._events(("LOOP_STAGE",))), n_events)
        self.assertEqual(offline.calls, [])
        # the retry is bounded: the backoff doubles
        app._fcc_health_at = 0.0
        third = app._auto_tick(app._fcc_cooldown_until + 1)
        self.assertFalse(third["ran"])
        self.assertIn("FCC offline", third["skipped"])
        ev = self._last_stage("VALIDATE")
        self.assertEqual((ev["meta"]["consecutive_failures"], ev["meta"]["backoff_sec"]), (2, 30))
        self.assertEqual(app.auto_cycle["consecutive_failures"], 2)
        # recovery: the gateway is back, the cycle runs, and reconciliation precedes any order
        app.client = Phase2FCC()
        app._fcc_health_at = 0.0
        order = self._wrap_engine(("reconcile_with_broker", "submit_market_order"))
        fourth = app._auto_tick(app._fcc_cooldown_until + 1)
        self.assertEqual((fourth["ran"], fourth["launched"]), (True, ["XAUUSDc"]), fourth)
        res = self._last_job()
        self.assertEqual(res["loop"]["stages"]["EXECUTE"], "filled")
        self.assertEqual(order[0], "reconcile_with_broker")
        self.assertIn("submit_market_order", order)
        self.assertEqual(self._last_stage("EXECUTE")["outcome"], "filled")
        self.assertEqual(app.loop.state()["state"], "RUNNING")
        self.assertEqual(app.auto_cycle["consecutive_failures"], 0)
        self.assertIsNone(app.auto_cycle["cooldown_until"])
        self.assertIsNone(app.auto_cycle["last_error"])


class AgentErrorTests(FailureBase):
    def test_every_analyst_failing_is_an_agent_error_safe_state_then_recovers(self):
        app = self.app
        failing = _FailingFCC()
        app.client = failing
        res = self._cycle()
        self.assertEqual(res["loop"]["paused"], "agent_error")
        evs = [e for e in self._events(("LOOP_STAGE",)) if e.get("cycle_id") == res["loop"]["cycle_id"]]
        self.assertEqual([e["stage"] for e in evs], list(LOOP_STAGES))
        validate = evs[3]
        self.assertEqual(validate["outcome"], "agent_error")
        self.assertEqual(validate["meta"], {
            "decision_id": res["id"], "action": "WAIT",
            "error": f"{MODEL_ERROR}; {MODEL_ERROR}; {MODEL_ERROR}",
            # the failed verdict keeps its data label like any other
            "market_source": res["market_source"], "is_demo_data": True})
        self.assertTrue(res["is_demo_data"])
        self.assertIn("agent_error", validate["label"])
        for stage in LOOP_STAGES[4:]:
            e = next(x for x in evs if x["stage"] == stage)
            self.assertEqual((e["outcome"], e["meta"]), ("skipped", {"reason": "cycle_paused:agent_error"}), stage)
        self.assertFalse(res["execution"]["opened"])
        self.assertEqual(len(failing.calls), 3, "one bounded call per analyst; no judge, no risk review")
        self.assertEqual(app.paper.ledger.all_trades(), [])
        self.assertEqual(self._events(("ORDER_FILLED", "SUBMITTING_ORDER", "ORDER_REJECTED")), [])
        loop = app.loop.state()
        self.assertEqual(loop["state"], "SAFE_LOCK")
        self.assertTrue(str(loop["reason"]).startswith(f"agent_error: {MODEL_ERROR}"), loop)
        self.assertEqual(app.memory.decision_count(), 1)
        st = app.get_state()
        self.assertEqual((st["loop"]["state"], st["loop"]["reason"]), ("SAFE_LOCK", loop["reason"]))
        self.assertTrue(st["auto"]["safe_lock"])
        self.assertEqual(st["auto"]["paused_reason"], "safe_lock")
        self.assertEqual(st["positions"], [])
        self.assertEqual(app.auto_cycle["consecutive_failures"], 1)
        self.assertTrue(app.auto_cycle["cooldown_until"], "a failed cycle counts for the backoff")
        # recovery: the model answers again
        app.client = Phase2FCC()
        res2 = self._cycle()
        self.assertEqual(res2["loop"]["stages"]["EXECUTE"], "filled")
        self.assertNotEqual(res2["id"], res["id"])
        self.assertEqual(app.loop.state()["state"], "RUNNING")
        self.assertEqual(app.auto_cycle["consecutive_failures"], 0)
        self.assertIsNone(app.auto_cycle["cooldown_until"])
        self.assertEqual(len(app.paper.ledger.open_positions()), 1)

    def test_judge_failing_is_an_agent_error_safe_state_without_an_order(self):
        failing = _FailingFCC(only="Thực thi")
        self.app.client = failing
        res = self._run()
        self.assertEqual(res["stages"]["VALIDATE"], "agent_error")
        self.assertEqual(res["stage_meta"]["VALIDATE"]["error"], MODEL_ERROR)
        self.assertEqual(res["paused"], "agent_error")
        self.assertEqual(len(failing.calls), 4, "three analysts and the judge; no risk review after a failed judge")
        self.assertTrue(str(self.app.loop.state()["reason"]).startswith(f"agent_error: {MODEL_ERROR}"))
        self.assertEqual(self.app.paper.ledger.all_trades(), [])
        self.assertEqual(self._events(("ORDER_FILLED", "SUBMITTING_ORDER", "ORDER_REJECTED")), [])


class SubmitTimeoutTests(FailureBase):
    def _time_out(self, flag):
        adapter = self.app.paper.adapter
        sent, real = [], adapter.submit_market_order

        def counted(*a, **k):
            sent.append(k.get("symbol"))
            return real(*a, **k)

        adapter.submit_market_order = counted
        setattr(adapter, flag, True)
        try:
            res = self._run()
        finally:
            setattr(adapter, flag, False)
        return res, sent

    def _assert_timed_out(self, res, sent):
        engine, ledger = self.app.paper.engine, self.app.paper.ledger
        self.assertEqual(res["stages"]["EXECUTE"], "blocked")
        em = res["stage_meta"]["EXECUTE"]
        self.assertEqual(em["status"], TradeStatus.ORDER_SUBMITTED)
        self.assertTrue(em["block_reasons"], em)
        self.assertEqual(res["paused"], "broker_disconnected")
        for stage in LOOP_STAGES[6:]:
            self.assertEqual(res["stages"][stage], "skipped", stage)
            self.assertEqual(res["stage_meta"][stage], {"reason": "cycle_paused:broker_disconnected"}, stage)
        self.assertFalse(res["execution"]["opened"])
        self.assertTrue(engine.is_safe_locked)
        loop = self.app.loop.state()
        self.assertEqual(loop["state"], "SAFE_LOCK")
        self.assertTrue(str(loop["reason"]).startswith("broker_disconnected: simulated_timeout"), loop)
        self.assertEqual(sent, ["XAUUSDc"], "submitted exactly once")
        did = res["verdict"]["id"]
        # the order's outcome is unknown: the chart shows it as submitted, never as rejected or filled
        self.assertEqual(self._events(("ORDER_REJECTED", "ORDER_FILLED")), [])
        sub = self._events(("SUBMITTING_ORDER",))
        self.assertEqual(len(sub), 1, sub)
        self.assertEqual(sub[0]["meta"]["sl"], res["order_payload"]["sl"])
        plans = [o for o in self.app.chart_controller.registry.list_objects(symbol="XAUUSDc", kind="entry_plan")
                 if (o.get("source") or {}).get("decision_id") == did]
        self.assertTrue(plans and all(o["state"] == "active" for o in plans), plans)
        trades = [t for t in ledger.all_trades() if t.decision_id == did]
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].execution_status, TradeStatus.ORDER_SUBMITTED)
        self.assertTrue(ledger.verify_chain().valid)
        auto = self.app._auto_view(self.app.clock())
        self.assertTrue(auto["safe_lock"])
        self.assertEqual(auto["paused_reason"], "safe_lock")
        return trades[0]

    def test_submit_timeout_after_accept_is_adopted_by_reconciliation_not_resubmitted(self):
        adapter, engine, ledger = self.app.paper.adapter, self.app.paper.engine, self.app.paper.ledger
        res, sent = self._time_out("simulate_timeout_after_accept")
        trade = self._assert_timed_out(res, sent)
        self.assertEqual(len(adapter._positions), 1, "the broker did fill it")
        self.assertEqual(ledger.open_positions(), [], "the ledger does not know that yet")
        ticket = next(iter(adapter._positions.values()))["ticket"]
        # A viewer's poll marks the paper account, so reconciliation may run from outside the loop:
        # the ledger follows the broker, but the chart learns the outcome only from the next OBSERVE.
        self.assertEqual(self.app.get_state()["positions"][0]["ticket"], ticket)
        self.assertEqual(self._events(("ORDER_FILLED", "ORDER_REJECTED")), [])
        self.assertEqual(self.app.loop.state()["state"], "SAFE_LOCK", "a read never releases the lock")
        order = self._wrap_engine(("reconcile_with_broker", "submit_market_order"))
        res2 = self._run()
        self.assertEqual(res2["stages"]["OBSERVE"], "ok")
        self.assertEqual(order[0], "reconcile_with_broker")
        rec = ledger.get_trade(trade.order_id)
        self.assertEqual(rec.execution_status, TradeStatus.POSITION_OPEN)
        self.assertEqual(rec.broker_ticket, ticket)
        self.assertEqual(res2["stage_meta"]["OBSERVE"]["orders_resolved"], [
            {"order_id": rec.order_id, "status": TradeStatus.POSITION_OPEN, "ticket": ticket}])
        self.assertFalse(engine.is_safe_locked)
        self.assertEqual(self.app.loop.state()["state"], "RUNNING")
        self.assertEqual(self.app.loop.state()["reason"], "recovered: broker reconciliation ok")
        filled = self._events(("ORDER_FILLED",))
        self.assertEqual(len(filled), 1, filled)
        self.assertEqual((filled[0]["meta"]["decision_id"], filled[0]["meta"]["ticket"]), (rec.decision_id, ticket))
        self.assertEqual((filled[0]["symbol"], filled[0]["timeframe"]), ("XAUUSDc", "M5"))
        self.assertIsNotNone(filled[0]["t"])
        self.assertEqual([e for e in self._events(("ORDER_REJECTED",))
                          if e["meta"].get("decision_id") == rec.decision_id], [])
        plans = [o for o in self.app.chart_controller.registry.list_objects(symbol="XAUUSDc", kind="entry_plan")
                 if (o.get("source") or {}).get("decision_id") == rec.decision_id]
        self.assertTrue(plans and all(o["state"] == "consumed" and o["meta"].get("filled") for o in plans), plans)
        self.assertEqual(len([t for t in ledger.all_trades() if t.decision_id == rec.decision_id]), 1,
                         "the timed-out order is never re-sent")
        self.assertEqual(len(ledger.open_positions()), 1)
        self.assertEqual(ledger.open_positions()[0].broker_ticket, ticket)
        self.assertTrue(ledger.verify_chain().valid)
        self.assertEqual(self.app.get_state()["positions"][0]["ticket"], ticket)
        # the fresh decisions of the next cycles are blocked while the adopted position is open (one
        # position per symbol), so the broker still has received exactly one order, and nothing is
        # reported a second time
        self.assertEqual(res2["stages"]["EXECUTE"], "blocked")
        self.assertEqual(res2["verdict"]["id"] != rec.decision_id, True)
        self._run()
        self.assertEqual(sent, ["XAUUSDc"])
        self.assertEqual(self._events(("ORDER_FILLED",)), filled)

    def test_submit_timeout_before_accept_is_closed_by_reconciliation_and_not_retried(self):
        adapter, engine, ledger = self.app.paper.adapter, self.app.paper.engine, self.app.paper.ledger
        res, sent = self._time_out("simulate_timeout_before_accept")
        trade = self._assert_timed_out(res, sent)
        self.assertEqual(adapter._positions, {}, "the broker never accepted it")
        order = self._wrap_engine(("reconcile_with_broker", "submit_market_order"))
        res2 = self._run()
        self.assertEqual(res2["stages"]["OBSERVE"], "ok")
        self.assertEqual(order[0], "reconcile_with_broker")
        rec = ledger.get_trade(trade.order_id)
        self.assertEqual(rec.execution_status, TradeStatus.ORDER_REJECTED)
        self.assertIn(rec.execution_status, TradeStatus.TERMINAL)
        self.assertEqual(rec.reject_reason, "reconciled_absent_on_broker")
        self.assertEqual(res2["stage_meta"]["OBSERVE"]["orders_resolved"], [
            {"order_id": rec.order_id, "status": TradeStatus.ORDER_REJECTED, "ticket": None}])
        self.assertFalse(engine.is_safe_locked)
        self.assertEqual(self.app.loop.state()["state"], "RUNNING")
        rejected = self._events(("ORDER_REJECTED",))
        self.assertEqual(len(rejected), 1, rejected)
        self.assertEqual(rejected[0]["meta"]["decision_id"], rec.decision_id)
        self.assertEqual(rejected[0]["meta"]["block_reasons"], ["reconciled_absent_on_broker"])
        self.assertEqual(rejected[0]["meta"]["order_id"], rec.order_id)
        filled = self._events(("ORDER_FILLED",))
        self.assertEqual(len(filled), 1, filled)
        self.assertEqual(filled[0]["meta"]["decision_id"], res2["verdict"]["id"])
        # the next order is a fresh decision, not a retry of the timed-out one
        self.assertEqual(res2["stages"]["EXECUTE"], "filled")
        self.assertNotEqual(res2["verdict"]["id"], rec.decision_id)
        self.assertEqual(sent, ["XAUUSDc", "XAUUSDc"])
        self.assertEqual(len(ledger.open_positions()), 1)
        self.assertEqual(ledger.open_positions()[0].decision_id, res2["verdict"]["id"])
        self.assertEqual(len([t for t in ledger.all_trades() if t.decision_id == rec.decision_id]), 1)
        self.assertTrue(ledger.verify_chain().valid)


class OperatorResumeTests(FailureBase):
    def test_resume_cannot_bypass_a_broker_lock(self):
        app, adapter = self.app, self.app.paper.adapter
        adapter.simulate_disconnect = True
        res = self._run()
        self.assertEqual((res["stages"]["OBSERVE"], app.loop.state()["state"]), ("broker_disconnected", "SAFE_LOCK"))
        code, out = app.control.handle("resume", {"confirm": "RESUME"}, "khoa")
        self.assertEqual((code, out["ok"]), (200, True))
        self.assertEqual(app.loop.state()["state"], "RUNNING")
        # the broker is still down: the next cycle locks again before any stage that could order
        res2 = self._run()
        self.assertEqual(res2["stages"]["OBSERVE"], "broker_disconnected")
        self.assertEqual({res2["stages"][s] for s in LOOP_STAGES[1:]}, {"skipped"})
        self.assertEqual(app.loop.state()["state"], "SAFE_LOCK")
        self.assertEqual(app.paper.ledger.all_trades(), [])
        adapter.simulate_disconnect = False
        order = self._wrap_engine(("reconcile_with_broker", "submit_market_order"))
        res3 = self._run()
        self.assertEqual((res3["stages"]["OBSERVE"], res3["stages"]["EXECUTE"]), ("ok", "filled"))
        self.assertEqual(order[0], "reconcile_with_broker")
        self.assertEqual((app.loop.state()["state"], app.loop.state()["reason"]),
                         ("RUNNING", "recovered: broker reconciliation ok"))
        self.assertEqual(len(app.paper.ledger.all_trades()), 1)


class FailureHttpTests(_Http, FailureBase):
    def _cycle_feed(self, cycle_id):
        feed = self._http("GET", "/api/chart/activity?limit=200")
        self.assertTrue(feed["only_view"])
        return feed, [e for e in feed["events"] if e["type"] == "LOOP_STAGE" and e.get("cycle_id") == cycle_id]

    def test_broker_disconnect_is_visible_over_http_and_recovers(self):
        self.app.paper.adapter.simulate_disconnect = True
        res = self._run()
        st = self._http("GET", "/api/state")
        self.assertEqual(st["loop"]["state"], "SAFE_LOCK")
        self.assertTrue(str(st["loop"]["reason"]).startswith("broker_disconnected"), st["loop"])
        self.assertTrue(st["auto"]["safe_lock"])
        self.assertEqual(st["auto"]["paused_reason"], "safe_lock")
        self.assertEqual(st["positions"], [])
        feed, evs = self._cycle_feed(res["cycle_id"])
        self.assertEqual(len(evs), len(LOOP_STAGES))
        self.assertEqual((evs[0]["stage"], evs[0]["outcome"]), ("OBSERVE", "broker_disconnected"))
        self.assertEqual(evs[0]["meta"]["engine_connected"], False)
        self.assertTrue(evs[0]["meta"]["broker_error"])
        self.assertIn("broker_disconnected", evs[0]["label"])
        self.assertEqual({e["outcome"] for e in evs[1:]}, {"skipped"})
        self.assertGreaterEqual(feed["count"], len(LOOP_STAGES))
        self.app.paper.adapter.simulate_disconnect = False
        self._run()
        st = self._http("GET", "/api/state")
        self.assertEqual(st["loop"]["state"], "RUNNING")
        self.assertEqual(st["loop"]["reason"], "recovered: broker reconciliation ok")
        self.assertEqual(st["auto"]["paused_reason"], None)
        self.assertEqual(len(st["positions"]), 1)

    def test_stale_data_at_the_tick_is_visible_over_http(self):
        LoopStageBase._make_market_stale(self, self.app)
        self._enable_auto()
        out = self.app._auto_tick(self.app.clock() + 31)
        self.assertEqual(out["paused_reason"], "market_stale")
        self.assertEqual(out["stale_symbols"], ["XAUUSDc"])
        st = self._http("GET", "/api/state")
        self.assertTrue(st["auto"]["market_stale"])
        self.assertEqual(st["auto"]["paused_reason"], "market_stale")
        self.assertTrue(st["auto"]["auto_paused"])
        self.assertEqual(st["auto"]["stale_symbols"], ["XAUUSDc"])
        self.assertEqual(st["loop"]["state"], "RUNNING", "stale data pauses the auto cycle; it is not a lock")
        self.assertEqual(st["positions"], [])
        last = [e for e in self._http("GET", "/api/chart/activity?limit=200")["events"]
                if e["type"] == "LOOP_STAGE"][-1]
        self.assertEqual((last["stage"], last["outcome"]), ("OBSERVE", "stale_data"))
        self.assertEqual((last["symbol"], last["timeframe"]), ("XAUUSDc", self.app.watched["timeframe"]))
        self.assertEqual(last["meta"]["reason"], "market_stale")
        self.assertEqual(last["meta"]["stale_symbol"], "XAUUSDc")
        self.assertIn("market_stale", last["label"])
        self.assertEqual(self.client.calls, [], "a stale tick makes no model call")

    def test_agent_error_and_an_in_cycle_exception_are_visible_over_http(self):
        self.app.client = _FailingFCC()
        res = self._run()
        _feed, evs = self._cycle_feed(res["cycle_id"])
        self.assertEqual(evs[3]["outcome"], "agent_error")
        st = self._http("GET", "/api/state")
        self.assertEqual(st["loop"]["state"], "SAFE_LOCK")
        self.assertTrue(str(st["loop"]["reason"]).startswith(f"agent_error: {MODEL_ERROR}"), st["loop"])
        self.assertEqual(st["auto"]["paused_reason"], "safe_lock")
        self.assertEqual(st["positions"], [])
        self.app.client = Phase2FCC()
        ctl = self.app.chart_controller
        real = ctl.sync_market_analysis

        def boom(*a, **k):
            raise RuntimeError("simulated analysis failure")

        ctl.sync_market_analysis = boom
        try:
            res2 = self._run()
        finally:
            ctl.sync_market_analysis = real
        self.assertEqual(res2["stages"]["ANALYZE"], "error")
        st = self._http("GET", "/api/state")
        self.assertEqual(st["loop"]["state"], "SAFE_LOCK")
        self.assertEqual(st["loop"]["reason"], "ANALYZE: RuntimeError: simulated analysis failure")
        self.assertEqual(st["auto"]["paused_reason"], "safe_lock")
        _feed, evs = self._cycle_feed(res2["cycle_id"])
        self.assertEqual((evs[1]["stage"], evs[1]["outcome"]), ("ANALYZE", "error"))
        self.assertEqual(evs[1]["meta"]["error"], "RuntimeError: simulated analysis failure")
        self.assertEqual({e["outcome"] for e in evs[2:]}, {"skipped"})
        self.assertEqual(self.app.paper.ledger.all_trades(), [])
        res3 = self._run()
        self.assertEqual(res3["stages"]["EXECUTE"], "filled")
        self.assertEqual(self._http("GET", "/api/state")["loop"]["state"], "RUNNING")


if __name__ == "__main__":
    unittest.main()
