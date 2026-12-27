"""Tests for the AGI Trading Terminal (stdlib unittest, pytest-compatible).

Run:
    python -m unittest discover -s trading_web/tests -v
    TRADING_WEB_LIVE_SMOKE=1 python -m unittest trading_web.tests.test_trading_web.LiveSmokeTests -v
"""
from __future__ import annotations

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
from trading_web.existing_systems import ExistingSystems, collect_existing_systems  # noqa: E402
from trading_web.market import MarketService, generate_demo_bars  # noqa: E402
from trading_web.onchart_bridge import council, indicators, risk, schema  # noqa: E402
from trading_web.paper import PaperBroker  # noqa: E402
from trading_web.server import make_server  # noqa: E402
from trading_web.tests.control_helpers import CONTROL_HEADERS, as_control  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class FakeFCC:
    """Deterministic fake of FCCClient.complete_json / health."""

    def __init__(self, scenario="buy_approve", healthy=True):
        self.scenario = scenario
        self.healthy = healthy
        self.calls = []
        self._lock = threading.Lock()

    def health(self):
        if not self.healthy:
            return {"healthy": False, "latency_ms": 0, "error": "connection refused (mock offline)", "model": ""}
        return {"healthy": True, "latency_ms": 4, "error": None, "model": ""}

    def complete_json(self, models, system, user, max_tokens=700, timeout=None, temperature=0.2):
        with self._lock:
            self.calls.append({"models": list(models or []), "system": system[:80], "user": user[:120]})
        if "Thực thi" in system:
            if self.scenario == "buy_approve":
                data = {"action": "BUY", "regime": "TREND_UP", "confidence": 0.82, "uncertainty": 0.18,
                        "abstain": False, "entry": 0, "sl": 0, "tp": 0, "risk_pct": 0.5,
                        "rationale": "Xu hướng tăng, cấu trúc ủng hộ mua."}
            elif self.scenario == "sell_conflict":
                data = {"action": "SELL", "regime": "TREND_DOWN", "confidence": 0.8, "uncertainty": 0.2,
                        "abstain": False, "entry": 0, "sl": 0, "tp": 0, "risk_pct": 0.5,
                        "rationale": "Bán ngược hội đồng."}
            else:
                data = {"action": "WAIT", "regime": "RANGE", "confidence": 0.4, "uncertainty": 0.5,
                        "abstain": True, "entry": 0, "sl": 0, "tp": 0, "risk_pct": 0.0,
                        "rationale": "Chờ tín hiệu."}
        elif "Giám đốc Rủi ro" in system:
            data = {"veto": False, "reasons": [], "notes": "mock risk ok"}
        elif "Cấu trúc" in system:
            if self.scenario == "sell_conflict":
                data = {"stance": "BULL", "confidence": 0.85, "uncertainty": 0.15,
                        "rationale": "Cấu trúc tăng.", "key_factors": ["EMA20 > EMA50", "BOS tăng"]}
            else:
                data = {"stance": "BULL", "confidence": 0.8, "uncertainty": 0.2,
                        "rationale": "Cấu trúc tăng.", "key_factors": ["EMA20 > EMA50", "BOS tăng"]}
        elif "Động lượng" in system:
            data = {"stance": "BULL", "confidence": 0.7, "uncertainty": 0.3,
                    "rationale": "Động lượng dương.", "key_factors": ["RSI 61", "ADX 30"]}
        else:
            data = {"stance": "NEUTRAL", "confidence": 0.4, "uncertainty": 0.5,
                    "rationale": "Bối cảnh trung tính.", "key_factors": ["không tin tức"]}
        return {"ok": True, "data": data, "model_used": "mock/model-test", "latency_ms": 7,
                "attempts": [{"model": "mock/model-test", "ok": True, "latency_ms": 7}], "error": None}


class FakeExisting:
    def collect(self, force=False):
        return {
            "collected_at": "2026-12-24T00:00:00+00:00", "read_only": True, "errors": [],
            "dca_bot": {"dir": "mock", "available": True, "symbols": {}, "council_feed": None,
                        "memory": {"recent": [{"ts": "2026-12-23T12:00:00+00:00", "symbol": "XAUUSDc", "side": "SELL",
                                               "pnl_usc": -32.0, "lesson": "Không bán vào reclaim đáy.", "playbook": "SWEEP"}]}},
            "gold_daemon": {"available": True, "heartbeat": {"status": "RUNNING_AUTONOMOUS_LIVE_100PCT", "fresh": True,
                                                             "age_sec": 12, "mt5_account": {"login": 184131385, "server": "Exness-MT5Real25",
                                                                                           "currency": "USC", "balance": 558.22, "equity": 558.22,
                                                                                           "connected": True, "open_positions_count": 0}},
                            "db": {"available": True, "live_executions": [], "audit_events": []}},
            "services": {"fcc": {"healthy": True, "latency_ms": 4, "url": "http://127.0.0.1:8082/health"},
                         "laya": {"healthy": True, "latency_ms": 5, "url": "http://127.0.0.1:8090/health"},
                         "bridge": {"healthy": True, "latency_ms": 3, "url": "http://127.0.0.1:8099/health"}},
        }


class AppTestCase(unittest.TestCase):
    scenario = "buy_approve"
    healthy = True

    def setUp(self):
        self._old_source = os.environ.get("TRADING_WEB_SOURCE")
        os.environ["TRADING_WEB_SOURCE"] = "demo"
        self.tmp = tempfile.mkdtemp(prefix="trading_web_test_")
        self.cfg = load_config()
        self.client = FakeFCC(scenario=self.scenario, healthy=self.healthy)
        self.app = TradingWebApp(self.cfg, state_dir=self.tmp, existing=FakeExisting(), client=self.client,
                                 start_scheduler=False)

    def tearDown(self):
        try:
            self.app.shutdown()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)
            if self._old_source is None:
                os.environ.pop("TRADING_WEB_SOURCE", None)
            else:
                os.environ["TRADING_WEB_SOURCE"] = self._old_source

    def run_job(self, symbol="XAUUSDc", tf="M5", timeout=10.0):
        code, body = self.app.run_council_async(symbol, tf, "demo")
        self.assertEqual(code, 202, body)
        self.assertTrue(body.get("job_id"))
        deadline = time.time() + timeout
        status = None
        while time.time() < deadline:
            c, st = self.app.council_status(body["job_id"])
            self.assertEqual(c, 200)
            status = st
            if st.get("status") != "running":
                break
            time.sleep(0.02)
        self.assertIsNotNone(status)
        self.assertNotEqual(status.get("status"), "running", "council job did not finish in time")
        return body["job_id"], status


class StateAndSchemaTests(AppTestCase):
    def test_state_schema(self):
        st = self.app.get_state()
        self.assertTrue(st["ok"])
        for key in ("app", "mode", "safety", "watched", "symbols", "timeframes", "market", "indicators",
                    "account", "positions", "orders", "closed_trades", "equity_curve", "paper_stats",
                    "risk", "council", "journal", "systems", "errors"):
            self.assertIn(key, st, f"missing state key {key}")
        self.assertEqual(st["mode"], "PAPER")
        self.assertTrue(st["safety"]["paper_default"])
        self.assertTrue(st["safety"]["live_requires_double_confirm"])
        self.assertFalse(st["safety"]["live_execution_enabled"])
        self.assertFalse(st["safety"]["live_execution_active"])
        self.assertEqual(st["market"]["source"], "DEMO")
        self.assertTrue(st["market"]["is_demo"])
        self.assertFalse(st["market"]["is_live"])
        self.assertIn(st["watched"]["symbol"], ("XAUUSDc", "BTCUSDc"))
        self.assertEqual(st["account"]["currency"], "USD")
        self.assertGreater(st["account"]["equity"], 0)
        self.assertEqual(len(st["risk"]["gates"]), 4)
        gate_names = {g["name"] for g in st["risk"]["gates"]}
        self.assertEqual(gate_names, {"daily_loss_stop", "spread_filter", "max_positions", "max_daily_trades"})
        for k in ("limits", "current", "veto_reasons", "latest_checks"):
            self.assertIn(k, st["risk"])
        self.assertIn("latest", st["council"])
        self.assertIn("auto_cycle", st["council"])
        self.assertIn("fcc", st["council"])
        self.assertIn("paper_trades", st["journal"])
        self.assertIn("memory_outcomes", st["journal"])
        self.assertIn("dca_bot", st["systems"])
        self.assertIn("gold_daemon", st["systems"])
        self.assertIn("mt5", st["systems"])
        # JSON serializable
        json.dumps(st, ensure_ascii=False)

    def test_health_schema(self):
        h = self.app.health()
        self.assertEqual(h["status"], "healthy")
        self.assertEqual(h["service"], "trading-web")
        self.assertTrue(h["ok"])
        self.assertEqual(h["mode"], "PAPER")
        self.assertFalse(h["live_execution_enabled"])
        self.assertTrue(h["fcc"]["healthy"])
        self.assertEqual(h["skills"], ["context-sentiment", "execution-trader", "market-structure", "momentum-volatility", "risk-manager"])

    def test_candles_demo_endpoint(self):
        code, c = self.app.get_candles("XAUUSDc", "M5", 120, "demo")
        self.assertEqual(code, 200)
        self.assertTrue(c["ok"])
        self.assertEqual(c["source"], "DEMO")
        self.assertTrue(c["is_demo"])
        self.assertEqual(len(c["bars"]), 120)
        closes = [b["c"] for b in c["bars"]]
        self.assertEqual(c["bars"][-1]["c"], c["mid"])
        self.assertTrue(all(b["h"] >= b["l"] for b in c["bars"]))
        self.assertIn("ema20", c["indicators"])
        self.assertEqual(len(c["indicators"]["ema20"]), 120)
        self.assertIsNotNone(c["indicators"]["rsi14"])
        self.assertIsNotNone(c["indicators"]["atr14"])

    def test_unknown_symbol_rejected(self):
        code, c = self.app.get_candles("NOPE", "M5", 60, "demo")
        self.assertEqual(code, 400)
        self.assertFalse(c["ok"])
        code, body = self.app.run_council_async("NOPE", "M5", "demo")
        self.assertEqual(code, 400)


class CouncilMockTests(AppTestCase):
    scenario = "buy_approve"

    def test_council_mock_approved_then_paper_flow(self):
        job_id, st = self.run_job()
        self.assertEqual(st["status"], "done", st.get("error"))
        v = st["result"]
        schema.validate_verdict(v)
        self.assertEqual(v["action"], "BUY")
        self.assertEqual(v["side"], "BUY")
        self.assertFalse(v["risk"]["veto"], v["risk"]["veto_reasons"])
        self.assertGreater(v["lot"], 0)
        self.assertGreater(v["entry"], 0)
        self.assertLess(v["sl"], v["entry"])
        self.assertGreater(v["tp"], v["entry"])
        self.assertGreaterEqual(v["risk"]["rr"], 1.5)
        self.assertGreater(v["votes"]["bull"], 0.5)
        roles = {a["role"]: a for a in v["council"]}
        self.assertEqual(set(roles), {"structure", "momentum", "context"})
        self.assertTrue(all(a["ok"] for a in v["council"]))
        self.assertEqual(v["fcc"]["model_used"], "mock/model-test")
        self.assertIn("summary_vi", v)
        self.assertEqual(self.client.health()["healthy"], True)

        # latest verdict persisted in memory of app
        latest = self.app.council_latest("XAUUSDc", "M5")
        self.assertEqual(latest["verdict"]["id"], v["id"])

        # Paper order from approved decision
        code, res = self.app.open_paper_order({"decision_id": v["id"]})
        self.assertEqual(code, 200, res)
        pos = res["position"]
        self.assertEqual(pos["symbol"], "XAUUSDc")
        self.assertEqual(pos["side"], "BUY")
        self.assertAlmostEqual(pos["lot"], v["lot"])
        self.assertEqual(pos["source"], "COUNCIL")
        self.assertEqual(res["order"]["mode"], "PAPER")
        st_after = self.app.get_state()
        self.assertEqual(len(st_after["positions"]), 1)
        self.assertEqual(st_after["positions"][0]["id"], pos["id"])
        self.assertEqual(len(st_after["orders"]), 1)
        self.assertEqual(st_after["orders"][0]["status"], "FILLED")

        # Close manually (paper flow) -> closed trade + memory outcome/lesson
        code, closed = self.app.close_paper_position({"id": pos["id"]})
        self.assertEqual(code, 200, closed)
        trade = closed["trade"]
        self.assertEqual(trade["exit_reason"], "MANUAL_CLOSE")
        self.assertIn(trade["outcome"], ("WIN", "LOSS", "BE"))
        self.assertEqual(len(self.app.paper.state["positions"]), 0)
        self.assertEqual(len(self.app.paper.state["closed"]), 1)
        outcomes = self.app.memory.recent_outcomes(5)
        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0]["lesson"])
        self.assertIn("PAPER", outcomes[0]["note"])

    def test_paper_tp_and_sl_auto_close(self):
        # Manual PAPER long (RR 1.58 >= min_rr 1.5); simulate TP hit and SL hit via quote moves
        quotes = {"XAUUSDc": {"symbol": "XAUUSDc", "bid": 3600.0, "ask": 3600.2, "digits": 3, "point": 0.001}}
        res, err = self.app.paper.open_position({"symbol": "XAUUSDc", "side": "BUY", "lot": 0.01, "sl": 3594.0, "tp": 3610.0}, quotes)
        self.assertIsNone(err, err)
        pid = res["position"]["id"]
        self.assertEqual(res["order"]["mode"], "PAPER")
        # TP hit
        closed = self.app.paper.mark({"XAUUSDc": {"bid": 3611.0, "ask": 3611.2}})
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["exit_reason"], "TP_HIT")
        self.assertEqual(closed[0]["outcome"], "WIN")
        self.assertGreater(closed[0]["pnl"], 0)
        # SL hit
        res2, err2 = self.app.paper.open_position({"symbol": "XAUUSDc", "side": "BUY", "lot": 0.01, "sl": 3594.0, "tp": 3610.0}, quotes)
        self.assertIsNone(err2)
        closed2 = self.app.paper.mark({"XAUUSDc": {"bid": 3589.0, "ask": 3589.2}})
        self.assertEqual(len(closed2), 1)
        self.assertEqual(closed2[0]["exit_reason"], "SL_HIT")
        self.assertEqual(closed2[0]["outcome"], "LOSS")
        self.assertLess(closed2[0]["pnl"], 0)
        self.assertEqual(self.app.paper.state["positions"], [])

    def test_manual_paper_order_validation(self):
        code, res = self.app.open_paper_order({"symbol": "XAUUSDc", "side": "BUY", "lot": 0.02, "sl": 3595.0, "tp": 3620.0})
        self.assertEqual(code, 200, res)
        pid = res["position"]["id"]
        code2, res2 = self.app.open_paper_order({"symbol": "XAUUSDc", "side": "SELL", "lot": 0.01, "sl": 99999.0})
        # sl far away + no tp -> the independent risk policy rejects (risk_per_trade gate)
        self.assertEqual(code2, 400)
        self.assertIn("risk_per_trade", res2["error"])
        self.assertIn("risk_per_trade", res2["block_reasons"])
        self.assertEqual(len(self.app.paper.state["positions"]), 1)
        code3, err3 = self.app.open_paper_order({"symbol": "XAUUSDc", "side": "BUY", "lot": 0.01, "sl": 99999.0})
        self.assertEqual(code3, 400)

    def test_auto_cycle_config(self):
        code, res = self.app.update_config({"auto_cycle": {"enabled": True, "interval_sec": 45}})
        self.assertEqual(code, 200)
        self.assertTrue(res["auto_cycle"]["enabled"])
        self.assertEqual(res["auto_cycle"]["interval_sec"], 45)
        self.assertIsNotNone(res["auto_cycle"]["next_cycle_at"])
        code, res = self.app.update_config({"auto_cycle": {"enabled": False}})
        self.assertEqual(code, 200)
        self.assertFalse(res["auto_cycle"]["enabled"])
        self.assertIsNone(res["auto_cycle"]["next_cycle_at"])
        code, res = self.app.update_config({"interval_sec": 2})
        self.assertEqual(code, 400)


class RiskVetoMockTests(AppTestCase):
    scenario = "sell_conflict"

    def test_council_veto_when_execution_opposes_majority(self):
        _job, st = self.run_job()
        self.assertEqual(st["status"], "done", st.get("error"))
        v = st["result"]
        schema.validate_verdict(v)
        self.assertTrue(v["risk"]["veto"])
        self.assertFalse(v["risk"]["approved"])
        self.assertEqual(v["action"], "WAIT")
        self.assertEqual(v["side"], "NONE")
        self.assertEqual(v["lot"], 0.0)
        self.assertEqual(v["proposed"]["action"], "SELL")
        reasons = " ".join(v["risk"]["veto_reasons"])
        self.assertIn("council_opposes", reasons)
        # paper order from vetoed decision must be refused
        code, res = self.app.open_paper_order({"decision_id": v["id"]})
        self.assertEqual(code, 400)
        self.assertIn("VETO", res["error"].upper())

    def test_deterministic_spread_filter_veto_direct(self):
        cfg = load_config()
        rcfg = self.app.risk_limits("XAUUSDc")
        scfg = {s["symbol"]: s for s in cfg["symbols"]}["XAUUSDc"]
        bars = generate_demo_bars(scfg, "M5", 300, 3600.0, 1798000000)
        feats = indicators.compute_features(bars, scfg["point"], scfg["digits"])
        snapshot = {
            "symbol": "XAUUSDc", "timeframe": "M5", "mode": "PAPER", "point": scfg["point"], "digits": scfg["digits"],
            "market": {"bid": 3600.0, "ask": 3600.5, "spread_points": 500, "point": scfg["point"], "digits": scfg["digits"]},
            "account": {"equity": 10000.0, "balance": 10000.0, "currency": "USD", "tick_size": scfg["tick_size"],
                        "tick_value": scfg["tick_value"], "contract_size": scfg["contract_size"],
                        "lot_min": 0.01, "lot_step": 0.01, "lot_max": 50.0},
            "symbol_info": {"tick_size": scfg["tick_size"], "tick_value": scfg["tick_value"]},
            "bar_time": bars[-1]["t"],
        }
        proposal = {"action": "BUY", "side": "BUY", "entry": 0.0, "sl": 0.0, "tp": 0.0, "risk_pct": 0.5,
                    "confidence": 0.85, "uncertainty": 0.15, "abstain": False, "rationale": "test"}
        votes = {"bull": 0.8, "bear": 0.0, "neutral": 0.2, "bull_count": 2, "bear_count": 0, "neutral_count": 1}
        rep = risk.evaluate_risk(proposal, snapshot, feats, rcfg, votes=votes)
        self.assertTrue(rep["veto"])
        self.assertIn("spread_filter", " ".join(rep["veto_reasons"]))
        self.assertEqual(proposal["action"], "WAIT")
        self.assertEqual(proposal["lot"], 0.0)
        # With normal spread (<= limit) the same proposal is approved and lot is sized.
        snapshot["market"]["ask"] = 3600.2
        snapshot["market"]["spread_points"] = 200
        proposal2 = {"action": "BUY", "side": "BUY", "entry": 0.0, "sl": 0.0, "tp": 0.0, "risk_pct": 0.5,
                     "confidence": 0.85, "uncertainty": 0.15, "abstain": False, "rationale": "test"}
        rep2 = risk.evaluate_risk(proposal2, snapshot, feats, rcfg, votes=votes)
        self.assertFalse(rep2["veto"], rep2["veto_reasons"])
        self.assertEqual(proposal2["action"], "BUY")
        self.assertGreater(proposal2["lot"], 0)
        self.assertLessEqual(rep2["effective_risk_pct"], rcfg["hard_max_risk_pct"] + 1e-6)
        self.assertGreaterEqual(rep2["rr"], rcfg["min_rr"])

    def test_deterministic_daily_loss_stop_veto(self):
        rcfg = self.app.risk_limits("XAUUSDc")
        scfg = {s["symbol"]: s for s in self.cfg["symbols"]}["XAUUSDc"]
        bars = generate_demo_bars(scfg, "M5", 300, 3600.0, 1798000000)
        feats = indicators.compute_features(bars, scfg["point"], scfg["digits"])
        snapshot = {
            "symbol": "XAUUSDc", "timeframe": "M5", "mode": "PAPER", "point": scfg["point"], "digits": scfg["digits"],
            "market": {"bid": 3600.0, "ask": 3600.2, "spread_points": 200, "point": scfg["point"], "digits": scfg["digits"]},
            "account": {"equity": 9500.0, "balance": 9500.0, "currency": "USD", "tick_size": scfg["tick_size"],
                        "tick_value": scfg["tick_value"], "contract_size": scfg["contract_size"], "lot_min": 0.01, "lot_step": 0.01, "lot_max": 50.0},
            "risk": {"daily_loss_pct": 5.0, "open_positions": 0, "trades_today": 1, "spread_points": 200},
            "positions": [],
        }
        proposal = {"action": "BUY", "side": "BUY", "entry": 0.0, "sl": 0.0, "tp": 0.0, "risk_pct": 0.5,
                    "confidence": 0.85, "uncertainty": 0.15, "abstain": False, "rationale": "test"}
        rep = risk.evaluate_risk(proposal, snapshot, feats, rcfg, votes={"bull": 0.8, "bear": 0.0, "neutral": 0.2})
        self.assertTrue(rep["veto"])
        self.assertIn("daily_loss_stop", " ".join(rep["veto_reasons"]))


class OfflineAndSafetyTests(AppTestCase):
    healthy = False

    def test_fcc_offline_fail_closed_wait(self):
        job_id, st = self.run_job()
        self.assertEqual(st["status"], "done")
        v = st["result"]
        schema.validate_verdict(v)
        self.assertEqual(v["action"], "WAIT")
        self.assertEqual(v["side"], "NONE")
        self.assertEqual(v["lot"], 0.0)
        self.assertTrue(v["risk"]["veto"])
        self.assertFalse(v["fcc"]["healthy"])
        self.assertIn("FCC OFFLINE", v["rationale"])
        self.assertTrue(v["abstain"])
        self.assertTrue(council.censor_check(v))
        # paper order from fallback WAIT refused
        code, res = self.app.open_paper_order({"decision_id": v["id"]})
        self.assertEqual(code, 400)
        # state exposes FCC offline + WAIT
        stt = self.app.get_state()
        self.assertFalse(stt["council"]["fcc"]["healthy"])
        self.assertEqual(stt["council"]["latest"]["action"], "WAIT")

    def test_live_mode_requires_double_confirm_and_stays_read_only(self):
        self.assertEqual(self.app.mode, "PAPER")
        code, res = self.app.set_mode({"mode": "LIVE"})
        self.assertEqual(code, 400)
        self.assertEqual(self.app.mode, "PAPER")
        code, res = self.app.set_mode({"mode": "LIVE", "confirm_live": True, "confirm_risk": True, "confirm_phrase": "SAI"})
        self.assertEqual(code, 400)
        self.assertEqual(self.app.mode, "PAPER")
        code, res = self.app.set_mode({"mode": "LIVE", "confirm_live": True, "confirm_phrase": "LIVE READ-ONLY"})
        self.assertEqual(code, 400)  # missing confirm_risk
        code, res = self.app.set_mode({"mode": "LIVE", "confirm_live": True, "confirm_risk": True, "confirm_phrase": "LIVE READ-ONLY"})
        self.assertEqual(code, 200, res)
        self.assertEqual(self.app.mode, "LIVE")
        self.assertFalse(res["live_execution_enabled"])
        self.assertFalse(res["live_execution_active"])
        self.assertTrue(res["live_read_only"])
        # Paper ordering locked in LIVE
        code, res = self.app.open_paper_order({"symbol": "XAUUSDc", "side": "BUY", "lot": 0.01})
        self.assertEqual(code, 400)
        self.assertIn("PAPER", res["error"].upper())
        # Back to PAPER is always allowed
        code, res = self.app.set_mode({"mode": "PAPER"})
        self.assertEqual(code, 200)
        self.assertEqual(self.app.mode, "PAPER")

    def test_state_safety_flags(self):
        st = self.app.get_state()
        self.assertEqual(st["mode"], "PAPER")
        self.assertTrue(st["safety"]["live_read_only"])
        self.assertFalse(st["safety"]["live_execution_active"])
        self.assertFalse(st["safety"]["live_execution_enabled"])
        self.assertEqual(st["safety"]["live_confirm_phrase"], "LIVE READ-ONLY")


class AdapterTests(unittest.TestCase):
    def test_demo_bars_deterministic_and_anchored(self):
        scfg = {"symbol": "XAUUSDc", "digits": 3, "base_price": 3600.0, "demo_vol_atr": 0.0012}
        a = generate_demo_bars(scfg, "M5", 80, 3601.5, 1798000000)
        b = generate_demo_bars(scfg, "M5", 80, 3601.5, 1798000000)
        self.assertEqual(a, b)
        self.assertEqual(a[-1]["c"], 3601.5)
        self.assertTrue(all(x["h"] >= x["l"] for x in a))
        self.assertTrue(all(a[i]["t"] < a[i + 1]["t"] for i in range(len(a) - 1)))

    def test_market_fallback_chain_mt5_offline_to_feed_snapshot_then_demo(self):
        cfg = load_config()
        old = os.environ.pop("TRADING_WEB_SOURCE", None)
        try:
            def fake_probe(payload, timeout):
                return {"ok": False, "error": "mock: terminal offline"}
            snap = {"gold_daemon": {"heartbeat": {"live_gold_quote": {"symbol": "XAUUSDc", "bid": 3600.0, "ask": 3600.2, "spread_points": 200},
                                                   "last_heartbeat_utc": "2026-12-23T14:00:00+00:00"}}}
            ms = MarketService(cfg, snapshot_provider=lambda: snap, probe_runner=fake_probe)
            md = ms.get_market("XAUUSDc", "M5", 120, source="auto")
            self.assertEqual(md["source"], "FEED_SNAPSHOT+DEMO_BARS")
            self.assertTrue(md["is_demo"])
            self.assertFalse(md["is_live"])
            self.assertEqual(md["quote_source"], "EXISTING_FEED")
            self.assertAlmostEqual(md["bid"], 3600.0)
            self.assertAlmostEqual(md["mid"], 3600.1)
            self.assertAlmostEqual(md["bars"][-1]["c"], 3600.1, places=3)
            self.assertIn("DEMO", md["note"].upper())
            # No feed at all -> pure DEMO
            ms2 = MarketService(cfg, snapshot_provider=lambda: {}, probe_runner=fake_probe)
            md2 = ms2.get_market("BTCUSDc", "M15", 100, source="auto")
            self.assertEqual(md2["source"], "DEMO")
            self.assertTrue(md2["is_demo"])
            self.assertFalse(md2["is_live"])
            self.assertEqual(md2["quote_source"], "DEMO")
            # Explicit demo bypasses MT5 entirely
            called = {"n": 0}
            def counting_probe(payload, timeout):
                called["n"] += 1
                return {"ok": False, "error": "x"}
            ms3 = MarketService(cfg, snapshot_provider=lambda: snap, probe_runner=counting_probe)
            md3 = ms3.get_market("XAUUSDc", "M5", 100, source="demo")
            self.assertEqual(md3["source"], "DEMO")
            self.assertEqual(called["n"], 0)
        finally:
            if old is not None:
                os.environ["TRADING_WEB_SOURCE"] = old

    def test_existing_systems_reads_fixture_files_and_tolerates_missing(self):
        tmp = tempfile.mkdtemp(prefix="tw_dca_fixture_")
        try:
            dca = os.path.join(tmp, "dca-bot")
            os.makedirs(dca)
            with open(os.path.join(dca, "xau_scalper_telemetry.json"), "w", encoding="utf-8") as fh:
                json.dump({"ts": "2026-12-23T14:01:46+00:00", "version": "v11-agi", "symbol": "XAUUSDc", "equity": 0.22,
                           "effective_lot": 0.01, "entry_block": "free margin 0 < 300.0",
                           "signal": {"side": None, "reason": "council VETO: test", "m5_close": 3577.865, "atr14": 5.44},
                           "agi": {"regime": "TREND_DOWN", "htf_bias": "BEAR",
                                   "council": {"judge_decision": "VETO", "side": "SELL", "confidence": 0.35,
                                               "model_used": "anthropic/opencode_zen/deepseek-v4.1-flash-free",
                                               "judge_rationale": "ML p_win < 0.5", "fallback": False},
                                   "ml_meta": {"p_win_long": 0.5093, "p_win_short": 0.4001, "edge": 0.1092}}}, fh)
            with open(os.path.join(dca, "xau_scalper_state.json"), "w", encoding="utf-8") as fh:
                json.dump({"date": "2026-12-23", "trades": 0, "realized": 0.0}, fh)
            with open(os.path.join(dca, "agi_council_cache.json"), "w", encoding="utf-8") as fh:
                json.dump({"XAUUSDc:1": {"symbol": "XAUUSDc", "evaluated_ts": 100.0, "judge_decision": "VETO", "side": "SELL",
                                        "confidence": 0.3, "model_used": "m1", "ts": "2026-12-23T13:00:00+00:00"},
                           "XAUUSDc:2": {"symbol": "XAUUSDc", "evaluated_ts": 200.0, "judge_decision": "CONFIRM", "side": "BUY",
                                        "confidence": 0.7, "model_used": "m2", "ts": "2026-12-23T14:00:00+00:00"}}, fh)
            with open(os.path.join(dca, "agi_council_feed.jsonl"), "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": "2026-12-23T14:00:00+00:00", "symbol": "XAUUSDc", "judge_decision": "VETO",
                                     "side": "SELL", "confidence": 0.2, "model_used": "deterministic_fallback",
                                     "judge_rationale": "fallback", "fallback": True}) + "\n")
            with open(os.path.join(dca, "agi_memory.jsonl"), "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": "2026-12-22T19:44:04+00:00", "symbol": "XAUUSDc", "side": "SELL",
                                     "playbook": "TREND_PULLBACK", "pnl_usc": -32.0,
                                     "lesson": "Không bán vào reclaim đáy.", "root_cause": "counter-sweep"}) + "\n")
            with open(os.path.join(dca, "xau_scalper.log"), "w", encoding="utf-8") as fh:
                fh.write("line1\nline2\nline3\n")
            cfg = load_config()
            cfg = copy.deepcopy(cfg)
            cfg["sources"]["dca_bot_dir"] = dca
            cfg["sources"]["gold_runtime_dir"] = os.path.join(tmp, "nonexistent-runtime")
            out = collect_existing_systems(cfg, now=1798000000.0)
            self.assertTrue(out["read_only"])
            self.assertTrue(out["dca_bot"]["available"])
            xau = out["dca_bot"]["symbols"]["XAUUSDc"]
            self.assertTrue(xau["telemetry_present"])
            self.assertEqual(xau["council"]["judge_decision"], "VETO")
            self.assertEqual(xau["regime"], "TREND_DOWN")
            self.assertAlmostEqual(xau["signal"]["m5_close"], 3577.865)
            self.assertEqual(xau["state"]["trades"], 0)
            btc = out["dca_bot"]["symbols"]["BTCUSDc"]
            self.assertFalse(btc["telemetry_present"])
            self.assertIsNone(btc.get("signal"))
            self.assertIsNone(btc.get("council"))
            self.assertIsNone(btc.get("regime"))
            self.assertIsNone(btc.get("state"))
            self.assertEqual(out["dca_bot"]["council_latest_by_symbol"]["XAUUSDc"]["judge_decision"], "CONFIRM")
            self.assertEqual(out["dca_bot"]["council_feed"]["last"]["judge_decision"], "VETO")
            self.assertEqual(out["dca_bot"]["memory"]["recent"][0]["symbol"], "XAUUSDc")
            self.assertEqual(out["dca_bot"]["logs"]["xau"]["tail"][-1], "line3")
            # missing runtime dir -> no crash, available False or another sibling discovered
            self.assertIn("gold_daemon", out)
            self.assertIn("services", out)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_existing_systems_missing_dir_does_not_crash(self):
        cfg = copy.deepcopy(load_config())
        cfg["sources"]["dca_bot_dir"] = os.path.join(tempfile.gettempdir(), "definitely-missing-dca-dir-xyz")
        cfg["sources"]["gold_runtime_dir"] = os.path.join(tempfile.gettempdir(), "definitely-missing-gold-dir-xyz")
        cfg["sources"]["services"] = {}
        out = ExistingSystems(cfg).collect()
        self.assertFalse(out["dca_bot"]["available"])
        self.assertEqual(out["dca_bot"]["symbols"], {})
        self.assertIn("gold_daemon", out)
        self.assertIn("services", out)
        json.dumps(out)

    def test_real_machine_adapters_read_only_when_present(self):
        cfg = load_config()
        dca_dir = (cfg.get("sources") or {}).get("dca_bot_dir")
        if not dca_dir or not os.path.isdir(dca_dir):
            self.skipTest("dca-bot dir not present on this machine")
        out = ExistingSystems(cfg).collect()
        self.assertTrue(out["dca_bot"]["available"])
        self.assertIn("XAUUSDc", out["dca_bot"]["symbols"])
        self.assertIn("BTCUSDc", out["dca_bot"]["symbols"])
        # gold daemon runtime may or may not be present depending on worktree layout
        self.assertIn("gold_daemon", out)
        self.assertIn("services", out)
        json.dumps(out)


class HttpEndpointTests(AppTestCase):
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
            self.server.app.shutdown()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)
            if self._old_source is None:
                os.environ.pop("TRADING_WEB_SOURCE", None)
            else:
                os.environ["TRADING_WEB_SOURCE"] = self._old_source

    def _get(self, path, expect=200):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        try:
            with _OPENER.open(req, timeout=10) as r:
                body = r.read().decode("utf-8", errors="replace")
                self.assertEqual(r.status, expect, f"GET {path}")
                return body
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, expect, f"GET {path}")
            return exc.read().decode("utf-8", errors="replace")

    def _post(self, path, payload, expect=200):
        path, payload = as_control(path, payload)
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method="POST",
                                     headers={"Content-Type": "application/json", **CONTROL_HEADERS})
        try:
            with _OPENER.open(req, timeout=15) as r:
                body = r.read().decode("utf-8", errors="replace")
                self.assertEqual(r.status, expect, f"POST {path}: {body[:200]}")
                return json.loads(body)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            self.assertEqual(exc.code, expect, f"POST {path}: {body[:200]}")
            return json.loads(body)

    def test_static_pages(self):
        html = self._get("/")
        self.assertIn("AGI", html)
        self.assertIn("/static/app.js", html)
        js = self._get("/static/app.js")
        self.assertIn("CHẠY HỘI ĐỒNG", js)
        css = self._get("/static/styles.css")
        self.assertIn("--bg", css)

    def test_api_health_state_candles(self):
        h = json.loads(self._get("/api/health"))
        self.assertTrue(h["ok"])
        self.assertEqual(h["status"], "healthy")
        st = json.loads(self._get("/api/state"))
        self.assertTrue(st["ok"])
        self.assertEqual(st["mode"], "PAPER")
        self.assertIn("council", st)
        c = json.loads(self._get("/api/candles?symbol=XAUUSDc&timeframe=M5&limit=80&source=demo"))
        self.assertTrue(c["ok"])
        self.assertEqual(c["source"], "DEMO")
        self.assertEqual(len(c["bars"]), 80)
        self.assertTrue(c["is_demo"])
        j = json.loads(self._get("/api/journal"))
        self.assertTrue(j["ok"])
        sy = json.loads(self._get("/api/systems"))
        self.assertTrue(sy["ok"])
        self.assertEqual(self._get("/api/nope", 404)[:1], "{")

    def test_http_council_job_and_paper_flow(self):
        res = self._post("/api/council/run", {"symbol": "XAUUSDc", "timeframe": "M5"}, expect=202)
        self.assertTrue(res["accepted"])
        jid = res["job_id"]
        deadline = time.time() + 10
        job = None
        while time.time() < deadline:
            job = json.loads(self._get(f"/api/council/status?job_id={jid}"))
            if job.get("status") != "running":
                break
            time.sleep(0.03)
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "done", job.get("error"))
        v = job["result"]
        self.assertEqual(v["action"], "BUY")
        # state exposes latest verdict
        st = json.loads(self._get("/api/state"))
        self.assertEqual(st["council"]["latest"]["id"], v["id"])
        # dedup: hold the mocked council on a threading.Event until the second
        # POST has returned, so the first job is deterministically still running
        # when r2 arrives (prevents the "council finished too fast" flake).
        gate = threading.Event()
        started = threading.Event()
        hold = {"on": True}
        orig_complete = self.client.complete_json

        def gated_complete(models, system, user, max_tokens=700, timeout=None, temperature=0.2):
            if hold["on"]:
                started.set()
                gate.wait(timeout=10)
            return orig_complete(models, system, user, max_tokens, timeout, temperature)

        self.client.complete_json = gated_complete
        try:
            r1 = self._post("/api/council/run", {"symbol": "XAUUSDc", "timeframe": "M5"}, expect=202)
            self.assertTrue(r1.get("job_id"))
            self.assertTrue(started.wait(timeout=10), "first council did not reach the mocked LLM call")
            r2 = self._post("/api/council/run", {"symbol": "XAUUSDc", "timeframe": "M5"}, expect=202)
            self.assertEqual(r2.get("job_id"), r1.get("job_id"))
            self.assertTrue(r2.get("dedup"))
            gate.set()
            hold["on"] = False
            # wait for finish to avoid teardown races
            deadline = time.time() + 10
            jj = None
            while time.time() < deadline:
                jj = json.loads(self._get(f"/api/council/status?job_id={r1['job_id']}"))
                if jj.get("status") != "running":
                    break
                time.sleep(0.03)
            self.assertIsNotNone(jj)
            self.assertEqual(jj.get("status"), "done", jj.get("error"))
        finally:
            gate.set()
            hold["on"] = False
            self.client.complete_json = orig_complete
        # paper order from decision
        order = self._post("/api/paper/order", {"decision_id": v["id"]})
        self.assertTrue(order["ok"])
        pid = order["position"]["id"]
        self.assertEqual(order["order"]["mode"], "PAPER")
        # close
        closed = self._post("/api/paper/close", {"id": pid})
        self.assertTrue(closed["ok"])
        self.assertIn(closed["trade"]["outcome"], ("WIN", "LOSS", "BE"))
        # mode safety over HTTP
        bad = self._post("/api/mode", {"mode": "LIVE"}, expect=400)
        self.assertFalse(bad["ok"])
        self.assertEqual(json.loads(self._get("/api/state"))["mode"], "PAPER")
        ok = self._post("/api/mode", {"mode": "LIVE", "confirm_live": True, "confirm_risk": True, "confirm_phrase": "LIVE READ-ONLY"})
        self.assertEqual(ok["mode"], "LIVE")
        self.assertFalse(ok["live_execution_enabled"])
        self.assertTrue(ok["live_read_only"])
        back = self._post("/api/mode", {"mode": "PAPER"})
        self.assertEqual(back["mode"], "PAPER")
        # config
        cfgres = self._post("/api/config", {"symbol": "BTCUSDc", "timeframe": "M15"})
        self.assertEqual(cfgres["symbol"], "BTCUSDc")
        st2 = json.loads(self._get("/api/state"))
        self.assertEqual(st2["watched"]["symbol"], "BTCUSDc")
        self.assertEqual(st2["watched"]["timeframe"], "M15")
        # unknown endpoints
        self._post("/api/nope", {}, expect=404)
        self._get("/api/council/status", expect=400)


@unittest.skipUnless(os.environ.get("TRADING_WEB_LIVE_SMOKE") == "1", "live smoke disabled (set TRADING_WEB_LIVE_SMOKE=1)")
class LiveSmokeTests(unittest.TestCase):
    """Live smoke: real FCC gateway (:8082) + real MT5 read-only market data."""

    def setUp(self):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
        self.tmp = tempfile.mkdtemp(prefix="trading_web_live_")
        os.environ.pop("TRADING_WEB_SOURCE", None)
        self.cfg = load_config()
        self.app = TradingWebApp(self.cfg, state_dir=self.tmp, start_scheduler=False)

    def tearDown(self):
        try:
            self.app.shutdown()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def test_market_source_live_or_labelled_fallback(self):
        md = self.app.market.get_market("XAUUSDc", "M5", 200, source="auto")
        print("\n[LIVE SMOKE] market source:", md["source"], "| label:", md["source_label"], "| is_live:", md["is_live"],
              "| is_demo:", md["is_demo"], "| bid/ask:", md["bid"], md["ask"], "| spread_pts:", md["spread_points"],
              "| bars:", len(md["bars"]), "| probe_ms:", md["latency_ms"])
        self.assertIn(md["source"], ("MT5_LIVE", "FEED_SNAPSHOT+DEMO_BARS", "DEMO"))
        if md["source"] == "MT5_LIVE":
            self.assertTrue(md["is_live"])
            self.assertFalse(md["is_demo"])
            self.assertGreater(md["bid"], 0)
            self.assertGreater(len(md["bars"]), 100)
        else:
            self.assertTrue(md["is_demo"], "Non-live source must be labelled demo")
            self.assertFalse(md["is_live"])

    def test_live_fcc_council_smoke(self):
        h = self.app.health()
        print("\n[LIVE SMOKE] FCC health:", h.get("fcc"))
        self.assertTrue(h.get("fcc"))
        if not h["fcc"].get("healthy"):
            self.skipTest("FCC gateway offline at 127.0.0.1:8082")
        code, body = self.app.run_council_async("XAUUSDc", "M5", "auto")
        self.assertEqual(code, 202, body)
        jid = body["job_id"]
        deadline = time.time() + 110
        job = None
        while time.time() < deadline:
            _c, job = self.app.council_status(jid)
            if job.get("status") != "running":
                break
            time.sleep(0.5)
        self.assertIsNotNone(job)
        self.assertNotEqual(job.get("status"), "running", "live council timed out")
        v = job.get("result")
        schema.validate_verdict(v)
        print("[LIVE SMOKE] council job status:", job.get("status"), "| error:", job.get("error"))
        print("[LIVE SMOKE] verdict:", v["action"], v["side"], "entry", v["entry"], "sl", v["sl"], "tp", v["tp"],
              "lot", v["lot"], "rr", v["risk"].get("rr"), "veto", v["risk"].get("veto"),
              "reasons", v["risk"].get("veto_reasons"))
        print("[LIVE SMOKE] votes:", v["votes"], "| fcc:", {k: v["fcc"].get(k) for k in ("healthy", "model_used", "latency_ms", "degraded", "error")})
        print("[LIVE SMOKE] council agents:", [(a.get("role"), a.get("stance"), a.get("confidence"), a.get("ok"), a.get("model"), a.get("latency_ms")) for a in v["council"]])
        print("[LIVE SMOKE] summary_vi:", v.get("summary_vi"))
        print("[LIVE SMOKE] market_source:", v.get("market_source"), "| is_demo_data:", v.get("is_demo_data"))
        if not v["fcc"].get("healthy"):
            self.assertEqual(v["action"], "WAIT")
            self.assertEqual(v["lot"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
