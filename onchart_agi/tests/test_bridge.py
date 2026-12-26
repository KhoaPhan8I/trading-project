"""End-to-end unit tests for the ON-CHART AGI bridge.

Run from repo root:
    python -m unittest discover -s onchart_agi/tests -v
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

from onchart_agi.bridge import council, indicators, risk, schema
from onchart_agi.bridge.config import load_config, resolve_skills_dir
from onchart_agi.bridge.fcc_client import FCCClient, extract_json
from onchart_agi.bridge.memory import MemoryStore
from onchart_agi.bridge.server import make_server
from onchart_agi.bridge.skills_loader import SkillLoader

CFG = load_config()
SKILLS = SkillLoader(resolve_skills_dir(CFG))
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def make_bars(n=120, start=2200.0, step=1.0):
    bars = []
    c = start
    for i in range(n):
        o = c
        c = c + step
        bars.append({
            "t": 1766500000 + i * 300,
            "o": round(o, 2), "h": round(max(o, c) + 0.6, 2),
            "l": round(min(o, c) - 0.4, 2), "c": round(c, 2), "v": 100 + (i % 7) * 10,
        })
    return bars


def make_snapshot(**over):
    snap = {
        "symbol": "XAUUSDc", "timeframe": "M5", "digits": 2, "point": 0.01,
        "market": {"bid": 2320.0, "ask": 2320.2, "spread_points": 20, "point": 0.01, "digits": 2},
        "bars": make_bars(),
        "account": {"balance": 10000.0, "equity": 10000.0, "margin_free": 9000.0, "currency": "USD",
                    "leverage": 500, "tick_value": 1.0, "tick_size": 0.01, "contract_size": 100.0,
                    "lot_min": 0.01, "lot_step": 0.01, "lot_max": 100.0},
        "positions": [],
        "risk": {"daily_loss_pct": 0.0, "spread_points": 20, "open_positions": 0, "trades_today": 0},
        "mode": "PAPER", "request_cycle": True, "bar_time": 1766500000 + 119 * 300,
        "news": "",
    }
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(snap.get(k), dict):
            snap[k] = {**snap[k], **v}
        else:
            snap[k] = v
    return snap


class FakeClient:
    """Deterministic stand-in for FCCClient. Records calls."""

    def __init__(self, healthy=True, stances=None, judge=None, risk_review=None,
                 fail_stage=None, invalid_json_stage=None, latency_ms=12):
        self.healthy = healthy
        self.stances = stances or {"structure": "BULL", "momentum": "BULL", "context": "NEUTRAL"}
        self.judge = judge if judge is not None else {
            "action": "BUY", "side": "BUY", "regime": "TREND_UP", "confidence": 0.72, "uncertainty": 0.25,
            "abstain": False, "entry": 2320.2, "sl": 2317.0, "tp": 2327.0, "risk_pct": 0.4,
            "rationale": "Xu hướng tăng, EMA20>EMA50, hội đồng đồng thuận mua.",
        }
        self.risk_review = risk_review
        self.fail_stage = fail_stage
        self.invalid_json_stage = invalid_json_stage
        self.latency_ms = latency_ms
        self.calls = []

    def health(self):
        return {"healthy": self.healthy, "latency_ms": 3, "error": None if self.healthy else "offline", "model": "fake-model"}

    def _stage(self, system, user):
        if "EXECUTION_PROPOSAL" in user:
            return "risk"
        if "ANALYST_OPINIONS" in user:
            return "judge"
        if "Cấu trúc" in system or "market-structure" in system:
            return "structure"
        if "Động lượng" in system or "momentum-volatility" in system:
            return "momentum"
        if "Bối cảnh" in system or "context-sentiment" in system:
            return "context"
        return "unknown"

    def complete_json(self, models, system, user, max_tokens=700, timeout=None, temperature=0.2):
        stage = self._stage(system, user)
        self.calls.append(stage)
        if self.fail_stage in (stage, "*"):
            return {"ok": False, "data": None, "model_used": "", "latency_ms": self.latency_ms,
                    "attempts": [{"model": models[0] if models else "?", "ok": False, "error": "forced failure"}],
                    "error": "forced failure"}
        if self.invalid_json_stage in (stage, "*"):
            return {"ok": True, "data": {"garbage": True}, "model_used": models[0], "latency_ms": self.latency_ms,
                    "attempts": [{"model": models[0], "ok": True}], "error": None}
        if stage in ("structure", "momentum", "context"):
            stance = self.stances.get(stage, "NEUTRAL")
            data = {"stance": stance, "confidence": 0.7 if stance != "NEUTRAL" else 0.4,
                    "uncertainty": 0.25 if stance != "NEUTRAL" else 0.5,
                    "rationale": f"{stage}: dữ liệu context ủng hộ {stance}",
                    "key_factors": [f"{stage}-factor"]}
        elif stage == "judge":
            data = self.judge
        elif stage == "risk":
            data = self.risk_review or {"veto": False, "reasons": [], "notes": "ổn"}
        else:
            data = {"veto": False, "reasons": [], "notes": ""}
        return {"ok": True, "data": data, "model_used": models[0] if models else "fake-model",
                "latency_ms": self.latency_ms, "attempts": [{"model": models[0] if models else "fake-model", "ok": True}],
                "error": None}


class TempStateMixin:
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="onchart_agi_test_")
        self.cfg = copy.deepcopy(CFG)
        self.cfg["memory"] = {"max_decisions": 5, "max_outcomes": 5, "max_events": 6, "recall_k": 3}
        self.mem = MemoryStore(self.tmp, self.cfg)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
class TestIndicators(unittest.TestCase):
    def test_features_ready_on_uptrend(self):
        f = indicators.compute_features(make_bars(), 0.01, 2)
        self.assertTrue(f["ready"])
        self.assertEqual(f["trend"], "TREND_UP")
        self.assertGreater(f["ema20"], f["ema50"])
        self.assertIsNotNone(f["rsi14"])
        self.assertGreater(f["rsi14"], 70)
        self.assertIsNotNone(f["atr14"])
        self.assertGreater(f["atr14"], 0)
        self.assertEqual(f["bos"], "BULL")

    def test_short_bars_not_ready(self):
        f = indicators.compute_features(make_bars(5), 0.01, 2)
        self.assertFalse(f["ready"])
        self.assertEqual(f["bars_count"], 5)

    def test_downtrend(self):
        f = indicators.compute_features(make_bars(step=-1.0), 0.01, 2)
        self.assertEqual(f["trend"], "TREND_DOWN")
        self.assertLess(f["rsi14"], 30)


class TestSchema(unittest.TestCase):
    def test_validate_analyst_clamps_and_normalizes(self):
        r = schema.validate_analyst({"stance": "bullish", "confidence": 5, "uncertainty": -1,
                                     "rationale": "x" * 900, "key_factors": ["a"] * 20})
        self.assertEqual(r["stance"], "BULL")
        self.assertEqual(r["confidence"], 1.0)
        self.assertEqual(r["uncertainty"], 0.0)
        self.assertEqual(len(r["rationale"]), 400)
        self.assertEqual(len(r["key_factors"]), 5)

    def test_llm_text_is_single_line(self):
        r = schema.validate_analyst({"rationale": "1) buy\n2) hold\t\r\nnext", "key_factors": ["a\nb"]})
        self.assertEqual(r["rationale"], "1) buy 2) hold next")
        self.assertEqual(r["key_factors"], ["a b"])
        self.assertEqual(schema.validate_judge({"action": "WAIT", "rationale": "wait\nnow"})["rationale"], "wait now")

    def test_unknown_stance_neutral(self):
        self.assertEqual(schema.validate_analyst({"stance": "??"})["stance"], "NEUTRAL")

    def test_judge_invalid_action_raises(self):
        with self.assertRaises(schema.SchemaError):
            schema.validate_judge({"action": "YOLO"})
        with self.assertRaises(schema.SchemaError):
            schema.validate_judge("not-an-object")

    def test_judge_side_derived(self):
        j = schema.validate_judge({"action": "BUY", "confidence": 2, "entry": "2320.2"})
        self.assertEqual(j["side"], "BUY")
        self.assertEqual(j["confidence"], 1.0)
        self.assertEqual(j["entry"], 2320.2)

    def test_verdict_schema_rejects_missing(self):
        with self.assertRaises(schema.SchemaError):
            schema.validate_verdict({"action": "WAIT"})


class TestRisk(TempStateMixin, unittest.TestCase):
    def _proposal(self, **over):
        p = schema.validate_judge({
            "action": "BUY", "side": "BUY", "regime": "TREND_UP", "confidence": 0.72,
            "uncertainty": 0.25, "abstain": False, "entry": 2320.2, "sl": 2317.0,
            "tp": 2327.0, "risk_pct": 0.4, "rationale": "test",
        })
        p.update(over)
        return p

    def _eval(self, snap=None, **over):
        snap = snap or make_snapshot()
        f = indicators.compute_features(snap["bars"], 0.01, 2)
        votes_override = over.pop("votes", None)
        p = self._proposal(**over)
        if votes_override is not None:
            votes = votes_override
        elif p["action"] == "SELL":
            votes = {"bull": 0.0, "bear": 0.7, "neutral": 0.3, "bull_count": 0, "bear_count": 1, "neutral_count": 1}
        else:
            votes = {"bull": 0.7, "bear": 0.0, "neutral": 0.3, "bull_count": 1, "bear_count": 0, "neutral_count": 1}
        rep = risk.evaluate_risk(p, snap, f, CFG["risk"], votes=votes)
        return p, rep, f

    def test_approved_buy_has_valid_levels_and_lot(self):
        p, rep, f = self._eval()
        self.assertTrue(rep["approved"], rep["veto_reasons"])
        self.assertFalse(rep["veto"])
        self.assertEqual(p["action"], "BUY")
        self.assertLess(p["sl"], p["entry"])
        self.assertGreater(p["tp"], p["entry"])
        self.assertGreater(p["lot"], 0)
        self.assertLessEqual(rep["risk_pct"], CFG["risk"]["max_risk_pct"])
        self.assertLessEqual(rep["effective_risk_pct"], CFG["risk"]["hard_max_risk_pct"])
        self.assertGreaterEqual(rep["rr"], CFG["risk"]["min_rr"] - 1e-9)
        # sl clamped into ATR bounds
        atr = f["atr14"]
        dist = p["entry"] - p["sl"]
        self.assertGreaterEqual(dist, CFG["risk"]["min_sl_atr"] * atr - 1e-6)
        self.assertLessEqual(dist, CFG["risk"]["max_sl_atr"] * atr + 1e-6)

    def test_daily_loss_stop_vetoes_entry(self):
        snap = make_snapshot(risk={"daily_loss_pct": 3.5})
        p, rep, _ = self._eval(snap)
        self.assertTrue(rep["veto"])
        self.assertTrue(any("daily_loss_stop" in r for r in rep["veto_reasons"]))
        self.assertEqual(p["action"], "WAIT")
        self.assertEqual(p["original_action"], "BUY")
        self.assertEqual(p["lot"], 0.0)

    def test_spread_filter_vetoes_entry(self):
        snap = make_snapshot(market={"spread_points": 99})
        p, rep, _ = self._eval(snap)
        self.assertTrue(rep["veto"])
        self.assertTrue(any("spread_filter" in r for r in rep["veto_reasons"]))

    def test_max_positions_vetoes_entry(self):
        snap = make_snapshot(positions=[{"ticket": 1, "side": "BUY", "volume": 0.01}], risk={"open_positions": 2})
        p, rep, _ = self._eval(snap)
        self.assertTrue(rep["veto"])
        self.assertTrue(any("max_positions" in r for r in rep["veto_reasons"]))

    def test_low_confidence_and_high_uncertainty(self):
        p, rep, _ = self._eval(confidence=0.3)
        self.assertTrue(rep["veto"])
        self.assertTrue(any("low_confidence" in r for r in rep["veto_reasons"]))
        p, rep, _ = self._eval(uncertainty=0.9)
        self.assertTrue(rep["veto"])
        self.assertTrue(any("high_uncertainty" in r for r in rep["veto_reasons"]))

    def test_council_conflict_and_opposes(self):
        snap = make_snapshot()
        f = indicators.compute_features(snap["bars"], 0.01, 2)
        p = self._proposal()
        rep = risk.evaluate_risk(p, snap, f, CFG["risk"],
                                 votes={"bull": 0.45, "bear": 0.40, "neutral": 0.15})
        self.assertTrue(rep["veto"])
        self.assertTrue(any("council_conflict" in r for r in rep["veto_reasons"]))
        p = self._proposal()
        rep = risk.evaluate_risk(p, snap, f, CFG["risk"],
                                 votes={"bull": 0.10, "bear": 0.70, "neutral": 0.20})
        self.assertTrue(any("council_opposes" in r for r in rep["veto_reasons"]))

    def test_risk_pct_clamped_and_hard_cap_veto(self):
        p, rep, _ = self._eval(risk_pct=0.9)
        self.assertIn("risk_pct_clamped_to_max", rep["caps_applied"])
        self.assertLessEqual(p["risk_pct"], CFG["risk"]["max_risk_pct"])
        p, rep, _ = self._eval(risk_pct=5.0)
        self.assertTrue(rep["veto"])
        self.assertTrue(any("risk_above_hard_cap" in r for r in rep["veto_reasons"]))

    def test_sl_tp_geometry_fixed(self):
        # BUY with SL above entry and TP below entry must be repaired, not accepted as-is
        p, rep, f = self._eval(sl=2400.0, tp=2300.0, entry=2320.2)
        self.assertFalse(rep["veto"], rep["veto_reasons"])
        self.assertLess(p["sl"], p["entry"])
        self.assertGreater(p["tp"], p["entry"])
        self.assertTrue(any(c in rep["caps_applied"] for c in ("sl_orientation_fixed", "tp_defaulted_to_rr", "tp_rr_clamped")))
        # SELL geometry
        p, rep, _ = self._eval(action="SELL", side="SELL", sl=2400.0, tp=2300.0)
        self.assertEqual(p["action"], "SELL")
        self.assertGreater(p["sl"], p["entry"])
        self.assertLess(p["tp"], p["entry"])

    def test_abstain_vetoes_entry(self):
        p, rep, _ = self._eval(abstain=True)
        self.assertTrue(rep["veto"])
        self.assertTrue(any("abstain" in r for r in rep["veto_reasons"]))

    def test_close_and_hold_always_allowed_even_when_gates_tripped(self):
        snap = make_snapshot(risk={"daily_loss_pct": 9.0, "open_positions": 5}, market={"spread_points": 500})
        f = indicators.compute_features(snap["bars"], 0.01, 2)
        for action in ("CLOSE", "HOLD", "WAIT"):
            p = {"action": action, "side": "NONE", "entry": 0.0, "sl": 0.0, "tp": 0.0, "risk_pct": 0.0,
                 "confidence": 0.9, "uncertainty": 0.1, "abstain": False}
            rep = risk.evaluate_risk(p, snap, f, CFG["risk"], votes=None)
            self.assertTrue(rep["approved"], action)
            self.assertFalse(rep["veto"], action)
            self.assertEqual(p["action"], action)

    def test_lot_sizing_math(self):
        snap = make_snapshot(account={"equity": 10000.0, "tick_value": 1.0, "tick_size": 0.01, "contract_size": 100.0,
                                      "lot_min": 0.01, "lot_step": 0.01, "lot_max": 100.0})
        sizing = risk.calc_lot(10000.0, 0.5, 2.0, snap, CFG["risk"])
        # loss per lot = 2.0 * (1.0/0.01) = 200; risk amount = 50 -> 0.25 lots
        self.assertTrue(sizing["viable"])
        self.assertAlmostEqual(sizing["lot"], 0.25, places=6)
        self.assertAlmostEqual(sizing["effective_risk_pct"], 0.5, places=4)

    def test_lot_min_fallback_and_hard_cap(self):
        snap = make_snapshot(account={"equity": 500.0, "tick_value": 1.0, "tick_size": 0.01, "contract_size": 100.0,
                                      "lot_min": 0.01, "lot_step": 0.01, "lot_max": 100.0})
        # risk 0.5% of 500 = $2.5; loss per lot with SL 2.0 = 200 -> raw 0.0125 -> 0.01 lots (risk $2 = 0.4%)
        sizing = risk.calc_lot(500.0, 0.5, 2.0, snap, CFG["risk"])
        self.assertTrue(sizing["viable"])
        self.assertEqual(sizing["lot"], 0.01)
        # risk 0.05% of 500 = $0.25 -> raw 0.00125 -> clamps to min lot 0.01 which risks $2 = 0.4% <= 1% hard cap
        sizing = risk.calc_lot(500.0, 0.05, 2.0, snap, CFG["risk"])
        self.assertTrue(sizing["viable"])
        self.assertEqual(sizing["lot"], 0.01)
        # hard cap too low for min lot: risk with min lot = 200/500 = 40% > 1% -> not viable
        sizing = risk.calc_lot(500.0, 0.05, 200.0, snap, CFG["risk"])
        self.assertFalse(sizing["viable"])
        self.assertEqual(sizing["reason"], "min_lot_exceeds_hard_risk_cap")

    def test_lot_capped_at_max(self):
        snap = make_snapshot(account={"equity": 10_000_000.0, "tick_value": 1.0, "tick_size": 0.01,
                                      "contract_size": 100.0, "lot_min": 0.01, "lot_step": 0.01, "lot_max": 1000.0})
        sizing = risk.calc_lot(10_000_000.0, 1.0, 2.0, snap, CFG["risk"])
        self.assertTrue(sizing["viable"])
        self.assertLessEqual(sizing["lot"], CFG["risk"]["max_lot"])
        self.assertEqual(sizing["lot"], CFG["risk"]["max_lot"])


class TestCouncil(TempStateMixin, unittest.TestCase):
    def _run(self, client, snap=None, mem=None):
        return council.run_council(snap or make_snapshot(), self.cfg, client, SKILLS, mem or self.mem)

    def test_council_buy_verdict_valid_and_recorded(self):
        client = FakeClient()
        v = self._run(client)
        schema.validate_verdict(v)
        self.assertEqual(v["action"], "BUY")
        self.assertEqual(v["side"], "BUY")
        self.assertFalse(v["risk"]["veto"])
        self.assertGreater(v["lot"], 0)
        self.assertEqual(v["votes"]["bull"], round(1.4 / 1.8, 4))
        self.assertEqual(len(v["council"]), 3)
        self.assertTrue(all(c["ok"] for c in v["council"]))
        self.assertIn("BUY", v["summary_vi"])
        self.assertEqual(client.calls.count("structure"), 1)
        self.assertEqual(client.calls.count("judge"), 1)
        self.assertEqual(client.calls.count("risk"), 1)
        self.assertEqual(self.mem.stats()["decisions"], 1)
        self.assertTrue(any("HỘI ĐỒNG" in e["text"] for e in self.mem.recent_feed(5)))

    def test_council_risk_veto_from_spread(self):
        snap = make_snapshot(market={"spread_points": 200})
        v = self._run(FakeClient(), snap)
        schema.validate_verdict(v)
        self.assertEqual(v["action"], "WAIT")
        self.assertTrue(v["risk"]["veto"])
        self.assertTrue(v["abstain"])
        self.assertEqual(v["lot"], 0.0)
        self.assertEqual(v["proposed"]["action"], "BUY")
        self.assertTrue(any("spread_filter" in r for r in v["risk"]["veto_reasons"]))
        self.assertIn("RISK VETO", v["rationale"])
        self.assertTrue(any(e["level"] == "warn" and "VETO" in e["text"] for e in self.mem.recent_feed(5)))

    def test_council_llm_risk_veto(self):
        client = FakeClient(risk_review={"veto": True, "reasons": ["biến động bất thường"], "notes": "thận trọng"})
        v = self._run(client)
        self.assertEqual(v["action"], "WAIT")
        self.assertTrue(v["risk"]["llm_veto"])
        self.assertTrue(any("risk_manager_llm" in r for r in v["risk"]["veto_reasons"]))

    def test_council_llm_risk_cannot_clear_deterministic_veto(self):
        client = FakeClient(risk_review={"veto": False, "reasons": [], "notes": "ok"})
        snap = make_snapshot(risk={"daily_loss_pct": 5.0})
        v = self._run(client, snap)
        self.assertEqual(v["action"], "WAIT")
        self.assertTrue(v["risk"]["veto"])
        # LLM risk review skipped when deterministic veto already fired
        self.assertNotIn("risk", client.calls)

    def test_council_fcc_offline_fallback_wait(self):
        client = FakeClient(healthy=False)
        v = self._run(client)
        schema.validate_verdict(v)
        self.assertEqual(v["action"], "WAIT")
        self.assertTrue(v["abstain"])
        self.assertEqual(v["lot"], 0.0)
        self.assertFalse(v["fcc"]["healthy"])
        self.assertIn("FCC OFFLINE", v["rationale"])
        self.assertEqual(client.calls, [])
        self.assertTrue(any(e["level"] == "error" and "FCC OFFLINE" in e["text"] for e in self.mem.recent_feed(5)))

    def test_council_all_analysts_fail_fallback_wait(self):
        client = FakeClient(fail_stage="*")
        v = self._run(client)
        self.assertEqual(v["action"], "WAIT")
        self.assertTrue(v["risk"]["veto"])
        self.assertIn("WAIT", v["summary_vi"])

    def test_council_judge_garbage_fallback_wait(self):
        client = FakeClient(invalid_json_stage="judge")
        v = self._run(client)
        self.assertEqual(v["action"], "WAIT")
        self.assertTrue(v["abstain"])
        self.assertIn("Execution Trader", v["rationale"])
        # analysts produced votes which are preserved (2 BULL + 1 NEUTRAL)
        self.assertEqual(v["votes"]["bull_count"], 2)
        self.assertEqual(v["votes"]["neutral_count"], 1)

    def test_council_bearish_sell(self):
        client = FakeClient(stances={"structure": "BEAR", "momentum": "BEAR", "context": "NEUTRAL"},
                            judge={"action": "SELL", "side": "SELL", "regime": "TREND_DOWN", "confidence": 0.7,
                                   "uncertainty": 0.3, "abstain": False, "entry": 2320.0, "sl": 2323.5,
                                   "tp": 2313.0, "risk_pct": 0.4, "rationale": "Cấu trúc giảm."})
        v = self._run(client)
        self.assertEqual(v["action"], "SELL")
        self.assertGreater(v["sl"], v["entry"])
        self.assertLess(v["tp"], v["entry"])
        self.assertGreater(v["lot"], 0)

    def test_council_judge_wait_abstains(self):
        client = FakeClient(stances={"structure": "NEUTRAL", "momentum": "NEUTRAL", "context": "NEUTRAL"},
                            judge={"action": "WAIT", "side": "NONE", "regime": "RANGE", "confidence": 0.3,
                                   "uncertainty": 0.7, "abstain": True, "entry": 0, "sl": 0, "tp": 0,
                                   "risk_pct": 0, "rationale": "Thị trường nhiễu, đứng ngoài."})
        v = self._run(client)
        self.assertEqual(v["action"], "WAIT")
        self.assertTrue(v["abstain"])
        self.assertEqual(v["lot"], 0.0)
        self.assertFalse(v["risk"]["veto"])

    def test_council_close_allowed_despite_daily_loss_stop(self):
        snap = make_snapshot(risk={"daily_loss_pct": 8.0},
                             positions=[{"ticket": 5, "side": "BUY", "volume": 0.1, "open": 2330.0}])
        client = FakeClient(stances={"structure": "BEAR", "momentum": "BEAR", "context": "BEAR"},
                            judge={"action": "CLOSE", "side": "NONE", "regime": "TREND_DOWN", "confidence": 0.8,
                                   "uncertainty": 0.2, "abstain": False, "entry": 0, "sl": 0, "tp": 0,
                                   "risk_pct": 0, "rationale": "Đảo chiều, đóng vị thế."})
        v = self._run(client, snap)
        self.assertEqual(v["action"], "CLOSE")
        self.assertFalse(v["risk"]["veto"])

    def test_memory_lessons_injected_into_analyst_prompt(self):
        self.mem.record_outcome({"symbol": "XAUUSDc", "side": "BUY", "action": "BUY", "regime": "TREND_UP",
                                 "outcome": "LOSS", "pnl_r": -1.0, "exit_reason": "SL", "note": "spread rộng"})
        captured = {}

        class CaptureClient(FakeClient):
            def complete_json(self, models, system, user, max_tokens=700, timeout=None, temperature=0.2):
                stage = self._stage(system, user)
                if stage == "structure":
                    captured["user"] = user
                return super().complete_json(models, system, user, max_tokens, timeout, temperature)

        self._run(CaptureClient())
        self.assertIn("MEMORY_LESSONS", captured["user"])
        self.assertIn("spread rộng", captured["user"])


class TestMemory(TempStateMixin, unittest.TestCase):
    def test_outcomes_bounded_and_recall_ranked(self):
        for i in range(8):
            self.mem.record_outcome({"symbol": "XAUUSDc" if i % 2 == 0 else "EURUSD", "side": "BUY",
                                     "regime": "TREND_UP", "outcome": "WIN" if i % 2 else "LOSS",
                                     "pnl_r": 1.5 if i % 2 else -1.0, "exit_reason": "TP" if i % 2 else "SL"})
        stats = self.mem.stats()
        self.assertEqual(stats["outcomes"], 5)  # bounded to max_outcomes=5
        self.assertEqual(stats["wins"] + stats["losses"], 5)
        recalled = self.mem.recall("XAUUSDc", "BUY", "TREND_UP", k=3)
        self.assertEqual(len(recalled), 3)
        self.assertTrue(all("lesson" in r for r in recalled))
        self.assertGreaterEqual(recalled[0]["similarity"], recalled[-1]["similarity"])
        # outcomes file trimmed on disk too
        with open(self.mem.outcomes_path, "r", encoding="utf-8") as fh:
            lines = [ln for ln in fh.read().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 5)

    def test_events_bounded_and_feed_filtered(self):
        for i in range(10):
            self.mem.record_event("info", f"evt-{i}", symbol="XAUUSDc" if i % 2 == 0 else "EURUSD")
        self.assertEqual(len(self.mem.recent_feed(100)), 6)
        xau = self.mem.recent_feed(100, symbol="XAUUSDc")
        self.assertTrue(all(e["symbol"] in ("XAUUSDc", "") for e in xau))
        self.assertEqual(len(xau), 3)

    def test_day_state_persists_daily_loss(self):
        day1 = self.mem.update_day_state("XAUUSDc", 10000.0, now=1766500000)
        self.assertEqual(day1["daily_loss_pct"], 0.0)
        day2 = self.mem.update_day_state("XAUUSDc", 9700.0, now=1766500100)
        self.assertAlmostEqual(day2["daily_loss_pct"], 3.0, places=3)
        self.assertAlmostEqual(day2["peak_equity"], 10000.0, places=2)
        # reload from disk
        mem2 = MemoryStore(self.tmp, self.cfg)
        day3 = mem2.update_day_state("XAUUSDc", 9700.0, now=1766500200)
        self.assertAlmostEqual(day3["daily_loss_pct"], 3.0, places=3)

    def test_derive_lesson(self):
        from onchart_agi.bridge.memory import derive_lesson
        lesson = derive_lesson({"action": "BUY", "side": "BUY", "outcome": "WIN", "pnl_r": 2.1, "exit_reason": "TP"})
        self.assertIn("thắng", lesson)
        self.assertIn("+2.10R", lesson)


class TestFCCClient(unittest.TestCase):
    def test_extract_json_variants(self):
        self.assertEqual(extract_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(extract_json('prefix {"a": {"b": "}"}} suffix'), {"a": {"b": "}"}})
        self.assertIsNone(extract_json("no json here"))
        self.assertIsNone(extract_json('{"broken": '))

    def test_offline_health_fast_false(self):
        client = FCCClient(base_url="http://127.0.0.1:1", api_key="test", health_timeout=1.0, request_timeout=1.0)
        h = client.health()
        self.assertFalse(h["healthy"])
        res = client.complete_json(["m1", "m2"], "sys", "user", timeout=1.0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["model_used"], "")
        self.assertTrue(all(not a["ok"] for a in res["attempts"]))

    def test_circuit_breaker_trips_for_cooldown(self):
        class DeadClient(FCCClient):
            def complete(self, *a, **k):
                raise __import__("onchart_agi.bridge.fcc_client", fromlist=["FCCError"]).FCCError("HTTP 429: rate limit")

        c = DeadClient("http://127.0.0.1:1", cooldown_sec=60)
        r1 = c.complete_json(["m1", "m2"], "s", "u", timeout=0.1)
        self.assertFalse(r1["ok"])
        r2 = c.complete_json(["m1", "m2"], "s", "u", timeout=0.1)
        self.assertFalse(r2["ok"])
        self.assertTrue(all(a["error"] == "circuit_open" for a in r2["attempts"]))


class TestSkillsAndConfig(unittest.TestCase):
    def test_five_skills_load(self):
        names = set(SKILLS.names())
        for expected in ("market-structure", "momentum-volatility", "context-sentiment", "risk-manager", "execution-trader"):
            self.assertIn(expected, names)
            body = SKILLS.body(expected)
            self.assertGreater(len(body), 200)
            self.assertTrue(SKILLS.description(expected))
        self.assertIn("JSON", SKILLS.body("execution-trader"))

    def test_config_env_override(self):
        cfg = load_config(overrides={"risk": {"max_risk_pct": 0.25}})
        self.assertEqual(cfg["risk"]["max_risk_pct"], 0.25)
        self.assertEqual(cfg["risk"]["hard_max_risk_pct"], 1.0)  # deep merge keeps other keys


class TestServerIntegration(TempStateMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.client = FakeClient()
        self.httpd, self.app = make_server(self.cfg, state_dir=self.tmp, port=0, client=self.client)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        self.app.shutdown()
        super().tearDown()

    def _req(self, method, path, body=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with _OPENER.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            payload = json.loads(exc.read().decode("utf-8"))
            exc.close()
            return exc.code, payload

    def _wait_decision(self, symbol="XAUUSDc", tf="M5", timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            code, poll = self._req("GET", f"/api/v1/poll?symbol={symbol}&tf={tf}")
            self.assertEqual(code, 200)
            if poll.get("decision") and not poll.get("running"):
                return poll
            time.sleep(0.05)
        self.fail("decision did not arrive in time")

    def test_health(self):
        code, h = self._req("GET", "/health")
        self.assertEqual(code, 200)
        self.assertTrue(h["ok"])
        self.assertEqual(h["service"], "onchart-agi-bridge")
        self.assertTrue(h["fcc"]["healthy"])
        self.assertIn("market-structure", h["skills"])

    def test_full_cycle_context_poll_outcome_feed(self):
        code, resp = self._req("POST", "/api/v1/context", make_snapshot())
        self.assertIn(code, (200, 202))
        self.assertTrue(resp["accepted"])
        poll = self._wait_decision()
        d = poll["decision"]
        schema.validate_verdict(d)
        self.assertEqual(d["action"], "BUY")
        self.assertGreater(poll["seq"], 0)
        self.assertTrue(poll["fcc"]["healthy"])
        self.assertEqual(poll["memory"]["decisions"], 1)
        self.assertGreater(len(poll["feed"]), 0)

        # dedup while running (dedup or already done is acceptable — just no crash)
        code, resp2 = self._req("POST", "/api/v1/context", make_snapshot())
        self.assertIn(code, (200, 202))
        self._wait_decision()

        code, out = self._req("POST", "/api/v1/outcome", {
            "decision_id": d["id"], "symbol": "XAUUSDc", "action": "BUY", "side": "BUY",
            "regime": "TREND_UP", "entry": d["entry"], "exit": d["tp"], "lot": d["lot"],
            "pnl": 12.0, "pnl_r": 2.0, "outcome": "WIN", "exit_reason": "TP",
        })
        self.assertEqual(code, 200)
        self.assertTrue(out["ok"])
        self.assertEqual(out["memory"]["wins"], 1)
        self.assertIn("lesson", out["recorded"])

        code, ev = self._req("POST", "/api/v1/event", {"level": "info", "text": "Test event", "symbol": "XAUUSDc"})
        self.assertEqual(code, 200)
        poll2 = self._wait_decision()
        texts = [e["text"] for e in poll2["feed"]]
        self.assertTrue(any("Test event" in t for t in texts))
        self.assertTrue(any("KẾT QUẢ" in t for t in texts))
        self.assertFalse(any("Test event" in t for t in []))
        # symbol filter on feed
        code, fd = self._req("GET", "/api/v1/feed?symbol=EURUSD&limit=5")
        self.assertEqual(code, 200)
        self.assertTrue(all(e.get("symbol") in ("EURUSD", "") for e in fd["feed"]))

    def test_context_validation_errors(self):
        code, r = self._req("POST", "/api/v1/context", {"timeframe": "M5"})
        self.assertEqual(code, 400)
        self.assertFalse(r["ok"])
        code, r = self._req("POST", "/api/v1/context", {"symbol": "XAUUSDc", "bars": []})
        self.assertEqual(code, 400)
        code, r = self._req("GET", "/api/v1/nope")
        self.assertEqual(code, 404)
        code, r = self._req("POST", "/api/v1/event", {"text": ""})
        self.assertEqual(code, 400)

    def test_offline_fcc_poll_returns_wait(self):
        self.app.client = FakeClient(healthy=False)
        code, _ = self._req("POST", "/api/v1/context", make_snapshot())
        self.assertIn(code, (200, 202))
        poll = self._wait_decision()
        self.assertEqual(poll["decision"]["action"], "WAIT")
        self.assertFalse(poll["fcc"]["healthy"])
        self.assertTrue(poll["decision"]["abstain"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
