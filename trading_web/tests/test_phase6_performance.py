"""Phase 6a — Deliverable 6: performance metrics come from the persistent ledger.

Run:
    python -m unittest trading_web.tests.test_phase6_performance -v

Closed losing trades give peak / trough / max_drawdown_abs and an equity curve read from the ledger
(not from the paper.json display buffer); the numbers survive a reload; per-symbol and per-regime
scored counts come from the ledger features; the evolution stats consume the ledger's outcomes.
PAPER / simulated data only: no network, no real model call.
"""
from __future__ import annotations

import unittest

from trading_web.tests.test_phase6_execution_engine import EngineBase, _quote

SYMBOL = "XAUUSDc"
PERF_KEYS = ("paper_trades", "losses", "wins", "total_pnl", "max_drawdown_abs", "max_drawdown_pct",
             "peak_equity", "trough_equity", "equity_points", "equity_source")
DECISION = {"confidence": 0.7, "uncertainty": 0.3, "risk": {"rr": 2.0}, "regime": "TREND_UP"}


class PerformanceLedgerTests(EngineBase):
    def _trade(self, i: int, move: float, decision: dict = None) -> dict:
        """Open through the engine at the market price, close through the engine ``move`` price units later."""
        price = float(self.app.market.get_market(SYMBOL, "M5", 5, source="auto", force=True)["bid"])
        payload = {"symbol": SYMBOL, "side": "BUY", "lot": 0.01, "entry": price, "sl": price - 6.0,
                   "tp": price + 12.0, "decision_id": f"dec_d6_{i}"}
        res, err = self.app.paper.open_position(payload, _quote(price), decision=decision)
        self.assertIsNone(err, err)
        trade, err = self.app.paper.close_position(res["position"]["id"], _quote(price + move))
        self.assertIsNone(err, err)
        return trade

    def test_closed_losing_trades_give_a_drawdown_that_survives_a_reload(self):
        app = self.app
        init = app.paper.initial_balance
        # loss, win, loss, loss: two losses in a row would open the consecutive-loss circuit breaker
        trades = [self._trade(0, -3.0), self._trade(1, 2.0), self._trade(2, -4.0), self._trade(3, -5.0)]
        pnls = [t["pnl"] for t in trades]
        self.assertEqual([p < -0.01 for p in pnls], [True, False, True, True], pnls)
        running, curve = init, [init]
        for p in pnls:
            running = round(running + p, 4)
            curve.append(running)
        trough = min(curve)

        perf = app.get_state()["performance"]
        self.assertEqual((perf["paper_trades"], perf["losses"], perf["wins"]), (4, 3, 1))
        self.assertAlmostEqual(perf["total_pnl"], sum(pnls), places=4)
        self.assertEqual(perf["equity_source"], "ledger")
        self.assertEqual(len(perf["equity_curve"]), 5)
        for point, expected in zip(perf["equity_curve"], curve):
            self.assertAlmostEqual(point["equity"], expected, places=4)
        self.assertEqual([p["order_id"] for p in perf["equity_curve"][1:]], [t["id"] for t in trades])
        self.assertEqual(perf["equity_points"], 5)
        self.assertAlmostEqual(perf["peak_equity"], init, places=4)
        self.assertAlmostEqual(perf["trough_equity"], trough, places=4)
        self.assertGreater(perf["max_drawdown_abs"], 0.0)
        self.assertAlmostEqual(perf["max_drawdown_abs"], init - trough, places=4)
        self.assertAlmostEqual(perf["max_drawdown_pct"], round((init - trough) / init * 100.0, 4), places=4)

        app2 = self.make_app()
        try:
            perf2 = app2.get_state()["performance"]
            for key in PERF_KEYS:
                self.assertEqual(perf2[key], perf[key], key)
            # the replay re-stamps the genesis point from the first stored row, so compare by second
            self.assertEqual([(p["t"], p["equity"], p["order_id"]) for p in perf2["equity_curve"]],
                             [(p["t"], p["equity"], p["order_id"]) for p in perf["equity_curve"]])
        finally:
            app2.shutdown()

    def test_scored_counts_and_evolution_stats_come_from_the_ledger(self):
        app = self.app
        self._trade(10, -3.0, decision=DECISION)
        self._trade(11, 2.0, decision={**DECISION, "regime": "RANGE"})
        self._trade(12, -1.0)  # no decision features: counted, never scored
        self.assertEqual(app.memory.recent_outcomes(50), [], "only the ledger knows these closes")

        perf = app.get_state()["performance"]
        self.assertEqual([(r["symbol"], r["trades"], r["losses"], r["wins"], r["scored"], r["unscored"])
                          for r in perf["per_symbol"]], [(SYMBOL, 3, 2, 1, 2, 1)])
        regimes = {r["regime"]: r for r in perf["per_regime"]}
        self.assertEqual((regimes["TREND_UP"]["trades"], regimes["TREND_UP"]["scored"], regimes["TREND_UP"]["losses"]), (1, 1, 1))
        self.assertEqual((regimes["RANGE"]["trades"], regimes["RANGE"]["scored"], regimes["RANGE"]["wins"]), (1, 1, 1))
        self.assertEqual((regimes["—"]["trades"], regimes["—"]["scored"], regimes["—"]["unscored"]), (1, 0, 1))

        stats = app.evolution_view()["stats"]
        self.assertEqual((stats["total"], stats["wins"], stats["losses"], stats["scored"], stats["unscored"]), (3, 1, 2, 2, 1))
        self.assertEqual((stats["per_symbol"][SYMBOL]["n"], stats["per_symbol"][SYMBOL]["scored"]), (3, 2))
        self.assertEqual((stats["per_regime"]["TREND_UP"]["n"], stats["per_regime"]["TREND_UP"]["scored"]), (1, 1))
        self.assertEqual((stats["per_regime"]["RANGE"]["n"], stats["per_regime"]["RANGE"]["scored"]), (1, 1))
        tick = app.evolution.tick(now=app.clock())
        self.assertEqual((tick["scored"], tick["unscored"]), (2, 1))

        app2 = self.make_app()
        try:
            stats2 = app2.evolution_view()["stats"]
            self.assertEqual((stats2["total"], stats2["scored"], stats2["unscored"]), (3, 2, 1))
        finally:
            app2.shutdown()


if __name__ == "__main__":
    unittest.main()
