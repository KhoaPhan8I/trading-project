"""Phase 3 tests: structure, watchlist/SSE, systems aggregate, ask AGI, analytics/journal CSV, safety.

Run:
    python -m unittest trading_web.tests.test_phase3 -v
"""
from __future__ import annotations

import copy
import csv
import io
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

from trading_web import performance, structure, systems_view  # noqa: E402
from trading_web.app import TradingWebApp, load_config  # noqa: E402
from trading_web.server import make_server  # noqa: E402
from trading_web.tests.control_helpers import CONTROL_HEADERS, as_control  # noqa: E402
from trading_web.tests.test_trading_web import FakeExisting, FakeFCC  # noqa: E402
from trading_web.tests.test_phase2 import MockBroker  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class AskFCC(FakeFCC):
    """FakeFCC with free-form complete() used by the read-only /api/ask advisor."""

    def __init__(self, healthy=True, answer="Nhận định: cấu trúc tăng, chờ pullback. Đây là tư vấn read-only.",
                 delay=0.0):
        super().__init__(healthy=healthy)
        self.answer_text = answer
        self.delay = delay
        self.complete_calls = []

    def complete(self, model, system, user, max_tokens=1200, temperature=0.2, timeout=None):
        with self._lock:
            self.complete_calls.append({"model": model, "system": system, "user": user,
                                        "max_tokens": max_tokens})
        if self.delay:
            time.sleep(self.delay)
        if not self.healthy:
            raise RuntimeError("FCC offline (mock)")
        return self.answer_text, 37


class Phase3Base(unittest.TestCase):
    ask_healthy = True
    ask_delay = 0.0

    def setUp(self):
        self._old_source = os.environ.get("TRADING_WEB_SOURCE")
        self._old_live = os.environ.get("TRADING_WEB_LIVE_EXECUTION_ENABLED")
        os.environ["TRADING_WEB_SOURCE"] = "demo"
        os.environ.pop("TRADING_WEB_LIVE_EXECUTION_ENABLED", None)
        self.tmp = tempfile.mkdtemp(prefix="trading_web_p3_")
        self.cfg = load_config()
        self.cfg["ask"] = {**(self.cfg.get("ask") or {}), "min_interval_sec": 10.0}
        self.now = [1700000000.0]
        self.broker = MockBroker()
        self.client = AskFCC(healthy=self.ask_healthy, delay=self.ask_delay)
        self.app = TradingWebApp(self.cfg, state_dir=self.tmp, existing=FakeExisting(),
                                 client=self.client, clock=lambda: self.now[0],
                                 start_scheduler=False, broker=self.broker)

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

    def wait_ask(self, job_id, timeout=8.0):
        deadline = time.time() + timeout
        st = None
        while time.time() < deadline:
            _code, st = self.app.ask_status(job_id)
            if st.get("status") != "running":
                return st
            time.sleep(0.02)
        return st


# ------------------------------------------------------------------- structure
class StructureTests(unittest.TestCase):
    def _bars(self, n=120):
        from trading_web.market import generate_demo_bars
        scfg = {"symbol": "XAUUSDc", "digits": 3, "base_price": 3600.0, "demo_vol_atr": 0.0012}
        return generate_demo_bars(scfg, "M5", n, 3600.0, 1700000000.0)

    def test_fractal_swings_confirmed_and_labelled(self):
        bars = self._bars(80)
        sw = structure.fractal_swings(bars, lookback=5)
        self.assertTrue(len(sw["highs"]) > 0)
        self.assertTrue(len(sw["lows"]) > 0)
        labels = {s["label"] for s in sw["swings"]}
        self.assertTrue(labels & {"HH", "LH", "HL", "LL", "H", "L"})
        for s in sw["swings"]:
            self.assertLess(s["idx"] + 5, len(bars))
            self.assertEqual(s["confirmed_idx"], s["idx"] + 5)

    def test_bos_and_choch_detection(self):
        # 30 flat bars; crafted swings and closes break them sequentially.
        bars = [{"t": i * 60, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0, "v": 1.0} for i in range(32)]
        bars[5] = {"t": 5 * 60, "o": 100.0, "h": 110.0, "l": 100.0, "c": 104.0, "v": 1.0}
        bars[12] = {"t": 12 * 60, "o": 104.0, "h": 106.0, "l": 104.0, "c": 105.0, "v": 1.0}   # close > 110? no
        bars[13] = {"t": 13 * 60, "o": 105.0, "h": 112.0, "l": 105.0, "c": 111.0, "v": 1.0}   # break high 110 -> BOS BULL
        bars[20] = {"t": 20 * 60, "o": 100.0, "h": 100.0, "l": 90.0, "c": 95.0, "v": 1.0}
        bars[26] = {"t": 26 * 60, "o": 95.0, "h": 95.0, "l": 90.0, "c": 89.0, "v": 1.0}       # break low 90 -> CHoCH BEAR
        swings = {"highs": [{"idx": 5, "t": 5 * 60, "price": 110.0, "kind": "HIGH", "confirmed_idx": 10}],
                  "lows": [{"idx": 20, "t": 20 * 60, "price": 90.0, "kind": "LOW", "confirmed_idx": 25}],
                  "swings": []}
        events = structure.detect_events(bars, swings, lookback=5)
        kinds = [(e["kind"], e["dir"]) for e in events]
        self.assertIn(("BOS", "BULL"), kinds)
        self.assertIn(("CHoCH", "BEAR"), kinds)
        bull = next(e for e in events if e["dir"] == "BULL")
        self.assertEqual(bull["price"], 110.0)
        self.assertEqual(bull["idx"], 13)

    def test_compute_structure_shape_and_no_lookahead(self):
        bars = self._bars(160)
        st = structure.compute_structure(bars, 0.001, 3)
        self.assertTrue(st["ok"])
        self.assertEqual(st["closed_bars"], 160)
        self.assertFalse(st["lookahead"])
        for k in ("swings", "events", "zones", "atr14", "atr_pct", "volatility", "trend", "bos", "last_event"):
            self.assertIn(k, st)
        self.assertIsNotNone(st["atr14"])
        self.assertGreater(st["atr14"], 0)
        # Mutating only the final (not yet confirmed) candle must not alter confirmed swings/events.
        modified = copy.deepcopy(bars)
        last = modified[-1]
        last["c"] = last["c"] * 1.5
        last["h"] = last["h"] * 1.5
        st2 = structure.compute_structure(modified, 0.001, 3)
        cutoff = len(bars) - 2 * structure.LOOKBACK - 1
        self.assertEqual([s for s in st["swings"] if s["idx"] <= cutoff],
                         [s for s in st2["swings"] if s["idx"] <= cutoff])
        self.assertEqual([e for e in st["events"] if e["idx"] <= cutoff],
                         [e for e in st2["events"] if e["idx"] <= cutoff])
        # future-append invariance: computing on the first k bars gives the same confirmed swings as on full bars
        short = structure.compute_structure(bars[:100], 0.001, 3)
        full_prefix = [s for s in st["swings"] if s["confirmed_idx"] < 100]
        self.assertEqual(short["swings"], full_prefix)
        # zones only originate from swings already confirmed before the cutoff (no lookahead)
        self.assertTrue(all(z["start_idx"] <= 100 - structure.LOOKBACK - 1 for z in short["zones"]))

    def test_closed_bars_drops_forming_last(self):
        md = {"forming_last": True, "bars": [{"t": i, "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 1} for i in range(80)]}
        closed = structure.closed_bars_from_market(md)
        self.assertEqual(len(closed), 79)
        md2 = {"forming_last": False, "bars": md["bars"]}
        self.assertEqual(len(structure.closed_bars_from_market(md2)), 80)


# ------------------------------------------------------------------ performance
class PerformanceTests(unittest.TestCase):
    def test_compute_performance_stats_and_symbols(self):
        trades = [
            {"symbol": "XAUUSDc", "outcome": "WIN", "pnl": 20.0, "pnl_r": 2.0},
            {"symbol": "XAUUSDc", "outcome": "LOSS", "pnl": -10.0, "pnl_r": -1.0},
            {"symbol": "XAUUSDc", "outcome": "WIN", "pnl": 30.0, "pnl_r": 3.0},
            {"symbol": "BTCUSDc", "outcome": "LOSS", "pnl": -15.0, "pnl_r": -1.5},
            {"symbol": "BTCUSDc", "outcome": "BE", "pnl": 0.0, "pnl_r": 0.0},
        ]
        curve = [{"t": 1, "equity": 10000}, {"t": 2, "equity": 10200}, {"t": 3, "equity": 9900},
                 {"t": 4, "equity": 10100}, {"t": 5, "equity": 10050}]
        perf = performance.compute_performance(trades, curve, 10000.0, decisions_count=7)
        self.assertEqual(perf["decisions"], 7)
        self.assertEqual(perf["paper_trades"], 5)
        self.assertEqual(perf["wins"], 2)
        self.assertEqual(perf["losses"], 2)
        self.assertEqual(perf["be"], 1)
        self.assertAlmostEqual(perf["winrate"], 0.5)
        self.assertAlmostEqual(perf["total_pnl"], 25.0)
        self.assertAlmostEqual(perf["total_pnl_r"], 2.5)
        self.assertAlmostEqual(perf["avg_r"], 0.5)
        self.assertAlmostEqual(perf["profit_factor"], 50.0 / 25.0, places=2)
        self.assertAlmostEqual(perf["max_drawdown_abs"], 300.0)
        self.assertAlmostEqual(perf["max_drawdown_pct"], round(300 / 10200 * 100, 4), places=3)
        self.assertEqual(perf["streak"], 0)  # last trade is BE -> streak reset
        self.assertEqual(perf["best_win_streak"], 1)
        syms = {r["symbol"]: r for r in perf["per_symbol"]}
        self.assertEqual(syms["XAUUSDc"]["trades"], 3)
        self.assertEqual(syms["XAUUSDc"]["wins"], 2)
        self.assertAlmostEqual(syms["XAUUSDc"]["total_pnl"], 40.0)
        self.assertEqual(syms["BTCUSDc"]["losses"], 1)
        self.assertEqual(syms["BTCUSDc"]["be"], 1)
        json.dumps(perf)

    def test_profit_factor_infinite_and_empty(self):
        only_win = performance.compute_performance([{"symbol": "XAUUSDc", "outcome": "WIN", "pnl": 5.0, "pnl_r": 1.0}], [], 1000.0)
        self.assertIsNone(only_win["profit_factor"])
        self.assertEqual(only_win["profit_factor_label"], "∞")
        empty = performance.compute_performance([], [], 1000.0)
        self.assertEqual(empty["paper_trades"], 0)
        self.assertEqual(empty["profit_factor_label"], "—")


# ---------------------------------------------------------------- systems view
class SystemsAggregateTests(unittest.TestCase):
    def _existing(self):
        return {
            "collected_at": "2026-12-24T00:00:00+00:00", "read_only": True, "errors": [],
            "dca_bot": {
                "available": True,
                "symbols": {
                    "XAUUSDc": {"telemetry_present": True, "fresh": True, "ts": "2026-12-24T00:00:00+00:00",
                                "age_sec": 10, "open_slots": 1, "pending_slots": 0, "lane_floating": 2.5,
                                "lane_realized_today": -1.0, "equity": 220.0, "effective_lot": 0.01,
                                "regime": "TREND_UP", "htf_bias": "BULL", "entry_block": None,
                                "signal": {"side": "BUY", "m5_close": 3600.0},
                                "council": {"judge_decision": "CONFIRM", "side": "BUY", "confidence": 0.7,
                                            "model_used": "m", "judge_rationale": "ok"},
                                "state": {"trades": 2, "realized": -1.0}},
                    "BTCUSDc": {"telemetry_present": False},
                },
                "council_feed_lines": 12,
                "council_feed_recent": [
                    {"ts": "2026-12-23T23:00:00+00:00", "symbol": "BTCUSDc", "judge_decision": "VETO", "side": "SELL",
                     "confidence": 0.3, "model_used": "m1", "judge_rationale": "fallback"},
                    {"ts": "2026-12-24T00:00:00+00:00", "symbol": "XAUUSDc", "judge_decision": "CONFIRM", "side": "BUY",
                     "confidence": 0.7, "model_used": "m2", "judge_rationale": "ok"},
                ],
                "memory": {"count": 5, "recent": [{"ts": "2026-12-23T19:00:00+00:00", "symbol": "XAUUSDc",
                                                   "side": "SELL", "lesson": "Đừng bán đáy.", "pnl_usc": -32.0}]},
            },
            "gold_daemon": {
                "available": True,
                "heartbeat": {"status": "RUNNING_AUTONOMOUS_LIVE_100PCT", "fresh": True, "age_sec": 5,
                              "last_heartbeat_utc": "2026-12-24T00:00:00+00:00", "execution_mode": "LIVE",
                              "pid": 1234,
                              "metrics": {"cycles_completed": 10, "live_orders_placed": 1, "last_error": None},
                              "mt5_account": {"login": 111, "server": "Exness", "currency": "USC", "balance": 500.0,
                                              "equity": 505.0, "connected": True, "open_positions_count": 1,
                                              "open_positions": [{"ticket": 9, "symbol": "XAUUSDc", "type": "BUY",
                                                                  "volume": 0.01, "profit": 2.5}]},
                              "live_gold_quote": {"symbol": "XAUUSDc", "bid": 3600.0, "ask": 3600.2, "spread_points": 200},
                              "last_cycle_summary": {"detected_regime": "TREND_UP", "candidate_action": "BUY",
                                                     "risk_rejected_reasons": []}},
                "db": {"available": True, "live_executions": [], "audit_events": []},
                "errors": [],
            },
            "services": {
                "fcc": {"healthy": True, "latency_ms": 4, "url": "http://127.0.0.1:8082/health", "detail": {"service": "fcc"}},
                "laya": {"healthy": False, "latency_ms": 1, "url": "http://127.0.0.1:8090/health", "error": "refused"},
                "bridge": {"healthy": True, "latency_ms": 3, "url": "http://127.0.0.1:8099/health"},
            },
        }

    def test_aggregate_cards_exposure_and_feeds(self):
        paper = {"balance": 10000.0, "equity": 10050.0, "floating_pnl": 50.0,
                 "positions": [{"symbol": "XAUUSDc", "lot": 0.05, "pnl": 3.2, "side": "BUY"}],
                 "stats": {"total_closed": 3, "total_pnl": 50.0, "total_pnl_r": 2.5, "winrate": 0.66, "streak": 1}}
        agg = systems_view.aggregate_systems(
            self._existing(), paper=paper, fcc={"healthy": True, "model": "m", "latency_ms": 5},
            mt5={"available": True, "python": "py", "source": "MT5_LIVE"},
            live_positions=[{"ticket": 1, "symbol": "XAUUSDc", "side": "BUY", "volume": 0.02, "profit": 1.0}],
            auto={"enabled": True, "interval_sec": 60}, now_ts=1700000000.0,
            now_iso="2026-12-24T00:00:00+00:00")
        self.assertTrue(agg["ok"])
        self.assertTrue(agg["read_only"])
        cards = {c["id"]: c for c in agg["cards"]}
        for cid in ("paper", "dca_XAUUSDc", "dca_BTCUSDc", "gold_daemon", "fcc", "laya", "onchart", "mt5"):
            self.assertIn(cid, cards)
            self.assertIn(cards[cid]["status"], ("ok", "warn", "bad"))
            self.assertIn("last_updated", cards[cid])
            self.assertIn("errors", cards[cid])
        self.assertEqual(cards["paper"]["status"], "ok")
        self.assertEqual(cards["dca_XAUUSDc"]["status"], "ok")
        self.assertEqual(cards["dca_BTCUSDc"]["status"], "bad")
        self.assertEqual(cards["gold_daemon"]["status"], "ok")
        self.assertEqual(cards["fcc"]["status"], "ok")
        self.assertEqual(cards["laya"]["status"], "bad")
        self.assertIn("refused", " ".join(cards["laya"]["errors"]))
        self.assertEqual(cards["onchart"]["status"], "ok")
        exp = agg["exposure"]
        self.assertEqual(exp["paper"]["positions_count"], 1)
        self.assertAlmostEqual(exp["paper"]["volume"], 0.05)
        self.assertEqual(exp["real"]["positions_count"], 1)
        self.assertAlmostEqual(exp["real"]["volume"], 0.02)
        self.assertAlmostEqual(exp["real"]["floating_pnl"], 1.0)
        self.assertEqual(exp["combined"]["positions_count"], 2)
        self.assertAlmostEqual(exp["combined"]["volume"], 0.07)
        self.assertAlmostEqual(exp["combined"]["floating_pnl"], 4.2)
        self.assertEqual(exp["accounts"][0]["login"], 111)
        bysym = {r["symbol"]: r for r in exp["by_symbol"]}
        self.assertEqual(bysym["XAUUSDc"]["paper_positions"], 1)
        self.assertEqual(bysym["XAUUSDc"]["real_positions"], 1)
        self.assertEqual(len(agg["feeds"]["council_feed"]["latest"]), 2)
        self.assertEqual(agg["feeds"]["council_feed"]["latest"][0]["symbol"], "XAUUSDc")
        self.assertEqual(agg["feeds"]["memory"]["latest"][0]["lesson"], "Đừng bán đáy.")
        # backward-compatible raw blocks
        self.assertIn("dca_bot", agg)
        self.assertIn("gold_daemon", agg)
        self.assertIn("services", agg)
        json.dumps(agg, ensure_ascii=False)

    def test_missing_files_defensive(self):
        agg = systems_view.aggregate_systems({}, paper={"positions": [], "stats": {}},
                                             now_ts=1700000000.0, now_iso="2026-12-24T00:00:00+00:00")
        self.assertTrue(agg["ok"])
        cards = {c["id"]: c for c in agg["cards"]}
        self.assertEqual(cards["gold_daemon"]["status"], "bad")
        self.assertEqual(cards["dca_XAUUSDc"]["status"], "bad")
        self.assertEqual(cards["fcc"]["status"], "bad")
        self.assertEqual(agg["exposure"]["combined"]["positions_count"], 0)
        json.dumps(agg)


# ------------------------------------------------------------------ HTTP tests
class Phase3HttpTests(Phase3Base):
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

    def _req(self, method, path, body=None, expect=200, raw=False):
        path, body = as_control(path, body) if method == "POST" else (path, body)
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json", **CONTROL_HEADERS} if data is not None else {})
        try:
            with _OPENER.open(req, timeout=15) as r:
                txt = r.read().decode("utf-8", errors="replace")
                self.assertEqual(r.status, expect, f"{method} {path}: {txt[:200]}")
                if raw:
                    return txt, dict(r.headers)
                return json.loads(txt)
        except urllib.error.HTTPError as exc:
            txt = exc.read().decode("utf-8", errors="replace")
            self.assertEqual(exc.code, expect, f"{method} {path}: {txt[:200]}")
            return json.loads(txt)

    def test_structure_watchlist_state_shape(self):
        st = self._req("GET", "/api/state")
        self.assertIn("structure", st)
        self.assertIn("performance", st)
        self.assertIn("watchlist", st)
        wl = st["watchlist"]
        self.assertTrue(wl["ok"])
        syms = [i["symbol"] for i in wl["items"]]
        self.assertIn("XAUUSDc", syms)
        self.assertEqual(syms, ["XAUUSDc"])   # gold-only SuperChart: no other instrument on the watchlist
        for item in wl["items"]:
            for key in ("symbol", "bid", "ask", "spread_points", "change_pct", "sparkline", "active"):
                self.assertIn(key, item)
            self.assertGreaterEqual(len(item["sparkline"]), 2)
        self.assertTrue(any(i["active"] for i in wl["items"]))
        # structure endpoint
        sr = self._req("GET", "/api/structure?symbol=XAUUSDc&timeframe=M5&source=demo")
        self.assertTrue(sr["ok"])
        self.assertEqual(sr["symbol"], "XAUUSDc")
        self.assertIn("structure", sr)
        s = sr["structure"]
        self.assertFalse(s["lookahead"])
        self.assertIn("swings", s)
        self.assertIn("events", s)
        self.assertIn("zones", s)
        self.assertGreater(s["closed_bars"], 50)
        self.assertIsNotNone(s["atr14"])
        self.assertIn("summary_vi", sr)
        self._req("GET", "/api/structure?symbol=NOPE&timeframe=M5", expect=400)
        # candles include structure + level_lines for backward compat
        c = self._req("GET", "/api/candles?symbol=XAUUSDc&timeframe=M5&limit=120&source=demo")
        self.assertIn("structure", c)
        self.assertIn("level_lines", c)
        self.assertIn("levels", c)
        # watchlist endpoint
        wl2 = self._req("GET", "/api/watchlist")
        self.assertTrue(wl2["ok"])
        self.assertEqual(wl2["count"], len(wl2["items"]))

    def test_systems_endpoint_aggregate(self):
        sy = self._req("GET", "/api/systems")
        self.assertTrue(sy["ok"])
        self.assertIn("cards", sy)
        self.assertIn("exposure", sy)
        self.assertIn("feeds", sy)
        self.assertTrue(sy["read_only"])
        ids = {c["id"] for c in sy["cards"]}
        self.assertTrue({"paper", "dca_XAUUSDc", "dca_BTCUSDc", "gold_daemon", "fcc", "laya", "onchart"} <= ids)
        self.assertIn("paper", sy["exposure"])
        self.assertIn("combined", sy["exposure"])

    def test_ask_endpoint_mocked_fcc_prompt_grounded_and_readonly(self):
        before_positions = len(self.app.paper.state["positions"])
        before_broker_calls = len(self.broker.calls)
        code, res = self.app.ask_async({"question": "Phân tích XAUUSDc bây giờ?", "symbol": "XAUUSDc", "timeframe": "M5"})
        self.assertEqual(code, 202, res)
        self.assertTrue(res["accepted"])
        self.assertTrue(res["read_only"])
        job = self.wait_ask(res["job_id"])
        self.assertEqual(job["status"], "done", job.get("error"))
        self.assertIn("Nhận định", job["answer"])
        self.assertEqual(job["model"], self.client.complete_calls[0]["model"])
        self.assertEqual(job["latency_ms"], 37)
        self.assertTrue(job["read_only"])
        # Prompt is grounded on the current snapshot
        call = self.client.complete_calls[0]
        self.assertIn("SNAPSHOT", call["user"])
        self.assertIn("Phân tích XAUUSDc bây giờ?", call["user"])
        self.assertIn("XAUUSDc", call["user"])
        self.assertIn("CHỈ BÁO", call["user"])
        self.assertIn("CẤU TRÚC THỊ TRƯỜNG", call["user"])
        self.assertIn("TÀI KHOẢN PAPER", call["user"])
        self.assertIn("RISK LIMITS", call["user"])
        self.assertIn("read-only", call["system"].lower())
        # Saving Q/A to history + endpoint
        hist = self._req("GET", "/api/ask/history?limit=10")
        self.assertTrue(hist["ok"])
        self.assertEqual(hist["items"][0]["question"], "Phân tích XAUUSDc bây giờ?")
        self.assertEqual(hist["items"][0]["answer"], job["answer"])
        # Never trades: no PAPER positions opened, broker never called
        self.assertEqual(len(self.app.paper.state["positions"]), before_positions)
        self.assertEqual(len(self.broker.calls), before_broker_calls)
        self.assertEqual(len(self.client.complete_calls), 1)
        # Rate limit: second immediate ask -> 429
        rl = self._req("POST", "/api/ask", {"question": "Hỏi tiếp", "symbol": "XAUUSDc", "timeframe": "M5"}, expect=429)
        self.assertTrue(rl.get("rate_limited"))
        self.assertGreater(rl.get("retry_after_sec"), 0)
        # After interval elapsed, accepted again
        self.now[0] += 11.0
        ok = self._req("POST", "/api/ask", {"question": "Hỏi lại sau 11s", "symbol": "XAUUSDc", "timeframe": "M5"}, expect=202)
        job2 = self.wait_ask(ok["job_id"])
        self.assertEqual(job2["status"], "done")
        # Validation
        self._req("POST", "/api/ask", {"question": "", "symbol": "XAUUSDc"}, expect=400)
        self._req("POST", "/api/ask", {"question": "x", "symbol": "NOPE", "timeframe": "M5"}, expect=400)
        self._req("GET", "/api/ask/status?job_id=missing", expect=404)
        self._req("GET", "/api/ask/status", expect=400)

    def test_ask_http_202_and_fail_closed_offline(self):
        ok = self._req("POST", "/api/ask", {"question": "Vì sao WAIT?", "symbol": "XAUUSDc", "timeframe": "M5"}, expect=202)
        self.assertTrue(ok["accepted"])
        job = self.wait_ask(ok["job_id"])
        self.assertEqual(job["status"], "done")
        # Offline FCC -> fail-closed error, no answer, no trades
        self.client.healthy = False
        self.now[0] += 20.0
        bad = self.app.ask_async({"question": "Phân tích BTC?", "symbol": "BTCUSDc", "timeframe": "M5"})
        self.assertEqual(bad[0], 202)
        job2 = self.wait_ask(bad[1]["job_id"])
        self.assertEqual(job2["status"], "error")
        self.assertIsNone(job2["answer"])
        self.assertIn("Không thể hỏi AGI", job2["error"])
        self.assertEqual(len(self.app.paper.state["positions"]), 0)
        self.assertEqual(len(self.broker.calls), 0)
        hist = self.app.ask_history(5)
        self.assertFalse(hist["items"][0]["ok"])

    def test_journal_filters_pagination_and_csv(self):
        def verdict(i, sym, action, outcome=None):
            v = {
                "id": f"dec_p3_{i}", "symbol": sym, "timeframe": "M5", "created_at": "2026-12-24T00:00:00+00:00",
                "action": action, "side": action if action in ("BUY", "SELL") else "NONE",
                "entry": 3600.0, "sl": 3595.0, "tp": 3610.0, "lot": 0.01, "risk_pct": 0.2,
                "confidence": 0.8, "uncertainty": 0.2, "regime": "TREND_UP", "abstain": False,
                "rationale": f"lý do {sym} {action}", "summary_vi": f"Tóm tắt {action}",
                "latency_ms": 50, "bar_time": 1, "proposed": {"action": action},
                "votes": {"bull": 0.7}, "council": [], "fcc": {"healthy": True, "model_used": "mock/m1", "latency_ms": 5},
                "risk": {"approved": not outcome is None, "veto": False, "veto_reasons": [], "checks": [], "rr": 2.0},
                "execution": {"note": "test exec"},
            }
            self.app.memory.record_decision(v)
            if outcome:
                self.app.memory.update_decision_outcome(v["id"], {
                    "id": f"pt_{i}", "outcome": outcome, "pnl": 10.0 if outcome == "WIN" else -5.0,
                    "pnl_r": 2.0 if outcome == "WIN" else -1.0, "exit": 3610.0,
                    "exit_reason": "TP_HIT" if outcome == "WIN" else "SL_HIT",
                    "closed_at": "2026-12-24T01:00:00+00:00", "symbol": sym, "side": action, "lot": 0.01,
                })
        verdict(1, "XAUUSDc", "BUY", "WIN")
        verdict(2, "XAUUSDc", "SELL", "LOSS")
        verdict(3, "BTCUSDc", "WAIT", None)
        verdict(4, "BTCUSDc", "BUY", "WIN")
        # unfiltered + pagination
        j = self._req("GET", "/api/journal?limit=2&page=1")
        self.assertEqual(j["total"], 4)
        self.assertEqual(j["pages"], 2)
        self.assertEqual(len(j["decisions"]), 2)
        self.assertEqual(j["decisions"][0]["id"], "dec_p3_4")
        self.assertIn("performance", j)
        self.assertEqual(j["performance"]["decisions"], 4)
        self.assertIn("memory_lessons", j)
        j2 = self._req("GET", "/api/journal?limit=2&page=2")
        self.assertEqual(len(j2["decisions"]), 2)
        self.assertEqual(j2["page"], 2)
        # filters
        by_sym = self._req("GET", "/api/journal?symbol=BTCUSDc")
        self.assertEqual(by_sym["total"], 2)
        self.assertTrue(all(d["symbol"] == "BTCUSDc" for d in by_sym["decisions"]))
        by_action = self._req("GET", "/api/journal?action=WAIT")
        self.assertEqual(by_action["total"], 1)
        self.assertEqual(by_action["decisions"][0]["id"], "dec_p3_3")
        by_out = self._req("GET", "/api/journal?outcome=WIN")
        self.assertEqual(by_out["total"], 2)
        self.assertTrue(all((d.get("outcome") or {}).get("outcome") == "WIN" for d in by_out["decisions"]))
        pending = self._req("GET", "/api/journal?outcome=PENDING")
        self.assertEqual(pending["total"], 1)
        search = self._req("GET", "/api/journal?q=BTCUSDc")
        self.assertEqual(search["total"], 2)
        # outcome linked in decision row
        win_row = next(d for d in by_out["decisions"] if d["id"] == "dec_p3_1")
        self.assertEqual(win_row["outcome"]["outcome"], "WIN")
        self.assertEqual(win_row["outcome"]["exit_reason"], "TP_HIT")
        # CSV export respects filters + headers
        txt, headers = self._req("GET", "/api/journal.csv?outcome=WIN", raw=True)
        self.assertIn("text/csv", headers.get("Content-Type", ""))
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        self.assertTrue(txt.startswith("\ufeff"))
        rows = list(csv.DictReader(io.StringIO(txt.lstrip("\ufeff"))))
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["outcome"] == "WIN" for r in rows))
        self.assertIn("pnl_r", rows[0])
        self.assertIn("rationale", rows[0])
        self.assertTrue(all(r["symbol"] in ("XAUUSDc", "BTCUSDc") for r in rows))
        all_txt, _ = self._req("GET", "/api/journal.csv", raw=True)
        all_rows = list(csv.DictReader(io.StringIO(all_txt.lstrip("\ufeff"))))
        self.assertEqual(len(all_rows), 4)

    def test_stream_sse_once(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/stream?once=1&interval=0.25")
        with _OPENER.open(req, timeout=10) as r:
            self.assertEqual(r.status, 200)
            self.assertIn("text/event-stream", r.headers.get("Content-Type", ""))
            body = r.read().decode("utf-8", errors="replace")
        self.assertIn("event: state", body)
        line = next((ln for ln in body.splitlines() if ln.startswith("data: ")), "")
        self.assertTrue(line)
        payload = json.loads(line[len("data: "):])
        self.assertEqual(payload["type"], "state")
        self.assertTrue(payload["state"]["ok"])
        self.assertIn("watchlist", payload["state"])
        self.assertIn("market", payload["state"])

    def test_safety_live_disabled_and_ask_never_trades(self):
        st = self._req("GET", "/api/state")
        self.assertFalse(st["safety"]["live_execution_enabled"])
        self.assertFalse(st["safety"]["live_session_armed"])
        self.assertTrue(st["safety"]["live_read_only"])
        self.assertEqual(st["mode"], "PAPER")
        for path, body in (("/api/live/order", {"symbol": "XAUUSDc", "side": "BUY", "volume": 0.01, "sl": 3590.0}),
                           ("/api/live/close", {"ticket": 1}), ("/api/live/close_all", {"confirm": True}),
                           ("/api/live/arm", {"confirm_live": True, "confirm_risk": True, "confirm_phrase": "XAC NHAN LIVE"})):
            res = self._req("POST", path, body, expect=403)
            self.assertFalse(res["ok"])
        # Ask never trades and never appends live audit events
        audit_before = len(self.app.live_audit.tail(20))
        code, res = self.app.ask_async({"question": "Nên mua không?", "symbol": "XAUUSDc", "timeframe": "M5"})
        self.assertEqual(code, 202)
        job = self.wait_ask(res["job_id"])
        self.assertEqual(job["status"], "done")
        self.assertEqual(len(self.app.paper.state["positions"]), 0)
        self.assertEqual(len(self.app.paper.state["closed"]), 0)
        self.assertEqual(len(self.broker.calls), 0)
        self.assertEqual(len(self.app.live_audit.tail(20)), audit_before)
        # config file default stays off
        cfg = load_config()
        self.assertFalse(cfg["safety"]["live_execution_enabled"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
