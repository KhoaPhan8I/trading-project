"""Phase 4 follow-up tests: evaluator consistency/legacy scoring, outcome feature
persistence (PAPER + LIVE AUTO), and stale-market guard.

Run:
    C:/Python314/python.exe -m pytest trading_web/tests/test_phase4_followup.py -q
"""
from __future__ import annotations

import copy
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from trading_web import evolution  # noqa: E402
from trading_web.app import TradingWebApp, load_config  # noqa: E402
from trading_web.onchart_bridge import council  # noqa: E402
from trading_web.onchart_bridge.fcc_client import FCCClient  # noqa: E402
from trading_web.onchart_bridge.memory import MemoryStore  # noqa: E402
from trading_web.tests.test_phase4 import LiveAutoBase, MAGIC  # noqa: E402
from trading_web.trade_ledger import TradeLedger  # noqa: E402

PROD_PNLS = [0.1005, 0.1001, -0.0021, 0.5856, 0.4286, -0.2485,
             -0.0489, 0.4379, 0.2076, 0.1190, -0.4963]


def _legacy_outcome(i: int, pnl_r: float, symbol: str = "XAUUSDc", regime: str = "TREND_DOWN") -> dict:
    """Production-shaped legacy outcome row (no features fields)."""
    return {
        "symbol": symbol, "side": "SELL" if pnl_r > 0 else "BUY", "action": "PAPER",
        "regime": regime, "outcome": "WIN" if pnl_r > 0 else "LOSS",
        "pnl": round(pnl_r * 20.0, 3), "pnl_r": pnl_r, "exit_reason": "COUNCIL_HOLD",
        "decision_id": f"dec_legacy_{i}", "note": f"PAPER pt_legacy_{i} entry=3600 exit=3601 lot=0.1",
        "ts": f"2026-12-24T10:{i:02d}:00+00:00", "lesson": "legacy lesson",
    }


def _featured_outcome(symbol: str, regime: str, pnl_r: float, conf=0.72, unc=0.22,
                      rr=1.8, align=0.8, i: int = 0) -> dict:
    outcome = "WIN" if pnl_r > 0 else ("LOSS" if pnl_r < 0 else "BE")
    feats = {"confidence": conf, "uncertainty": unc, "rr": rr, "vote_alignment": align,
             "regime": regime, "sl_atr": 1.4, "symbol": symbol}
    return {
        "symbol": symbol, "side": "BUY", "action": "PAPER", "source": "PAPER", "mode": "PAPER",
        "regime": regime, "outcome": outcome, "pnl": round(pnl_r * 20.0, 3), "pnl_r": pnl_r,
        "exit_reason": "TP_HIT" if pnl_r > 0 else "SL_HIT",
        "decision_id": f"dec_feat_{i}", "ts": f"2026-12-25T10:{i:02d}:00+00:00",
        "confidence": conf, "uncertainty": unc, "rr": rr, "vote_alignment": align,
        "sl_atr": 1.4, "features": feats, "note": "PAPER featured",
    }


class EvaluatorFollowupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tw_fu_eval_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _memory_with_outcomes(self, rows):
        council = os.path.join(self.tmp, "council")
        os.makedirs(council, exist_ok=True)
        with open(os.path.join(council, "outcomes.jsonl"), "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        return MemoryStore(council, {"memory": {}})

    def test_production_shaped_legacy_sample_expected_numbers(self):
        rows = [_legacy_outcome(i, p) for i, p in enumerate(PROD_PNLS)]
        mem = self._memory_with_outcomes(rows)
        samples = evolution.collect_samples(mem)
        self.assertEqual(len(samples), 11)
        self.assertTrue(all(not evolution._is_scored_sample(s) for s in samples))
        st = evolution.summary_stats(samples)
        self.assertEqual(st["total"], 11)
        self.assertEqual(st["wins"], 7)
        self.assertEqual(st["losses"], 4)
        self.assertEqual(st["be"], 0)
        self.assertEqual(st["winrate"], 0.6364)
        self.assertEqual(st["expectancy_r"], 0.1076)
        self.assertEqual(st["total_r"], 1.1835)
        self.assertEqual(st["max_drawdown_r"], 0.4963)
        self.assertEqual(st["scored"], 0)
        self.assertEqual(st["unscored"], 11)
        self.assertEqual(st["legacy_count"], 11)
        keys = ("n", "wins", "losses", "winrate", "expectancy_r", "total_r", "max_drawdown_r")
        xau = st["per_symbol"]["XAUUSDc"]
        reg = st["per_regime"]["TREND_DOWN"]
        for k in keys:
            self.assertEqual(xau[k], st[k], f"per_symbol {k}")
            self.assertEqual(reg[k], st[k], f"per_regime {k}")
        self.assertEqual(xau["unscored"], 11)
        self.assertEqual(reg["unscored"], 11)

    def test_mixed_symbols_and_regimes_buckets_sum_to_totals(self):
        rows = [
            _featured_outcome("XAUUSDc", "TREND_UP", 1.5, i=0),
            _featured_outcome("XAUUSDc", "RANGE", -1.0, i=1),
            _featured_outcome("BTCUSDc", "TREND_UP", 0.5, i=2),
            _legacy_outcome(99, 2.0, symbol="BTCUSDc", regime="RANGE"),
        ]
        mem = self._memory_with_outcomes(rows)
        samples = evolution.collect_samples(mem)
        st = evolution.summary_stats(samples)
        self.assertEqual(st["total"], 4)
        self.assertEqual(st["wins"], 3)
        self.assertEqual(st["losses"], 1)
        self.assertEqual(st["winrate"], 0.75)
        self.assertEqual(st["expectancy_r"], 0.75)
        self.assertEqual(st["total_r"], 3.0)
        self.assertEqual(st["scored"], 3)
        self.assertEqual(st["unscored"], 1)
        for dim in ("per_symbol", "per_regime"):
            buckets = st[dim]
            self.assertEqual(sum(b["n"] for b in buckets.values()), st["total"])
            self.assertEqual(sum(b["wins"] for b in buckets.values()), st["wins"])
            self.assertEqual(sum(b["losses"] for b in buckets.values()), st["losses"])
            self.assertEqual(round(sum(b["total_r"] for b in buckets.values()), 4), st["total_r"])
            self.assertEqual(sum(b["scored"] for b in buckets.values()), st["scored"])
            self.assertEqual(sum(b["unscored"] for b in buckets.values()), st["unscored"])
        self.assertEqual(st["per_symbol"]["XAUUSDc"]["total_r"], 0.5)
        self.assertEqual(st["per_symbol"]["XAUUSDc"]["n"], 2)
        self.assertEqual(st["per_symbol"]["BTCUSDc"]["total_r"], 2.5)
        self.assertEqual(st["per_symbol"]["BTCUSDc"]["n"], 2)
        self.assertEqual(st["per_regime"]["TREND_UP"]["total_r"], 2.0)
        self.assertEqual(st["per_regime"]["TREND_UP"]["n"], 2)
        self.assertEqual(st["per_regime"]["RANGE"]["total_r"], 1.0)
        # buckets also share the same drawdown helper
        self.assertEqual(st["per_symbol"]["XAUUSDc"]["max_drawdown_r"], 1.0)
        self.assertEqual(st["per_regime"]["RANGE"]["max_drawdown_r"], 1.0)

    def test_known_drawdown_sequence(self):
        pnls = [1.0, -0.5, -0.5, 2.0]
        rows = [_featured_outcome("XAUUSDc", "TREND_UP", p, i=i) for i, p in enumerate(pnls)]
        samples = [evolution._extract_sample(r) for r in rows]
        st = evolution.summary_stats(samples)
        self.assertEqual(st["total_r"], 2.0)
        self.assertEqual(st["max_drawdown_r"], 1.0)
        rep = evolution.replay_genome(evolution.default_genome({"risk": {}}), samples)
        self.assertEqual(rep["n"], 4)
        self.assertEqual(rep["max_drawdown_r"], 1.0)
        # direct helper on known sequence
        m = evolution._metrics_from_rows([{"pnl_r": p, "win": p > 0} for p in pnls])
        self.assertEqual(m["max_drawdown_r"], 1.0)

    def test_legacy_rows_are_unscored_not_zeros_and_in_reflection_prompt(self):
        rows = [_legacy_outcome(i, p) for i, p in enumerate(PROD_PNLS)]
        mem = self._memory_with_outcomes(rows)
        samples = evolution.collect_samples(mem)
        # replay excludes legacy rows (no confidence=0/uncd=1 pseudo-scored trades)
        rp = evolution.replay_genome(evolution.default_genome({"risk": {}}), samples)
        self.assertEqual(rp["n"], 0)
        self.assertEqual(rp["n_total"], 0)
        self.assertEqual(rp["unscored"], 11)
        self.assertEqual(rp["score"], -999.0)
        # run_cycle uses scored count for min-sample guard, still logs legacy honestly
        cfg = {"risk": {"hard_max_risk_pct": 1.0},
               "evolution": {"min_samples": 5, "population_size": 2, "seed": 3}}
        engine = evolution.EvolutionEngine(cfg, self.tmp, memory=mem, client=None, clock=lambda: 1000.0)
        try:
            before = engine.active_genome()
            r = engine.run_cycle(now=1000.0, samples=samples)
            self.assertFalse(r["promoted"])
            self.assertEqual(r["reason"], "min_samples_not_met")
            self.assertEqual(r["n"], 0)
            self.assertEqual(r["n_total"], 11)
            self.assertEqual(r["unscored"], 11)
            self.assertEqual(engine.state["generation"], 0)
            self.assertEqual(engine.active_genome(), before)
            system, user = engine._reflection_prompt([], samples)
            self.assertIn("UNSCORED_LEGACY_OUTCOMES: 11/11", user)
            self.assertIn('"unscored": 11', user)
            self.assertIn('"total": 11', user)
        finally:
            engine.shutdown()


class OutcomeFeatureFollowupTests(LiveAutoBase):
    enable_live = True
    scenario = "buy_approve"

    def test_paper_outcome_keeps_features_after_decision_evicted(self):
        v = self.run_auto_cycle()
        self.assertEqual(v["action"], "BUY")
        self.assertTrue(v["execution"]["opened"], v["execution"])
        pos_id = v["execution"]["position_id"]
        pos = next(p for p in self.app.paper.state["positions"] if p.get("id") == pos_id)
        self.assertIn("features", pos)
        self.assertEqual(pos["features"].get("symbol"), "XAUUSDc")
        self.assertEqual(pos["features"].get("regime"), "TREND_UP")
        self.assertIsNotNone(pos["features"].get("confidence"))
        self.assertIsNotNone(pos["features"].get("uncertainty"))
        self.assertIsNotNone(pos["features"].get("rr"))
        self.assertIsNotNone(pos["features"].get("vote_alignment"))
        self.assertIsNotNone(pos["features"].get("sl_atr"))
        # Evict the decision row from bounded decision memory (cap 200 in prod).
        self.app.memory.max_decisions = 5
        for i in range(12):
            self.app.memory.record_decision({
                "id": f"dec_evict_{i}", "symbol": "XAUUSDc", "timeframe": "M5", "action": "WAIT",
                "side": "NONE", "entry": 0.0, "sl": 0.0, "tp": 0.0, "lot": 0.0, "risk_pct": 0.0,
                "confidence": 0.0, "uncertainty": 1.0, "regime": "RANGE", "abstain": True,
                "rationale": "x", "summary_vi": "x", "latency_ms": 1, "proposed": {}, "votes": {},
                "council": [], "risk": {"approved": False, "veto": True, "veto_reasons": ["x"]},
                "fcc": {"healthy": True},
            })
        self.assertIsNone(self.app.memory.decision_by_id(v["id"]))
        # Close the PAPER position -> outcome row must still carry the features.
        code, res = self.app.close_paper_position({"id": pos_id})
        self.assertEqual(code, 200, res)
        outcomes = self.app.memory.recent_outcomes(5)
        self.assertTrue(outcomes)
        out = next(o for o in reversed(outcomes) if o.get("decision_id") == v["id"])
        self.assertEqual(out["action"], "PAPER")
        self.assertEqual(out["source"], "PAPER")
        self.assertEqual(out["mode"], "PAPER")
        self.assertEqual(out["regime"], "TREND_UP")
        feats = out.get("features")
        self.assertIsInstance(feats, dict)
        for key in ("confidence", "uncertainty", "rr", "vote_alignment", "regime", "sl_atr", "symbol"):
            self.assertIsNotNone(feats.get(key), f"features.{key}")
            self.assertIsNotNone(out.get(key), f"top-level {key}")
        self.assertAlmostEqual(out["confidence"], v["confidence"], places=4)
        self.assertAlmostEqual(out["uncertainty"], v["uncertainty"], places=4)
        self.assertEqual(out["symbol"], "XAUUSDc")
        samples = evolution.collect_samples(self.app.memory)
        out_sample = samples[-1]
        self.assertTrue(evolution._is_scored_sample(out_sample))
        self.assertAlmostEqual(out_sample["confidence"], v["confidence"], places=4)
        st = evolution.summary_stats(samples)
        self.assertEqual(st["total"], 1)
        self.assertEqual(st["scored"], 1)
        self.assertEqual(st["unscored"], 0)
        self.assertEqual(st["per_symbol"]["XAUUSDc"]["total_r"], st["total_r"])

    def test_live_closed_trade_writes_outcome_row_marked_live_with_features(self):
        self.arm_auto()
        v = self.run_auto_cycle()
        self.assertTrue(v["execution"]["opened"], v["execution"])
        ticket = v["execution"]["ticket"]
        # Mark tracked trade as seen open (ticket echoed by broker), then close via deal history.
        self.broker.positions_list = [{
            "ticket": ticket, "symbol": "XAUUSDc", "side": "BUY", "lot": v["execution"]["lot"],
            "entry": v["execution"]["entry"], "price": v["execution"]["entry"],
            "sl": v["execution"]["sl"], "tp": v["execution"]["tp"], "profit": 0.0, "magic": MAGIC,
        }]
        self.app._sync_live_performance(snap=self.broker.snapshot(force=True), now=self.now[0], force=True)
        self.broker.positions_list = []
        self.broker.deals = [{
            "ticket": 777, "position_id": ticket, "entry": 1, "type": 1, "price": 3623.0,
            "volume": v["execution"]["lot"], "profit": 100.0, "swap": 0.0, "commission": 0.0,
            "fee": 0.0, "time": int(self.now[0]), "magic": MAGIC,
        }]
        self.app._sync_live_performance(snap=self.broker.snapshot(force=True), now=self.now[0], force=True)
        outcomes = self.app.memory.recent_outcomes(10)
        live_rows = [o for o in outcomes if o.get("action") == "LIVE"]
        self.assertEqual(len(live_rows), 1, outcomes)
        out = live_rows[0]
        self.assertEqual(out["source"], "LIVE_AUTO")
        self.assertEqual(out["mode"], "LIVE")
        self.assertTrue(out["is_live"])
        self.assertEqual(out["decision_id"], v["id"])
        self.assertEqual(out["symbol"], "XAUUSDc")
        self.assertEqual(out["outcome"], "WIN")
        feats = out.get("features")
        self.assertIsInstance(feats, dict)
        for key in ("confidence", "uncertainty", "rr", "vote_alignment", "regime", "sl_atr", "symbol"):
            self.assertIsNotNone(feats.get(key), f"live features.{key}")
            self.assertIsNotNone(out.get(key), f"live top-level {key}")
        self.assertAlmostEqual(out["confidence"], v["confidence"], places=4)
        self.assertEqual(out["regime"], "TREND_UP")
        # The same memory store serves PAPER + LIVE outcomes for evolution.
        samples = evolution.collect_samples(self.app.memory)
        self.assertTrue(evolution._is_scored_sample(samples[-1]))
        st = evolution.summary_stats(samples)
        self.assertEqual(st["total"], 1)
        self.assertEqual(st["scored"], 1)
        self.assertEqual(st["unscored"], 0)
        self.assertEqual(st["total_r"], out["pnl_r"])
        self.assertEqual(st["per_symbol"]["XAUUSDc"]["total_r"], st["total_r"])


class StaleMarketFollowupTests(LiveAutoBase):
    enable_live = True
    scenario = "buy_approve"

    def _make_market_stale(self, app, bars_back: int = 20, tf: str = "M5", symbol: str = "XAUUSDc"):
        md = app.market.get_market(symbol, tf, 120, source="auto")
        stale = copy.deepcopy(md)
        shift = bars_back * 300
        for b in stale.get("bars", []):
            b["t"] = int(b.get("t") or 0) - shift
        stale["forming_last"] = False
        last_closed_t = int(stale["bars"][-1]["t"])

        def fake_get_market(sym=symbol, timeframe=tf, limit=120, source="auto", force=False):
            m = copy.deepcopy(stale)
            m["symbol"] = sym
            m["timeframe"] = timeframe
            return m

        app.market.get_market = fake_get_market
        return stale, last_closed_t

    def test_stale_market_skips_council_no_llm_no_decision_state_flags_and_live_refuses(self):
        cfg = copy.deepcopy(self.cfg)
        cfg.pop("data", None)  # must work with configs lacking data.max_stale_bars
        app = self.make_app(cfg=cfg)
        try:
            stale_md, expected_last = self._make_market_stale(app, bars_back=20)
            app.set_auto({"enabled": True, "interval_sec": 60, "symbols": ["XAUUSDc"]})
            before_calls = len(self.client.calls)
            before_decisions = app.memory.decision_count()
            self.now[0] += 61
            r = app._auto_tick(self.now[0])
            self.assertFalse(r["ran"], r)
            self.assertIn("market_stale", r["skipped"])
            self.assertTrue(r.get("market_stale"))
            self.assertEqual(r["launched"], [])
            time.sleep(0.25)
            self.assertEqual(len(self.client.calls), before_calls)  # zero LLM calls
            self.assertEqual(app.memory.decision_count(), before_decisions)  # no decision appended
            self.assertEqual([j for j in app._jobs.values() if j.get("symbol") == "XAUUSDc"], [])
            # state + health flags
            st = app.get_state()
            self.assertTrue(st["market_stale"])
            self.assertEqual(st["last_bar_time"], expected_last)
            self.assertGreater(st["stale_sec"], 3000)
            self.assertTrue(st["auto"]["market_stale"])
            self.assertTrue(st["auto"]["auto_paused"])
            self.assertEqual(st["auto"]["paused_reason"], "market_stale")
            self.assertEqual(st["auto"]["last_bar_time"], expected_last)
            h = app.health()
            self.assertTrue(h["market_stale"])
            self.assertTrue(h["auto"]["market_stale"])
            self.assertEqual(h["auto"]["last_bar_time"], expected_last)
            self.assertGreater(h["auto"]["stale_sec"], 3000)
            # manual decide-now still runs, labelled stale_data=true on verdict + decision row
            code, res = app.run_council_async("XAUUSDc", "M5", "auto")
            self.assertEqual(code, 202, res)
            job = self.wait_all_jobs(app)
            self.assertEqual(job.get("status"), "done", job.get("error"))
            v = job["result"]
            self.assertTrue(v.get("stale_data"))
            self.assertEqual(v.get("last_bar_time"), expected_last)
            self.assertFalse((v.get("execution") or {}).get("opened"))
            row = app.memory.decision_by_id(v["id"])
            self.assertIsNotNone(row)
            self.assertTrue(row.get("stale_data"))
            # LIVE AUTO armed -> status shows stale_data, arm stays; order attempt vetoed + audited + no broker order
            self.arm_auto(app)
            la = app.live_auto_status()
            self.assertTrue(la["armed"])
            self.assertTrue(la["active"])
            self.assertFalse(la["can_trade"])
            self.assertEqual(la["trade_block_reason"], "stale_data")
            self.assertEqual(la["cannot_trade_reason"], "stale_data")
            self.assertTrue(la["stale_data"])
            verdict = {
                "id": "dec_stale_live", "symbol": "XAUUSDc", "timeframe": "M5",
                "action": "BUY", "side": "BUY", "entry": 3600.2, "sl": 3588.0, "tp": 3623.0,
                "lot": 0.01, "confidence": 0.82, "uncertainty": 0.18, "regime": "TREND_UP",
                "votes": {"bull": 1.0, "bear": 0.0, "neutral": 0.0},
                "risk": {"approved": True, "veto": False, "veto_reasons": [], "rr": 2.0},
                "fcc": {"healthy": True},
            }
            ex = app._process_live_auto_verdict(verdict, stale_md)
            self.assertFalse(ex["opened"])
            self.assertIn("stale_data", ex["note"])
            self.assertTrue(ex.get("stale_data"))
            self.assertEqual(self.broker.calls, [])  # mock broker records no order call
            blocked = [e for e in app.live_audit.tail(60)
                       if e["event"] == "live_auto_blocked" and "stale_data" in str(e["data"].get("reason"))]
            self.assertTrue(blocked)
            self.assertTrue(app.live_auto_status()["armed"])  # arm stays after stale veto
        finally:
            app.shutdown()

    def test_live_auto_block_reasons_list_paper_disarmed_stale(self):
        app = self.app
        self._make_market_stale(app)
        st = app.live_auto_status()
        self.assertEqual(st["mode"], "PAPER")
        self.assertFalse(st["armed"])
        self.assertTrue(st["enabled"])
        self.assertTrue(st["stale_data"])
        # block_reason unchanged (first priority), block_reasons lists all applicable in order
        self.assertEqual(st["block_reason"], "stale_data")
        self.assertEqual(st["block_reasons"], ["stale_data", "mode_not_live", "live_auto_not_armed"])
        self.assertFalse(st["can_trade"])
        # disabled config adds live_execution_disabled in priority order too
        cfg = copy.deepcopy(self.cfg)
        cfg["safety"] = {**(cfg.get("safety") or {}), "live_execution_enabled": False}
        app2 = self.make_app(cfg=cfg)
        try:
            self._make_market_stale(app2)
            st2 = app2.live_auto_status()
            self.assertEqual(st2["block_reason"], "stale_data")
            self.assertEqual(st2["block_reasons"],
                             ["stale_data", "live_execution_disabled", "mode_not_live", "live_auto_not_armed"])
        finally:
            app2.shutdown()

    def test_fresh_market_behaviour_unchanged(self):
        app = self.app
        ok = app.set_auto({"enabled": True, "interval_sec": 60, "symbols": ["XAUUSDc"]})
        self.assertEqual(ok[0], 200, ok[1])
        self.now[0] += 61
        r = app._auto_tick(self.now[0])
        self.assertTrue(r["ran"], r)
        self.assertEqual(r["launched"], ["XAUUSDc"])
        self.assertNotIn("market_stale", str(r.get("skipped") or ""))
        job = self.wait_all_jobs(app)
        self.assertEqual(job.get("status"), "done", job.get("error"))
        v = job["result"]
        self.assertFalse(v.get("stale_data"))
        self.assertEqual(v["action"], "BUY")
        self.assertTrue(v["execution"]["opened"])
        self.assertEqual(app.memory.decision_count(), 1)
        st = app.get_state()
        self.assertFalse(st["market_stale"])
        self.assertFalse(st["auto"]["market_stale"])
        self.assertFalse(st["auto"]["auto_paused"])
        self.assertLessEqual(st["stale_sec"], st["auto"]["stale_limit_sec"])
        self.assertFalse(app.health()["auto"]["market_stale"])

    def test_evaluate_live_auto_entry_stale_data_gate(self):
        from trading_web import live_auto
        verdict = {
            "symbol": "XAUUSDc", "action": "BUY", "sl": 3595.0, "tp": 3610.0, "lot": 0.05,
            "confidence": 0.82, "uncertainty": 0.18, "regime": "TREND_UP",
            "votes": {"bull": 1.0, "bear": 0.0, "neutral": 0.0},
            "risk": {"approved": True, "veto": False, "rr": 2.0},
        }
        quote = self.broker.quotes["XAUUSDc"]
        g = live_auto.evaluate_live_auto_entry(
            verdict, account={"equity": 10000.0, "balance": 10000.0}, positions_own=[], quote=quote,
            day_state={"start_equity": 10000.0},
            live_cfg={"symbol_whitelist": ["XAUUSDc"], "max_risk_pct": 0.5, "daily_loss_stop_pct": 3.0,
                      "max_positions": 2, "max_positions_per_symbol": 1, "max_spread_points": 350,
                      "max_volume": 1.0, "max_daily_trades": 5, "hard_max_risk_pct": 1.0},
            risk_limits={"min_confidence": 0.55, "max_uncertainty": 0.6, "min_rr": 1.5,
                         "max_risk_pct": 0.5, "vote_min_alignment": 0.5},
            fcc_healthy=True, symbol_cfg=self.app.symbols["XAUUSDc"],
            perf_day={"trades": 0}, market_stale=True)
        self.assertFalse(g["approved"])
        self.assertIn("stale_data", " ".join(g["reasons"]))


class PaperCurrencyTests(LiveAutoBase):
    enable_live = False

    def _patch_live_md(self, app, currency):
        md = app.market.get_market("XAUUSDc", "M5", 120, source="auto")
        live = copy.deepcopy(md)
        live["live_account"] = {"login": 111, "server": "Mock-Demo", "currency": currency,
                                "balance": 1000.0, "equity": 1000.0}

        def fake_get_market(sym="XAUUSDc", timeframe="M5", limit=120, source="auto", force=False):
            m = copy.deepcopy(live)
            m["symbol"] = sym
            m["timeframe"] = timeframe
            return m

        app.market.get_market = fake_get_market
        return live

    def test_paper_currency_follows_live_account_and_usd_equivalent_without_mutating_values(self):
        app = self.app
        st0 = app.get_state()
        self.assertEqual(st0["account"]["currency"], "USD")
        self.assertFalse(st0["account"]["is_cent_currency"])
        # open a PAPER position so floating PnL / balance are non-trivial
        code, res = app.open_paper_order({"symbol": "XAUUSDc", "side": "BUY", "lot": 0.01,
                                          "sl": 3590.0, "tp": 3620.0})
        self.assertEqual(code, 200, res)
        before = app.get_state()
        eq0 = before["account"]["equity"]
        bal0 = before["account"]["balance"]
        fl0 = before["account"]["floating_pnl"]
        self._patch_live_md(app, "USC")
        st = app.get_state()
        self.assertEqual(st["account"]["currency"], "USC")
        self.assertTrue(st["account"]["is_cent_currency"])
        self.assertEqual(st["account"]["usd_factor"], 0.01)
        self.assertAlmostEqual(st["account"]["equity_usd"], round(eq0 * 0.01, 2), places=2)
        self.assertAlmostEqual(st["account"]["balance_usd"], round(bal0 * 0.01, 2), places=2)
        self.assertAlmostEqual(st["account"]["floating_pnl_usd"], round(fl0 * 0.01, 2), places=2)
        # label change does not alter stored numeric values (still in USC units)
        self.assertEqual(st["account"]["equity"], eq0)
        self.assertEqual(st["account"]["balance"], bal0)
        self.assertEqual(st["account"]["floating_pnl"], fl0)
        self.assertEqual(st["paper_stats"], before["paper_stats"])
        # stored numeric values (now kept by the ledger on disk) are still in account units
        stored = TradeLedger(os.path.join(self.tmp, "trade_ledger.jsonl"))
        self.assertAlmostEqual(stored.realized_balance(), bal0, places=4)
        self.assertAlmostEqual(stored.open_positions()[0].volume, 0.01, places=4)

    def test_paper_currency_fallback_config_and_cent_equivalent(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["paper"] = {**(cfg.get("paper") or {}), "currency": "EUC"}
        app = self.make_app(cfg=cfg)
        try:
            st = app.get_state()
            self.assertEqual(st["account"]["currency"], "EUC")
            self.assertTrue(st["account"]["is_cent_currency"])
            self.assertAlmostEqual(st["account"]["equity_usd"], round(st["account"]["equity"] * 0.01, 2), places=2)
            self.assertEqual(app.paper.currency, "EUC")
        finally:
            app.shutdown()


class LiveWordingAndViewOnlyTests(unittest.TestCase):
    def setUp(self):
        static = os.path.join(ROOT, "trading_web", "static")
        self.js = open(os.path.join(static, "app.js"), encoding="utf-8").read()
        self.sc = open(os.path.join(static, "superchart.js"), encoding="utf-8").read()
        self.html = open(os.path.join(static, "index.html"), encoding="utf-8").read()

    def test_live_wording_follows_execution_enabled_and_page_is_view_only(self):
        js, html = self.js, self.html
        for helper in ("function liveModeEnabled(", "function liveAccountLabel(",
                       "function evoScoreValue(", "function evoScoreText("):
            self.assertIn(helper, js)
        # enabled branch: truthful real-order warning + account + risk gates
        self.assertIn("live_execution_enabled=true", js)
        self.assertIn("SẼ gửi lệnh THẬT", js)
        self.assertIn("LIVE EXECUTION", js)
        self.assertIn("LIVE AUTO", js)
        self.assertIn("Rủi ro/lệnh", js)
        self.assertIn("hard cap", js)
        self.assertIn("KL tối đa", js)
        self.assertIn("Lệnh/ngày", js)
        self.assertIn("vị thế", js)
        self.assertIn("Dừng lỗ ngày", js)
        self.assertIn("magic", js)
        self.assertIn("liveAccountLabel(st)", js)
        self.assertIn("login", js)
        self.assertIn("server", js)
        # header pill / banners
        self.assertIn("if (liveExecOn) {", js)
        self.assertIn("LIVE · LỆNH THẬT", js)
        self.assertIn("CHẾ ĐỘ LIVE — LIVE EXECUTION ĐANG BẬT", js)
        # view-only page: the mode pill is plain text and no confirm modal or typed phrase exists any more
        self.assertIn('<span class="mode-badge paper" id="mode-badge">PAPER</span>', html)
        for gone in ("open-mode-modal", "modal-root", "close-modal", "XAC NHAN LIVE"):
            self.assertNotIn(gone, html)
            self.assertNotIn(gone, js)

    def test_page_has_no_trading_control(self):
        """Superchart page is view-only: every backend call is a GET on the viewer route table (docs/PHASE6_LOOP.md §4),
        and the UI of the refused routes (AGI chat box, symbol/timeframe picker) is gone."""
        view_only = {"brain-tab", "toggle-decision", "pos-tab", "set-view", "toggle-layer",
                     "open-drawer", "close-drawer", "refresh-systems", "refresh-journal",
                     "toggle-journal-decision", "journal-page", "journal-clear", "refresh-evolution"}
        used = set(re.findall(r'data-action="([^"]+)"', self.html + self.js + self.sc))
        self.assertEqual(used - view_only, set())
        viewer_get = {"/api/state", "/api/candles", "/api/stream", "/api/council/status", "/api/systems", "/api/journal",
                      "/api/journal.csv", "/api/evolution", "/api/live/auto", "/api/chart/viewport",
                      "/api/chart/objects", "/api/chart/activity", "/api/control/status"}
        calls = (set(re.findall(r'api\([`"](/api/[a-z_/]+)', self.js))
                 | set(re.findall(r'EventSource\([`"](/api/[a-z_/]+)', self.js))
                 | set(re.findall(r'href="(/api/[a-z_./]+)"', self.html)))
        self.assertEqual(calls, viewer_get)
        self.assertNotIn("method:", self.js)
        for gone in ("ask-form", "ask-input", "ask-suggest", "/api/ask", "/api/config", "symbol-select", "tf-pills",
                     "watch-symbol", "set-tf", "<form"):
            self.assertNotIn(gone, self.html)
            self.assertNotIn(gone, self.js)
        self.assertIn('id="ws-symbol"', self.html)
        self.assertIn('id="ws-timeframe"', self.html)
        self.assertNotIn("BTCUSDc", self.html)   # gold-only SuperChart: no other instrument in the page
        self.assertNotIn("method:", self.js)
        self.assertNotIn("XMLHttpRequest", self.js)
        self.assertNotIn("sendBeacon", self.js)

    def test_phase6b_d7_legend_and_attribution_lane(self):
        """D7: the price-pane legend is compact (two rows of five, tight rows) and stays clear of the attribution
        logo, which is kept visible in the bottom-right corner (free of the legend and the pane text)."""
        css, html, sc = (open(os.path.join(ROOT, "trading_web", "static", n), encoding="utf-8").read()
                         for n in ("styles.css", "index.html", "superchart.js"))
        self.assertNotIn("attributionLogo: false", sc)   # the licence logo stays visible (vendor inserts it)
        self.assertIn("attributionLogo: true", sc)
        self.assertIn("a#tv-attr-logo { left: auto !important; right: 12px !important; bottom: 4px !important; }", css)
        self.assertIn(".sc-rows { display: grid; grid-template-columns: repeat(5, max-content); column-gap: 16px; row-gap: 0; }", css)
        self.assertIn(".sc-title { height: 20px; }", css)
        self.assertIn(".sc-row, .sc-regime { height: 14px; line-height: 14px; font-size: 11px; gap: 4px; }", css)
        self.assertIn(".sc-activity { position: fixed; right: 22px; bottom: 8px;", css)
        self.assertIn("function placeActivity()", sc)
        self.assertIn("placeActivity();", sc)
        self.assertIn("sc-rows", css + html + sc)       # the legend rows are unchanged, only tightened by CSS
        self.assertEqual(sc.count("function layout()"), 1)

    def test_phase6b_activity_feed_and_ai_cursor_are_wired(self):
        """D4/D5: the page polls activity/control read-only and draws the AI cursor itself (not only the API)."""
        js, sc = self.js, self.sc
        self.assertIn("/api/chart/activity?since_seq=", js)
        self.assertIn("ChartModel.activityMerge(", js)
        self.assertIn("LOOP_STAGE", js)
        self.assertIn("setInterval(fetchActivity, 2000)", js)
        self.assertIn("setInterval(fetchControl, 2000)", js)
        self.assertIn('id="sc-activity-list"', self.html)
        self.assertIn('id="sc-loop"', self.html)
        # the cursor is drawn in the chart and toggleable, on the same viewport object the poll fills
        self.assertIn("M.aiCursor(c, ctx.viewport", sc)
        self.assertIn("aiCursorText(", sc)
        self.assertIn('row("ai"', sc)
        self.assertIn('if (d.ai && on("ai"))', sc)

    def test_evolution_polish_score_sentinel_and_processed_wording(self):
        js = self.js
        self.assertNotIn("xuất chi", js)
        self.assertIn("Đã xử lý", js)
        self.assertIn("evoScoreText(am, stats)", js)
        self.assertIn("chưa chấm", js)
        # -999 / null score is mapped to "chưa chấm", never printed raw
        self.assertIn("n <= -900", js)
        self.assertNotIn('am.score !== undefined ? esc(String(am.score))', js)

    def test_evolution_live_auto_panel_shows_all_block_reasons(self):
        js = self.js
        self.assertIn("la.block_reasons", js)
        self.assertIn("LIVE AUTO đang bị chặn — tất cả lý do", js)
        self.assertIn("laBlockReasons.map", js)

    def test_paper_currency_header_uses_account_currency_and_usd_equivalent(self):
        js = self.js
        self.assertIn("function isCentCurrency(", js)
        self.assertIn("function centCurrencyUsd(", js)
        self.assertIn("function moneyWithUsd(", js)
        self.assertIn("moneyWithUsd(acc.equity, cur)", js)
        self.assertIn("moneyWithUsd(acc.balance, cur)", js)
        self.assertIn("moneyWithUsd(fl, cur, true)", js)
        self.assertIn('moneyWithUsd(oc.pnl, (S.state && S.state.account && S.state.account.currency) || "USD")', js)
        self.assertNotIn('money(oc.pnl, "USD")', js)
        self.assertNotIn('const cur = "USD";', js)

    def test_footer_live_state_is_rendered_from_state_never_hardcoded_off(self):
        self.assertIn('id="footer-live-state"', self.html)
        # static HTML must not hardcode the old false "LIVE execution tắt an toàn" claim
        self.assertNotIn("LIVE execution tắt an toàn", self.html)
        js = self.js
        self.assertIn('$("footer-live-state")', js)
        self.assertIn("LIVE execution tắt an toàn", js)          # disabled branch only
        self.assertIn("LIVE execution ĐÃ BẬT · chưa arm", js)     # enabled + not armed
        self.assertIn("LIVE execution ĐANG ARM", js)              # enabled + armed
        self.assertIn("live_execution_active || st.safety.live_session_armed", js)
        self.assertIn("st.live_auto.armed", js)


class _SkillStub:
    def body(self, name):
        return "stub skill " + str(name)


class FallbackDiagnosticsTests(unittest.TestCase):
    """Fallback branch only: persisted FCC diagnostics without sensitive data."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tw_fu_diag_")
        self.cfg = {
            "council_budget_sec": 60.0, "fcc_request_timeout_sec": 5.0,
            "risk": {}, "memory": {},
            "models": {"analyst": ["mock/m1"], "judge": ["mock/m1"], "risk": []},
        }
        self.snapshot = {
            "symbol": "XAUUSDc", "timeframe": "M5", "mode": "PAPER",
            "market": {"bid": 3600.0, "ask": 3600.2, "spread_points": 20, "point": 0.01},
            "account": {"equity": 1000.0, "balance": 1000.0}, "bars": [],
        }

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _client(self):
        return FCCClient(base_url="http://127.0.0.1:9", api_key="sk-test-secret-key", request_timeout=0.05)

    def _run(self, client, tmp=None):
        mem = MemoryStore(tmp or self.tmp, self.cfg)
        verdict = council.run_council(self.snapshot, self.cfg, client, _SkillStub(), mem)
        row = mem.recent_decisions(1)[-1]
        return verdict, row

    def test_invalid_json_reply_persists_type_message_and_raw_excerpt(self):
        client = self._client()
        long_reply = "not json at all " + ("z" * 800)
        client.complete = lambda *a, **k: (long_reply, 5)
        client.health = lambda: {"healthy": True, "latency_ms": 3, "error": None}
        verdict, row = self._run(client)
        self.assertEqual(verdict["action"], "WAIT")
        diag = row["fallback_diag"]
        self.assertEqual(diag["error_type"], "InvalidJSON")
        self.assertEqual(diag["message"], "reply is not valid JSON object")
        self.assertIsNone(diag["http_status"])
        self.assertEqual(diag["raw_reply"], long_reply[:500])
        self.assertEqual(len(diag["raw_reply"]), 500)
        blob = json.dumps(diag, ensure_ascii=False)
        self.assertNotIn("sk-test-secret-key", blob)
        self.assertNotIn("Authorization", blob)
        self.assertNotIn("headers", blob)
        self.assertNotIn("prompt", blob.lower())

    def test_timeout_raises_and_persists_error_type_and_message(self):
        client = self._client()
        client.health = lambda: {"healthy": True, "latency_ms": 3, "error": None}
        with mock.patch("trading_web.onchart_bridge.fcc_client._OPENER.open",
                        side_effect=urllib.error.URLError(TimeoutError("timed out"))):
            verdict, row = self._run(client)
        self.assertEqual(verdict["action"], "WAIT")
        diag = row["fallback_diag"]
        self.assertEqual(diag["error_type"], "TimeoutError")
        self.assertIn("timed out", diag["message"])
        self.assertLessEqual(len(diag["message"]), 300)
        self.assertIsNone(diag["http_status"])
        self.assertNotIn("raw_reply", diag)
        self.assertNotIn("sk-test-secret-key", json.dumps(diag, ensure_ascii=False))

    def test_http_429_persists_status(self):
        client = self._client()
        client.health = lambda: {"healthy": True, "latency_ms": 3, "error": None}
        hdrs = {"Content-Type": "application/json"}
        err = urllib.error.HTTPError("http://127.0.0.1:9/v1/messages", 429, "Too Many Requests",
                                     hdrs, io.BytesIO(b'{"error":"rate limited"}'))
        with mock.patch("trading_web.onchart_bridge.fcc_client._OPENER.open", side_effect=err):
            verdict, row = self._run(client)
        self.assertEqual(verdict["action"], "WAIT")
        diag = row["fallback_diag"]
        self.assertEqual(diag["error_type"], "HTTPError")
        self.assertEqual(diag["http_status"], 429)
        self.assertIn("rate limited", diag["message"])
        self.assertLessEqual(len(diag["message"]), 300)

    def test_normal_decision_row_has_no_fallback_diag(self):
        from trading_web.tests.test_trading_web import FakeFCC, FakeExisting
        from trading_web.onchart_bridge.skills_loader import SkillLoader
        self.cfg = load_config()
        client = FakeFCC(scenario="buy_approve")
        # normal path requires real skill bodies so the fake matches its Vietnamese prompts
        skills = SkillLoader(os.path.join(ROOT, "trading_web", "skills"))
        app = TradingWebApp(self.cfg, state_dir=self.tmp, existing=FakeExisting(),
                            client=client, start_scheduler=False)
        try:
            code, res = app.run_council_async("XAUUSDc", "M5", "demo")
            self.assertEqual(code, 202, res)
            jid = res["job_id"]
            deadline = time.time() + 15
            job = None
            while time.time() < deadline:
                c, job = app.council_status(jid)
                self.assertEqual(c, 200)
                if job.get("status") != "running":
                    break
                time.sleep(0.02)
            self.assertIsNotNone(job)
            self.assertEqual(job.get("status"), "done", job.get("error"))
            self.assertEqual(job["result"]["action"], "BUY")
            row = app.memory.recent_decisions(1)[-1]
            self.assertIsNone(row["fallback_diag"])
        finally:
            app.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
