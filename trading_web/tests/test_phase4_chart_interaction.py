"""SuperChart AGI Phase 4 tests — ChartObjectRegistry, SMC/ICT MTF detectors,
AgentChartController, AI Cursor & Activity Stream, Persistence, and Backend Only View.

Covers Master Prompt Acceptance Criteria:
- Test 1 (Signal Detection)
- Test 2 (Chart Manipulation, Deduplication & Auto-Mitigation/Expiry)
- Test 3 (Trade Preparation: Entry, SL, TP, Position Size, R:R)
- Test 7 (Only View HTTP 403 enforcement on /api/chart/* with port=0)
- Persistence reload across state_dir restarts.

Run:
    python -m unittest trading_web.tests.test_phase4_chart_interaction -v
"""
from __future__ import annotations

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
from typing import Any, Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from trading_web import smc_detectors, structure  # noqa: E402
from trading_web.agent_activity import (  # noqa: E402
    ACTIVITY_TYPES,
    AgentActivityFeed,
    AgentChartController,
    AgentViewportState,
)
from trading_web.app import TradingWebApp, load_config  # noqa: E402
from trading_web.chart_registry import (  # noqa: E402
    VALID_BIASES,
    VALID_KINDS,
    VALID_STATES,
    ChartObjectRegistry,
)
from trading_web.server import make_server  # noqa: E402
from trading_web.tests.test_phase2 import MockBroker  # noqa: E402
from trading_web.tests.test_trading_web import FakeExisting, FakeFCC  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

MANDATORY_OBJECT_KEYS = {
    "id",
    "dedup_key",
    "kind",
    "symbol",
    "timeframe",
    "coords",
    "label",
    "bias",
    "probability",
    "state",
    "source",
    "created_at",
    "updated_at",
    "expires_at",
}
MANDATORY_COORD_KEYS = {"t0", "t1", "p0", "p1", "price"}
MANDATORY_SOURCE_KEYS = {"agent_id", "strategy_id", "decision_id", "origin"}


def _build_smc_bullish_bars(base_t: float = 1700000000.0, step: float = 300.0) -> List[Dict[str, float]]:
    """Deterministic closed-candle series containing:
    - Equal Lows (EQL) around 3590.0 (confirmed fractal swings)
    - Sell-side Liquidity Sweep wick to 3587.5 closing back at 3592.0
    - Bearish candle (Bullish Order Block) followed by displacement + Bullish FVG + Bullish BOS above 3605.0
    """
    bars: List[Dict[str, float]] = []
    for i in range(42):
        bars.append({
            "t": base_t + i * step,
            "o": 3596.0,
            "h": 3598.0,
            "l": 3594.0,
            "c": 3596.5,
            "v": 500.0,
        })

    # Confirmed swing high at idx 6 (3605.0)
    bars[6].update({"o": 3598.0, "h": 3605.0, "l": 3597.0, "c": 3601.0})
    # First swing low at idx 12 (3590.0)
    bars[12].update({"o": 3595.0, "h": 3596.0, "l": 3590.0, "c": 3593.0})
    # Second swing high at idx 18 (3604.8 -> EQH candidate near 3605.0)
    bars[18].update({"o": 3599.0, "h": 3604.8, "l": 3598.0, "c": 3600.0})
    # Second swing low at idx 24 (3590.1 -> forms EQL with idx 12, confirmed at idx 29)
    bars[24].update({"o": 3594.5, "h": 3595.5, "l": 3590.1, "c": 3593.5})

    # Liquidity sweep at idx 31: wick pierces below EQL (3590.0) to 3587.5 and closes back inside at 3592.5
    bars[31].update({"o": 3594.0, "h": 3595.0, "l": 3587.5, "c": 3592.5})

    # Bearish candle at idx 33 -> becomes the Bullish Order Block [3591.0, 3594.0]
    bars[33].update({"o": 3594.0, "h": 3594.5, "l": 3591.0, "c": 3591.5})

    # Displacement impulse at idx 34 & 35 creating Bullish FVG (bars[33].h=3594.5 < bars[35].l=3601.0)
    # and breaking above confirmed swing high 3605.0 (Bullish BOS)
    bars[34].update({"o": 3591.5, "h": 3604.0, "l": 3591.5, "c": 3603.5, "v": 1800.0})
    bars[35].update({"o": 3603.5, "h": 3609.0, "l": 3601.0, "c": 3608.0, "v": 2100.0})

    # Subsequent bars stay above the FVG [3594.5, 3601.0] so FVG & OB remain active
    for j in range(36, 42):
        bars[j].update({"o": 3607.5, "h": 3610.0, "l": 3605.5, "c": 3608.5})
    return bars


def _build_htf_bullish_bars(base_t: float = 1699850000.0, step: float = 3600.0) -> List[Dict[str, float]]:
    """Deterministic H1 bullish structure series with an active H1 Bullish OB/FVG overlapping ~3591..3602."""
    bars: List[Dict[str, float]] = []
    for i in range(36):
        bars.append({
            "t": base_t + i * step,
            "o": 3588.0,
            "h": 3591.0,
            "l": 3585.0,
            "c": 3589.0,
            "v": 2000.0,
        })
    # Confirmed H1 swing high at idx 8 (3598.0)
    bars[8].update({"o": 3590.0, "h": 3598.0, "l": 3589.0, "c": 3594.0})
    # Confirmed H1 swing low at idx 16 (3580.0)
    bars[16].update({"o": 3586.0, "h": 3587.0, "l": 3580.0, "c": 3583.0})
    # H1 bearish candle before BOS at idx 24 -> H1 Bullish OB [3589.0, 3595.0]
    bars[24].update({"o": 3595.0, "h": 3595.5, "l": 3589.0, "c": 3590.0})
    # H1 displacement + BOS breaking 3598.0 + H1 Bullish FVG [3595.5, 3600.5]
    bars[25].update({"o": 3590.0, "h": 3603.0, "l": 3590.0, "c": 3602.0, "v": 6000.0})
    bars[26].update({"o": 3602.0, "h": 3611.0, "l": 3600.5, "c": 3609.0, "v": 6500.0})
    for j in range(27, 36):
        bars[j].update({"o": 3608.0, "h": 3613.0, "l": 3604.0, "c": 3609.0})
    return bars


class Phase4ChartTestBase(unittest.TestCase):
    def setUp(self):
        self._old_source = os.environ.get("TRADING_WEB_SOURCE")
        self._old_live = os.environ.get("TRADING_WEB_LIVE_EXECUTION_ENABLED")
        self._old_quiet = os.environ.get("TRADING_WEB_QUIET")
        os.environ["TRADING_WEB_SOURCE"] = "demo"
        os.environ["TRADING_WEB_QUIET"] = "1"
        os.environ.pop("TRADING_WEB_LIVE_EXECUTION_ENABLED", None)
        self.tmp = tempfile.mkdtemp(prefix="tw_superchart_p4_")
        self.now = [1700012600.0]
        self.cfg = load_config()
        self.broker = MockBroker()
        self.client = FakeFCC(healthy=True)
        self.app = TradingWebApp(
            self.cfg,
            state_dir=self.tmp,
            existing=FakeExisting(),
            client=self.client,
            clock=lambda: self.now[0],
            start_scheduler=False,
            broker=self.broker,
        )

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
            if self._old_quiet is None:
                os.environ.pop("TRADING_WEB_QUIET", None)
            else:
                os.environ["TRADING_WEB_QUIET"] = self._old_quiet

    def assertValidChartObject(self, obj: Dict[str, Any]) -> None:
        self.assertTrue(MANDATORY_OBJECT_KEYS.issubset(obj.keys()),
                        f"Missing keys: {MANDATORY_OBJECT_KEYS - set(obj.keys())}")
        self.assertIn(obj["kind"], VALID_KINDS)
        self.assertIn(obj["bias"], VALID_BIASES)
        self.assertIn(obj["state"], VALID_STATES)
        self.assertGreaterEqual(obj["probability"], 0.0)
        self.assertLessEqual(obj["probability"], 1.0)
        self.assertTrue(MANDATORY_COORD_KEYS.issubset(obj["coords"].keys()))
        self.assertTrue(MANDATORY_SOURCE_KEYS.issubset(obj["source"].keys()))


class Test1SignalDetectionAndSMC(Phase4ChartTestBase):
    """Test 1 (Signal Detection): Agent detects SMC/ICT + MTF signals and marks zones on SuperChart."""

    def test_smc_detectors_fvg_ob_liquidity_sweep_and_sr(self):
        bars = _build_smc_bullish_bars()

        fvgs = smc_detectors.detect_fvgs(bars, digits=3)
        bull_fvgs = [f for f in fvgs if f["bias"] == "BULLISH" and f["state"] == "active"]
        self.assertTrue(len(bull_fvgs) >= 1)
        target_fvg = next(f for f in bull_fvgs if abs(f["gap_low"] - 3594.5) < 1e-6)
        self.assertAlmostEqual(target_fvg["gap_high"], 3601.0, places=3)
        self.assertEqual(target_fvg["fill_pct"], 0.0)
        self.assertFalse(target_fvg["mitigated"])

        obs = smc_detectors.detect_order_blocks(bars, digits=3)
        bull_obs = [o for o in obs if o["bias"] == "BULLISH" and o["state"] == "active"]
        self.assertTrue(len(bull_obs) >= 1)
        ob = bull_obs[-1]
        self.assertAlmostEqual(ob["low"], 3591.0, places=3)
        self.assertAlmostEqual(ob["high"], 3594.0, places=3)
        self.assertTrue(ob["has_fvg"])

        liq = smc_detectors.detect_liquidity(bars, digits=3)
        sweeps = liq["sweeps"]
        bull_sweeps = [s for s in sweeps if s["bias"] == "BULLISH"]
        self.assertTrue(len(bull_sweeps) >= 1)
        self.assertAlmostEqual(bull_sweeps[-1]["wick_extreme"], 3587.5, places=3)
        self.assertGreater(bull_sweeps[-1]["close_price"], bull_sweeps[-1]["swept_level"])
        # The EQL zone at ~3590 was swept at idx 31 -> marked consumed
        eql_zones = [z for z in liq["zones"] if z["pool_kind"] == "EQL"]
        self.assertTrue(len(eql_zones) >= 1)
        self.assertEqual(eql_zones[0]["state"], "consumed")
        # The EQH zone near ~3605 was broken by BOS at idx 35 -> also consumed
        eqh_zones = [z for z in liq["zones"] if z["pool_kind"] == "EQH"]
        self.assertTrue(len(eqh_zones) >= 1)

        sr_zones = smc_detectors.detect_support_resistance(bars, digits=3)
        self.assertTrue(len(sr_zones) >= 1)
        self.assertTrue(all(z["touches"] >= 2 for z in sr_zones))

    def test_session_liquidity_detection(self):
        # 24 hours of H1 bars spanning ASIA (00-08), LONDON (08-16), and active NY (16-21)
        start_utc = 1700006400.0  # 2023-11-15T00:00:00Z
        bars = []
        for hr in range(21):
            px = 3600.0 + (4.0 if hr == 3 else (-5.0 if hr == 11 else 0.0))
            bars.append({
                "t": start_utc + hr * 3600.0,
                "o": 3600.0,
                "h": max(3601.0, px + 2.0),
                "l": min(3599.0, px - 2.0),
                "c": 3600.2,
                "v": 1000.0,
            })
        liq = smc_detectors.detect_liquidity(bars, digits=2)
        pool_kinds = {z["pool_kind"] for z in liq["zones"]}
        self.assertIn("SESSION_HIGH", pool_kinds)
        self.assertIn("SESSION_LOW", pool_kinds)

    def test_mtf_confluence_and_agent_sync_marks_zones_on_chart(self):
        m5_bars = _build_smc_bullish_bars()
        h1_bars = _build_htf_bullish_bars()
        ctrl = self.app.chart_controller

        summary = ctrl.sync_market_analysis(
            "XAUUSDc", "M5", m5_bars, mtf_bars={"H1": h1_bars}, point=0.001, digits=3,
        )
        self.assertEqual(summary["bias"], "BULLISH")
        self.assertEqual(summary["alignment"], "ALIGNED_BULLISH")
        self.assertGreater(summary["confluence_score"], 0.7)
        self.assertTrue(len(summary["confluent_matches"]) >= 1)

        # Verify both H1 and M5 objects are registered with their true source timeframe
        all_objs = self.app.chart_registry.list_objects(symbol="XAUUSDc")
        self.assertGreater(len(all_objs), 0)
        for obj in all_objs:
            self.assertValidChartObject(obj)

        h1_objs = self.app.chart_registry.list_objects(symbol="XAUUSDc", timeframe="H1")
        m5_objs = self.app.chart_registry.list_objects(symbol="XAUUSDc", timeframe="M5")
        self.assertTrue(len(h1_objs) >= 1)
        self.assertTrue(len(m5_objs) >= 1)
        self.assertTrue(all(o["meta"].get("source_timeframe") == "H1" for o in h1_objs))
        self.assertTrue(any(o["meta"].get("htf_confluence") is True for o in m5_objs))

        # Verify concise visual activity stream & AI cursor updated
        events = ctrl.activity.list_events(limit=20)
        emitted_types = {e["type"] for e in events}
        self.assertIn("BIAS_CHANGED", emitted_types)
        self.assertIn("MARKING_FVG", emitted_types)
        self.assertIn("MARKING_ORDER_BLOCK", emitted_types)
        self.assertIn("LIQUIDITY_SWEEP_DETECTED", emitted_types)
        for ev in events:
            self.assertIn(ev["type"], ACTIVITY_TYPES)
            self.assertLessEqual(len(ev["label"]), 110)

        vp = ctrl.viewport.to_dict()
        self.assertEqual(vp["bias"], "BULLISH")
        self.assertIsNotNone(vp["ai_cursor"]["price"])
        self.assertIsNotNone(vp["ai_cursor"]["t"])

    def test_council_run_projects_signal_and_plan_into_chart_registry(self):
        code, res = self.app.run_council_async("XAUUSDc", "M5", source="demo")
        self.assertEqual(code, 202)
        job_id = res["job_id"]
        deadline = time.time() + 8.0
        status = {}
        while time.time() < deadline:
            _c, status = self.app.council_status(job_id)
            if status.get("status") != "running":
                break
            time.sleep(0.02)
        self.assertEqual(status.get("status"), "done")
        # FakeFCC produces an approved BUY verdict -> verify signal_marker & entry_plan are projected
        plans = self.app.chart_registry.list_objects(symbol="XAUUSDc", kind="entry_plan", state="active")
        signals = self.app.chart_registry.list_objects(symbol="XAUUSDc", kind="signal_marker", state="active")
        self.assertTrue(len(plans) >= 1)
        self.assertTrue(len(signals) >= 1)
        self.assertEqual(plans[-1]["source"]["decision_id"], status["result"]["id"])


class Test2ChartManipulationAndLifecycle(Phase4ChartTestBase):
    """Test 2 (Chart Manipulation): Timeframe/symbol switch, CRUD, tick dedup, and bar auto-mitigation/expiry."""

    def test_programmatic_navigation_crud_and_dedup(self):
        ctrl = self.app.chart_controller
        reg = self.app.chart_registry

        # Switch symbol & timeframe + zoom & pan
        ctrl.set_symbol("BTCUSDc", "M15", price=46950.0, t=1700000000.0)
        ctrl.set_timeframe("H1", price=47000.0, t=1700003600.0)
        ctrl.zoom_to_range(1699950000.0, 1700003600.0, 46500.0, 47500.0)
        vp = ctrl.pan_to_price_zone(46800.0, 47100.0, t=1700003600.0, mark_focus=True)
        self.assertEqual(vp["symbol"], "BTCUSDc")
        self.assertEqual(vp["timeframe"], "H1")
        self.assertEqual(vp["focus_price_low"], 46800.0)
        self.assertEqual(vp["focus_price_high"], 47100.0)

        # Draw horizontal line, trendline, price zone, FVG, OB, liquidity zone
        hl = ctrl.draw_horizontal_line(47050.0, "Weekly Open", dedup_key="hl:weekly_open")
        tl = ctrl.draw_trendline(1699990000.0, 46600.0, 1700003600.0, 47000.0, "Ascending Support", dedup_key="tl:main")
        pz = ctrl.draw_price_zone(47200.0, 47350.0, "Supply Cap", bias="BEARISH", dedup_key="pz:supply_1")
        fvg = ctrl.mark_fvg(46850.0, 46920.0, bias="BULLISH", t0=1700000000.0, dedup_key="fvg:manual_1")
        ob = ctrl.mark_order_block(46700.0, 46780.0, bias="BULLISH", t0=1700000000.0, dedup_key="ob:manual_1")
        lz = ctrl.mark_liquidity_zone(47400.0, 47420.0, pool_kind="EQH", t0=1700000000.0, dedup_key="lz:eqh_1")

        for obj in (hl, tl, pz, fvg, ob, lz):
            self.assertValidChartObject(obj)

        count_before = len(reg.list_objects(symbol="BTCUSDc", timeframe="H1"))

        # Repeated AGI tick upsert with identical (symbol, timeframe, kind, dedup_key) MUST update in-place
        self.now[0] += 60.0
        fvg_tick2 = ctrl.mark_fvg(46860.0, 46920.0, bias="BULLISH", t0=1700000000.0,
                                  label="Bull FVG (Partially Mitigated)", probability=0.79, dedup_key="fvg:manual_1")
        self.assertEqual(fvg_tick2["id"], fvg["id"])
        self.assertEqual(fvg_tick2["created_at"], fvg["created_at"])
        self.assertEqual(fvg_tick2["coords"]["p0"], 46860.0)
        self.assertEqual(fvg_tick2["probability"], 0.79)
        self.assertEqual(len(reg.list_objects(symbol="BTCUSDc", timeframe="H1")), count_before)

        # Repeated sync_market_analysis ticks produce zero duplicates
        bars = _build_smc_bullish_bars()
        ctrl.sync_market_analysis("XAUUSDc", "M5", bars, point=0.001, digits=3)
        n_first = len(reg.list_objects(symbol="XAUUSDc", timeframe="M5"))
        ctrl.sync_market_analysis("XAUUSDc", "M5", bars, point=0.001, digits=3)
        n_second = len(reg.list_objects(symbol="XAUUSDc", timeframe="M5"))
        self.assertEqual(n_first, n_second)

        # Update & delete object
        updated_hl = ctrl.update_object(hl["id"], price=47075.0, label="Adjusted Weekly Open")
        self.assertEqual(updated_hl["coords"]["price"], 47075.0)
        self.assertEqual(updated_hl["label"], "Adjusted Weekly Open")

        self.assertTrue(ctrl.delete_object(tl["id"]))
        self.assertIsNone(reg.get(tl["id"]))

    def test_auto_reconcile_mitigates_consumes_and_expires_on_new_bars(self):
        ctrl = self.app.chart_controller
        reg = self.app.chart_registry
        ctrl.set_symbol("XAUUSDc", "M5")
        t_anchor = self.now[0]

        fvg_bull = ctrl.mark_fvg(3600.0, 3604.0, bias="BULLISH", t0=t_anchor, dedup_key="fvg:test_fill")
        ob_bull = ctrl.mark_order_block(3592.0, 3595.0, bias="BULLISH", t0=t_anchor, dedup_key="ob:test_break")
        liq_bsl = ctrl.mark_liquidity_zone(3614.5, 3615.0, pool_kind="EQH", t0=t_anchor, dedup_key="liq:test_sweep")
        expiring_zone = ctrl.draw_price_zone(
            3620.0, 3622.0, "Short-Lived Focus", t0=t_anchor,
            expires_at=t_anchor + 600.0, dedup_key="pz:expiring",
        )
        ttl_bars_zone = ctrl.draw_price_zone(
            3625.0, 3627.0, "Two-Bar TTL", t0=t_anchor,
            meta={"ttl_bars": 2}, dedup_key="pz:ttl_bars",
        )

        # Bar 1 (t + 300): dips to 3594.0 -> fills FVG (<=3600.0) and taps OB [3592, 3595] WITHOUT breaking it (close=3597)
        bar_1 = {"t": t_anchor + 300.0, "o": 3605.0, "h": 3606.0, "l": 3594.0, "c": 3597.0, "v": 900.0}
        res1 = reg.reconcile_with_bars("XAUUSDc", "M5", [bar_1])
        self.assertEqual(res1["counts"]["mitigated"], 1)
        self.assertEqual(res1["counts"]["expired"], 0)
        self.assertEqual(reg.get(fvg_bull["id"])["state"], "mitigated")
        self.assertEqual(reg.get(expiring_zone["id"])["state"], "active")
        self.assertEqual(reg.get(ttl_bars_zone["id"])["state"], "active")
        ob_after_tap = reg.get(ob_bull["id"])
        self.assertEqual(ob_after_tap["state"], "active")
        self.assertTrue(ob_after_tap["meta"].get("tapped"))

        # Bar 2 (t + 600): spikes to 3616.2 (sweeping BSL > 3615.0) and reaches expires_at (t_anchor + 600) + ttl_bars=2
        bar_2 = {"t": t_anchor + 600.0, "o": 3597.0, "h": 3616.2, "l": 3596.5, "c": 3612.0, "v": 1200.0}
        res2 = reg.reconcile_with_bars("XAUUSDc", "M5", [bar_1, bar_2])
        self.assertEqual(res2["counts"]["consumed"], 1)
        self.assertEqual(res2["counts"]["expired"], 2)
        self.assertEqual(reg.get(liq_bsl["id"])["state"], "consumed")
        self.assertEqual(reg.get(expiring_zone["id"])["state"], "expired")
        self.assertEqual(reg.get(ttl_bars_zone["id"])["state"], "expired")

        # Bar 3 (t + 900): closes at 3589.5 (< 3592.0) -> breaks Bullish Order Block -> mitigated
        bar_3 = {"t": t_anchor + 900.0, "o": 3612.0, "h": 3612.5, "l": 3588.0, "c": 3589.5, "v": 1500.0}
        res3 = reg.reconcile_with_bars("XAUUSDc", "M5", [bar_1, bar_2, bar_3])
        self.assertEqual(res3["counts"]["mitigated"], 1)
        self.assertEqual(reg.get(ob_bull["id"])["state"], "mitigated")

    def test_bearish_lifecycle_and_bounded_registry_eviction(self):
        small_reg = ChartObjectRegistry(self.tmp, filename="bounded_test.json", max_objects=32, clock=lambda: self.now[0])
        t0 = self.now[0]
        # Insert 20 mitigated objects then 20 active objects -> bounded at 32, all 20 active MUST survive
        for idx in range(20):
            small_reg.upsert({
                "kind": "fvg", "symbol": "XAUUSDc", "timeframe": "M5",
                "dedup_key": f"mit_{idx}", "coords": {"t0": t0, "p0": 3500 + idx, "p1": 3501 + idx},
                "bias": "BEARISH", "state": "mitigated",
            })
        active_ids = []
        for idx in range(20):
            obj = small_reg.upsert({
                "kind": "order_block", "symbol": "XAUUSDc", "timeframe": "M5",
                "dedup_key": f"act_{idx}", "coords": {"t0": t0, "p0": 3600 + idx, "p1": 3601 + idx},
                "bias": "BEARISH", "state": "active",
            })
            active_ids.append(obj["id"])
        self.assertEqual(len(small_reg.list_objects()), 32)
        for aid in active_ids:
            self.assertIsNotNone(small_reg.get(aid))

        # Bearish FVG fill + Bearish OB break + SSL sweep
        bfvg = small_reg.upsert({
            "kind": "fvg", "symbol": "BTCUSDc", "timeframe": "M5", "dedup_key": "bfvg_1",
            "coords": {"t0": t0, "t1": t0, "p0": 47000.0, "p1": 47100.0},
            "bias": "BEARISH", "state": "active",
        })
        bob = small_reg.upsert({
            "kind": "order_block", "symbol": "BTCUSDc", "timeframe": "M5", "dedup_key": "bob_1",
            "coords": {"t0": t0, "t1": t0, "p0": 47150.0, "p1": 47250.0},
            "bias": "BEARISH", "state": "active",
        })
        ssl = small_reg.upsert({
            "kind": "liquidity_zone", "symbol": "BTCUSDc", "timeframe": "M5", "dedup_key": "ssl_1",
            "coords": {"t0": t0, "t1": t0, "p0": 46800.0, "p1": 46810.0},
            "bias": "NEUTRAL", "state": "active", "meta": {"pool_kind": "EQL", "pool_side": "SSL"},
        })
        bars = [
            {"t": t0 + 300.0, "o": 46950.0, "h": 46960.0, "l": 46750.0, "c": 46850.0, "v": 100.0},  # sweeps SSL
            {"t": t0 + 600.0, "o": 46850.0, "h": 47300.0, "l": 46840.0, "c": 47280.0, "v": 200.0},  # fills Bearish FVG & breaks Bearish OB
        ]
        res = small_reg.reconcile_with_bars("BTCUSDc", "M5", bars)
        self.assertEqual(res["counts"]["consumed"], 1)
        self.assertEqual(res["counts"]["mitigated"], 2)
        self.assertEqual(small_reg.get(ssl["id"])["state"], "consumed")
        self.assertEqual(small_reg.get(bfvg["id"])["state"], "mitigated")
        self.assertEqual(small_reg.get(bob["id"])["state"], "mitigated")


class Test3TradePreparationProjection(Phase4ChartTestBase):
    """Test 3 (Trade Preparation): Entry, SL, TP, Position Size, and R:R projected as structured chart objects."""

    def test_entry_sl_tp_position_size_rr_projection_and_modification(self):
        ctrl = self.app.chart_controller
        reg = self.app.chart_registry
        ctrl.set_symbol("XAUUSDc", "M5")
        t0 = 1700010000.0

        plan = ctrl.mark_entry_sl_tp(
            side="BUY",
            entry=3600.0,
            sl=3592.0,
            tp=3620.0,
            position_size=0.25,
            t0=t0,
            t1=t0 + 3600.0,
            dedup_key="plan:gold_long_1",
        )
        self.assertValidChartObject(plan)
        self.assertEqual(plan["kind"], "entry_plan")
        self.assertEqual(plan["bias"], "BULLISH")
        self.assertAlmostEqual(plan["coords"]["price"], 3600.0)
        self.assertAlmostEqual(plan["coords"]["p0"], 3592.0)
        self.assertAlmostEqual(plan["coords"]["p1"], 3620.0)
        self.assertAlmostEqual(plan["meta"]["entry"], 3600.0)
        self.assertAlmostEqual(plan["meta"]["sl"], 3592.0)
        self.assertAlmostEqual(plan["meta"]["tp"], 3620.0)
        self.assertAlmostEqual(plan["meta"]["position_size"], 0.25)
        self.assertAlmostEqual(plan["meta"]["rr"], 2.5, places=3)
        self.assertEqual(plan["meta"]["profit_zone"], [3600.0, 3620.0])
        self.assertEqual(plan["meta"]["loss_zone"], [3592.0, 3600.0])

        # Directional validation rejects malformed SL/TP ordering
        with self.assertRaises(ValueError):
            ctrl.mark_entry_sl_tp("BUY", entry=3600.0, sl=3605.0, tp=3620.0, position_size=0.1)
        with self.assertRaises(ValueError):
            ctrl.mark_entry_sl_tp("SELL", entry=3600.0, sl=3595.0, tp=3580.0, position_size=0.1)

        # Modify SL -> updates coords, recalculates R:R, and emits MODIFYING_SL_TP
        updated = ctrl.update_object(plan["id"], sl=3595.0)
        self.assertAlmostEqual(updated["coords"]["p0"], 3595.0)
        self.assertAlmostEqual(updated["meta"]["rr"], 4.0, places=3)
        self.assertEqual(ctrl.activity.latest()["type"], "MODIFYING_SL_TP")

        # Execution lifecycle notifications emit SUBMITTING_ORDER and CLOSING_POSITION
        sub_ev = ctrl.notify_order_submitted("BUY", 3600.0, 0.25, sl=3595.0, tp=3620.0, ticket=9001, t=t0 + 60)
        self.assertEqual(sub_ev["type"], "SUBMITTING_ORDER")

        # Reconcile TP hit on subsequent candle
        tp_bar = {"t": t0 + 300.0, "o": 3602.0, "h": 3621.5, "l": 3601.0, "c": 3620.5, "v": 1100.0}
        reg.reconcile_with_bars("XAUUSDc", "M5", [tp_bar])
        resolved = reg.get(plan["id"])
        self.assertEqual(resolved["state"], "consumed")
        self.assertEqual(resolved["meta"]["outcome"], "TP_HIT")

        close_ev = ctrl.notify_position_closed(3620.5, side="BUY", pnl=512.5, reason="TP_HIT", t=t0 + 300.0)
        self.assertEqual(close_ev["type"], "CLOSING_POSITION")


class Test7OnlyViewHttpAndPersistence(Phase4ChartTestBase):
    """Test 7 (Only View): HTTP mutations on /api/chart/* return 403 only_view_enforced; GET + persistence work."""

    def setUp(self):
        super().setUp()
        # Ephemeral OS port=0 ONLY (never bind 8788 or 8789)
        self.server = make_server(self.app, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.assertNotIn(self.port, (8788, 8789))
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        try:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=3.0)
        finally:
            super().tearDown()

    def _http(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with _OPENER.open(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            try:
                payload = json.loads(err.read().decode("utf-8"))
            finally:
                err.close()
            return err.code, payload

    def test_only_view_rejects_post_put_patch_delete_and_serves_readonly_get(self):
        ctrl = self.app.chart_controller
        ctrl.set_symbol("XAUUSDc", "M15", price=3602.5, t=1700010000.0)
        fvg = ctrl.mark_fvg(3598.0, 3601.5, bias="BULLISH", t0=1700010000.0, dedup_key="fvg:http_1")
        plan = ctrl.mark_entry_sl_tp("SELL", entry=3610.0, sl=3615.0, tp=3598.0,
                                     position_size=0.10, t0=1700010000.0, dedup_key="plan:http_1")

        # Every external HTTP mutation verb to /api/chart/* MUST be rejected with 403 only_view_enforced
        mutation_targets = [
            ("POST", "/api/chart/objects", {"kind": "horizontal_line", "price": 3500.0}),
            ("PUT", f"/api/chart/objects/{fvg['id']}", {"label": "Hacked by viewer"}),
            ("PATCH", f"/api/chart/objects/{plan['id']}", {"sl": 9999.0}),
            ("DELETE", f"/api/chart/objects/{fvg['id']}", None),
            ("POST", "/api/chart/viewport", {"timeframe": "H4"}),
            ("PUT", "/api/chart/activity", {"type": "SUBMITTING_ORDER"}),
            ("DELETE", "/api/chart", None),
        ]
        for verb, path, payload in mutation_targets:
            status, data = self._http(verb, path, payload)
            self.assertEqual(status, 403, f"Expected 403 for {verb} {path}, got {status}: {data}")
            self.assertFalse(data["ok"])
            self.assertEqual(data["error"], "only_view_enforced")
            self.assertTrue(isinstance(data.get("message"), str) and len(data["message"]) > 10)

        # Verify viewer attempts did NOT mutate any backend state
        self.assertIsNotNone(self.app.chart_registry.get(fvg["id"]))
        self.assertEqual(self.app.chart_registry.get(plan["id"])["meta"]["sl"], 3615.0)
        self.assertEqual(self.app.chart_controller.viewport.timeframe, "M15")

        # GET /api/chart/objects with filters
        code, objs_res = self._http("GET", "/api/chart/objects?symbol=XAUUSDc&timeframe=M15&state=active")
        self.assertEqual(code, 200)
        self.assertTrue(objs_res["ok"])
        self.assertTrue(objs_res["only_view"])
        self.assertEqual(objs_res["count"], 2)

        # GET /api/chart/viewport
        code, vp_res = self._http("GET", "/api/chart/viewport")
        self.assertEqual(code, 200)
        self.assertEqual(vp_res["viewport"]["symbol"], "XAUUSDc")
        self.assertEqual(vp_res["viewport"]["timeframe"], "M15")
        self.assertEqual(vp_res["ai_cursor"]["price"], 3610.0)

        # GET /api/chart/activity with since_seq incremental polling
        code, act_res = self._http("GET", "/api/chart/activity?limit=10")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(act_res["count"], 3)
        seq_checkpoint = act_res["events"][0]["seq"]
        code, delta_res = self._http("GET", f"/api/chart/activity?since_seq={seq_checkpoint}&limit=10")
        self.assertEqual(code, 200)
        self.assertTrue(all(e["seq"] > seq_checkpoint for e in delta_res["events"]))

        # GET /api/state includes additive chart_workspace summary
        code, state_res = self._http("GET", "/api/state")
        self.assertEqual(code, 200)
        ws = state_res.get("chart_workspace")
        self.assertIsInstance(ws, dict)
        self.assertTrue(ws["only_view"])
        self.assertEqual(ws["active_object_count"], 2)
        self.assertEqual(ws["viewport"]["timeframe"], "M15")
        self.assertEqual(ws["ai_cursor"]["action"], "CALCULATING_ENTRY")
        self.assertIsNotNone(ws["latest_activity"])

    def test_persistence_reload_survives_restart(self):
        ctrl = self.app.chart_controller
        ctrl.set_symbol("BTCUSDc", "H1", price=47120.0, t=1700010000.0)
        ctrl.zoom_to_range(1700000000.0, 1700010000.0, 46800.0, 47400.0)
        ob = ctrl.mark_order_block(46900.0, 47020.0, bias="BULLISH", t0=1700006400.0, dedup_key="ob:persist_1")
        plan = ctrl.mark_entry_sl_tp("BUY", entry=47000.0, sl=46850.0, tp=47375.0,
                                     position_size=0.05, t0=1700010000.0, dedup_key="plan:persist_1")
        last_seq_before = ctrl.activity.latest_seq()

        # Reload into fresh Registry / Viewport / Activity / Controller instances from same state_dir
        reg2 = ChartObjectRegistry(self.tmp, clock=lambda: self.now[0])
        vp2 = AgentViewportState(self.tmp, clock=lambda: self.now[0])
        act2 = AgentActivityFeed(self.tmp, clock=lambda: self.now[0])
        ctrl2 = AgentChartController(reg2, self.tmp, viewport=vp2, activity=act2, clock=lambda: self.now[0])

        self.assertIsNotNone(reg2.get(ob["id"]))
        self.assertIsNotNone(reg2.get(plan["id"]))
        self.assertEqual(reg2.get(plan["id"])["meta"]["rr"], 2.5)
        self.assertEqual(vp2.symbol, "BTCUSDc")
        self.assertEqual(vp2.timeframe, "H1")
        self.assertEqual(vp2.to_dict()["ai_cursor"]["price"], 47000.0)
        self.assertEqual(act2.latest_seq(), last_seq_before)

        # Dedup index also survived reload: upserting ob:persist_1 keeps original id
        ob_after = ctrl2.mark_order_block(46910.0, 47020.0, bias="BULLISH", t0=1700006400.0, dedup_key="ob:persist_1")
        self.assertEqual(ob_after["id"], ob["id"])
        self.assertEqual(act2.latest_seq(), last_seq_before + 1)


if __name__ == "__main__":
    unittest.main()
