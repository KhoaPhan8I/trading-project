"""Gold-only XAUUSDc + 0.15-lot aggressive x3 production profile tests.

Run:
    python -X utf8 -m unittest trading_web.tests.test_gold_x3_profile -v
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from trading_web import live_auto  # noqa: E402
from trading_web.app import TradingWebApp, load_config  # noqa: E402
from trading_web.live_broker import evaluate_live_order  # noqa: E402
from trading_web.onchart_bridge import risk as risk_mod  # noqa: E402
from trading_web.tests.test_phase2 import MockBroker, Phase2FCC  # noqa: E402
from trading_web.tests.test_trading_web import FakeExisting  # noqa: E402

X3_LIVE = {
    "symbol_whitelist": ["XAUUSDc"],
    "max_risk_pct": 6.0,
    "hard_max_risk_pct": 9.0,
    "daily_loss_stop_pct": 20.0,
    "max_positions": 1,
    "max_positions_per_symbol": 1,
    "max_spread_points": 350,
    "max_volume": 0.30,
    "min_target_lot": 0.15,
    "target_equity_usc": 4575.0,
    "max_daily_trades": 5,
}

XAU_QUOTE = {"symbol": "XAUUSDc", "bid": 3600.0, "ask": 3600.2, "point": 0.001, "digits": 3,
             "spread_points": 200.0, "tick_size": 0.001, "tick_value": 0.1, "contract_size": 1.0,
             "lot_min": 0.01, "lot_step": 0.01, "lot_max": 50.0}


def _verdict(sl, tp, lot=0.0, action="BUY"):
    return {"symbol": "XAUUSDc", "action": action, "sl": sl, "tp": tp, "lot": lot,
            "confidence": 0.82, "uncertainty": 0.18, "regime": "TREND_UP",
            "votes": {"bull": 1.0, "bear": 0.0, "neutral": 0.0},
            "risk": {"approved": True, "veto": False, "rr": 2.0}}


def _size(equity, sl, tp=3620.0, lot=0.0, live=None):
    return live_auto.size_live_volume(
        _verdict(sl, tp, lot=lot),
        account={"equity": equity, "balance": equity},
        quote=dict(XAU_QUOTE),
        symbol_cfg={"symbol": "XAUUSDc", "tick_size": 0.001, "tick_value": 0.1,
                    "contract_size": 1.0, "lot_min": 0.01, "lot_step": 0.01},
        live_cfg=dict(live or X3_LIVE),
        risk_pct_cap=6.0)


class _Base(unittest.TestCase):
    enable_live = False

    def setUp(self):
        self._old_source = os.environ.get("TRADING_WEB_SOURCE")
        self._old_live = os.environ.get("TRADING_WEB_LIVE_EXECUTION_ENABLED")
        os.environ["TRADING_WEB_SOURCE"] = "demo"
        if self.enable_live:
            os.environ["TRADING_WEB_LIVE_EXECUTION_ENABLED"] = "1"
        else:
            os.environ.pop("TRADING_WEB_LIVE_EXECUTION_ENABLED", None)
        self.tmp = tempfile.mkdtemp(prefix="tw_gold_x3_")
        self.apps = []

    def tearDown(self):
        for app in self.apps:
            try:
                app.shutdown()
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k, old in (("TRADING_WEB_SOURCE", self._old_source),
                       ("TRADING_WEB_LIVE_EXECUTION_ENABLED", self._old_live)):
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old

    def _app(self, live=None, equity=10000.0, cfg_edit=None):
        cfg = load_config()
        if self.enable_live:
            cfg["safety"] = {**(cfg.get("safety") or {}), "live_execution_enabled": True}
        if live is not None:
            cfg["live"] = {**(cfg.get("live") or {}), **live}
        if cfg_edit:
            cfg_edit(cfg)
        broker = MockBroker(equity=equity, balance=equity)
        broker.quotes["XAUUSDc"] = dict(XAU_QUOTE)
        app = TradingWebApp(cfg, state_dir=self.tmp, existing=FakeExisting(),
                            client=Phase2FCC(), start_scheduler=False, broker=broker)
        self.apps.append(app)
        return app, broker


class GoldOnlyDefaultsTests(_Base):
    def test_a_repo_default_config_is_backwards_compatible(self):
        cfg = load_config()
        self.assertNotIn("min_target_lot", cfg.get("live") or {})
        self.assertNotIn("target_equity_usc", cfg.get("live") or {})
        self.assertEqual((cfg.get("live") or {}).get("max_volume"), 1.0)
        self.assertEqual((cfg.get("risk") or {}).get("max_lot"), 1.0)
        self.assertEqual((cfg.get("live") or {}).get("symbol_whitelist"), ["XAUUSDc", "BTCUSDc"])
        app, _b = self._app()
        self.assertEqual(float(app.live_cfg.get("min_target_lot", 0.0) or 0.0), 0.0)
        self.assertEqual(float(app.live_cfg.get("target_equity_usc", 0.0) or 0.0), 0.0)
        rg = app.live_auto_status()["risk_gates"]
        self.assertEqual(float(rg.get("min_target_lot", 0.0)), 0.0)
        self.assertEqual(float(rg.get("target_equity_usc", 0.0)), 0.0)
        out = _size(1471.80, 3595.0, live={"symbol_whitelist": ["XAUUSDc"], "max_risk_pct": 0.5,
                                           "hard_max_risk_pct": 1.0, "max_volume": 1.0})
        self.assertTrue(out["ok"], out)
        self.assertLess(out["volume"], 0.15)

    def test_b_gold_only_defaults_when_keys_absent(self):
        def edit(cfg):
            cfg.pop("live", None)
            cfg["auto_cycle"] = {**(cfg.get("auto_cycle") or {}), "symbols": []}
            cfg["default_symbol"] = "XAUUSDc"
        app, _b = self._app(cfg_edit=edit)
        self.assertEqual(app.live_cfg["symbol_whitelist"], ["XAUUSDc"])
        self.assertEqual(app.auto_cycle["symbols"], ["XAUUSDc"])
        self.assertEqual(app._auto_symbols(), ["XAUUSDc"])

    def test_c_gold_only_watchlist_even_when_config_lists_both(self):
        app, _b = self._app(live=dict(X3_LIVE))
        wl = app.get_watchlist()
        self.assertEqual([i["symbol"] for i in wl["items"]], ["XAUUSDc"])

    def test_d_explicit_symbol_overrides_are_preserved(self):
        cfg = load_config()
        app, _b = self._app()
        self.assertTrue(app.live_cfg["symbol_whitelist"])
        # explicit config override (as used by synthetic-symbol fixtures)
        tmp2 = tempfile.mkdtemp(prefix="tw_gold_x3_ovr_")
        try:
            cfg2 = load_config()
            cfg2["auto_cycle"] = {**(cfg2.get("auto_cycle") or {}), "symbols": ["BTCUSDc"]}
            cfg2["live"] = {**(cfg2.get("live") or {}), "symbol_whitelist": ["BTCUSDc"]}
            app2 = TradingWebApp(cfg2, state_dir=tmp2, existing=FakeExisting(),
                                 client=Phase2FCC(), start_scheduler=False, broker=MockBroker())
            self.apps.append(app2)
            self.assertEqual(app2.live_cfg["symbol_whitelist"], ["BTCUSDc"])
            self.assertEqual(app2.auto_cycle["symbols"], ["BTCUSDc"])
        finally:
            pass


class GoldX3SizingTests(unittest.TestCase):
    def test_1_normal_m5_atr_floor_pass(self):
        # M5 ATR=3.95, SL=1.65xATR=$6.50 at 1471.80 USC: 6% budget = 88.31 USC,
        # risk-based lot 0.13 < min_target_lot 0.15. Exact loss of 0.15 lot = 97.5 USC
        # = 6.63% <= hard cap 9.0% -> floor up to 0.15 and PASS.
        out = _size(1471.80, 3593.70, tp=3610.0)
        self.assertTrue(out["ok"], out)
        self.assertAlmostEqual(out["volume"], 0.15, places=6)
        s = out["sizing"]
        self.assertEqual(s["reason"], "")
        self.assertAlmostEqual(s["loss_per_lot"], 650.0, places=4)
        self.assertAlmostEqual(s["risk_amount"], 97.5, places=3)
        self.assertAlmostEqual(s["effective_risk_pct"], 6.6246, places=3)
        self.assertLessEqual(s["effective_risk_pct"], 9.0)

    def test_1b_quoted_sl_474_risk_lot_above_floor(self):
        # Quoted ATR=3.95 SL=$4.74 from entry ask 3600.2 -> SL distance $4.94,
        # loss_per_lot=494 USC; 6% budget 88.31 / 494 = 0.1787 raw -> 0.17 lot
        # already above min_target_lot 0.15, effective risk 5.71% <= 9%.
        out = _size(1471.80, 3595.26, tp=3610.0)
        self.assertTrue(out["ok"], out)
        self.assertAlmostEqual(out["volume"], 0.17, places=6)
        s = out["sizing"]
        self.assertAlmostEqual(s["loss_per_lot"], 494.0, places=4)
        self.assertAlmostEqual(s["risk_amount"], 83.98, places=3)
        self.assertAlmostEqual(s["effective_risk_pct"], 5.7059, places=3)
        self.assertLessEqual(s["effective_risk_pct"], 9.0)

    def test_2_compounding_scales_from_015_to_030(self):
        out = _size(3600.0, 3596.70, tp=3610.0)
        self.assertTrue(out["ok"], out)
        self.assertAlmostEqual(out["volume"], 0.30, places=6)
        s = out["sizing"]
        self.assertAlmostEqual(s["loss_per_lot"], 350.0, places=4)
        self.assertAlmostEqual(s["risk_amount"], 105.0, places=3)
        self.assertAlmostEqual(s["effective_risk_pct"], 2.9167, places=3)
        low = _size(1525.0, 3599.16, tp=3610.0)  # 6%*1525=91.5 / (1.04*100=104) = 0.88 -> cap 0.30
        self.assertTrue(low["ok"], low)
        self.assertAlmostEqual(low["volume"], 0.30, places=6)
        # still floors up to 0.15 when the 6% budget is smaller than 0.15 at this SL
        mid = _size(1525.0, 3592.00, tp=3615.0)  # SL $8.20 -> 6%*1525=91.5 / 820 = 0.11 raw
        self.assertTrue(mid["ok"], mid)
        self.assertAlmostEqual(mid["volume"], 0.15, places=6)
        self.assertLessEqual(mid["sizing"]["effective_risk_pct"], 9.0)

    def test_3_extreme_volatility_spike_skips_cleanly(self):
        out = _size(1471.80, 3589.00, tp=3615.0)
        self.assertFalse(out["ok"], out)
        self.assertEqual(out["volume"], 0.0)
        self.assertIn("min_target_lot_exceeds_hard_risk_cap", out["reason"])
        self.assertEqual(out["sizing"]["reason"], "min_target_lot_exceeds_hard_risk_cap")
        snap = {"account": {"equity": 1471.80, "tick_size": 0.001, "tick_value": 0.1, "contract_size": 1.0}}
        r = risk_mod.calc_lot(1471.80, 6.0, 11.0, snap,
                              {"min_lot": 0.01, "lot_step": 0.01, "max_lot": 0.30,
                               "hard_max_risk_pct": 9.0, "min_target_lot": 0.15})
        self.assertFalse(r["viable"])
        self.assertEqual(r["reason"], "min_target_lot_exceeds_hard_risk_cap")

    def test_4_min_target_lot_exceeds_max_volume_skips(self):
        out = _size(1471.80, 3595.26, tp=3610.0, live={**X3_LIVE, "max_volume": 0.10})
        self.assertFalse(out["ok"], out)
        self.assertEqual(out["volume"], 0.0)
        self.assertIn("min_target_lot_exceeds_max_volume", out["reason"])
        snap = {"account": {"equity": 1471.80, "tick_size": 0.001, "tick_value": 0.1, "contract_size": 1.0}}
        r = risk_mod.calc_lot(1471.80, 6.0, 4.74, snap,
                              {"min_lot": 0.01, "lot_step": 0.01, "max_lot": 0.10,
                               "hard_max_risk_pct": 9.0, "min_target_lot": 0.15})
        self.assertFalse(r["viable"])
        self.assertEqual(r["reason"], "min_target_lot_exceeds_max_volume")


class GoldX3TargetLockTests(_Base):
    enable_live = True

    def test_5_target_equity_reached_blocks_and_disarms_with_audit(self):
        app, broker = self._app(live=dict(X3_LIVE), equity=4580.0)
        app.mode = "LIVE"
        app._live_auto_state.update({"armed": True, "armed_at": app.clock(),
                                     "expires_at": app.clock() + 3600})
        broker.account.update({"equity": 4580.0, "balance": 4580.0})
        for _ in range(3):
            app._auto_tick(app.clock())
        st = app.live_auto_status()
        self.assertTrue(st.get("target_reached"), st)
        self.assertFalse(st.get("armed"))
        self.assertIn("target_equity_reached", st.get("block_reasons") or [])
        evs = [e for e in app.live_audit.tail(500) if e.get("event") == "live_auto_target_reached"]
        self.assertTrue(evs, "audit event live_auto_target_reached missing")
        self.assertGreaterEqual(float(evs[-1]["data"]["equity"]), 4575.0)
        self.assertEqual(float(evs[-1]["data"]["target_equity_usc"]), 4575.0)
        self.assertEqual(set(evs[-1]["data"].keys()), {"equity", "target_equity_usc"})
        code, res = app.arm_live_auto({"confirm_phrase": app.live_execution_phrase,
                                       "confirm_auto_risk": True, "confirm_live": True})
        self.assertEqual(code, 409, res)
        self.assertEqual(res.get("block_reason"), "target_equity_reached")
        ev = evaluate_live_order(
            {"symbol": "XAUUSDc", "side": "BUY", "volume": 0.15, "sl": 3590.0, "tp": 3620.0},
            account={"equity": 4580.0, "balance": 4580.0}, positions=[],
            quote=dict(XAU_QUOTE), day_state={"start_equity": 4580.0},
            live_cfg=dict(X3_LIVE),
            symbol_cfg={"symbol": "XAUUSDc", "lot_max": 50.0})
        checks = {c["name"]: c for c in (ev.get("checks") or [])}
        self.assertIn("target_equity_reached", checks)
        self.assertFalse(checks["target_equity_reached"]["passed"])
        self.assertNotIn("target_equity_reached", ev.get("reasons") or [])
        self.assertTrue(any("target_equity_reached" in r for r in (ev.get("reasons") or [])), ev.get("reasons"))
        ev2 = evaluate_live_order(
            {"symbol": "XAUUSDc", "side": "BUY", "volume": 0.15, "sl": 3590.0, "tp": 3620.0},
            account={"equity": 3600.0, "balance": 3600.0}, positions=[],
            quote=dict(XAU_QUOTE), day_state={"start_equity": 3600.0},
            live_cfg=dict(X3_LIVE),
            symbol_cfg={"symbol": "XAUUSDc", "lot_max": 50.0})
        checks2 = {c["name"]: c for c in (ev2.get("checks") or [])}
        self.assertTrue(checks2.get("target_equity_reached", {}).get("passed"))

    def test_6_risk_gates_expose_target_and_min_lot(self):
        app, _broker = self._app(live=dict(X3_LIVE), equity=1700.0)
        st = app.live_auto_status()
        rg = st.get("risk_gates") or {}
        self.assertEqual(float(rg.get("target_equity_usc")), 4575.0)
        self.assertEqual(float(rg.get("min_target_lot")), 0.15)
        self.assertEqual(rg.get("symbol_whitelist"), ["XAUUSDc"])
        self.assertEqual(float(rg.get("max_volume")), 0.30)
        self.assertEqual(float(rg.get("max_risk_pct")), 6.0)
        self.assertEqual(float(rg.get("hard_max_risk_pct")), 9.0)
        self.assertEqual(float(rg.get("daily_loss_stop_pct")), 20.0)
        self.assertEqual(st.get("target_equity_usc"), 4575.0)
        self.assertFalse(st.get("target_reached"))


if __name__ == "__main__":
    unittest.main()
