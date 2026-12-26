"""Phase 6a — Deliverable 3: every trade goes through the execution engine.

Run:
    python -m unittest trading_web.tests.test_phase6_execution_engine -v

Covers: decision -> IndependentRiskPolicy (11 gates, side-effect-free RISK_CHECK preview) ->
ExecutionEngine on the paper adapter -> TradeLedger (mandatory Section 7 fields, hash chain);
broker-confirmed events only on the chart (ORDER_FILLED / ORDER_REJECTED / CLOSING_POSITION);
broker-side SL/TP closes with a machine-readable exit_reason; close delivery once across a restart;
broker disconnect -> SAFE_LOCK with reconciliation before the next order; idempotent retry; the legacy
paper.json importer; /api/state compatibility; and the end-to-end HTTP run on port 0.
PAPER / simulated data only: no network, no real model call.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone

from trading_web.agent_loop import LOOP_STAGES
from trading_web.app import TradingWebApp
from trading_web.server import make_server
from trading_web.tests.test_phase2 import Phase2Base
from trading_web.tests.test_trading_web import FakeExisting
from trading_web.trade_ledger import DEFAULT_MAGIC, TradeStatus

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

EXPECTED_PATH = [TradeStatus.SIGNAL_DETECTED, TradeStatus.SIGNAL_VALIDATED, TradeStatus.RISK_APPROVED,
                 TradeStatus.ORDER_SUBMITTED, TradeStatus.FILLED, TradeStatus.POSITION_OPEN]
BROKER_STATES = (TradeStatus.ORDER_ACCEPTED, TradeStatus.PARTIALLY_FILLED, TradeStatus.FILLED,
                 TradeStatus.POSITION_OPEN, TradeStatus.POSITION_MODIFIED, TradeStatus.POSITION_CLOSED)


def _quote(price: float, symbol: str = "XAUUSDc") -> dict:
    return {symbol: {"symbol": symbol, "bid": price, "ask": price}}


class EngineBase(Phase2Base):
    def _run(self, symbol="XAUUSDc", tf="M5"):
        return self.app.loop.run_cycle(symbol, tf, "auto", auto_run=True)

    def _cycle(self, symbol="XAUUSDc", tf="M5"):
        """One cycle through the job runner the auto tick uses (``run_council_async(auto_run=True)``)."""
        code, acc = self.app.run_council_async(symbol, tf, "auto", auto_run=True)
        self.assertEqual(code, 202, acc)
        st = self.wait_job(acc["job_id"], timeout=60)
        self.assertEqual(st["status"], "done", st)
        return st["result"]

    def _open_one(self):
        res = self._run()
        self.assertTrue(res["execution"]["opened"], res["stage_meta"])
        pos = self.app.paper.view({})["positions"][0]
        return res, pos

    def _events(self, types=None, since=0):
        evs = self.app.chart_controller.activity.list_events(limit=1000, since_seq=since or None)
        return [e for e in evs if types is None or e["type"] in types]

    def _patch_market(self, md):
        def fake_get_market(symbol="XAUUSDc", timeframe="M5", limit=300, source="auto", force=False):
            out = copy.deepcopy(md)
            out["symbol"], out["timeframe"] = symbol, timeframe
            return out
        self.app.market.get_market = fake_get_market


class EngineTradeTests(EngineBase):
    def test_order_goes_through_engine_and_ledger_with_mandatory_fields(self):
        res = self._run()
        ex, verdict = res["execution"], res["verdict"]
        self.assertTrue(ex["opened"], ex)
        self.assertEqual(res["stages"]["RISK_CHECK"], "ok")
        self.assertEqual(res["stages"]["EXECUTE"], "filled")
        self.assertEqual(sorted(res["stage_meta"]["RISK_CHECK"]["gates"]), sorted({
            "risk_per_trade", "max_daily_loss", "max_drawdown", "max_open_positions", "max_exposure",
            "max_spread", "slippage_protection", "margin_protection", "duplicate_order_protection",
            "emergency_stop_and_circuit_breaker", "broker_connection_and_symbol_freshness"}))
        self.assertTrue(all(res["stage_meta"]["RISK_CHECK"]["gates"].values()))

        ledger = self.app.paper.ledger
        rec = ledger.get_trade(ex["position_id"])
        self.assertIsNotNone(rec, ex)
        for field in ("order_id", "broker_ticket", "created_at", "execution_status", "order_type", "entry", "sl",
                      "tp", "volume", "actual_fill_price"):
            self.assertIsNotNone(getattr(rec, field), field)
        self.assertEqual(rec.strategy_id, "council")
        self.assertEqual(rec.agent_id, "superchart_agi")
        self.assertEqual(rec.decision_id, verdict["id"])
        self.assertEqual(rec.symbol, "XAUUSDc")
        self.assertEqual(rec.execution_status, TradeStatus.POSITION_OPEN)
        self.assertEqual(rec.order_type, "MARKET_BUY")
        self.assertEqual(rec.magic, DEFAULT_MAGIC)
        self.assertEqual(rec.source_mode, "PAPER")
        self.assertTrue(rec.is_simulated)
        self.assertAlmostEqual(rec.actual_fill_price, ex["entry"], places=6)
        self.assertAlmostEqual(rec.volume, verdict["lot"], places=8)
        self.assertAlmostEqual(rec.sl, ex["sl"], places=6)
        self.assertAlmostEqual(rec.tp, ex["tp"], places=6)
        chain = ledger.verify_chain()
        self.assertTrue(chain.valid, chain)
        self.assertGreaterEqual(chain.checked_count, 1)
        path = [e["to_state"] for e in rec.transition_log if e["to_state"] in EXPECTED_PATH]
        self.assertEqual(path, EXPECTED_PATH, rec.transition_log)
        for entry in rec.transition_log:
            if entry["to_state"] in BROKER_STATES:
                self.assertTrue(entry["broker_confirmed"], entry)

        # the legacy view is a projection of the ledger/engine, not a second book
        pos = self.app.paper.view({})["positions"]
        self.assertEqual([p["id"] for p in pos], [rec.order_id])
        self.assertEqual(pos[0]["ticket"], rec.broker_ticket)
        self.assertEqual(pos[0]["source_mode"], "PAPER")
        self.assertTrue(pos[0]["is_simulated"])

        # the chart learned about the trade only from the broker-confirmed fill
        fills = self._events(("ORDER_FILLED",))
        self.assertEqual(len(fills), 1, fills)
        self.assertEqual(fills[0]["meta"]["ticket"], rec.broker_ticket)
        self.assertEqual(fills[0]["meta"]["decision_id"], verdict["id"])
        self.assertEqual(fills[0]["meta"]["side"], "BUY")
        plans = [o for o in self.app.chart_registry.list_objects(symbol="XAUUSDc", timeframe="M5")
                 if o["kind"] in ("signal_marker", "entry_plan")
                 and (o.get("source") or {}).get("decision_id") == verdict["id"]]
        self.assertTrue(plans, "the decision's signal/plan must be on the chart")
        for o in plans:
            self.assertEqual(o["state"], "consumed", o)
            self.assertTrue(o["meta"].get("filled"))
            self.assertEqual(o["meta"].get("ticket"), rec.broker_ticket)
        self.assertFalse(self._events(("SUBMITTING_ORDER", "ORDER_REJECTED")), "no submission before confirmation")

    def test_risk_rejected_order_is_not_a_trade(self):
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
        self.assertEqual(res["stages"]["VALIDATE"], "rejected", "min_rr is enforced before the order exists")
        self.assertEqual(res["stage_meta"]["VALIDATE"]["reason"], "min_rr")
        self.assertEqual(res["stages"]["RISK_CHECK"], "blocked")
        rm = res["stage_meta"]["RISK_CHECK"]
        self.assertEqual(rm["status"], "RISK_REJECTED")
        self.assertIn("risk_per_trade", rm["block_reasons"], rm)
        self.assertTrue(any("rr_below_min" in g["detail"] for g in rm["risk_gates"] if not g["passed"]), rm)
        self.assertEqual(res["stages"]["EXECUTE"], "blocked")
        self.assertFalse(res["execution"]["opened"])

        ledger = self.app.paper.ledger
        self.assertEqual(ledger.all_trades(), [], "no order may exist before the policy passes")
        self.assertEqual(ledger.open_positions(), [])
        self.assertEqual(self.app.paper.view({})["positions"], [])

        evs = self._events(("ORDER_REJECTED", "ORDER_FILLED", "CLOSING_POSITION"))
        self.assertEqual([e["type"] for e in evs], ["ORDER_REJECTED"], evs)
        rej = evs[0]
        self.assertEqual(rej["meta"]["status"], "RISK_REJECTED")
        self.assertEqual(rej["meta"]["block_reasons"], rm["block_reasons"])
        self.assertEqual(rej["meta"]["decision_id"], res["verdict"]["id"])
        self.assertTrue(rej["label"].startswith("RISK_REJECTED BUY XAUUSDc"))
        objs = [o for o in self.app.chart_registry.list_objects(symbol="XAUUSDc", timeframe="M5")
                if o["kind"] in ("signal_marker", "entry_plan")
                and (o.get("source") or {}).get("decision_id") == res["verdict"]["id"]]
        self.assertTrue(objs)
        self.assertEqual({o["state"] for o in objs}, {"cancelled"}, objs)

    def test_broker_side_tp_close_through_engine(self):
        res, pos = self._open_one()
        pid, tp = pos["id"], pos["tp"]
        self.assertGreater(tp, pos["entry"])
        ledger = self.app.paper.ledger
        closed = self.app.paper.mark(_quote(tp + 2.0))
        self.assertEqual([t["id"] for t in closed], [pid])
        trade = closed[0]
        self.assertEqual(trade["exit_reason"], "TP_HIT")
        self.assertEqual(trade["outcome"], "WIN")
        self.assertAlmostEqual(trade["exit"], tp, places=6)
        self.assertGreater(trade["pnl"], 0)
        self.assertGreater(trade["pnl_r"], 1.4)
        self.assertEqual(trade["source_mode"], "PAPER")
        rec = ledger.get_trade(pid)
        self.assertEqual(rec.execution_status, TradeStatus.POSITION_CLOSED)
        self.assertEqual(rec.exit_reason, "TP_HIT")
        self.assertAlmostEqual(rec.realized_pnl, trade["pnl"], places=4)
        self.assertTrue(rec.transition_log[-1]["broker_confirmed"], rec.transition_log)
        self.assertTrue(ledger.verify_chain().valid)
        self.assertEqual(ledger.open_positions(), [])
        self.assertEqual(self.app.paper.mark(_quote(tp + 2.0)), [], "a close is handed over once")

        before = self.app.chart_controller.activity.latest_seq()
        self.app._deliver_paper_closes(closed, "M5")
        closes = self._events(("CLOSING_POSITION",), since=before)
        self.assertEqual(len(closes), 1, closes)
        self.assertEqual(closes[0]["meta"]["reason"], "TP_HIT")
        self.assertEqual(closes[0]["meta"]["decision_id"], res["verdict"]["id"])
        self.assertAlmostEqual(closes[0]["meta"]["pnl"], trade["pnl"], places=4)
        outcomes = self.app.memory.recent_outcomes(1000)
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]["exit_reason"], "TP_HIT")
        self.assertEqual(outcomes[0]["decision_id"], res["verdict"]["id"])

    def test_broker_side_sl_close_records_the_loss(self):
        _res, pos = self._open_one()
        closed = self.app.paper.mark(_quote(pos["sl"] - 2.0))
        self.assertEqual(len(closed), 1)
        trade = closed[0]
        self.assertEqual(trade["exit_reason"], "SL_HIT")
        self.assertEqual(trade["outcome"], "LOSS")
        self.assertLess(trade["pnl"], 0)
        self.assertAlmostEqual(trade["pnl_r"], -1.0, places=2)
        rec = self.app.paper.ledger.get_trade(pos["id"])
        self.assertEqual(rec.execution_status, TradeStatus.POSITION_CLOSED)
        self.assertAlmostEqual(self.app.paper.ledger.realized_balance(), 10000.0 + trade["pnl"], places=4)
        self.assertTrue(self.app.paper.ledger.verify_chain().valid)

    def test_broker_reject_is_reported_not_traded(self):
        self.app.paper.adapter.simulate_reject = True
        res = self._run()
        self.assertEqual(res["stages"]["RISK_CHECK"], "ok")
        self.assertEqual(res["stages"]["EXECUTE"], "blocked")
        em = res["stage_meta"]["EXECUTE"]
        self.assertTrue(em["status"], em)
        self.assertTrue(em["block_reasons"], em)
        self.assertFalse(res["execution"]["opened"])
        self.assertEqual(self.app.paper.ledger.open_positions(), [])
        self.assertFalse(self.app.paper.ledger.closed_trades())
        rej = self._events(("ORDER_REJECTED",))
        self.assertEqual(len(rej), 1, rej)
        self.assertEqual(rej[0]["meta"]["status"], em["status"])
        self.assertEqual(rej[0]["meta"]["block_reasons"], em["block_reasons"])
        self.assertEqual(self._events(("ORDER_FILLED",)), [])
        self.assertTrue(self.app.paper.ledger.verify_chain().valid)

    def test_idempotent_retry_does_not_duplicate_the_position(self):
        res = self._run()
        ledger = self.app.paper.ledger
        n = len(ledger.all_trades())
        again, err = self.app.paper.open_position(res["order_payload"], res["quotes"], decision=res["verdict"])
        self.assertIsNone(err, err)
        self.assertTrue(again["idempotent_replay"])
        self.assertEqual(again["position"]["id"], res["execution"]["position_id"])
        self.assertEqual(len(ledger.all_trades()), n)
        self.assertEqual(len(ledger.open_positions()), 1)
        self.assertTrue(ledger.verify_chain().valid)

    def test_close_is_delivered_once_across_a_restart(self):
        res, pos = self._open_one()
        pid, tp, did = pos["id"], pos["tp"], res["verdict"]["id"]
        self.app.shutdown()
        self.app = self.make_app()
        pv = self.app.paper.view({})
        self.assertEqual([p["id"] for p in pv["positions"]], [pid])
        self.assertEqual(pv["positions"][0]["ticket"], pos["ticket"])

        md = self.app.market.get_market("XAUUSDc", "M5", 300, source="auto", force=True)
        md["bid"] = md["ask"] = tp + 3.0
        self._patch_market(md)
        res2 = self._run()
        self.assertEqual(res2["stages"]["OBSERVE"], "ok")
        self.assertEqual(res2["stage_meta"]["OBSERVE"]["broker_closed"], [pid])
        rec = self.app.paper.ledger.get_trade(pid)
        self.assertEqual(rec.exit_reason, "TP_HIT")
        outcomes = [o for o in self.app.memory.recent_outcomes(1000) if o.get("decision_id") == did]
        self.assertEqual(len(outcomes), 1, outcomes)
        self.assertEqual(outcomes[0]["exit_reason"], "TP_HIT")
        for key in ("confidence", "uncertainty", "rr"):
            self.assertIsNotNone(outcomes[0].get(key), key)
        # a later read of the state does not report the close a second time
        self.app.get_state()
        self.assertEqual([o for o in self.app.memory.recent_outcomes(1000) if o.get("decision_id") == did], outcomes)
        closes = [e for e in self._events(("CLOSING_POSITION",)) if e["meta"].get("decision_id") == did]
        self.assertEqual(len(closes), 1, closes)
        self.assertEqual(closes[0]["meta"]["reason"], "TP_HIT")

    def test_broker_disconnect_safe_lock_and_recovery(self):
        _res, pos = self._open_one()
        closed = self.app.paper.mark(_quote(pos["tp"] + 2.0))
        self.app._deliver_paper_closes(closed, "M5")
        first_bar = self.app.paper.ledger.get_trade(pos["id"]).bar_timestamp
        ledger, adapter, engine = self.app.paper.ledger, self.app.paper.adapter, self.app.paper.engine

        adapter.simulate_disconnect = True
        calls, n_trades = len(self.client.calls), len(ledger.all_trades())
        res2 = self._run()
        self.assertEqual(res2["stages"]["OBSERVE"], "broker_disconnected")
        om = res2["stage_meta"]["OBSERVE"]
        self.assertFalse(om["engine_connected"])
        self.assertTrue(om.get("broker_error"), om)
        for stage in LOOP_STAGES[1:]:
            self.assertEqual(res2["stages"][stage], "skipped", stage)
            self.assertEqual(res2["stage_meta"][stage], {"reason": "cycle_paused:broker_disconnected"})
        self.assertEqual(self.app.loop.state()["state"], "SAFE_LOCK")
        self.assertTrue(str(self.app.loop.state()["reason"]).startswith("broker_disconnected"))
        self.assertTrue(engine.is_safe_locked)
        self.assertEqual(len(self.client.calls), calls, "a paused cycle makes no model call")
        self.assertEqual(len(ledger.all_trades()), n_trades, "a paused cycle creates no order")
        st = self.app.get_state()
        self.assertEqual(st["loop"]["state"], "SAFE_LOCK")
        self.assertEqual(st["positions"], [])
        self.assertEqual(st["paper_stats"]["open_positions"], 0)

        adapter.simulate_disconnect = False
        order = []
        for name in ("reconcile_with_broker", "submit_market_order"):
            real = getattr(engine, name)

            def wrapped(*a, _n=name, _real=real, **k):
                order.append(_n)
                return _real(*a, **k)

            setattr(engine, name, wrapped)
        md = self.app.market.get_market("XAUUSDc", "M5", 300, source="auto", force=True)
        shift = -300 if int(md["bars"][-1]["t"]) - 300 != first_bar else -600
        for b in md["bars"]:
            b["t"] = int(b.get("t") or 0) + shift
        self._patch_market(md)
        res3 = self._run()
        self.assertEqual(res3["stages"]["OBSERVE"], "ok")
        self.assertTrue(res3["stage_meta"]["OBSERVE"]["engine_connected"])
        self.assertFalse(engine.is_safe_locked)
        self.assertEqual(self.app.loop.state()["state"], "RUNNING")
        self.assertEqual(res3["stages"]["RISK_CHECK"], "ok")
        self.assertEqual(res3["stages"]["EXECUTE"], "filled")
        self.assertEqual(order[0], "reconcile_with_broker", order)
        self.assertIn("submit_market_order", order)
        self.assertNotEqual(res3["execution"]["position_id"], pos["id"])
        self.assertEqual(len(ledger.open_positions()), 1)
        self.assertEqual(len(ledger.closed_trades()), 1)
        self.assertTrue(ledger.verify_chain().valid)
        self.assertEqual(self.app.get_state()["loop"]["state"], "RUNNING")

    def test_legacy_paper_state_is_adopted_not_replayed(self):
        legacy_dir = tempfile.mkdtemp(prefix="trading_web_p6_legacy_")
        now = time.time()
        iso = lambda ts: datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")  # noqa: E731
        # levels sit around the current simulated price so the mark-to-market cannot trip SL/TP
        gold_entry = round(float(self.app.market.get_market("XAUUSDc", "M5", 60, source="auto", force=True)["bid"]), 3)
        btc_entry = round(float(self.app.market.get_market("BTCUSDc", "M5", 60, source="auto", force=True)["bid"]), 2)
        gold_sl, gold_tp = round(gold_entry - 60.0, 3), round(gold_entry + 60.0, 3)
        legacy = {
            "initial_balance": 10000.0, "balance": 10056.88,
            "positions": [
                {"id": "pp_0123456789", "symbol": "XAUUSDc", "side": "BUY", "lot": 0.01, "entry": gold_entry,
                 "sl": gold_sl, "tp": gold_tp, "opened_at": iso(now - 3600), "opened_ts": now - 3600,
                 "source": "AUTO", "decision_id": "dec_legacy_1", "confidence": 0.8, "risk_pct": 0.5,
                 "regime": "TREND_UP"},
                {"id": "pp_abcdefghij", "symbol": "BTCUSDc", "side": "SELL", "lot": 0.02, "entry": btc_entry,
                 "sl": round(btc_entry + 300.0, 2), "tp": round(btc_entry - 300.0, 2),
                 "opened_at": iso(now - 1800), "opened_ts": now - 1800,
                 "source": "MANUAL", "decision_id": None, "confidence": None, "risk_pct": None, "regime": None},
            ],
            "orders": [{"id": "po_0123456789", "symbol": "XAUUSDc", "side": "BUY", "lot": 0.01, "entry": gold_entry,
                        "sl": gold_sl, "tp": gold_tp, "status": "FILLED", "mode": "PAPER", "source": "AUTO",
                        "position_id": "pp_0123456789", "decision_id": "dec_legacy_1", "ts": iso(now - 3600),
                        "ts_epoch": now - 3600}],
            "closed": [{"id": "pt_0123456789", "position_id": "pp_old", "symbol": "XAUUSDc", "side": "BUY",
                        "lot": 0.01, "entry": 3590.0, "exit": 3580.0, "sl": 3580.0, "tp": 3610.0, "pnl": -10.0,
                        "pnl_r": -1.0, "outcome": "LOSS", "exit_reason": "SL_HIT", "exit_reason_vi": "Chạm Stop Loss",
                        "opened_at": iso(now - 7200), "opened_ts": now - 7200, "closed_at": iso(now - 7000),
                        "closed_ts": now - 7000, "decision_id": "dec_old", "source": "AUTO", "confidence": 0.7,
                        "regime": "RANGE"}],
            "equity_curve": [{"t": int(now - 9000), "equity": 10000.0}, {"t": int(now - 60), "equity": 10056.88}],
            "day": {"date": datetime.fromtimestamp(now).strftime("%Y-%m-%d"), "start_equity": 10000.0,
                    "realized": 56.88, "trades": 3},
            "created_at": iso(now - 9000),
        }
        with open(os.path.join(legacy_dir, "paper.json"), "w", encoding="utf-8") as fh:
            json.dump(legacy, fh)
        app = TradingWebApp(self.cfg, state_dir=legacy_dir, existing=FakeExisting(), client=self.client,
                            broker=self.broker)
        self.addCleanup(shutil.rmtree, legacy_dir, True)
        self.addCleanup(app.shutdown)

        ledger = app.paper.ledger
        self.assertAlmostEqual(ledger.initial_balance, 10056.88, places=4)
        recs = {r.symbol: r for r in ledger.open_positions()}
        self.assertEqual(sorted(recs), ["BTCUSDc", "XAUUSDc"])
        gold = recs["XAUUSDc"]
        self.assertEqual(gold.execution_status, TradeStatus.POSITION_OPEN)
        self.assertEqual(gold.side, "BUY")
        self.assertAlmostEqual(gold.actual_fill_price, gold_entry, places=6)
        self.assertAlmostEqual(gold.sl, gold_sl, places=6)
        self.assertAlmostEqual(gold.tp, gold_tp, places=6)
        self.assertAlmostEqual(gold.volume, 0.01, places=8)
        self.assertEqual(gold.decision_id, "dec_legacy_1")
        self.assertEqual(gold.source_mode, "PAPER")
        self.assertTrue(gold.is_simulated)
        self.assertEqual(gold.features["legacy_position_id"], "pp_0123456789")
        self.assertAlmostEqual(gold.features["confidence"], 0.8)
        self.assertAlmostEqual(gold.initial_risk_amount, 60.0, places=6)
        self.assertEqual(recs["BTCUSDc"].side, "SELL")
        self.assertAlmostEqual(recs["BTCUSDc"].volume, 0.02, places=8)
        # no invented trades: only the two adopted positions, nothing closed by the import
        self.assertEqual(len(ledger.all_trades()), 2)
        self.assertEqual(ledger.closed_trades(), [])
        self.assertTrue(ledger.verify_chain().valid)
        self.assertTrue(os.path.exists(os.path.join(legacy_dir, "paper.json.legacy-backup.json")))
        with open(os.path.join(legacy_dir, "paper.json.legacy-backup.json"), "r", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["positions"][0]["id"], "pp_0123456789")
        self.assertEqual([t["id"] for t in app.paper.all_closed()], ["pt_0123456789"])
        legacy_closed = app.paper.all_closed()[0]
        self.assertEqual((legacy_closed["source_mode"], legacy_closed["is_simulated"]), ("PAPER", True))
        self.assertEqual(app.paper.extra["legacy"]["imported_positions"], sorted(
            [r.broker_ticket for r in recs.values()]))

        pv = app.paper.view({})
        self.assertAlmostEqual(pv["balance"], 10056.88, places=4)
        self.assertEqual(sorted(p["symbol"] for p in pv["positions"]), ["BTCUSDc", "XAUUSDc"])
        self.assertEqual({p["ticket"] for p in pv["positions"]}, {r.broker_ticket for r in recs.values()})
        state = app.get_state()
        self.assertEqual(sorted(p["symbol"] for p in state["positions"]), ["BTCUSDc", "XAUUSDc"])
        self.assertAlmostEqual(state["account"]["balance"], 10056.88, places=4)

        # restart on the migrated account: adopted once, never twice
        app.shutdown()
        app2 = TradingWebApp(self.cfg, state_dir=legacy_dir, existing=FakeExisting(), client=self.client,
                             broker=self.broker)
        self.addCleanup(app2.shutdown)
        self.assertEqual(len(app2.paper.ledger.open_positions()), 2)
        closed = app2.paper.mark(_quote(app2.paper.ledger.get_trade(gold.order_id).tp + 2.0))
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["exit_reason"], "TP_HIT")
        self.assertAlmostEqual(closed[0]["pnl"], 60.0, places=4)
        self.assertAlmostEqual(app2.paper.ledger.realized_balance(), 10056.88 + 60.0, places=4)
        self.assertTrue(app2.paper.ledger.verify_chain().valid)
        self.assertEqual(len(app2.paper.ledger.all_trades()), 2)


class EngineStateTests(EngineBase):
    POS_KEYS = ("id", "symbol", "side", "lot", "entry", "sl", "tp", "source", "pnl", "ticket", "mark", "age_sec",
                "decision_id")
    ORDER_KEYS = ("ticket", "symbol", "side", "lot", "sl", "tp", "entry", "mode", "status", "source", "ts")
    CLOSED_KEYS = ("entry", "exit", "exit_reason", "exit_reason_vi", "pnl", "pnl_r", "outcome", "closed_at", "side",
                   "symbol")
    # what trading_web/static/*.js reads from state.performance today (names and shapes unchanged)
    PERF_KEYS = ("avg_r", "be", "best_win_streak", "decisions", "gross_loss", "gross_profit", "largest_win", "losses",
                 "max_drawdown_abs", "max_drawdown_pct", "paper_trades", "per_symbol", "profit_factor",
                 "profit_factor_label", "streak", "total_pnl", "total_pnl_r", "winrate", "wins", "worst_loss_streak")
    PS_KEYS = ("losses", "streak", "total_closed", "total_pnl", "total_pnl_r", "trades_today", "winrate", "wins")

    def test_state_keeps_the_renderer_fields_from_the_ledger_view(self):
        verdict = self._cycle()
        self.assertTrue(verdict["execution"]["opened"], verdict["execution"])
        pos = self.app.paper.view({})["positions"][0]
        st = self.app.get_state()
        for key in ("positions", "orders", "closed_trades", "account", "performance", "paper_stats", "equity_curve",
                    "structure", "loop", "chart_workspace", "mode"):
            self.assertIn(key, st, key)
        self.assertEqual(st["mode"], "PAPER")
        self.assertEqual(len(st["positions"]), 1)
        for key in self.POS_KEYS:
            self.assertIn(key, st["positions"][0], key)
        self.assertEqual(st["positions"][0]["ticket"], pos["ticket"])
        self.assertEqual(st["positions"][0]["source_mode"], "PAPER")
        self.assertEqual(st["positions"][0]["is_simulated"], True)
        self.assertEqual(st["orders"][0]["status"], "FILLED")
        self.assertEqual(st["orders"][0]["mode"], "PAPER")
        for key in self.ORDER_KEYS:
            self.assertIn(key, st["orders"][0], key)
        for key in ("currency", "initial_balance", "live_orders", "live_positions", "live_readonly", "balance",
                    "equity", "floating_pnl"):
            self.assertIn(key, st["account"], key)
        self.assertEqual(st["account"]["mode"], "PAPER")
        for key in self.PERF_KEYS:
            self.assertIn(key, st["performance"], key)
        for key in self.PS_KEYS:
            self.assertIn(key, st["paper_stats"], key)
        self.assertTrue(st["equity_curve"])
        code, candles = self.app.get_candles("XAUUSDc", "M5")
        self.assertEqual(code, 200)
        levels = candles["levels"]
        self.assertEqual(levels["from"], "COUNCIL", levels)
        for key in ("action", "confidence", "entry", "from", "id", "lot", "side", "sl", "tp"):
            self.assertIn(key, levels, key)
        self.assertEqual(levels["id"], verdict["id"])
        self.assertEqual({line["kind"] for line in candles["level_lines"]}, {"ENTRY", "SL", "TP"})
        self.assertTrue(all(line["from"] == "COUNCIL" for line in candles["level_lines"]))

        closed = self.app.paper.mark(_quote(pos["tp"] + 2.0))
        self.app._deliver_paper_closes(closed, "M5")
        st2 = self.app.get_state()
        self.assertEqual(st2["positions"], [])
        self.assertEqual(len(st2["closed_trades"]), 1)
        for key in self.CLOSED_KEYS:
            self.assertIn(key, st2["closed_trades"][0], key)
        self.assertEqual(st2["closed_trades"][0]["exit_reason"], "TP_HIT")
        self.assertEqual(st2["closed_trades"][0]["source_mode"], "PAPER")
        self.assertEqual(st2["performance"]["paper_trades"], 1)
        self.assertEqual(st2["performance"]["wins"], 1)
        self.assertEqual(st2["performance"]["losses"], 0)
        self.assertAlmostEqual(st2["performance"]["total_pnl"], closed[0]["pnl"], places=4)
        self.assertAlmostEqual(st2["account"]["balance"], 10000.0 + closed[0]["pnl"], places=4)
        self.assertAlmostEqual(st2["paper_stats"]["total_pnl"], closed[0]["pnl"], places=4)


class EngineHttpTests(EngineBase):
    def setUp(self):
        super().setUp()
        self.server = make_server(self.app, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.assertNotIn(self.port, (8788, 8789))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        finally:
            super().tearDown()

    def _req(self, method, path, body=None, expect=200):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data is not None else {})
        try:
            with _OPENER.open(req, timeout=20) as r:
                txt = r.read().decode("utf-8", errors="replace")
                self.assertEqual(r.status, expect, f"{method} {path}: {txt[:300]}")
                return json.loads(txt)
        except urllib.error.HTTPError as exc:
            txt = exc.read().decode("utf-8", errors="replace")
            self.assertEqual(exc.code, expect, f"{method} {path}: {txt[:300]}")
            return json.loads(txt)

    def _activity_since(self, since):
        out = []
        while True:
            page = self._req("GET", f"/api/chart/activity?limit=200&since_seq={since}")
            out.extend(page["events"])
            since = page["latest_seq"]
            if len(page["events"]) < 200:
                return out, since

    def test_end_to_end_cycles_over_http(self):
        self.assertEqual(self._req("GET", "/api/health")["ok"], True)
        seq0 = self._req("GET", "/api/chart/activity?limit=1")["latest_seq"]
        ledger = self.app.paper.ledger

        v1 = self._cycle()
        ex = v1["execution"]
        self.assertTrue(ex["opened"], ex)
        self.assertEqual([s for s, o in v1["loop"]["stages"].items()], list(LOOP_STAGES))
        self.assertEqual(v1["loop"]["stages"]["RISK_CHECK"], "ok")
        self.assertEqual(v1["loop"]["stages"]["EXECUTE"], "filled")

        events, seq1 = self._activity_since(seq0)
        self.assertGreater(seq1, seq0)
        seqs = [e["seq"] for e in events]
        self.assertEqual(seqs, sorted(seqs))
        stage_events = [e for e in events if e["type"] == "LOOP_STAGE" and e.get("cycle_id") == v1["loop"]["cycle_id"]]
        self.assertEqual([e["stage"] for e in stage_events], list(LOOP_STAGES))
        fills = [e for e in events if e["type"] == "ORDER_FILLED"]
        self.assertEqual(len(fills), 1, [e["type"] for e in events])
        ticket = fills[0]["meta"]["ticket"]
        self.assertTrue(ticket)

        objs = self._req("GET", "/api/chart/objects?symbol=XAUUSDc&timeframe=M5")["objects"]
        self.assertTrue(objs)
        self.assertTrue(any(o.get("meta", {}).get("filled") and o["meta"].get("ticket") == ticket for o in objs), objs)

        st1 = self._req("GET", "/api/state")
        self.assertEqual(st1["mode"], "PAPER")
        self.assertEqual(len(st1["positions"]), 1)
        self.assertEqual(st1["positions"][0]["id"], ex["position_id"])
        self.assertEqual(st1["positions"][0]["ticket"], ticket)
        self.assertEqual(st1["positions"][0]["source_mode"], "PAPER")
        self.assertEqual(st1["closed_trades"], [])
        self.assertEqual(st1["performance"]["paper_trades"], 0)
        rec = ledger.get_trade(ex["position_id"])
        self.assertEqual(rec.broker_ticket, ticket)
        self.assertTrue(ledger.verify_chain().valid)

        # the market runs to the take profit; the next read lets the broker enforce it
        md = self.app.market.get_market("XAUUSDc", "M5", 300, source="auto", force=True)
        md["bid"] = md["ask"] = ex["tp"] + 3.0
        self._patch_market(md)
        st2 = self._req("GET", "/api/state")
        self.assertEqual(st2["positions"], [])
        self.assertEqual(len(st2["closed_trades"]), 1)
        closed = st2["closed_trades"][0]
        self.assertEqual(closed["id"], ex["position_id"])
        self.assertEqual(closed["exit_reason"], "TP_HIT")
        self.assertEqual(closed["outcome"], "WIN")
        self.assertEqual(closed["source_mode"], "PAPER")
        self.assertGreater(closed["pnl"], 0)
        rec = ledger.get_trade(ex["position_id"])
        self.assertEqual(rec.execution_status, TradeStatus.POSITION_CLOSED)
        self.assertEqual(rec.exit_reason, "TP_HIT")
        self.assertAlmostEqual(rec.realized_pnl, closed["pnl"], places=4)
        perf = st2["performance"]
        self.assertEqual((perf["paper_trades"], perf["wins"], perf["losses"]), (1, 1, 0))
        self.assertAlmostEqual(perf["total_pnl"], closed["pnl"], places=4)
        self.assertAlmostEqual(st2["account"]["balance"], 10000.0 + closed["pnl"], places=4)
        self.assertEqual(st2["paper_stats"]["total_closed"], 1)

        events, seq2 = self._activity_since(seq1)
        self.assertGreater(seq2, seq1)
        closes = [e for e in events if e["type"] == "CLOSING_POSITION"]
        self.assertEqual(len(closes), 1, [e["type"] for e in events])
        self.assertEqual(closes[0]["meta"]["reason"], "TP_HIT")

        # two more cycles keep the loop, the feed and the chain consistent
        for _ in range(2):
            v = self._cycle()
            self.assertEqual([s for s, o in v["loop"]["stages"].items()], list(LOOP_STAGES))
            self.assertIn(v["loop"]["stages"]["EXECUTE"], ("filled", "blocked", "no_action"))
        events, seq3 = self._activity_since(seq2)
        self.assertGreater(seq3, seq2)
        self.assertEqual(len([e for e in events if e["type"] == "LOOP_STAGE"
                              and e.get("cycle_id") != v1["loop"]["cycle_id"]]), 22)
        self.assertTrue(ledger.verify_chain().valid)
        st3 = self._req("GET", "/api/state")
        self.assertEqual(st3["performance"]["paper_trades"], len(ledger.closed_trades()))
        self.assertAlmostEqual(st3["performance"]["total_pnl"],
                               sum(t.realized_pnl for t in ledger.closed_trades()), places=4)
        self.assertEqual(st3["loop"]["state"], "RUNNING")
        self.assertEqual(st3["chart_workspace"]["viewport"]["symbol"], "XAUUSDc")


if __name__ == "__main__":
    unittest.main(verbosity=2)
