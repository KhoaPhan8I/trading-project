"""Unit tests for SuperChart AGI v3: XAUUSDc x10 upgrade, Kilo council fix,
quant gold confluence/fallback, flip guard, BE+ATR trailing SL, dynamic compounding,
x10 target auto-lock, and shared-account magic isolation.
"""
from __future__ import annotations

import copy
import io
import json
import math
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from trading_web import evolution, live_auto, mt5_trade, quant_gold  # noqa: E402
from trading_web.app import TradingWebApp, load_config  # noqa: E402
from trading_web.live_broker import evaluate_live_order  # noqa: E402
from trading_web.onchart_bridge import council, fcc_client, indicators, risk  # noqa: E402
from trading_web.onchart_bridge.memory import MemoryStore  # noqa: E402
from trading_web.tests.test_phase2 import Phase2FCC  # noqa: E402
from trading_web.tests.test_phase4 import LiveAutoBase, LiveAutoMockBroker, MAGIC  # noqa: E402
from trading_web.tests.test_trading_web import FakeExisting  # noqa: E402


def _trend_bars(direction: str = "UP", n: int = 120, start_price: float = 3600.0, t0: int = 1790000000):
    """Deterministic strong trend bars with realistic pullbacks (ADX >= 22, RSI in 50..70 / 30..50, BOS, impulse)."""
    sign = 1.0 if direction.upper() == "UP" else -1.0
    # 6-bar push/pullback pattern gives steady trend with healthy RSI (~60 UP / ~40 DOWN)
    pattern = [2.0, -1.3, 1.6, -1.2, 1.8, -1.1]
    bars = []
    px = start_price
    for i in range(n):
        if i == n - 1:
            delta = sign * 2.2
        else:
            delta = sign * pattern[i % len(pattern)]
        o = px
        c = o + delta
        h = max(o, c) + 0.6
        l = min(o, c) - 0.6
        bars.append({
            "t": t0 + i * 300,
            "o": round(o, 3),
            "h": round(h, 3),
            "l": round(l, 3),
            "c": round(c, 3),
            "v": 1000.0 + i * 5.0,
        })
        px = c
    return bars


def _range_bars(n: int = 120, center: float = 3600.0, t0: int = 1790000000):
    """Deterministic choppy range bars (ADX14 < 18)."""
    bars = []
    px = center
    for i in range(n):
        osc = math.sin(i * 0.9) * 3.0 + (0.9 if i % 2 == 0 else -0.9)
        o = px
        c = center + osc * 0.45
        h = max(o, c) + 1.8
        l = min(o, c) - 1.8
        bars.append({
            "t": t0 + i * 300,
            "o": round(o, 3),
            "h": round(h, 3),
            "l": round(l, 3),
            "c": round(c, 3),
            "v": 800.0,
        })
        px = c
    return bars


class _AllFailFCC:
    def health(self):
        return {"healthy": True, "latency_ms": 5, "error": None, "model": ""}

    def complete_json(self, models, system, user, max_tokens=1600, timeout=None, temperature=0.2):
        return {
            "ok": False, "data": None, "model_used": "", "latency_ms": 10,
            "attempts": [{"model": m, "ok": False, "error": "timeout"} for m in (models or [])],
            "error": "timeout",
        }


class _CustomVerdictFCC(Phase2FCC):
    def __init__(self, action="BUY", confidence=0.80, uncertainty=0.20):
        super().__init__(scenario="buy_approve", healthy=True)
        self.v_action = action
        self.v_conf = confidence
        self.v_unc = uncertainty

    def complete_json(self, models, system, user, max_tokens=1600, timeout=None, temperature=0.2):
        if "Execution Trader" in system or "execution-trader" in system.lower():
            act = self.v_action
            sl = 3592.0 if act == "BUY" else (3608.0 if act == "SELL" else 0.0)
            tp = 3622.0 if act == "BUY" else (3578.0 if act == "SELL" else 0.0)
            entry = 3600.2 if act == "BUY" else (3600.0 if act == "SELL" else 0.0)
            return {
                "ok": True,
                "data": {
                    "action": act,
                    "side": act if act in ("BUY", "SELL") else "NONE",
                    "regime": "TREND_UP" if act == "BUY" else ("TREND_DOWN" if act == "SELL" else "RANGE"),
                    "confidence": self.v_conf,
                    "uncertainty": self.v_unc,
                    "abstain": act in ("WAIT",),
                    "entry": entry, "sl": sl, "tp": tp, "risk_pct": 0.5,
                    "rationale": f"custom {act}",
                },
                "model_used": "anthropic/kilo/kilo-auto/free",
                "latency_ms": 5,
                "attempts": [{"model": "anthropic/kilo/kilo-auto/free", "ok": True}],
                "error": None,
            }
        if "Chuyên gia Cấu trúc" in system or "Động lượng" in system or "Bối cảnh" in system:
            stance = "BULL" if self.v_action == "BUY" else ("BEAR" if self.v_action == "SELL" else "NEUTRAL")
            return {
                "ok": True,
                "data": {
                    "stance": stance, "confidence": self.v_conf, "uncertainty": self.v_unc,
                    "rationale": f"mock {stance}", "key_factors": ["trend"],
                },
                "model_used": "anthropic/kilo/kilo-auto/free",
                "latency_ms": 4,
                "attempts": [{"model": "anthropic/kilo/kilo-auto/free", "ok": True}],
                "error": None,
            }
        return super().complete_json(models, system, user, max_tokens=max_tokens, timeout=timeout, temperature=temperature)


class _TrailingMockBroker(LiveAutoMockBroker):
    def __init__(self, equity=1000.0, balance=1000.0):
        super().__init__(equity=equity, balance=balance)
        self.modify_calls = []
        self.fail_modify = False

    def modify_position_sltp(self, ticket: int, *, sl: float, tp: float, symbol: str = "", magic: int = 0):
        self.calls.append({
            "method": "modify_position_sltp", "ticket": ticket, "sl": sl, "tp": tp,
            "symbol": symbol, "magic": magic,
        })
        self.modify_calls.append({"ticket": ticket, "sl": sl, "tp": tp, "symbol": symbol, "magic": magic})
        if self.fail_modify:
            return {"ok": False, "error": "mock modify fail"}
        for p in self.positions_list:
            if int(p.get("ticket") or 0) == int(ticket):
                if magic and int(p.get("magic") or 0) != int(magic):
                    return {"ok": False, "error": "magic_mismatch"}
                if symbol and str(p.get("symbol") or "") != symbol:
                    return {"ok": False, "error": "symbol_mismatch"}
                p["sl"] = sl
                p["tp"] = tp
                return {"ok": True, "ticket": ticket, "sl": sl, "tp": tp, "retcode": 10009}
        return {"ok": False, "error": "position_not_found"}


class _SkillStub:
    def body(self, name):
        return f"skill:{name}"


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class KiloJsonExtractionTests(unittest.TestCase):
    def test_extract_json_strips_think_fences_and_preamble_prefers_expected_keys(self):
        raw = (
            "<think>Let me weigh {not json} and maybe {\"note\": \"draft\"} first.\n"
            "Wait: {\"stance\": \"BEAR\", \"confidence\": 0.4} is old.\n</think>\n"
            "Analysis preamble with stray {foo: bar} brace and scratch {\"note\": \"ignore\"}.\n"
            "```json\n"
            "{\"stance\": \"BULL\", \"confidence\": 0.81, \"uncertainty\": 0.19, \"rationale\": \"EMA up\", \"key_factors\": [\"bos\"]}\n"
            "```\n"
            "Trailing footnote: {\"meta\": 1}"
        )
        obj = fcc_client.extract_json(raw)
        self.assertIsNotNone(obj)
        self.assertEqual(obj["stance"], "BULL")
        self.assertAlmostEqual(obj["confidence"], 0.81)

    def test_extract_json_prefers_last_matching_action_dict(self):
        raw = (
            "Draft: {\"action\": \"WAIT\", \"confidence\": 0.2}\n"
            "Final: {\"action\": \"BUY\", \"side\": \"BUY\", \"confidence\": 0.77, \"uncertainty\": 0.23}"
        )
        obj = fcc_client.extract_json(raw)
        self.assertEqual(obj["action"], "BUY")
        self.assertAlmostEqual(obj["confidence"], 0.77)

    def test_complete_ignores_anthropic_thinking_blocks_and_uses_1600_default(self):
        c = fcc_client.FCCClient(base_url="http://127.0.0.1:9", api_key="test")
        captured = {}

        def fake_open(req, timeout=20.0):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResponse({
                "content": [
                    {"type": "thinking", "thinking": "{\"stance\": \"BEAR\", \"confidence\": 0.99}"},
                    {"type": "text", "text": "{\"stance\": \"BULL\", \"confidence\": 0.74, \"uncertainty\": 0.26}"},
                ]
            })

        with mock.patch("trading_web.onchart_bridge.fcc_client._OPENER.open", side_effect=fake_open):
            res = c.complete_json(["anthropic/kilo/kilo-auto/free"], "sys", "usr")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["stance"], "BULL")
        self.assertEqual(captured["body"]["max_tokens"], 1600)
        self.assertEqual(c.request_timeout, 20.0)
        self.assertEqual(c.cooldown_sec, 15.0)


class QuantGoldConfluenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tw_x10_q_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _snapshot(self, bars, spread=200.0):
        last_c = bars[-1]["c"]
        return {
            "symbol": "XAUUSDc", "timeframe": "M5", "mode": "PAPER",
            "point": 0.001, "digits": 3,
            "market": {"bid": last_c, "ask": round(last_c + spread * 0.001, 3),
                       "spread_points": spread, "point": 0.001, "digits": 3},
            "account": {"equity": 1000.0, "balance": 1000.0, "currency": "USC",
                        "tick_size": 0.001, "tick_value": 0.1, "contract_size": 1.0,
                        "lot_min": 0.01, "lot_step": 0.01, "lot_max": 50.0},
            "symbol_info": {"tick_size": 0.001, "tick_value": 0.1, "contract_size": 1.0,
                            "lot_min": 0.01, "lot_step": 0.01, "lot_max": 50.0},
            "bars": bars,
            "positions": [],
            "risk": {"daily_loss_pct": 0.0, "open_positions": 0, "trades_today": 0, "spread_points": spread},
            "bar_time": bars[-1]["t"],
        }

    def test_trending_buy_and_sell_pass_and_range_blocks(self):
        rcfg = load_config(profile="xauusd_x10_live")["risk"]
        buy_bars = _trend_bars("UP")
        buy_snap = self._snapshot(buy_bars)
        q_buy = quant_gold.evaluate_quant_gold(buy_snap, None, rcfg)
        self.assertEqual(q_buy["action"], "BUY", q_buy)
        self.assertTrue(q_buy["qualified"], q_buy)
        self.assertGreaterEqual(q_buy["adx14"], 22.0)
        self.assertGreaterEqual(q_buy["confidence"], 0.65)
        self.assertLessEqual(q_buy["uncertainty"], 0.35)
        self.assertGreaterEqual(q_buy["rr"], 2.2)

        sell_bars = _trend_bars("DOWN")
        sell_snap = self._snapshot(sell_bars)
        q_sell = quant_gold.evaluate_quant_gold(sell_snap, None, rcfg)
        self.assertEqual(q_sell["action"], "SELL", q_sell)
        self.assertTrue(q_sell["qualified"], q_sell)
        self.assertGreaterEqual(q_sell["adx14"], 22.0)
        self.assertGreaterEqual(q_sell["rr"], 2.2)

        range_bars = _range_bars()
        range_snap = self._snapshot(range_bars)
        q_rng = quant_gold.evaluate_quant_gold(range_snap, None, rcfg)
        self.assertEqual(q_rng["action"], "WAIT", q_rng)
        self.assertFalse(q_rng["qualified"], q_rng)
        self.assertTrue(q_rng["chop_blocked"], q_rng)
        self.assertLess(q_rng["adx14"], 18.0)

    def test_quant_fallback_gated_by_flag_and_still_hits_risk_gates(self):
        mem = MemoryStore(os.path.join(self.tmp, "mem"), {})
        bars = _trend_bars("UP")
        snap = self._snapshot(bars, spread=200.0)

        # Default repo config has quant_fallback_enabled = false -> WAIT fallback
        cfg_off = load_config()
        v_off = council.run_council(snap, cfg_off, _AllFailFCC(), _SkillStub(), mem)
        self.assertEqual(v_off["action"], "WAIT")
        self.assertTrue(v_off.get("fallback"))

        # Enabled -> emits structured quant_fallback decision passing deterministic risk gates
        cfg_on = load_config(profile="xauusd_x10_live")
        v_on = council.run_council(snap, cfg_on, _AllFailFCC(), _SkillStub(), mem)
        self.assertEqual(v_on["action"], "BUY", v_on)
        self.assertEqual(v_on["source"], "quant_fallback")
        self.assertEqual(v_on["fcc"]["model_used"], "quant_gold_engine_v1")
        self.assertFalse(v_on.get("fallback", False))
        self.assertTrue(v_on["risk"]["approved"], v_on["risk"])
        self.assertGreaterEqual(v_on["risk"]["rr"], 2.2)

        # Wide spread MUST still veto quant fallback (never bypasses risk gates)
        snap_wide = self._snapshot(bars, spread=999.0)
        v_veto = council.run_council(snap_wide, cfg_on, _AllFailFCC(), _SkillStub(), mem)
        self.assertEqual(v_veto["action"], "WAIT")
        self.assertTrue(v_veto["risk"]["veto"])


class StrategyLeakAndTrailingTests(LiveAutoBase):
    enable_live = True
    scenario = "buy_approve"

    def test_hold_and_wait_never_close_and_flip_requires_conf_unc_and_min_hold(self):
        # PAPER: WAIT and HOLD do not close open position
        quote = {
            "symbol": "XAUUSDc", "bid": 3600.0, "ask": 3600.2, "spread_points": 200.0,
            "point": 0.001, "digits": 3, "last_bar_time": int(self.now[0]),
            "bars": _trend_bars("UP", n=40, start_price=3580.0, t0=int(self.now[0]) - 39 * 300),
        }
        res, err = self.app.paper.open_position(
            {"symbol": "XAUUSDc", "side": "BUY", "lot": 0.01, "entry": 3600.2, "sl": 3590.0, "tp": 3625.0,
             "decision_id": "d_open_1"},
            {"XAUUSDc": quote},
        )
        self.assertIsNone(err, err)
        self.assertIsNotNone(res)
        self.app.client = _CustomVerdictFCC(action="HOLD", confidence=0.90, uncertainty=0.10)
        cyc_hold = self.app.loop.run_cycle("XAUUSDc", "M5", "demo", auto_run=True)
        self.assertEqual(len(self.app.paper.view({})["positions"]), 1, cyc_hold["stage_meta"])

        self.app.client = _CustomVerdictFCC(action="WAIT", confidence=0.50, uncertainty=0.50)
        cyc_wait = self.app.loop.run_cycle("XAUUSDc", "M5", "demo", auto_run=True)
        self.assertEqual(len(self.app.paper.view({})["positions"]), 1, cyc_wait["stage_meta"])

        # LIVE flip guard: blocks premature/weak opposite SELL, allows strong SELL after 180s
        broker = _TrailingMockBroker(equity=1000.0, balance=1000.0)
        broker.positions_list = [{
            "ticket": 7001, "symbol": "XAUUSDc", "side": "BUY", "lot": 0.15,
            "entry": 3600.0, "price": 3601.0, "sl": 3592.0, "tp": 3622.0,
            "profit": 15.0, "magic": MAGIC, "time": int(self.now[0]),
        }]
        app = self.make_app(broker=broker, cfg=load_config(profile="xauusd_x10_live"))
        try:
            self.arm_auto(app)
            app.set_auto({"enabled": True, "interval_sec": 45, "symbols": ["XAUUSDc"]})
            app._live_perf["open"] = [{
                "id": "lo_7001", "ticket": 7001, "symbol": "XAUUSDc", "side": "BUY",
                "lot": 0.15, "volume": 0.15, "entry": 3600.0, "sl": 3592.0, "initial_sl": 3592.0,
                "initial_risk_dist": 8.0, "tp": 3622.0, "magic": MAGIC, "opened_ts": self.now[0],
                "seen_open": True, "risk_amount": 120.0, "vpp": 100.0,
            }]
            app.client = _CustomVerdictFCC(action="SELL", confidence=0.80, uncertainty=0.20)
            # Too early (60s < 180s) -> blocked
            self.now[0] += 60
            verdict_sell = {
                "id": "dec_flip_early", "symbol": "XAUUSDc", "timeframe": "M5",
                "action": "SELL", "side": "SELL", "entry": 3600.0, "sl": 3608.0, "tp": 3578.0,
                "lot": 0.15, "confidence": 0.80, "uncertainty": 0.20, "regime": "TREND_DOWN",
                "votes": {"bull": 0.0, "bear": 0.9, "neutral": 0.1},
                "risk": {"approved": True, "veto": False, "rr": 2.75},
                "fcc": {"healthy": True},
            }
            ex_early = app._process_live_auto_verdict(verdict_sell, None)
            self.assertEqual(ex_early["closed"], [])
            self.assertIn("flip_min_hold_not_elapsed", ex_early["note"])

            # Elapsed (200s >= 180s) but low confidence -> blocked
            self.now[0] += 140
            v_weak = {**verdict_sell, "id": "dec_flip_weak", "confidence": 0.65}
            ex_weak = app._process_live_auto_verdict(v_weak, None)
            self.assertEqual(ex_weak["closed"], [])
            self.assertIn("flip_low_confidence", ex_weak["note"])

            # Elapsed + strong opposite signal -> closes own magic 20261224
            v_ok = {**verdict_sell, "id": "dec_flip_ok", "confidence": 0.80, "uncertainty": 0.20}
            ex_ok = app._process_live_auto_verdict(v_ok, None)
            self.assertIn(7001, ex_ok["closed"])
        finally:
            app.shutdown()

    def test_trailing_be_and_atr_monotonic_and_magic_isolated(self):
        cfg = load_config(profile="xauusd_x10_live")
        broker = _TrailingMockBroker(equity=1000.0, balance=1000.0)
        broker.quotes["XAUUSDc"] = {
            "symbol": "XAUUSDc", "bid": 3610.0, "ask": 3610.2, "point": 0.001, "digits": 3,
            "spread_points": 200.0, "stops_level": 50, "tick_size": 0.001, "tick_value": 0.1,
            "contract_size": 1.0, "lot_min": 0.01, "lot_step": 0.01, "lot_max": 50.0,
        }
        broker.positions_list = [
            {"ticket": 8001, "symbol": "XAUUSDc", "side": "BUY", "lot": 0.15,
             "entry": 3600.0, "price": 3610.0, "sl": 3590.0, "tp": 3630.0, "profit": 150.0, "magic": MAGIC},
            {"ticket": 8002, "symbol": "XAUUSDc", "side": "BUY", "lot": 0.50,
             "entry": 3600.0, "price": 3610.0, "sl": 3590.0, "tp": 3630.0, "profit": 500.0, "magic": 0},
        ]
        app = self.make_app(broker=broker, cfg=cfg)
        try:
            self.enter_live(app)
            app._live_perf["open"] = [{
                "id": "lo_8001", "ticket": 8001, "symbol": "XAUUSDc", "side": "BUY",
                "lot": 0.15, "volume": 0.15, "entry": 3600.0, "sl": 3590.0, "initial_sl": 3590.0,
                "initial_risk_dist": 10.0, "tp": 3630.0, "magic": MAGIC, "opened_ts": self.now[0],
            }]
            md = {"symbol": "XAUUSDc", "indicators": {"atr14": 4.0}}
            # +1.0R -> move to BE + max(0.15*4.0=0.6, spread 0.2) = 3600.6
            acts1 = app.manage_open_positions(snap=broker.snapshot(force=True), md_by_symbol={"XAUUSDc": md}, now=self.now[0])
            self.assertEqual(len(acts1), 1)
            self.assertEqual(acts1[0]["ticket"], 8001)
            self.assertEqual(acts1[0]["stage"], "BREAKEVEN")
            self.assertAlmostEqual(acts1[0]["new_sl"], 3600.6, places=3)
            # magic 0 position MUST NEVER be modified
            self.assertEqual([c["ticket"] for c in broker.modify_calls], [8001])

            # Cooldown (< 15s) blocks second immediate modify even at +2.0R
            broker.quotes["XAUUSDc"]["bid"] = 3620.0
            broker.quotes["XAUUSDc"]["ask"] = 3620.2
            acts_cd = app.manage_open_positions(snap=broker.snapshot(force=True), md_by_symbol={"XAUUSDc": md}, now=self.now[0] + 5.0)
            self.assertEqual(acts_cd, [])

            # After cooldown at +2.0R -> ATR_TRAILING: max(3600+10, 3620-4) = 3616.0
            acts2 = app.manage_open_positions(snap=broker.snapshot(force=True), md_by_symbol={"XAUUSDc": md}, now=self.now[0] + 20.0)
            self.assertEqual(len(acts2), 1)
            self.assertEqual(acts2[0]["stage"], "ATR_TRAILING")
            self.assertAlmostEqual(acts2[0]["new_sl"], 3616.0, places=3)

            # Pullback to +1.3R -> strictly monotonic, NEVER widens SL back down
            broker.quotes["XAUUSDc"]["bid"] = 3613.0
            broker.quotes["XAUUSDc"]["ask"] = 3613.2
            acts3 = app.manage_open_positions(snap=broker.snapshot(force=True), md_by_symbol={"XAUUSDc": md}, now=self.now[0] + 40.0)
            self.assertEqual(acts3, [])
            self.assertAlmostEqual(broker.positions_list[0]["sl"], 3616.0, places=3)

            # Audit + activity stream emitted
            self.assertTrue(any(e["event"] == "live_sl_trailed" for e in app.live_audit.tail(50)))
            evs = app.chart_controller.activity.list_events(limit=50)
            self.assertTrue(any(e["type"] == "MODIFYING_SL_TP" for e in evs))
        finally:
            app.shutdown()

    def test_mt5_trade_modify_sltp_enforces_magic_and_symbol_scope(self):
        sent = []
        pos_other = SimpleNamespace(_asdict=lambda: {
            "ticket": 101, "symbol": "XAUUSDc", "type": 0, "volume": 0.2,
            "price_open": 3600.0, "price_current": 3605.0, "sl": 3590.0, "tp": 3620.0,
            "profit": 10.0, "swap": 0.0, "time": 1, "magic": 0, "comment": "",
        })
        pos_own = SimpleNamespace(_asdict=lambda: {
            "ticket": 102, "symbol": "XAUUSDc", "type": 0, "volume": 0.15,
            "price_open": 3600.0, "price_current": 3610.0, "sl": 3590.0, "tp": 3625.0,
            "profit": 150.0, "swap": 0.0, "time": 1, "magic": MAGIC, "comment": "agi",
        })
        fake_mt5 = SimpleNamespace(
            TRADE_ACTION_SLTP=6, TRADE_RETCODE_DONE=10009, TRADE_RETCODE_DONE_PARTIAL=10010, TRADE_RETCODE_NO_CHANGES=10025,
            positions_get=lambda ticket=0: [pos_other] if ticket == 101 else ([pos_own] if ticket == 102 else []),
            symbol_info=lambda sym: SimpleNamespace(digits=3),
            order_send=lambda req: (sent.append(req) or SimpleNamespace(_asdict=lambda: {"retcode": 10009, "comment": "done"})),
            last_error=lambda: (0, "ok"),
        )
        r_bad_magic = mt5_trade.handle(fake_mt5, {
            "action": "modify_position_sltp", "ticket": 101, "symbol": "XAUUSDc", "magic": MAGIC, "sl": 3601.0, "tp": 3620.0,
        })
        self.assertFalse(r_bad_magic["ok"])
        self.assertIn("magic_mismatch", r_bad_magic["error"])
        self.assertEqual(sent, [])

        r_bad_sym = mt5_trade.handle(fake_mt5, {
            "action": "modify_position_sltp", "ticket": 102, "symbol": "BTCUSDc", "magic": MAGIC, "sl": 3601.0, "tp": 3625.0,
        })
        self.assertFalse(r_bad_sym["ok"])
        self.assertIn("symbol_mismatch", r_bad_sym["error"])
        self.assertEqual(sent, [])

        r_ok = mt5_trade.handle(fake_mt5, {
            "action": "modify_position_sltp", "ticket": 102, "symbol": "XAUUSDc", "magic": MAGIC, "sl": 3600.6, "tp": 3625.0,
        })
        self.assertTrue(r_ok["ok"])
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["action"], 6)
        self.assertEqual(sent[0]["position"], 102)
        self.assertAlmostEqual(sent[0]["sl"], 3600.6, places=3)


class CompoundingTargetAndIsolationTests(LiveAutoBase):
    enable_live = True
    scenario = "buy_approve"

    def test_min_target_lot_pass_or_skip_and_dynamic_compounding(self):
        cfg = load_config(profile="xauusd_x10_live")
        lcfg = cfg["live"]
        scfg = next(s for s in cfg["symbols"] if s["symbol"] == "XAUUSDc")
        quote = {"bid": 3600.0, "ask": 3600.2, "spread_points": 200.0,
                 "tick_size": 0.001, "tick_value": 0.1, "contract_size": 1.0,
                 "lot_min": 0.01, "lot_step": 0.01, "lot_max": 50.0}
        verdict = {"symbol": "XAUUSDc", "action": "BUY", "sl": 3594.2, "tp": 3615.2, "lot": 0.01}  # sl_dist = 6.0

        # 604 USC, sl_dist=6.0 -> raw 12% = 0.12 lot < 0.15; risk at 0.15 = 90/604 = 14.9% <= 20% -> PROMOTE to 0.15
        s604 = live_auto.size_live_volume(verdict, account={"equity": 604.0}, quote=quote, symbol_cfg=scfg, live_cfg=lcfg)
        self.assertTrue(s604["ok"], s604)
        self.assertAlmostEqual(s604["volume"], 0.15, places=4)
        self.assertTrue(s604["promoted_to_min_target"])

        # Same promoted 0.15 lot must PASS evaluate_live_order too
        g604 = evaluate_live_order({"symbol": "XAUUSDc", "side": "BUY", "volume": 0.15, "sl": 3594.2, "tp": 3615.2},
                                   account={"equity": 604.0}, positions=[], quote=quote,
                                   day_state={"start_equity": 604.0}, live_cfg=lcfg, symbol_cfg=scfg)
        self.assertTrue(g604["approved"], g604["reasons"])

        # Equity 1500 USC -> 12% * 1500 / 600 = 0.30 lot
        s1500 = live_auto.size_live_volume(verdict, account={"equity": 1500.0}, quote=quote, symbol_cfg=scfg, live_cfg=lcfg)
        self.assertTrue(s1500["ok"], s1500)
        self.assertAlmostEqual(s1500["volume"], 0.30, places=4)

        # Equity 6000 USC -> 12% * 6000 / 600 = 1.20 lot
        s6000 = live_auto.size_live_volume(verdict, account={"equity": 6000.0}, quote=quote, symbol_cfg=scfg, live_cfg=lcfg)
        self.assertTrue(s6000["ok"], s6000)
        self.assertAlmostEqual(s6000["volume"], 1.20, places=4)

        # Equity 20000 USC -> capped at max_volume 3.0 lot
        s20k = live_auto.size_live_volume(verdict, account={"equity": 20000.0}, quote=quote, symbol_cfg=scfg, live_cfg=lcfg)
        self.assertTrue(s20k["ok"], s20k)
        self.assertAlmostEqual(s20k["volume"], 3.0, places=4)

        # Wide SL (10.0) on 604 USC -> risk at 0.15 = 150/604 = 24.8% > 20% -> REJECT min_target_lot_exceeds_hard_risk
        v_wide = {**verdict, "sl": 3590.2}
        s_skip = live_auto.size_live_volume(v_wide, account={"equity": 604.0}, quote=quote, symbol_cfg=scfg, live_cfg=lcfg)
        self.assertFalse(s_skip["ok"])
        self.assertEqual(s_skip["reason"], "min_target_lot_exceeds_hard_risk")

    def test_target_equity_auto_lock_and_equity_floor(self):
        cfg = load_config(profile="xauusd_x10_live")
        broker = _TrailingMockBroker(equity=1500.0, balance=1500.0)
        app = self.make_app(broker=broker, cfg=cfg)
        try:
            self.arm_auto(app)
            app.set_auto({"enabled": True, "interval_sec": 45, "symbols": ["XAUUSDc"]})
            # Raise equity above target while an own position is open -> stays armed (does NOT lock prematurely)
            broker.account["equity"] = 15300.0
            broker.account["balance"] = 15300.0
            broker.positions_list = [{"ticket": 9001, "symbol": "XAUUSDc", "side": "BUY", "lot": 0.5,
                                      "entry": 3600.0, "price": 3610.0, "sl": 3595.0, "tp": 3620.0,
                                      "profit": 500.0, "magic": MAGIC}]
            locked_open = app._check_live_target_lock(broker.account, broker.positions_list, now=self.now[0])
            self.assertFalse(locked_open)
            self.assertTrue(app.live_auto_status()["armed"])

            # Once own positions == 0 and equity >= 15250 -> auto-disarm & persist target_locked
            broker.positions_list = []
            locked = app._check_live_target_lock(broker.account, [], now=self.now[0])
            self.assertTrue(locked)
            st = app.live_auto_status()
            self.assertTrue(st["target_locked"])
            self.assertFalse(st["armed"])
            self.assertIn("live_auto_target_reached", [e["event"] for e in app.live_audit.tail(30)])
            self.assertTrue(any(e.get("outcome") == "target_reached" for e in app.chart_controller.activity.list_events(limit=30)))
            code, _ = app.arm_live_auto({"confirm_auto_risk": True, "confirm_phrase": "XAC NHAN LIVE"})
            self.assertEqual(code, 423)

            # Reload persists target_locked
            app2 = self.make_app(broker=broker, cfg=cfg)
            try:
                self.assertTrue(app2.live_auto_status()["target_locked"])
            finally:
                app2.shutdown()

            # Below equity floor (80 < 100) blocks entry with account_equity_below_floor
            app.disarm_live_auto({"reset_target_lock": True})
            broker.account["equity"] = 80.0
            broker.account["balance"] = 80.0
            self.arm_auto(app)
            verdict = {
                "id": "dec_floor", "symbol": "XAUUSDc", "timeframe": "M5",
                "action": "BUY", "side": "BUY", "entry": 3600.2, "sl": 3594.2, "tp": 3615.2,
                "lot": 0.15, "confidence": 0.80, "uncertainty": 0.20, "regime": "TREND_UP",
                "votes": {"bull": 1.0, "bear": 0.0, "neutral": 0.0},
                "risk": {"approved": True, "veto": False, "rr": 2.5},
                "fcc": {"healthy": True},
            }
            ex = app._process_live_auto_verdict(verdict, None)
            self.assertFalse(ex["opened"])
            self.assertIn("account_equity_below_floor", ex["note"])
        finally:
            app.shutdown()

    def test_shared_account_daily_loss_isolation_ignores_magic_0(self):
        cfg = load_config(profile="xauusd_x10_live")
        broker = _TrailingMockBroker(equity=500.0, balance=1000.0)
        today = live_auto.day_str(self.now[0])
        with open(os.path.join(self.tmp, "live_day_state.json"), "w", encoding="utf-8") as fh:
            json.dump({"date": today, "start_equity": 1000.0, "peak_equity": 1000.0}, fh)
        # Huge floating loss belongs ONLY to magic 0; account equity dropped 50% (> 35% daily_loss_stop_pct).
        broker.positions_list = [
            {"ticket": 55, "symbol": "XAUUSDc", "side": "SELL", "lot": 1.0,
             "entry": 3590.0, "price": 3600.0, "sl": 0.0, "tp": 0.0, "profit": -500.0, "swap": 0.0, "magic": 0},
        ]
        app = self.make_app(broker=broker, cfg=cfg)
        try:
            tripped_other = app._check_live_circuit_breakers(broker.account, now=self.now[0], positions=broker.positions_list)
            self.assertFalse(tripped_other)
            self.assertFalse(app.live_auto_status()["circuit_breaker"]["open"])

            # Now AGI's own magic 20261224 suffers -400 USC floating loss (-40% >= 35%) -> MUST trip!
            broker.positions_list.append(
                {"ticket": 56, "symbol": "XAUUSDc", "side": "BUY", "lot": 0.5,
                 "entry": 3608.0, "price": 3600.0, "sl": 3590.0, "tp": 3630.0, "profit": -400.0, "swap": 0.0, "magic": MAGIC},
            )
            tripped_own = app._check_live_circuit_breakers(broker.account, now=self.now[0], positions=broker.positions_list)
            self.assertTrue(tripped_own)
            self.assertEqual(app.live_auto_status()["circuit_breaker"]["reason"], "daily_loss_stop")
        finally:
            app.shutdown()

    def test_profile_and_default_config_contract(self):
        default_cfg = load_config()
        self.assertFalse(default_cfg["safety"]["live_execution_enabled"])
        self.assertFalse(default_cfg["council"]["quant_fallback_enabled"])
        self.assertEqual(default_cfg["models"]["analyst"][0], "anthropic/kilo/kilo-auto/free")
        self.assertEqual(default_cfg["fcc_max_tokens"], 1600)
        self.assertEqual(default_cfg["fcc_request_timeout_sec"], 20.0)
        self.assertEqual(default_cfg["model_cooldown_sec"], 15.0)

        x10_cfg = load_config(profile="xauusd_x10_live")
        self.assertTrue(x10_cfg["safety"]["live_execution_enabled"])
        self.assertEqual(x10_cfg["default_symbol"], "XAUUSDc")
        self.assertEqual(x10_cfg["watchlist"], ["XAUUSDc"])
        self.assertEqual(x10_cfg["auto_cycle"]["symbols"], ["XAUUSDc"])
        self.assertTrue(x10_cfg["council"]["quant_fallback_enabled"])
        self.assertEqual(x10_cfg["council"]["min_hold_sec_before_flip"], 180)
        self.assertEqual(x10_cfg["live"]["min_target_lot"], 0.15)
        self.assertEqual(x10_cfg["live"]["max_volume"], 3.0)
        self.assertEqual(x10_cfg["live"]["max_risk_pct"], 12.0)
        self.assertEqual(x10_cfg["live"]["hard_max_risk_pct"], 20.0)
        self.assertEqual(x10_cfg["live"]["target_equity_usc"], 15250.0)
        self.assertEqual(x10_cfg["live"]["min_account_equity_usc"], 100.0)
        self.assertEqual(x10_cfg["live"]["magic"], 20261224)
        self.assertEqual(x10_cfg["live"]["trailing_be_r"], 1.0)
        self.assertEqual(x10_cfg["live"]["trailing_start_r"], 1.8)
        self.assertEqual(x10_cfg["live"]["trailing_atr_mult"], 1.0)
        self.assertEqual(x10_cfg["risk"]["min_rr"], 2.0)
        self.assertEqual(x10_cfg["risk"]["default_rr"], 2.5)
        self.assertEqual(x10_cfg["risk"]["default_sl_atr"], 1.15)

        # Ensure risk_limits doesn't crush x10 max_risk_pct via EvolutionEngine's 1.0% ceiling
        app = self.make_app(cfg=x10_cfg)
        try:
            lim = app.risk_limits("XAUUSDc")
            self.assertEqual(lim["max_risk_pct"], 12.0)
            self.assertEqual(lim["hard_max_risk_pct"], 20.0)
        finally:
            app.shutdown()

    def test_paper_and_live_outcomes_carry_full_metadata_for_evolution(self):
        # PAPER closed trade
        quote = {
            "symbol": "XAUUSDc", "bid": 3600.0, "ask": 3600.2, "spread_points": 200.0,
            "point": 0.001, "digits": 3, "last_bar_time": int(self.now[0]),
            "bars": _trend_bars("UP", n=40, start_price=3580.0, t0=int(self.now[0]) - 39 * 300),
        }
        res, err = self.app.paper.open_position(
            {"symbol": "XAUUSDc", "side": "BUY", "lot": 0.01, "entry": 3600.2, "sl": 3590.0, "tp": 3625.0,
             "decision_id": "d_meta_p"},
            {"XAUUSDc": quote},
            decision={
                "id": "d_meta_p", "symbol": "XAUUSDc", "action": "BUY", "regime": "TREND_UP",
                "confidence": 0.78, "uncertainty": 0.22,
                "votes": {"bull": 0.85, "bear": 0.0, "neutral": 0.15},
                "risk": {"rr": 2.5, "sl_atr": 1.2, "risk_pct": 0.5},
            },
        )
        self.assertIsNone(err, err)
        self.assertIsNotNone(res)
        pid = res["position"]["id"]
        closed_p, err = self.app.paper.close_position(pid, {"XAUUSDc": {**quote, "bid": 3605.0, "ask": 3605.2}})
        self.assertIsNone(err)
        self.app._record_paper_trade(closed_p)
        samples = evolution.collect_samples(self.app.memory)
        self.assertEqual(len(samples), 1)
        self.assertTrue(evolution._is_scored_sample(samples[0]))
        st = evolution.summary_stats(samples)
        self.assertEqual(st["scored"], 1)
        self.assertEqual(st["unscored"], 0)
        for key in ("confidence", "uncertainty", "rr", "vote_alignment", "regime", "sl_atr"):
            self.assertIsNotNone(closed_p.get(key), f"paper closed_view missing {key}")


if __name__ == "__main__":
    unittest.main()
