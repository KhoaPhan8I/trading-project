"""Phase 6a — Deliverable 4: position management and exits.

Run:
    python -m unittest trading_web.tests.test_phase6_exits -v

Covers the exit rules of the loop: the plan's SL/TP are enforced by the paper broker before the
council votes; the strategy rule (a break of structure against the position that the analysis first
reports after the entry) closes with STRUCTURE_INVALIDATION, and breaks the entry already saw or
that run with the position do not; a policy gate (daily loss stop, max drawdown) closes with its own
exit_reason; min_rr is enforced at VALIDATE and RISK_CHECK before any order exists; every exit
carries conf, unc and rr in the ledger, the memory outcome (EVALUATE / LEARN) and the chart event.
PAPER / simulated data only.

The demo series is reseeded every 5 minutes, so every cycle of a test is served the same bars from
its first order on (the market is frozen before the entry cycle): a bucket change must not add
detector objects in the middle of a test, and a later order must never land in an earlier bar.
"""
from __future__ import annotations

import copy
import unittest
from unittest import mock

from trading_web import paper, smc_detectors
from trading_web.agent_loop import STRUCTURE_EXIT_REASON
from trading_web.app import TradingWebApp
from trading_web.chart_registry import _parse_ts
from trading_web.tests.test_phase2 import Phase2FCC
from trading_web.tests.test_phase6_execution_engine import EngineBase, _quote
from trading_web.tests.test_trading_web import FakeExisting
from trading_web.trade_ledger import TradeStatus


def _break_spec(bias: str, formed_at_t: float, price: float, timeframe: str) -> dict:
    """One detector output row for a break of structure, in the shape smc_detectors produces."""
    return {
        "kind": "bos_choch", "symbol": "XAUUSDc", "timeframe": timeframe,
        "dedup_key": f"bos_choch:BOS:{'BEAR' if bias == 'BEARISH' else 'BULL'}:p6test:{timeframe}",
        "coords": {"t0": formed_at_t - 900, "t1": formed_at_t, "p0": price, "p1": price, "price": price},
        "label": f"[{timeframe}] BOS (test)", "bias": bias, "probability": 0.7, "state": "active",
        "source": {"agent_id": "agi_core", "strategy_id": "smc_structure", "decision_id": None,
                   "origin": "smc_detector"},
        "meta": {"source_timeframe": timeframe, "projected_to": timeframe, "is_htf_projection": False,
                 "event_kind": "BOS", "formed_at_t": formed_at_t},
    }


class ExitBase(EngineBase):
    def _serve(self, bars_by_tf: dict) -> None:
        """Serve the given bars per timeframe (any other timeframe gets the M5 snapshot)."""
        def same_market(symbol="XAUUSDc", timeframe="M5", limit=300, source="auto", force=False):
            out = copy.deepcopy(bars_by_tf.get(timeframe) or bars_by_tf["M5"])
            out["symbol"], out["timeframe"] = symbol, timeframe
            return out

        self.app.market.get_market = same_market

    def _freeze(self) -> None:
        """Serve the current demo market (M5 and H1) unchanged from here on."""
        self._serve({tf: self.app.market.get_market("XAUUSDc", tf, n, source="auto", force=True)
                     for tf, n in (("M5", 300), ("H1", 200))})

    def _open_one(self):
        # Frozen before the entry cycle, not after it: the demo series is reseeded at every
        # 5-minute boundary, so a freeze taken after the cycle can be another bucket than the one
        # the order was placed in, and _shift_bars would then serve that order's bar again.
        self._freeze()
        return super()._open_one()

    def _shift_bars(self, seconds: int) -> None:
        """Serve the same demo market with every bar moved back, so the next order is in another bar."""
        seen = {tf: self.app.market.get_market("XAUUSDc", tf, n, source="auto", force=True)
                for tf, n in (("M5", 300), ("H1", 200))}
        for md in seen.values():
            for b in md["bars"]:
                b["t"] = int(b["t"]) - seconds
        self._serve(seen)

    def _inject_break(self, spec: dict):
        """Detector output gains one break of structure, as if the market had just broken."""
        real = smc_detectors.analyze_mtf_confluence

        def wrapped(*args, **kwargs):
            res = real(*args, **kwargs)
            res["registry_objects"].append(copy.deepcopy(spec))
            return res

        return mock.patch.object(smc_detectors, "analyze_mtf_confluence", wrapped)

    def _last_bar_t(self, tf: str = "M5") -> float:
        md = self.app.market.get_market("XAUUSDc", tf, 50, source="auto", force=True)
        return float(md["bars"][-1]["t"])

    def _last_price(self) -> float:
        md = self.app.market.get_market("XAUUSDc", "M5", 50, source="auto", force=True)
        return float(md["bars"][-1]["c"])

    def _closes_for(self, decision_id: str, since: int) -> list:
        return [c for c in self._events(("CLOSING_POSITION",), since=since)
                if c["meta"].get("decision_id") == decision_id]

    def _assert_exit_recorded(self, pid: str, reason: str, since: int) -> None:
        """The exit is in the ledger with conf/unc/rr, handed to memory and shown on the chart once."""
        rec = self.app.paper.ledger.get_trade(pid)
        self.assertEqual(rec.execution_status, TradeStatus.POSITION_CLOSED)
        self.assertEqual(rec.exit_reason, reason)
        for key in ("confidence", "uncertainty", "rr"):
            self.assertIsNotNone(rec.features.get(key), key)
        self.assertAlmostEqual(rec.realized_pnl_r, rec.realized_pnl / rec.initial_risk_amount, places=4)
        self.assertTrue(self.app.paper.ledger.verify_chain().valid)
        outcomes = [o for o in self.app.memory.recent_outcomes(100000) if o.get("decision_id") == rec.decision_id]
        self.assertEqual(len(outcomes), 1, outcomes)
        self.assertEqual(outcomes[0]["exit_reason"], reason)
        self.assertEqual((outcomes[0]["source"], outcomes[0]["mode"]), ("PAPER", "PAPER"))
        for key in ("confidence", "uncertainty", "rr"):
            self.assertIsNotNone(outcomes[0].get(key), key)
        closes = self._closes_for(rec.decision_id, since)
        self.assertEqual([c["meta"]["reason"] for c in closes], [reason], closes)
        row = next(t for t in self.app.get_state()["closed_trades"] if t["id"] == pid)
        self.assertEqual(row["exit_reason_vi"], paper.EXIT_REASON_VI[reason])
        self.assertTrue(row["is_simulated"])


class BrokerEnforcedTests(ExitBase):
    def test_broker_tp_fires_before_the_council_can_vote(self):
        _res, pos = self._open_one()
        pid, tp = pos["id"], pos["tp"]
        md = copy.deepcopy(self.app.market.get_market("XAUUSDc", "M5", 300, source="auto", force=True))
        px = tp + 2.0
        md["bid"] = md["ask"] = px
        if "mid" in md:
            md["mid"] = px
        last = md["bars"][-1]
        last["c"], last["h"] = px, max(float(last["h"]), px)
        self._patch_market(md)
        self.app.client = Phase2FCC(scenario="hold")  # the council would have said HOLD
        res2 = self._run()
        self.assertEqual(res2["verdict"]["action"], "HOLD")
        self.assertEqual(res2["stage_meta"]["OBSERVE"]["broker_closed"], [pid])
        self.assertEqual(res2["stages"]["CLOSE"], "no_action", res2["stage_meta"]["CLOSE"])
        self.assertEqual(res2["stage_meta"]["CLOSE"]["open_positions"], 0)
        self.assertEqual(res2["execution"]["closed"], [])
        self.assertEqual(res2["stages"]["EVALUATE"], "ok")
        rec = self.app.paper.ledger.get_trade(pid)
        self.assertEqual(rec.exit_reason, "TP_HIT")
        self.assertEqual(rec.execution_status, TradeStatus.POSITION_CLOSED)

    def test_plan_rr_is_checked_at_validate_and_stored_in_the_ledger(self):
        res, pos = self._open_one()
        vm = res["stage_meta"]["VALIDATE"]
        self.assertEqual(res["stages"]["VALIDATE"], "ok")
        self.assertGreaterEqual(vm["rr"], vm["min_rr"])
        v = res["verdict"]
        self.assertAlmostEqual(vm["rr"], abs(v["tp"] - v["entry"]) / abs(v["entry"] - v["sl"]), places=6)
        rec = self.app.paper.ledger.get_trade(pos["id"])
        self.assertEqual(rec.features["rr"], vm["rr"])
        self.assertIsNotNone(rec.features.get("confidence"))
        self.assertIsNotNone(rec.features.get("uncertainty"))

    def test_min_rr_is_enforced_at_validate_and_risk_check(self):
        import trading_web.agent_loop as loop_mod
        real_run = loop_mod.council.run_council

        def low_rr_run(snap, ccfg, client, skills, memory):
            v = real_run(snap, ccfg, client, skills, memory)
            entry = float(v["entry"])
            v["sl"], v["tp"] = entry - 30.0, entry + 10.0
            v["risk"]["rr"] = 10.0 / 30.0
            return v

        loop_mod.council.run_council = low_rr_run
        self.addCleanup(setattr, loop_mod.council, "run_council", real_run)

        res = self._run()
        self.assertEqual(res["stages"]["VALIDATE"], "rejected")
        vm = res["stage_meta"]["VALIDATE"]
        self.assertEqual(vm["reason"], "min_rr")
        self.assertAlmostEqual(vm["rr"], 1.0 / 3.0, places=3)
        self.assertEqual(vm["min_rr"], self.app.risk_limits("XAUUSDc")["min_rr"])
        self.assertEqual(res["stages"]["RISK_CHECK"], "blocked")
        rm = res["stage_meta"]["RISK_CHECK"]
        self.assertEqual(rm["status"], "RISK_REJECTED")
        self.assertEqual(rm["block_reasons"][0], "min_rr")
        self.assertIn("risk_per_trade", rm["block_reasons"])
        self.assertEqual(res["stages"]["EXECUTE"], "blocked")
        self.assertFalse(res["execution"]["opened"])
        ledger = self.app.paper.ledger
        self.assertEqual(ledger.all_trades(), [], "no order may exist before min_rr is met")
        evs = self._events(("ORDER_REJECTED", "ORDER_FILLED", "CLOSING_POSITION"))
        self.assertEqual([e["type"] for e in evs], ["ORDER_REJECTED"], evs)
        self.assertEqual(evs[0]["meta"]["block_reasons"], rm["block_reasons"])
        self.assertIn("min_rr", evs[0]["meta"]["block_reasons"])


class StructureRuleTests(ExitBase):
    def _assert_structure_exit(self, tf: str) -> None:
        res, pos = self._open_one()
        pid = pos["id"]
        since = self.app.chart_controller.activity.latest_seq()
        spec = _break_spec("BEARISH", self._last_bar_t(tf), pos["entry"], tf)
        with self._inject_break(spec):
            res2 = self._run()
        self.assertEqual(res2["stages"]["CLOSE"], "closed", res2["stage_meta"]["CLOSE"])
        cm = res2["stage_meta"]["CLOSE"]
        self.assertEqual((cm["reason"], cm["rule"], cm["closed"]), (STRUCTURE_EXIT_REASON, "structure_invalidation", [pid]))
        self.assertEqual(res2["execution"]["closed"], [pid])
        by = cm["invalidated_by"][0]
        self.assertEqual(by["position_id"], pid)
        self.assertEqual((by["break_bias"], by["break_timeframe"]), ("BEARISH", tf))
        obj = self.app.chart_registry.get(by["object_id"])
        self.assertEqual((obj["kind"], obj["bias"], obj["timeframe"]), ("bos_choch", "BEARISH", tf))
        self.assertEqual(res2["stages"]["MONITOR"], "ok")
        self.assertEqual((res2["stages"]["EVALUATE"], res2["stages"]["LEARN"]), ("ok", "ok"))
        self.assertEqual(self.app.paper.ledger.open_positions(), [])
        self._assert_exit_recorded(pid, STRUCTURE_EXIT_REASON, since)
        did = self.app.paper.ledger.get_trade(pid).decision_id
        close = self._closes_for(did, since)[0]
        self.assertEqual((close["meta"]["rule"], close["meta"]["invalidated_by"][0]["object_id"]),
                         ("structure_invalidation", obj["id"]))

    def test_break_against_the_position_on_the_working_timeframe_closes_it(self):
        self._assert_structure_exit("M5")

    def test_break_against_the_position_on_h1_closes_it(self):
        self._assert_structure_exit("H1")

    def test_break_in_the_position_direction_keeps_it(self):
        _res, pos = self._open_one()
        with self._inject_break(_break_spec("BULLISH", self._last_bar_t(), pos["entry"], "M5")):
            res2 = self._run()
        self.assertEqual(res2["stages"]["CLOSE"], "no_action", res2["stage_meta"]["CLOSE"])
        self.assertEqual(res2["stage_meta"]["CLOSE"], {"action": res2["verdict"]["action"], "open_positions": 1})
        self.assertEqual(len(self.app.paper.view({})["positions"]), 1)
        self.assertEqual(self.app.paper.ledger.closed_trades(), [])

    def test_break_the_entry_already_saw_does_not_close(self):
        # The same break is drawn before the entry cycle and again after it: it was part of the entry decision.
        self._freeze()
        spec = _break_spec("BEARISH", self._last_bar_t(), self._last_price(), "M5")
        with self._inject_break(spec):
            res, pos = self._open_one()
            obj = self.app.chart_registry.find_by_dedup("XAUUSDc", "M5", "bos_choch", spec["dedup_key"])
            self.assertEqual((obj["bias"], obj["state"]), ("BEARISH", "active"))
            self.assertLessEqual(_parse_ts(obj["created_at"]), pos["opened_ts"])
            res2 = self._run()
            obj2 = self.app.chart_registry.find_by_dedup("XAUUSDc", "M5", "bos_choch", spec["dedup_key"])
        self.assertEqual(res["stages"]["CLOSE"], "no_action")
        self.assertEqual(res2["stages"]["CLOSE"], "no_action", res2["stage_meta"]["CLOSE"])
        self.assertEqual(res2["stage_meta"]["CLOSE"], {"action": res2["verdict"]["action"], "open_positions": 1})
        self.assertEqual(obj2["created_at"], obj["created_at"], "a re-drawn break keeps its first-seen time")
        self.assertEqual(len(self.app.paper.view({})["positions"]), 1)
        self.assertEqual(self.app.paper.ledger.closed_trades(), [])


class RiskGateExitTests(ExitBase):
    def _two_positions_one_lost(self):
        _res, pos_a = self._open_one()
        lost = self.app.paper.mark(_quote(pos_a["sl"] - 2.0))
        self.assertEqual([(t["id"], t["exit_reason"]) for t in lost], [(pos_a["id"], "SL_HIT")])
        self._shift_bars(300)
        _res_b, pos_b = self._open_one()
        self.assertNotEqual(pos_b["id"], pos_a["id"])
        return pos_a, pos_b

    def _assert_risk_exit(self, field: str, limit: float, gate: str, reason: str, other: str) -> None:
        _pos_a, pos_b = self._two_positions_one_lost()
        pid = pos_b["id"]
        ledger, policy = self.app.paper.ledger, self.app.paper.engine.risk_policy
        setattr(policy.config, field, limit)
        since = self.app.chart_controller.activity.latest_seq()
        res = self._run()
        # the same gate stops the new order first: no trade, RISK_REJECTED with the gate as reason
        self.assertEqual(res["stages"]["RISK_CHECK"], "blocked")
        self.assertIn(gate, res["stage_meta"]["RISK_CHECK"]["block_reasons"])
        self.assertEqual(res["stages"]["EXECUTE"], "blocked")
        self.assertEqual(len(ledger.all_trades()), 2)
        self.assertEqual(res["stages"]["MONITOR"], "risk_breach")
        mm = res["stage_meta"]["MONITOR"]
        self.assertEqual(mm["risk_gates"], {other: True, gate: False})
        self.assertEqual([b["gate"] for b in mm["risk_breaches"]], [gate])
        self.assertEqual(mm["risk_breaches"][0]["exit_reason"], reason)
        self.assertEqual(res["stages"]["CLOSE"], "closed")
        cm = res["stage_meta"]["CLOSE"]
        self.assertEqual((cm["reason"], cm["rule"], cm["risk_gate"], cm["closed"]), (reason, "risk_gate", gate, [pid]))
        self.assertEqual(res["execution"]["closed"], [pid])
        self.assertEqual((res["stages"]["EVALUATE"], res["stages"]["LEARN"]), ("ok", "ok"))
        rec = ledger.get_trade(pid)
        self.assertEqual(rec.execution_status, TradeStatus.POSITION_CLOSED)
        self.assertEqual(rec.exit_reason, reason)
        self.assertTrue(rec.transition_log[-1]["broker_confirmed"], rec.transition_log)
        self.assertEqual(ledger.open_positions(), [])
        self._assert_exit_recorded(pid, reason, since)
        close = self._closes_for(rec.decision_id, since)[0]
        self.assertEqual((close["meta"]["rule"], close["meta"]["risk_gate"]), ("risk_gate", gate))

    def test_daily_loss_stop_closes_open_positions(self):
        self._assert_risk_exit("max_daily_loss_pct", 0.1, "max_daily_loss", "RISK_DAILY_LOSS_STOP", "max_drawdown")

    def test_max_drawdown_closes_open_positions(self):
        self._assert_risk_exit("max_drawdown_pct", 0.1, "max_drawdown", "RISK_MAX_DRAWDOWN", "max_daily_loss")

    def test_no_breach_no_exit(self):
        _pos_a, pos_b = self._two_positions_one_lost()
        res = self._run()
        self.assertEqual(res["stages"]["MONITOR"], "ok")
        self.assertEqual(res["stage_meta"]["MONITOR"]["risk_gates"], {"max_daily_loss": True, "max_drawdown": True})
        self.assertEqual(res["stages"]["CLOSE"], "no_action")
        self.assertEqual(len(self.app.paper.view({})["positions"]), 1)
        self.assertIsNone(self.app.paper.ledger.get_trade(pos_b["id"]).exit_reason)


class HelperClockRaceTests(ExitBase):
    """The exits helper must not depend on the wall clock.

    market.generate_demo_bars seeds the demo series by ``now // step``, so the series changes at
    every 5-minute boundary. Here the clock stands 110 s before a boundary and jumps over it right
    after the first fill, before the helper freezes the market and shifts the bars.
    """

    BUCKET = 1_793_000_100  # start of one M5 bucket
    BEFORE = BUCKET + 190.0
    AFTER = BUCKET + 300.0

    def make_app(self, client=None, start_scheduler=False):
        self.now = [self.BEFORE]
        return TradingWebApp(self.cfg, state_dir=self.tmp, existing=FakeExisting(),
                             client=client or self.client, start_scheduler=start_scheduler,
                             broker=self.broker, clock=lambda: self.now[0])

    def test_second_order_is_another_bar_when_the_clock_crosses_a_boundary_after_the_first_fill(self):
        real_view = self.app.paper.view

        def view_after_the_fill(quotes):
            out = real_view(quotes)
            if out["positions"]:
                self.now[0] = self.AFTER
            return out

        self.app.paper.view = view_after_the_fill
        _res_a, pos_a = self._open_one()
        self.assertEqual(self.now[0], self.AFTER)
        lost = self.app.paper.mark(_quote(pos_a["sl"] - 2.0))
        self.assertEqual([(t["id"], t["exit_reason"]) for t in lost], [(pos_a["id"], "SL_HIT")])
        self._shift_bars(300)
        res_b, pos_b = self._open_one()
        gates = res_b["stage_meta"]["RISK_CHECK"]["gates"]
        self.assertTrue(gates["duplicate_order_protection"], res_b["stage_meta"])
        ledger = self.app.paper.ledger
        self.assertEqual(ledger.get_trade(pos_a["id"]).bar_timestamp, self.BUCKET)
        self.assertEqual(ledger.get_trade(pos_b["id"]).bar_timestamp, self.BUCKET - 300)
        self.assertEqual(self._last_bar_t(), self.BUCKET - 300)


if __name__ == "__main__":
    unittest.main()
