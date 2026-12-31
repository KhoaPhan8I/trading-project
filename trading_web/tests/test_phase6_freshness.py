"""Phase 6a — Deliverable 5: data freshness is judged on the symbol that is traded, never on the watched one.

Run:
    python -m unittest trading_web.tests.test_phase6_freshness -v

Watched symbol fresh (BTCUSDc), traded symbol frozen (XAUUSDc): the auto tick pauses, the loop pauses at
OBSERVE, the risk policy's gate 11 rejects, LIVE AUTO reports stale_data and vetoes the order, and no order
exists. PAPER / simulated data only: no network, no real model call.
"""
from __future__ import annotations

import copy
import unittest

from trading_web.agent_loop import LOOP_STAGES
from trading_web.tests.test_phase4 import LiveAutoBase
from trading_web.tests.test_phase6_execution_engine import EngineBase

TRADED, WATCHED = "XAUUSDc", "BTCUSDc"
FRESHNESS_GATE = "broker_connection_and_symbol_freshness"


def _aged(md: dict, bars_back: int = 20) -> dict:
    """``md`` with every bar ``bars_back`` M5 bars old and the last bar closed: a frozen feed."""
    out = copy.deepcopy(md)
    for bar in out["bars"]:
        bar["t"] = int(bar["t"]) - bars_back * 300
    out["forming_last"] = False
    return out


def _freeze(app, frozen_symbol: str = TRADED, bars_back: int = 20):
    """Serve every closed bar of ``frozen_symbol`` ``bars_back`` M5 bars old; other symbols keep the demo series.

    Returns the frozen payload and the real ``get_market`` (restore with ``app.market.get_market = real``).
    """
    real = app.market.get_market
    frozen = _aged(real(frozen_symbol, "M5", 300, source="auto", force=True), bars_back)

    def fake_get_market(symbol="XAUUSDc", timeframe="M5", limit=300, source="auto", force=False):
        if symbol != frozen_symbol:
            return real(symbol, timeframe, limit, source=source, force=force)
        out = copy.deepcopy(frozen)
        out["symbol"], out["timeframe"] = symbol, timeframe
        return out

    app.market.get_market = fake_get_market
    return frozen, real


def _freshness_gate(pre: dict) -> dict:
    return next(g for g in pre["gates"] if g["name"] == FRESHNESS_GATE)


class TradedSymbolFreshnessTests(EngineBase):
    def _watch_one_trade_another(self):
        self.app.watched["symbol"] = WATCHED
        self.app.set_auto({"enabled": True, "interval_sec": 60, "symbols": [TRADED]})
        return _freeze(self.app)[0]

    def test_tick_pauses_naming_the_traded_symbol_and_no_order_is_created(self):
        app = self.app
        frozen = self._watch_one_trade_another()
        calls_before = len(self.client.calls)

        tick = app._auto_tick(app.clock() + 61)

        self.assertFalse(tick["ran"])
        self.assertTrue(tick["stale_data"])
        self.assertEqual(tick["stale_symbols"], [TRADED])
        self.assertEqual(tick["paused_reason"], "market_stale")
        self.assertIn(TRADED, tick["skipped"])
        self.assertIn("stale_data", tick["skipped"])
        self.assertEqual(tick["launched"], [])
        self.assertEqual(list(app._jobs.values()), [])
        self.assertEqual(len(self.client.calls), calls_before, "no council call on frozen data")
        self.assertEqual(app.paper.ledger.all_trades(), [])

        state = app.get_state()
        self.assertFalse(state["market_stale"], "the watched chart's own data is fresh")
        auto = state["auto"]
        self.assertTrue(auto["stale_data"])
        self.assertEqual(auto["stale_symbols"], [TRADED])
        self.assertEqual([s["symbol"] for s in auto["stale"]], [TRADED])
        self.assertTrue(auto["auto_paused"])
        self.assertEqual(auto["paused_reason"], "market_stale")
        self.assertEqual(auto["last_bar_time"], frozen["bars"][-1]["t"])
        self.assertGreater(auto["stale_sec"], auto["stale_limit_sec"])
        health = app.health()
        self.assertFalse(health["market_stale"])
        self.assertTrue(health["auto"]["stale_data"])
        self.assertEqual(health["auto"]["stale_symbols"], [TRADED])

    def test_loop_pauses_at_observe_with_stale_data_on_the_traded_symbol(self):
        app = self.app
        self._watch_one_trade_another()
        since = app.chart_controller.activity.latest_seq()

        res = app.loop.run_cycle(TRADED, "M5", "auto", auto_run=True)

        self.assertEqual(res["stages"]["OBSERVE"], "stale_data")
        self.assertEqual(res["stage_meta"]["OBSERVE"]["stale_symbol"], TRADED)
        self.assertEqual(res["paused"], "stale_data")
        for stage in LOOP_STAGES[1:]:
            self.assertEqual(res["stages"][stage], "skipped", stage)
            self.assertEqual(res["stage_meta"][stage], {"reason": "cycle_paused:stale_data"})
        self.assertFalse(res["execution"]["opened"])
        self.assertEqual(res["execution"]["closed"], [])
        self.assertEqual(app.paper.ledger.all_trades(), [])
        stages = self._events(("LOOP_STAGE",), since=since)
        self.assertEqual([e["outcome"] for e in stages], ["stale_data"] + ["skipped"] * (len(LOOP_STAGES) - 1))
        self.assertEqual(stages[0]["meta"]["stale_symbol"], TRADED)
        self.assertEqual(self._events(("ORDER_FILLED", "ORDER_REJECTED", "CLOSING_POSITION"), since=since), [])

    def test_risk_gate_judges_freshness_on_the_traded_symbol(self):
        app = self.app
        fresh_traded = copy.deepcopy(app.market.get_market(TRADED, "M5", 300, source="auto", force=True))
        fresh_watched = copy.deepcopy(app.market.get_market(WATCHED, "M5", 300, source="auto", force=True))
        frozen = _aged(fresh_traded)
        price = float(frozen["bars"][-1]["c"])
        payload = {"symbol": TRADED, "side": "BUY", "timeframe": "M5", "entry": price, "sl": price - 30.0,
                   "tp": price + 60.0, "lot": 0.01, "decision_id": "dec_d5_freshness"}

        def assert_rejected(pre: dict) -> None:
            gate = _freshness_gate(pre)
            self.assertFalse(gate["passed"], gate)
            self.assertIn("stale_data", gate["codes"])
            self.assertIn(f"symbol={TRADED} stale", gate["detail"])
            self.assertFalse(pre["approved"])

        assert_rejected(app.paper.precheck(payload, {TRADED: frozen, WATCHED: fresh_watched}))

        # The broker's own quote for the traded symbol frozen: fresh watched bars are no proof either.
        app.paper.mark({TRADED: frozen})
        assert_rejected(app.paper.precheck(payload, {WATCHED: fresh_watched}))

        # Traded symbol fresh, watched symbol frozen: the watched chart never blocks the traded order.
        app.paper.mark({TRADED: fresh_traded})
        pre = app.paper.precheck(payload, {WATCHED: _aged(fresh_watched)})
        gate = _freshness_gate(pre)
        self.assertTrue(gate["passed"], gate)
        self.assertIn(f"symbol={TRADED} connected & fresh", gate["detail"])


class LiveAutoFreshnessTests(LiveAutoBase):
    def test_live_auto_status_arm_and_order_follow_the_traded_symbols(self):
        app = self.app
        app.watched["symbol"] = WATCHED
        app.set_auto({"enabled": True, "interval_sec": 60, "symbols": [TRADED]})
        frozen, real = _freeze(app)

        st = app.live_auto_status()
        self.assertTrue(st["stale_data"])
        self.assertEqual(st["stale_symbols"], [TRADED])
        self.assertEqual(st["last_bar_time"], frozen["bars"][-1]["t"])
        self.assertFalse(st["can_trade"])
        self.assertEqual(st["trade_block_reason"], "stale_data")

        # Arming is unchanged: the arm stays, and every order attempt on frozen data is vetoed and audited.
        res = self.arm_auto(app)
        self.assertTrue(res["live_auto"]["armed"])
        self.assertTrue(res["live_auto"]["stale_data"])
        self.assertEqual(res["live_auto"]["stale_symbols"], [TRADED])
        self.assertFalse(res["live_auto"]["can_trade"])
        self.assertEqual(res["live_auto"]["trade_block_reason"], "stale_data")
        self.assertTrue(self.app.live_auto_status()["stale_data"])

        fresh_watched = copy.deepcopy(real(WATCHED, "M5", 300, source="auto", force=True))
        verdict = {
            "id": "dec_d5_live_freshness", "symbol": TRADED, "action": "BUY", "side": "BUY", "timeframe": "M5",
            "entry": 3600.2, "sl": 3588.0, "tp": 3623.0, "lot": 0.01, "confidence": 0.82,
            "uncertainty": 0.18, "regime": "TREND_UP", "votes": {"bull": 1.0, "bear": 0.0, "neutral": 0.0},
            "risk": {"approved": True, "veto": False, "veto_reasons": [], "rr": 2.0},
            "fcc": {"healthy": True},
        }
        ex = app._process_live_auto_verdict(verdict, fresh_watched)
        self.assertTrue(ex["stale_data"])
        self.assertFalse(ex["opened"])
        self.assertEqual(ex["stale"]["symbol"], TRADED)
        self.assertEqual(self.broker.calls, [])
        blocked = [e for e in app.live_audit.tail(30) if e["event"] == "live_auto_blocked"]
        self.assertEqual(blocked[-1]["data"]["reason"], "stale_data")
        self.assertEqual(blocked[-1]["data"]["symbol"], TRADED)

        app.market.get_market = real
        st = app.live_auto_status()
        self.assertFalse(st["stale_data"])
        self.assertEqual(st["stale_symbols"], [])


if __name__ == "__main__":
    unittest.main()
