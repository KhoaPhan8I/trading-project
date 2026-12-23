"""Tier 4 E2E Tests: Real-World Multi-Bar Application Scenarios (6 tests)."""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gold_trading_system import cli
from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon
from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.pipeline import GoldTradingSystem
from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.self_improving_coordinator import SelfImprovingCoordinator
from gold_trading_system.strategy_incubator import IncubatedTrade


def test_t4_s01_xauusdm_multi_bar_live_session(
    e2e_config, fake_mt5, mtf_bundle_factory, mock_ai_servers, weekday_bar_open_clock
) -> None:
    """Full multi-bar XAUUSDm session: entry -> 1.5R partial TP -> Stage 2 trail -> TP close -> reflection & Bayesian."""
    now = weekday_bar_open_clock()
    bundle = mtf_bundle_factory("XAUUSDm", "m30_vwap_pullback", end_time=now)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))

    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY, preset="balanced")
    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5

    # Bar 1: Entry
    res1 = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="XAUUSDm")
    assert res1["final_approved"] is True
    ticket = res1["executed_ticket"]
    assert ticket > 0

    pos = fake_mt5.positions_get(ticket=ticket)[0]
    r_dist = abs(pos.price_open - pos.sl)
    strat_id = res1["selected_candidate"]["strategy_id"]

    # Ensure volume >= 0.02 so partial TP splits cleanly
    if pos.volume < 0.02:
        pos.volume = 0.04

    # Bar 2: Price moves +1.6R -> Guardian triggers PARTIAL_TP + Stage 2 trail
    t_b2 = now + timedelta(minutes=15)
    fake_mt5.advance_tick("XAUUSDm", pos.price_open + 1.6 * r_dist, pos.price_open + 1.6 * r_dist + 0.24, ts=int(t_b2.timestamp()))
    acts = sys_obj.bridge.manage_live_positions(m15_atr_usd=4.5, h1_atr_usd=9.5, symbol="XAUUSDm")
    assert any("PARTIAL_TP" in a["reason"] for a in acts)
    assert any("STAGE2" in a["reason"] for a in acts)

    # Bar 3: Price hits TP -> closes remaining volume
    t_b3 = now + timedelta(minutes=30)
    events = fake_mt5.advance_tick("XAUUSDm", pos.tp + 1.0, pos.tp + 1.24, ts=int(t_b3.timestamp()))
    assert any(e["event"] == "CLOSED_TP" for e in events)
    assert len(fake_mt5.positions_get(symbol="XAUUSDm")) == 0

    # Bar 4: Next cycle reconciles closed live deal into TradeReflector & Bayesian
    sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=False, symbol="XAUUSDm")
    lessons = sys_obj.self_improving.reflector.get_lessons_for_strategy(strat_id)
    assert len(lessons) >= 1
    assert lessons[-1].symbol == "XAUUSDm"
    assert sys_obj.bayesian_ensemble.get_edge_multiplier(strat_id, res1["market_snapshot"]["detected_regime"], symbol="XAUUSDm") > 0.0


def test_t4_s02_btcusdm_multi_bar_live_session(
    e2e_config, fake_mt5, mtf_bundle_factory, offline_cache_writer, weekday_bar_open_clock
) -> None:
    """Full multi-bar BTCUSDm session (85000 USD, 1150-pt spread): zero Gold fallback, BTC grounding, BTC Bayesian/Reflector."""
    now = weekday_bar_open_clock()
    gold_b = mtf_bundle_factory("XAUUSDm", "trending_bull", end_time=now)
    btc_b = mtf_bundle_factory("BTCUSDm", "m30_vwap_pullback", end_time=now, spread_points=1150)
    fake_mt5.load_bundle(btc_b, tick_time_epoch=int(now.timestamp()))

    cfg = e2e_config(symbol="BTCUSDm", execution_mode=ExecutionMode.DEMO_ONLY, preset="balanced")
    # Put Gold .npz in cache dir to verify BTC never falls back to Gold
    offline_cache_writer(gold_b, Path(cfg.historical_npz_dir), npz_filename="Exness-MT5Real25_2026.npz")

    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5

    res = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="BTCUSDm")
    assert res["symbol"] == "BTCUSDm"
    assert res["market_snapshot"]["bid"] > 50000.0
    assert res["final_approved"] is True
    assert res["system2_fcc_review"]["grounding_passed"] is True

    pos = fake_mt5.positions_get(symbol="BTCUSDm")[0]
    events = fake_mt5.advance_tick("BTCUSDm", pos.tp + 50.0, pos.tp + 61.5, ts=int((now + timedelta(minutes=15)).timestamp()))
    assert any(e["event"] == "CLOSED_TP" for e in events)

    sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=False, symbol="BTCUSDm")
    strat_id = res["selected_candidate"]["strategy_id"]
    lessons = sys_obj.self_improving.reflector.get_lessons_for_strategy(strat_id)
    assert any(l.symbol == "BTCUSDm" for l in lessons)


def test_t4_s03_cli_offline_backtest_xau_and_btc(
    tmp_path: Path, e2e_config, mtf_bundle_factory, offline_cache_writer, capsys
) -> None:
    """End-to-end offline CLI backtest on tmp_path .npz (XAUUSDm) and .json (BTCUSDm) without MT5 initialization."""
    xau_b = mtf_bundle_factory("XAUUSDm", "m30_vwap_pullback", m15_bars=2500)
    btc_b = mtf_bundle_factory("BTCUSDm", "h4_breakout_pullback", m15_bars=2500)

    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.SIMULATION, with_research_gate=False)
    cache_dir = Path(cfg.historical_npz_dir)
    offline_cache_writer(xau_b, cache_dir, npz_filename="Exness-MT5Real25_2026.npz")
    offline_cache_writer(btc_b, cache_dir, btc_json_filename="m1_btcusd_bars_cache.json")

    cfg_path = tmp_path / "bt_cli.json"
    cfg.save_json(cfg_path)

    rc_xau = cli.main(["-c", str(cfg_path), "backtest", "--cached", "--symbol", "XAUUSDm", "--bars", "2400", "--strategy", "live_consensus"])
    out_xau = json.loads(capsys.readouterr().out)
    assert rc_xau == 0
    assert out_xau["symbol"] == "XAUUSDm"
    assert out_xau["bars_tested"] == 2400

    rc_btc = cli.main(["-c", str(cfg_path), "backtest", "--cached", "--symbol", "BTCUSDm", "--bars", "2400", "--strategy", "live_consensus"])
    out_btc = json.loads(capsys.readouterr().out)
    assert rc_btc == 0
    assert out_btc["symbol"] == "BTCUSDm"
    assert out_btc["bars_tested"] == 2400


def test_t4_s04_daemon_http_webhook_to_guardian_exit_and_reflection(
    e2e_config, fake_mt5, mtf_bundle_factory, get_free_port, monkeypatch, weekday_bar_open_clock
) -> None:
    """AutonomousGoldDaemon lifecycle: GET /status -> POST /webhook -> 1.5R partial TP -> TP close -> reflection."""
    now = weekday_bar_open_clock()
    monkeypatch.setitem(__import__("sys").modules, "MetaTrader5", fake_mt5)
    bundle = mtf_bundle_factory("XAUUSDm", "trending_bull", end_time=now)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))

    port = get_free_port()
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    cfg.tradingview.port = port
    daemon = AutonomousGoldDaemon(config=cfg, enable_webhook_server=True, port=port)
    daemon._start_webhook_server()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=5.0) as r:
            assert r.status == 200

        payload = {
            "symbol": "XAUUSDm",
            "action": "BUY",
            "strategy": "tv_pine_v6",
            "price": bundle.quote.ask,
            "sl": round(bundle.quote.ask - 10.0, 3),
            "tp1": round(bundle.quote.ask + 30.0, 3),
            "atr": 5.0,
            "timestamp": now.isoformat(),
        }
        sig = daemon.system.tv_bridge.compute_hmac_signature(json.dumps(payload, sort_keys=True))
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/webhook",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-TradingView-Signature": sig},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            wh_res = json.loads(resp.read().decode("utf-8"))
        assert wh_res["final_approved"] is True
        ticket = wh_res["executed_ticket"]
        pos = fake_mt5.positions_get(ticket=ticket)[0]
        if pos.volume < 0.02:
            pos.volume = 0.04

        # Move +1.6R -> guardian executes partial TP
        fake_mt5.advance_tick("XAUUSDm", pos.price_open + 16.0, pos.price_open + 16.24, ts=int((now + timedelta(minutes=15)).timestamp()))
        daemon.run_once_guardian_and_scan(run_full_scan=False)
        assert daemon.live_positions_modified >= 1

        # Move past TP -> close & reconcile on next cycle
        fake_mt5.advance_tick("XAUUSDm", pos.tp + 1.0, pos.tp + 1.24, ts=int((now + timedelta(minutes=30)).timestamp()))
        daemon.system.run_trading_cycle(prefer_live_data=True, run_ai_review=False, symbol="XAUUSDm")
        lessons = daemon.system.self_improving.reflector.get_lessons_for_strategy(wh_res["selected_candidate"]["strategy_id"])
        assert len(lessons) >= 1
    finally:
        if daemon._http_server is not None:
            daemon._http_server.shutdown()
            daemon._http_server.server_close()


def test_t4_s05_dual_account_isolation_and_restart_idempotency(
    tmp_path: Path, e2e_config, fake_mt5, mtf_bundle_factory, weekday_bar_open_clock
) -> None:
    """Demo 434464878 (USD) vs Real Cent 184131385 (USC): isolated state paths, no duplicate partial TP on restart."""
    now = weekday_bar_open_clock()
    bundle = mtf_bundle_factory("XAUUSDm", "trending_bull", end_time=now)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))

    cfg_demo = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY, login=434464878, currency="USD")
    cfg_real = e2e_config(symbol="XAUUSDc", execution_mode=ExecutionMode.SIMULATION, login=184131385, currency="USC")
    cfg_demo.custom_state_db_path = None
    cfg_real.custom_state_db_path = None

    assert cfg_demo.get_account_state_path("bayesian_weights.json") != cfg_real.get_account_state_path("bayesian_weights.json")
    assert cfg_demo.state_db_path != cfg_real.state_db_path

    sys_demo_1 = GoldTradingSystem(cfg_demo)
    sys_demo_1.bridge._mt5 = fake_mt5
    exec_res = sys_demo_1.bridge.place_market_order(
        "BUY", 0.04, 4140.0, 4180.0, symbol="XAUUSDm", risk_distance_usd=10.0, reward_distance_usd=30.0
    )
    assert exec_res.success is True
    fake_mt5.advance_tick("XAUUSDm", exec_res.executed_price + 16.0, exec_res.executed_price + 16.24, ts=int(now.timestamp()))
    acts1 = sys_demo_1.bridge.manage_live_positions(m15_atr_usd=4.0, h1_atr_usd=9.0, symbol="XAUUSDm")
    assert any("PARTIAL_TP" in a["reason"] for a in acts1)

    # Restart Demo system + verify Real Cent system stays completely separate
    sys_demo_2 = GoldTradingSystem(cfg_demo)
    sys_demo_2.bridge._mt5 = fake_mt5
    acts2 = sys_demo_2.bridge.manage_live_positions(m15_atr_usd=4.0, h1_atr_usd=9.0, symbol="XAUUSDm")
    assert not any("PARTIAL_TP" in a["reason"] for a in acts2)

    sys_real = GoldTradingSystem(cfg_real)
    assert sys_real.ledger.load_portfolio_state().open_shadow_positions == 0


def test_t4_s06_self_improving_audit_to_live_deployment_pipeline(
    tmp_path: Path, e2e_config, fake_mt5, mtf_bundle_factory
) -> None:
    """End-to-end self-improvement: rejects under-sampled candidate, audits valid >=2000-bar candidate, graduates, evaluates live."""
    bundle = mtf_bundle_factory("XAUUSDm", "m30_vwap_pullback", m15_bars=2200)
    si = SelfImprovingCoordinator(workspace_root=tmp_path, repos_dir=tmp_path / "empty_repos")

    weak_cand = StrategyCandidate(
        id="undersampled_alpha", name="Undersampled", source_repo="e2e", author="test",
        hypothesis="Weak", preferred_regimes=["RANGING_MEAN_REVERT"], parameters={},
    )
    weak_audit = si.audit_candidate_with_backtest(weak_cand, historical_df=bundle.df_m15.iloc[-80:])
    assert weak_audit.passed_gate is False

    valid_cand = StrategyCandidate(
        id="gold_m30_vwap_pullback_v1", name="M30 VWAP Candidate", source_repo="e2e", author="test",
        hypothesis="VWAP pullback", preferred_regimes=["trending_up"], parameters={"rsi_oversold": 60.0},
    )
    valid_audit = si.audit_candidate_with_backtest(valid_cand, historical_df=bundle.df_m15)
    assert valid_audit.candidate_id == valid_cand.id

    si.incubator.register_candidate(valid_cand)
    for i in range(20):
        si.incubator.record_trade(
            IncubatedTrade(f"S_{i}", valid_cand.id, "BUY", 4150.0, 4160.0, 10.0, "TRENDING_BULL")
        )
    assert si.incubator.evaluate_graduation(valid_cand.id) == "GRADUATED"

    # Deploy graduated strategy into live GoldTradingSystem coordinator
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.SIMULATION)
    cfg.workspace_root = str(tmp_path)
    fake_mt5.load_bundle(bundle)
    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5
    sys_obj._sync_graduated_strategies()
    assert any(getattr(s, "strategy_id", "") == valid_cand.id for s in sys_obj.coordinator.dynamic_strategies)
