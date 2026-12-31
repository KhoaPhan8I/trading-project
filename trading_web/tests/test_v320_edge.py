"""Unit tests for SuperChart AGI v3.2.0:
- Read-only backtest harness (feature parity, SL-wins-ties, BE/ATR trailing,
  fixed-fraction vs live-rule sizing, 4-fold walk-forward, static read-only check).
- ``live.one_entry_per_signal_bar`` (audit reason ``one_entry_per_bar``).
- ``live.pyramid_requires_breakeven`` (audit reason ``pyramid_needs_breakeven``).
- ``live.sizing_equity_basis = "min_balance_equity"`` (inflated/deflated magic 0 P&L).
- Version and default config / profile contract.
"""
from __future__ import annotations

import copy
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from trading_web import live_auto, quant_gold  # noqa: E402
from trading_web.app import APP_VERSION, load_config  # noqa: E402
from trading_web.live_broker import evaluate_live_order, resolve_sizing_equity  # noqa: E402
from trading_web.onchart_bridge import indicators  # noqa: E402
from trading_web.tests.test_phase4 import LiveAutoBase, LiveAutoMockBroker, MAGIC  # noqa: E402
from trading_web.tests.test_x10_upgrade import _trend_bars  # noqa: E402
from trading_web.tools import backtest_quant as bt  # noqa: E402


def _verdict(
    *,
    vid: str = "dec_v320",
    symbol: str = "XAUUSDc",
    timeframe: str = "M5",
    action: str = "BUY",
    entry: float = 3600.2,
    sl: float = 3594.2,
    tp: float = 3615.2,
    bar_time: int = 1790000100,
    lot: float = 0.15,
) -> dict:
    return {
        "id": vid,
        "symbol": symbol,
        "timeframe": timeframe,
        "action": action,
        "side": action,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "lot": lot,
        "bar_time": bar_time,
        "confidence": 0.80,
        "uncertainty": 0.20,
        "regime": "TREND_UP" if action == "BUY" else "TREND_DOWN",
        "votes": {
            "bull": 1.0 if action == "BUY" else 0.0,
            "bear": 1.0 if action == "SELL" else 0.0,
            "neutral": 0.0,
        },
        "risk": {"approved": True, "veto": False, "rr": 2.5},
        "fcc": {"healthy": True},
    }


def _quote_meta(bid: float = 3600.0, ask: float = 3600.2, spread: float = 200.0) -> dict:
    return {
        "symbol": "XAUUSDc",
        "bid": bid,
        "ask": ask,
        "spread_points": spread,
        "point": 0.001,
        "digits": 3,
        "tick_size": 0.001,
        "tick_value": 0.1,
        "contract_size": 1.0,
        "lot_min": 0.01,
        "lot_step": 0.01,
        "lot_max": 50.0,
    }


class BacktestHarnessTests(unittest.TestCase):
    def test_precompute_features_matches_indicators_closed_and_forming(self):
        bars = _trend_bars("UP", n=90, start_price=3550.0, t0=1790000000)
        closed_feats, atr_closed, forming_feats = bt.precompute_features_series(
            bars, point=0.001, digits=3, include_forming=True,
        )
        num_keys = (
            "last_close", "ema20", "ema50", "ema200", "ema20_slope", "ema50_slope",
            "rsi14", "atr14", "atr_pct", "adx14", "macd_hist", "momentum_5_pct", "range_pos",
        )
        exact_keys = ("ready", "bos", "trend", "bars_count")
        for i in range(len(bars)):
            ref = indicators.compute_features(bars[:i + 1], point=0.001, digits=3)
            got = closed_feats[i]
            for k in exact_keys:
                self.assertEqual(got[k], ref[k], f"closed bar {i} key={k}")
            for k in num_keys:
                rv, gv = ref[k], got[k]
                if rv is None:
                    self.assertIsNone(gv, f"closed bar {i} key={k}")
                else:
                    self.assertIsNotNone(gv, f"closed bar {i} key={k}")
                    self.assertAlmostEqual(gv, rv, delta=1e-9, msg=f"closed bar {i} key={k}")
            if i >= bt.DEFAULT_WARMUP:
                self.assertAlmostEqual(atr_closed[i], ref["atr14"], delta=1e-9)
                b = bars[i]
                fb = {"t": b["t"], "o": b["o"], "h": b["o"], "l": b["o"], "c": b["o"], "v": 1.0}
                ref_f = indicators.compute_features(bars[:i] + [fb], point=0.001, digits=3)
                got_f = forming_feats[i]
                self.assertIsNotNone(got_f)
                for k in exact_keys:
                    self.assertEqual(got_f[k], ref_f[k], f"forming bar {i} key={k}")
                for k in num_keys:
                    rv, gv = ref_f[k], got_f[k]
                    if rv is None:
                        self.assertIsNone(gv, f"forming bar {i} key={k}")
                    else:
                        self.assertAlmostEqual(gv, rv, delta=1e-9, msg=f"forming bar {i} key={k}")

    def test_simulate_trades_on_synthetic_trend_uses_real_quant_gold(self):
        cfg = load_config(profile="xauusd_x10_live")
        bars = _trend_bars("UP", n=140, start_price=3500.0, t0=1790000000)
        sym_info = dict(bt.DEFAULT_SYMBOL_INFO)
        closed_feats, atr_closed, forming_feats = bt.precompute_features_series(
            bars, point=0.001, digits=3, include_forming=True,
        )
        sigs_bc = bt.generate_signals(
            bars, sym_info, cfg["risk"], closed_feats, forming_feats, timing="bar_close",
        )
        self.assertGreater(len(sigs_bc), 0)
        trades, _ = bt.simulate_trades(bars, sym_info, sigs_bc, atr_closed, spread_points=200.0)
        self.assertGreater(len(trades), 0)
        for tr in trades:
            self.assertIn(tr["side"], ("BUY", "SELL"))
            self.assertIn(tr["exit_reason"], ("SL", "TP", "BREAKEVEN", "ATR_TRAILING"))

    def test_sl_wins_ties_when_sl_and_tp_both_hit_same_bar(self):
        sym_info = dict(bt.DEFAULT_SYMBOL_INFO)
        t0 = 1790000000
        bars = [{"t": float(t0 + i * 300), "o": 3600.0, "h": 3601.0, "l": 3599.0, "c": 3600.0, "v": 10.0}
                for i in range(60)]
        # Bar 51 hits BOTH SL (3595.0) and TP (3610.0) -> SL MUST win
        bars[51] = {"t": float(t0 + 51 * 300), "o": 3600.0, "h": 3615.0, "l": 3590.0, "c": 3605.0, "v": 100.0}
        sigs = {51: {"qualified": True, "action": "BUY", "entry": 3600.2, "sl": 3595.2, "tp": 3612.7,
                     "rsi14": 55.0, "adx14": 30.0}}
        trades, unclosed = bt.simulate_trades(bars, sym_info, sigs, [3.0] * len(bars), spread_points=200.0)
        self.assertEqual(unclosed, 0)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], "SL")
        self.assertAlmostEqual(trades[0]["pnl_r"], -1.0, places=4)

        # Same check for SELL
        bars[52] = {"t": float(t0 + 52 * 300), "o": 3600.0, "h": 3615.0, "l": 3580.0, "c": 3598.0, "v": 100.0}
        sigs_s = {52: {"qualified": True, "action": "SELL", "entry": 3600.0, "sl": 3605.0, "tp": 3587.5,
                       "rsi14": 45.0, "adx14": 30.0}}
        trades_s, _ = bt.simulate_trades(bars, sym_info, sigs_s, [3.0] * len(bars), spread_points=200.0)
        self.assertEqual(len(trades_s), 1)
        self.assertEqual(trades_s[0]["exit_reason"], "SL")
        self.assertAlmostEqual(trades_s[0]["pnl_r"], -1.0, places=4)

    def test_be_and_atr_trailing_trigger_and_exit(self):
        sym_info = dict(bt.DEFAULT_SYMBOL_INFO)
        t0 = 1790000000
        # Entry BUY at 3600.2, SL=3590.2 (R=10.0), TP=3650.2, ATR=4.0
        bars = [{"t": float(t0 + i * 300), "o": 3600.0, "h": 3601.0, "l": 3599.0, "c": 3600.0, "v": 10.0}
                for i in range(60)]
        # Bar 51 closes at +1.1R (3611.2) -> BE SL = 3600.2 + max(0.15*4.0=0.6, 0.2) = 3600.8
        bars[51] = {"t": float(t0 + 51 * 300), "o": 3600.0, "h": 3612.0, "l": 3599.5, "c": 3611.2, "v": 50.0}
        # Bar 52 dips to 3600.5 -> exits at BREAKEVEN 3600.8 (+0.06R)
        bars[52] = {"t": float(t0 + 52 * 300), "o": 3611.0, "h": 3611.5, "l": 3600.5, "c": 3602.0, "v": 50.0}
        sigs = {51: {"qualified": True, "action": "BUY", "entry": 3600.2, "sl": 3590.2, "tp": 3650.2,
                     "rsi14": 58.0, "adx14": 30.0}}
        trades, _ = bt.simulate_trades(bars, sym_info, sigs, [4.0] * len(bars), spread_points=200.0)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], "BREAKEVEN")
        self.assertAlmostEqual(trades[0]["exit_price"], 3600.8, places=3)
        self.assertGreater(trades[0]["pnl_r"], 0.0)

        # Now push bar 52 to +2.2R close (3622.2) -> ATR_TRAILING SL = max(3610.2, 3622.2 - 4.0) = 3618.2
        bars[52] = {"t": float(t0 + 52 * 300), "o": 3611.2, "h": 3623.0, "l": 3610.0, "c": 3622.2, "v": 50.0}
        bars[53] = {"t": float(t0 + 53 * 300), "o": 3622.0, "h": 3622.5, "l": 3617.5, "c": 3618.0, "v": 50.0}
        trades_tr, _ = bt.simulate_trades(bars, sym_info, sigs, [4.0] * len(bars), spread_points=200.0)
        self.assertEqual(len(trades_tr), 1)
        self.assertEqual(trades_tr[0]["exit_reason"], "ATR_TRAILING")
        self.assertAlmostEqual(trades_tr[0]["exit_price"], 3618.2, places=3)
        self.assertAlmostEqual(trades_tr[0]["pnl_r"], 1.8, places=3)

    def test_equity_curves_ff_vs_live_rule_and_floor_skip(self):
        sym_info = dict(bt.DEFAULT_SYMBOL_INFO)
        # Wide SL (15.0) at 600 USC -> 0.15 lot risks 225/600 = 37.5% > 32% -> skipped in live rule!
        trades = [
            {"entry_idx": 50, "exit_idx": 52, "side": "BUY", "entry": 3600.2, "initial_sl": 3585.2,
             "tp": 3637.7, "exit_price": 3637.7, "pnl_r": 2.5, "month": "2026-01", "fold": 1},
            {"entry_idx": 55, "exit_idx": 57, "side": "BUY", "entry": 3600.2, "initial_sl": 3595.2,
             "tp": 3612.7, "exit_price": 3612.7, "pnl_r": 2.5, "month": "2026-01", "fold": 1},
        ]
        eq = bt.evaluate_equity_curves(trades, sym_info, risk_pct=12.0, start_equity=600.0)
        self.assertEqual(eq["live_skipped"], 1)
        self.assertEqual(eq["live_trades"], 1)
        # FF compounds both trades: 600 * 1.3 * 1.3 = 1014.0
        self.assertAlmostEqual(eq["final_eq_ff"], 1014.0, places=2)
        # Live only trades the second (sl_dist=5.0 -> raw 12%*600/500 = 0.144 -> promoted 0.15 lot * 12.5 * 100 = +187.5)
        self.assertAlmostEqual(eq["final_eq_live"], 787.5, places=2)

    def test_walk_forward_flags_insignificant_folds_under_30_trades(self):
        sym_info = dict(bt.DEFAULT_SYMBOL_INFO)
        t0 = 1790000000
        bars = [{"t": float(t0 + i * 300), "o": 3600.0, "h": 3601.0, "l": 3599.0, "c": 3600.0, "v": 10.0}
                for i in range(200)]
        trades = [
            {"entry_idx": 60, "exit_idx": 62, "side": "BUY", "entry": 3600.2, "initial_sl": 3595.2,
             "tp": 3612.7, "exit_price": 3612.7, "pnl_r": 2.5, "month": "2026-01", "fold": 1}
        ]
        folds = bt.split_walk_forward(trades, bars, sym_info)
        self.assertEqual(len(folds), 4)
        self.assertFalse(folds[0]["significant"])
        self.assertFalse(folds[1]["significant"])
        chk = bt.check_oos_pass(folds, folds, bt.summarize_trades(trades, sym_info),
                                bt.summarize_trades(trades, sym_info), [], [], sym_info)
        self.assertFalse(chk["passed"])
        self.assertTrue(any("fold_trades<30" in r for r in chk["reasons"]))

    def test_backtest_tool_is_strictly_read_only_static_check(self):
        path = os.path.join(ROOT, "trading_web", "tools", "backtest_quant.py")
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        for forbidden in ("order_send", "order_check", "positions_get", "orders_get", "history_deals_get"):
            self.assertIsNone(re.search(r"\b" + forbidden + r"\b", src), f"forbidden symbol {forbidden} in backtest_quant.py")


class V320LiveGuardsTests(LiveAutoBase):
    enable_live = True
    scenario = "buy_approve"

    def test_one_entry_per_signal_bar_pure_and_live_integration(self):
        base_cfg = load_config()["live"]
        on_cfg = {**base_cfg, "max_positions": 2, "max_positions_per_symbol": 2,
                  "max_risk_pct": 12.0, "hard_max_risk_pct": 32.0, "min_target_lot": 0.15,
                  "max_volume": 3.0, "one_entry_per_signal_bar": True}
        off_cfg = {**on_cfg, "one_entry_per_signal_bar": False}
        acct = {"equity": 600.0, "balance": 600.0}
        quote = _quote_meta()
        limits = {"min_confidence": 0.58, "max_uncertainty": 0.55, "min_rr": 2.0, "max_daily_trades": 25}
        bar_t = 1790000100
        now_t = float(bar_t + 30)
        v = _verdict(bar_time=bar_t)

        # Flag ON blocks via last_entry_bar_ts, last_entry_ts bucket, positions_own, tracked_open
        g_bt = live_auto.evaluate_live_auto_entry(
            v, account=acct, positions_own=[], quote=quote, day_state={"start_equity": 600.0},
            live_cfg=on_cfg, risk_limits=limits, fcc_healthy=True,
            perf_day={"trades": 1, "last_entry_bar_ts": {"XAUUSDc": bar_t}}, now=now_t + 600,
        )
        self.assertFalse(g_bt["approved"])
        self.assertTrue(any(r.startswith("one_entry_per_bar") for r in g_bt["reasons"]), g_bt["reasons"])

        g_ts = live_auto.evaluate_live_auto_entry(
            _verdict(bar_time=bar_t + 999), account=acct, positions_own=[], quote=quote,
            day_state={"start_equity": 600.0}, live_cfg=on_cfg, risk_limits=limits, fcc_healthy=True,
            perf_day={"trades": 1, "last_entry_ts": {"XAUUSDc": now_t}}, now=now_t + 45,
        )
        self.assertFalse(g_ts["approved"])
        self.assertTrue(any(r.startswith("one_entry_per_bar") for r in g_ts["reasons"]), g_ts["reasons"])

        g_pos = live_auto.evaluate_live_auto_entry(
            _verdict(bar_time=bar_t + 999), account=acct,
            positions_own=[{"ticket": 1, "symbol": "XAUUSDc", "side": "BUY", "sl": 3600.5, "entry": 3600.2,
                            "time": int(now_t), "magic": MAGIC}],
            quote=quote, day_state={"start_equity": 600.0}, live_cfg=on_cfg, risk_limits=limits,
            fcc_healthy=True, perf_day={"trades": 1}, now=now_t + 45,
        )
        self.assertFalse(g_pos["approved"])
        self.assertTrue(any(r.startswith("one_entry_per_bar") for r in g_pos["reasons"]), g_pos["reasons"])

        # Flag OFF permits same-bar entry
        g_off = live_auto.evaluate_live_auto_entry(
            v, account=acct, positions_own=[], quote=quote, day_state={"start_equity": 600.0},
            live_cfg=off_cfg, risk_limits=limits, fcc_healthy=True,
            perf_day={"trades": 1, "last_entry_bar_ts": {"XAUUSDc": bar_t}, "last_entry_ts": {"XAUUSDc": now_t}},
            now=now_t + 45,
        )
        self.assertTrue(g_off["approved"], g_off["reasons"])

        # Integration via TradingWebApp._process_live_auto_verdict
        cfg = load_config(profile="xauusd_x10_live")
        broker = LiveAutoMockBroker(equity=1000.0, balance=1000.0)
        broker.quotes["XAUUSDc"] = _quote_meta()
        app = self.make_app(broker=broker, cfg=cfg)
        try:
            self.arm_auto(app)
            app.set_auto({"enabled": True, "interval_sec": 45, "symbols": ["XAUUSDc"]})
            cur_bar = (int(self.now[0]) // 300) * 300
            self.now[0] = float(cur_bar + 10)
            ex1 = app._process_live_auto_verdict(_verdict(vid="d1", bar_time=cur_bar), None)
            self.assertTrue(ex1["opened"], ex1["note"])

            # 45s later inside the SAME M5 bar: blocked even if broker position list is empty (closed quickly)
            self.now[0] = float(cur_bar + 55)
            broker.positions_list = []
            ex2 = app._process_live_auto_verdict(_verdict(vid="d2", bar_time=cur_bar), None)
            self.assertFalse(ex2["opened"])
            self.assertIn("one_entry_per_bar", ex2["note"])
            self.assertTrue(any("one_entry_per_bar" in str(e["data"].get("reason") or "")
                                for e in app.live_audit.tail(20)))

            # Next M5 bar with a fresh bar_time -> allowed (no open position)
            next_bar = cur_bar + 300
            self.now[0] = float(next_bar + 10)
            ex3 = app._process_live_auto_verdict(_verdict(vid="d3", bar_time=next_bar), None)
            self.assertTrue(ex3["opened"], ex3["note"])
            self.assertEqual(len([c for c in broker.calls if c["method"] == "place_order"]), 2)
        finally:
            app.shutdown()

    def test_pyramid_requires_breakeven_buy_sell_and_ignores_magic_0(self):
        cfg = load_config(profile="xauusd_x10_live")
        broker = LiveAutoMockBroker(equity=1200.0, balance=1200.0)
        broker.quotes["XAUUSDc"] = _quote_meta()
        app = self.make_app(broker=broker, cfg=cfg)
        try:
            self.arm_auto(app)
            app.set_auto({"enabled": True, "interval_sec": 45, "symbols": ["XAUUSDc"]})
            cur_bar = (int(self.now[0]) // 300) * 300
            prev_bar = cur_bar - 300
            self.now[0] = float(cur_bar + 20)

            # Open own BUY with SL below entry -> 2nd BUY in new M5 bar MUST be blocked
            broker.positions_list = [
                {"ticket": 501, "symbol": "XAUUSDc", "side": "BUY", "lot": 0.15,
                 "entry": 3600.0, "price": 3601.0, "sl": 3594.0, "tp": 3615.0,
                 "profit": 15.0, "magic": MAGIC, "time": prev_bar},
                # magic 0 position with wide SL must NEVER interfere
                {"ticket": 999, "symbol": "XAUUSDc", "side": "BUY", "lot": 1.0,
                 "entry": 3600.0, "price": 3601.0, "sl": 3500.0, "tp": 3700.0,
                 "profit": 100.0, "magic": 0, "time": prev_bar},
            ]
            ex_blk = app._process_live_auto_verdict(_verdict(vid="pyr1", bar_time=cur_bar), None)
            self.assertFalse(ex_blk["opened"])
            self.assertIn("pyramid_needs_breakeven", ex_blk["note"])
            self.assertTrue(any("pyramid_needs_breakeven" in str(e["data"].get("reason") or "")
                                for e in app.live_audit.tail(20)))

            # Move own BUY SL to breakeven (>= entry) -> 2nd BUY MUST be allowed
            broker.positions_list[0]["sl"] = 3600.5
            ex_ok = app._process_live_auto_verdict(_verdict(vid="pyr2", bar_time=cur_bar), None)
            self.assertTrue(ex_ok["opened"], ex_ok["note"])

            # Existing max_positions & one_position_per_symbol still block a 3rd entry
            broker.positions_list.append(
                {"ticket": 502, "symbol": "XAUUSDc", "side": "BUY", "lot": 0.15,
                 "entry": 3600.2, "price": 3601.0, "sl": 3600.5, "tp": 3615.2,
                 "profit": 12.0, "magic": MAGIC, "time": cur_bar}
            )
            self.now[0] = float(cur_bar + 320)
            ex_cap = app._process_live_auto_verdict(_verdict(vid="pyr3", bar_time=cur_bar + 300), None)
            self.assertFalse(ex_cap["opened"])
            self.assertIn("one_position_per_symbol", ex_cap["note"])
            self.assertIn("max_positions", ex_cap["note"])

            # SELL symmetry check (pure function)
            lcfg = cfg["live"]
            limits = {"min_confidence": 0.58, "max_uncertainty": 0.55, "min_rr": 2.0, "max_daily_trades": 25}
            vs = _verdict(action="SELL", entry=3600.0, sl=3606.0, tp=3585.0, bar_time=cur_bar + 600)
            g_s_blk = live_auto.evaluate_live_auto_entry(
                vs, account={"equity": 1200.0, "balance": 1200.0},
                positions_own=[{"ticket": 601, "symbol": "XAUUSDc", "side": "SELL", "entry": 3600.0,
                                "sl": 3605.0, "time": prev_bar, "magic": MAGIC}],
                quote=_quote_meta(), day_state={"start_equity": 1200.0},
                live_cfg=lcfg, risk_limits=limits, fcc_healthy=True, now=float(cur_bar + 620),
            )
            self.assertFalse(g_s_blk["approved"])
            self.assertTrue(any(r.startswith("pyramid_needs_breakeven") for r in g_s_blk["reasons"]))

            g_s_ok = live_auto.evaluate_live_auto_entry(
                vs, account={"equity": 1200.0, "balance": 1200.0},
                positions_own=[{"ticket": 601, "symbol": "XAUUSDc", "side": "SELL", "entry": 3600.0,
                                "sl": 3599.5, "time": prev_bar, "magic": MAGIC}],
                quote=_quote_meta(), day_state={"start_equity": 1200.0},
                live_cfg=lcfg, risk_limits=limits, fcc_healthy=True, now=float(cur_bar + 620),
            )
            self.assertTrue(g_s_ok["approved"], g_s_ok["reasons"])
        finally:
            app.shutdown()

    def test_sizing_equity_basis_min_balance_equity_inflated_and_deflated(self):
        cfg = load_config(profile="xauusd_x10_live")
        lcfg_min = cfg["live"]
        lcfg_eq = {**lcfg_min, "sizing_equity_basis": "equity"}
        scfg = next(s for s in cfg["symbols"] if s["symbol"] == "XAUUSDc")
        quote = _quote_meta()
        v = _verdict(sl=3595.2, tp=3612.7)  # sl_dist = 5.0 -> loss_per_lot = 500 USC

        # Inflated equity from magic 0 profit: balance=600, equity=1200
        # min_balance_equity -> sizes on 600 -> 12%*600/500 = 0.144 -> promoted to 0.15 lot
        s_inf = live_auto.size_live_volume(v, account={"balance": 600.0, "equity": 1200.0},
                                           quote=quote, symbol_cfg=scfg, live_cfg=lcfg_min)
        self.assertTrue(s_inf["ok"], s_inf)
        self.assertEqual(s_inf["sizing_equity"], 600.0)
        self.assertEqual(s_inf["sizing_equity_basis"], "min_balance_equity")
        self.assertAlmostEqual(s_inf["volume"], 0.15, places=4)

        # Default equity basis sizes on 1200 -> 12%*1200/500 = 0.288 -> 0.28 lot
        s_eq = live_auto.size_live_volume(v, account={"balance": 600.0, "equity": 1200.0},
                                          quote=quote, symbol_cfg=scfg, live_cfg=lcfg_eq)
        self.assertTrue(s_eq["ok"], s_eq)
        self.assertEqual(s_eq["sizing_equity"], 1200.0)
        self.assertAlmostEqual(s_eq["volume"], 0.28, places=4)

        # evaluate_live_order rejects the 0.28 lot sized for 1200 when sizing_equity=600 (risk=140/600=23.3% > 12%)
        g_inf = evaluate_live_order(
            {"symbol": "XAUUSDc", "side": "BUY", "volume": 0.28, "sl": 3595.2, "tp": 3612.7},
            account={"balance": 600.0, "equity": 1200.0}, positions=[], quote=quote,
            day_state={"start_equity": 600.0, "isolated_magic_pnl": True, "own_day_pl": 0.0},
            live_cfg=lcfg_min, symbol_cfg=scfg,
        )
        self.assertFalse(g_inf["approved"])
        self.assertTrue(any("max_risk_pct" in r for r in g_inf["reasons"]))
        self.assertEqual(g_inf["sizing_equity"], 600.0)

        # Deflated equity from magic 0 floating loss: balance=1200, equity=600 -> shrinks to 600 (0.15 lot)
        s_def = live_auto.size_live_volume(v, account={"balance": 1200.0, "equity": 600.0},
                                           quote=quote, symbol_cfg=scfg, live_cfg=lcfg_min)
        self.assertTrue(s_def["ok"], s_def)
        self.assertEqual(s_def["sizing_equity"], 600.0)
        self.assertAlmostEqual(s_def["volume"], 0.15, places=4)

        # Explicit 0 equity is preserved (never masked by positive balance)
        self.assertEqual(resolve_sizing_equity({"balance": 600.0, "equity": 0.0}, lcfg_min), 0.0)
        self.assertEqual(resolve_sizing_equity({"balance": 600.0, "equity": 0.0}, lcfg_eq), 0.0)

        # Floor and daily_loss_stop keep existing equity/own_day_pl semantics
        g_floor = evaluate_live_order(
            {"symbol": "XAUUSDc", "side": "BUY", "volume": 0.15, "sl": 3595.2, "tp": 3612.7},
            account={"balance": 600.0, "equity": 80.0}, positions=[], quote=quote,
            day_state={"start_equity": 600.0, "isolated_magic_pnl": True, "own_day_pl": 0.0},
            live_cfg=lcfg_min, symbol_cfg=scfg,
        )
        self.assertFalse(g_floor["approved"])
        self.assertTrue(any("account_equity_below_floor" in r for r in g_floor["reasons"]))
        self.assertFalse(any("daily_loss_stop" in r for r in g_floor["reasons"]))

    def test_v320_version_and_config_profile_contract(self):
        self.assertTrue(APP_VERSION.startswith("3.3."), APP_VERSION)
        default_cfg = load_config()
        self.assertFalse(default_cfg["safety"]["live_execution_enabled"])
        self.assertEqual(default_cfg["council"]["mode"], "classic")
        self.assertFalse(default_cfg["live"]["one_entry_per_signal_bar"])
        self.assertFalse(default_cfg["live"]["pyramid_requires_breakeven"])
        self.assertEqual(default_cfg["live"]["sizing_equity_basis"], "equity")

        x10_cfg = load_config(profile="xauusd_x10_live")
        self.assertTrue(x10_cfg["live"]["one_entry_per_signal_bar"])
        self.assertTrue(x10_cfg["live"]["pyramid_requires_breakeven"])
        self.assertEqual(x10_cfg["live"]["sizing_equity_basis"], "min_balance_equity")
        self.assertEqual(x10_cfg["risk"]["quant_adx_floor"], 28.0)
        self.assertEqual(x10_cfg["risk"]["quant_max_dist_ema20_atr"], 1.5)
        self.assertNotIn("quant_adx_floor", default_cfg["risk"])
        self.assertNotIn("quant_max_dist_ema20_atr", default_cfg["risk"])
        # Ensure live_auto_status exposes the new flags
        app = self.make_app(cfg=x10_cfg)
        try:
            rg = app.live_auto_status()["risk_gates"]
            self.assertTrue(rg["one_entry_per_signal_bar"])
            self.assertTrue(rg["pyramid_requires_breakeven"])
            self.assertEqual(rg["sizing_equity_basis"], "min_balance_equity")
        finally:
            app.shutdown()

    def test_quant_gold_parameterized_filters(self):
        bars = _trend_bars("UP", n=120, start_price=3600.0, t0=1790000000)
        f = indicators.compute_features(bars, 0.001, 3)
        dist = abs(f["last_close"] - f["ema20"]) / f["atr14"]
        base_rcfg = load_config()["risk"]
        snap = {
            "symbol": "XAUUSDc", "timeframe": "M5", "point": 0.001, "digits": 3,
            "market": {"bid": bars[-1]["c"], "ask": round(bars[-1]["c"] + 0.2, 3),
                       "spread_points": 200.0, "point": 0.001, "digits": 3},
            "bars": bars, "risk": {"spread_points": 200.0},
        }
        # Default qualifies (ensure fixture stays within the configured floor)
        cfg_floor = float(base_rcfg.get("quant_max_dist_ema20_atr", 3.0))
        self.assertLessEqual(dist, cfg_floor, f"fixture dist {dist:.3f} exceeds configured floor {cfg_floor}")
        q_def = quant_gold.evaluate_quant_gold(snap, f, base_rcfg)
        self.assertTrue(q_def["qualified"], q_def)
        # Tight EMA20 distance filter below actual dist blocks
        q_dist = quant_gold.evaluate_quant_gold(snap, f, {**base_rcfg, "quant_max_dist_ema20_atr": max(0.2, dist - 0.3)})
        self.assertFalse(q_dist["qualified"], q_dist)
        # Explicit both-direction check for both v3.2.0 (2.0) and v3.3.0 (1.5) floors
        for floor in (2.0, 1.5):
            with self.subTest(quant_max_dist_ema20_atr=floor):
                rcfg_f = {**base_rcfg, "quant_max_dist_ema20_atr": floor}
                # Within floor (dist derived below floor) -> accepted
                f_in = {**f, "last_close": f["ema20"] + max(0.2, floor - 0.3) * f["atr14"]}
                q_in = quant_gold.evaluate_quant_gold(snap, f_in, rcfg_f)
                self.assertTrue(q_in["qualified"], q_in)
                # Farther than floor (dist derived above floor) -> rejected
                f_out = {**f, "last_close": f["ema20"] + (floor + 0.3) * f["atr14"]}
                q_out = quant_gold.evaluate_quant_gold(snap, f_out, rcfg_f)
                self.assertFalse(q_out["qualified"], q_out)
        # High ADX floor above actual adx14 keeps qualified=False
        q_adx = quant_gold.evaluate_quant_gold(snap, f, {**base_rcfg, "quant_adx_floor": f["adx14"] + 1.0})
        self.assertFalse(q_adx["qualified"], q_adx)
        # RSI no-chase floor above (100 - rsi14) blocks BUY
        q_rsi = quant_gold.evaluate_quant_gold(snap, f, {**base_rcfg, "quant_rsi_no_chase_floor": 100.0 - f["rsi14"] + 1.0})
        self.assertFalse(q_rsi["qualified"], q_rsi)
        # Pullback branch toggle is honored on tiny-body bar
        b_pb = copy.deepcopy(bars)
        b_pb[-1]["o"] = round(b_pb[-1]["c"] - 0.01, 3)
        b_pb[-2]["o"] = round(b_pb[-2]["c"] - 0.01, 3)
        f_pb = indicators.compute_features(b_pb, 0.001, 3)
        snap_pb = {**snap, "bars": b_pb}
        q_pb_on = quant_gold.evaluate_quant_gold(snap_pb, f_pb, {**base_rcfg, "quant_pullback_enabled": True})
        q_pb_off = quant_gold.evaluate_quant_gold(snap_pb, f_pb, {**base_rcfg, "quant_pullback_enabled": False})
        self.assertTrue(q_pb_on["qualified"], q_pb_on)
        self.assertFalse(q_pb_off["qualified"], q_pb_off)


if __name__ == "__main__":
    unittest.main()
