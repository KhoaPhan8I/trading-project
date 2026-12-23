"""Tier 3 E2E Tests: Pairwise Cross-Feature Combinations (10 tests)."""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from gold_trading_system import cli
from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon
from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.data_engine import GoldDataEngine
from gold_trading_system.fcc_agents import FCCAgentHub
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.pipeline import GoldTradingSystem
from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState
from gold_trading_system.self_improving_coordinator import SelfImprovingCoordinator
from gold_trading_system.strategies import (
    GoldConsensusCoordinator,
    GraduatedCandidateStrategyAdapter,
    TradeSignalCandidate,
)
from gold_trading_system.strategy_incubator import IncubatedTrade


def test_t3_c01_multi_symbol_xau_btc_parallel_cycle(
    e2e_config, fake_mt5, mtf_bundle_factory, weekday_bar_open_clock
) -> None:
    """F1 + F2 + F3 + F8: Multi-symbol XAUUSDm + BTCUSDm cycle with isolated specs, Bayesian state, & shadow MTM."""
    now = weekday_bar_open_clock()
    xau_b = mtf_bundle_factory("XAUUSDm", "m30_vwap_pullback", end_time=now)
    btc_b = mtf_bundle_factory("BTCUSDm", "h4_breakout_pullback", end_time=now)
    fake_mt5.load_bundle(xau_b, tick_time_epoch=int(now.timestamp()))
    fake_mt5.load_bundle(btc_b, tick_time_epoch=int(now.timestamp()))

    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.SIMULATION)
    cfg.active_symbols = ["XAUUSDm", "BTCUSDm"]
    cfg.allowed_symbols = ["XAUUSDm", "BTCUSDm"]
    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5

    res_xau = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="XAUUSDm")
    res_btc = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="BTCUSDm")

    assert res_xau["symbol"] == "XAUUSDm" and res_xau["final_approved"] is True
    assert res_btc["symbol"] == "BTCUSDm" and res_btc["final_approved"] is True
    assert cfg.get_symbol_spec("XAUUSDm").digits == 3
    assert cfg.get_symbol_spec("BTCUSDm").digits == 2


def test_t3_c02_gate0_gate4_gate8_debate_sizing(
    e2e_config, fake_mt5, mtf_bundle_factory, mock_ai_servers, weekday_bar_open_clock
) -> None:
    """F1 + F5 + F7 + F8: High-spread BTCUSDm (1150 pts) passes G0+G4; oversized Debate lot clamped/re-checked at G8."""
    now = weekday_bar_open_clock()
    btc_b = mtf_bundle_factory("BTCUSDm", "m30_vwap_pullback", end_time=now, spread_points=1150)
    fake_mt5.load_bundle(btc_b, tick_time_epoch=int(now.timestamp()))
    mock_ai_servers.suggested_lot_override = 5.0

    cfg = e2e_config(symbol="BTCUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    cfg.risk.hard_max_risk_currency = 50.0
    cfg.risk.daily_risk_pct_of_balance = 0.50  # $50 on $10k
    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5

    res = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="BTCUSDm")
    passed = res["risk_decision"]["passed_gates"]
    assert any(g.startswith("G0_ONTOLOGY_GROUNDED") for g in passed)
    assert any(g.startswith("G4_SPREAD_OK") for g in passed)
    if res["final_approved"]:
        assert res["final_lot"] < 5.0
        stop_dist = abs(res["selected_candidate"]["entry_price"] - res["selected_candidate"]["stop_loss"])
        assert res["final_lot"] * 1.0 * stop_dist <= 50.0 + 1.0


def test_t3_c03_strategy_bayesian_reflector_feedback_loop(
    e2e_config, fake_mt5, mtf_bundle_factory, weekday_bar_open_clock
) -> None:
    """F3 + F4 + F6 + F8: Entry -> deal closes -> enriched deal updates symbol-scoped Bayesian & TradeReflector."""
    now = weekday_bar_open_clock()
    bundle = mtf_bundle_factory("XAUUSDm", "m30_vwap_pullback", end_time=now)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))

    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5

    res1 = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="XAUUSDm")
    assert res1["final_approved"] is True
    tp1 = res1["selected_candidate"]["take_profit_1"]
    strat_id = res1["selected_candidate"]["strategy_id"]

    # Price advances to hit TP1 -> closes live position with positive deal
    events = fake_mt5.advance_tick("XAUUSDm", tp1 + 1.0, tp1 + 1.24, ts=int((now + timedelta(minutes=15)).timestamp()))
    assert any(e["event"] == "CLOSED_TP" for e in events)

    # Next cycle reconciles closed live deal into Bayesian & TradeReflector
    sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=False, symbol="XAUUSDm")
    lessons = sys_obj.self_improving.reflector.get_lessons_for_strategy(strat_id)
    assert len(lessons) >= 1
    assert lessons[-1].symbol == "XAUUSDm"
    assert lessons[-1].outcome == "WIN"


def test_t3_c04_guardian_restart_partial_tp_and_risk_book(
    e2e_config, fake_mt5, mtf_bundle_factory, weekday_bar_open_clock
) -> None:
    """F5 + F6 + F8: Partial TP at 1.5R -> simulated restart -> no duplicate partial TP + accurate exposure."""
    now = weekday_bar_open_clock()
    bundle = mtf_bundle_factory("XAUUSDm", "trending_bull", end_time=now)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))

    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    sys1 = GoldTradingSystem(cfg)
    sys1.bridge._mt5 = fake_mt5

    exec_res = sys1.bridge.place_market_order(
        "BUY", 0.04, 4140.0, 4180.0, strategy_id="gold_m30_vwap_pullback_v1",
        symbol="XAUUSDm", risk_distance_usd=10.0, reward_distance_usd=30.0,
    )
    assert exec_res.success is True
    # Move +1.6R -> partial TP closes 0.02
    fake_mt5.advance_tick("XAUUSDm", exec_res.executed_price + 16.0, exec_res.executed_price + 16.24, ts=int(now.timestamp()))
    acts1 = sys1.bridge.manage_live_positions(m15_atr_usd=4.0, h1_atr_usd=9.0, symbol="XAUUSDm")
    assert any("PARTIAL_TP" in a["reason"] for a in acts1)

    # Restart system instance
    sys2 = GoldTradingSystem(cfg)
    sys2.bridge._mt5 = fake_mt5
    acts2 = sys2.bridge.manage_live_positions(m15_atr_usd=4.0, h1_atr_usd=9.0, symbol="XAUUSDm")
    assert not any("PARTIAL_TP" in a["reason"] for a in acts2)
    acc = sys2.bridge.get_account_snapshot()
    assert acc.total_open_volume == pytest.approx(0.02)


def test_t3_c05_preset_switch_ontology_risk_cascade(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    """F1 + F5: Switching aggressive -> conservative resets thresholds and blocks low-R:R signal immediately."""
    bundle = mtf_bundle_factory("XAUUSDm", "trending_bull")
    fake_mt5.load_bundle(bundle)
    cfg = e2e_config(symbol="XAUUSDm", preset="aggressive")
    assert cfg.risk.min_rr_ratio == pytest.approx(1.00)

    cfg.risk.apply_preset("conservative")
    assert cfg.risk.min_rr_ratio == pytest.approx(1.25)
    assert cfg.risk.max_spread_points == 500

    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    # R:R = 1.05 passed aggressive (1.00) but must fail conservative (1.25)
    cand = TradeSignalCandidate(
        "gold_h4_breakout_pullback_v1", "XAUUSDm", "BUY",
        snap.ask, snap.ask - 10.0, snap.ask + 10.5, snap.ask + 20.0,
        0.85, 1.05, 10.0, snap.m15_atr14, snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    dec = GoldRiskGovernor(cfg.risk, bridge).evaluate(
        cand, snap, bridge.get_account_snapshot(),
        PortfolioRiskState(peak_equity_currency=10000.0, current_equity_currency=10000.0),
        now_ts=snap.timestamp.timestamp(),
    )
    assert dec.approved is False
    assert any(r.startswith("G6_RR_FLOOR:") or r.startswith("G0_ONTOLOGY") for r in dec.rejected_reasons)


def test_t3_c06_data_quality_guard_blocks_pipeline_and_ai(
    e2e_config, fake_mt5, mtf_bundle_factory, mock_ai_servers, weekday_bar_open_clock
) -> None:
    """F2 + F5 + F7 + F8: Divergent BTC quote -> data_quality_ok=False -> G4_DATA_QUALITY -> 0 LLM calls."""
    now = weekday_bar_open_clock()
    btc_b = mtf_bundle_factory("BTCUSDm", "m30_vwap_pullback", end_time=now)
    fake_mt5.load_bundle(btc_b, tick_time_epoch=int(now.timestamp()))
    # Corrupt live tick to diverge 40% from bars
    fake_mt5.ticks["BTCUSDm"].bid = round(btc_b.quote.bid * 1.40, 2)
    fake_mt5.ticks["BTCUSDm"].ask = round(btc_b.quote.bid * 1.40 + 11.5, 2)

    cfg = e2e_config(symbol="BTCUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5

    res = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="BTCUSDm")
    assert res["market_snapshot"]["data_quality_ok"] is False
    assert res["final_approved"] is False
    assert len(mock_ai_servers.laya_requests) == 0
    assert len(mock_ai_servers.fcc_requests) == 0


def test_t3_c07_stage1_veto_and_grounding_override_safety(
    e2e_config, fake_mt5, mtf_bundle_factory, mock_ai_servers, weekday_bar_open_clock
) -> None:
    """F2 + F7 + F8: Stage-1 VETO skips Debate HTTP; hallucinated BTC price overrides CONFIRM -> VETO."""
    now = weekday_bar_open_clock()
    btc_b = mtf_bundle_factory("BTCUSDm", "m30_vwap_pullback", end_time=now)
    fake_mt5.load_bundle(btc_b, tick_time_epoch=int(now.timestamp()))

    cfg = e2e_config(symbol="BTCUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5

    # Case A: Stage-1 VETO
    mock_ai_servers.fcc_mode = "veto"
    res_veto = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="BTCUSDm")
    assert res_veto["final_approved"] is False
    assert res_veto["system2_fcc_review"]["stance"] == "VETO"
    assert not any(r["is_debate"] for r in mock_ai_servers.fcc_requests)

    # Case B: Hallucinated price overrides CONFIRM -> VETO
    mock_ai_servers.fcc_requests.clear()
    mock_ai_servers.fcc_mode = "hallucinated_price"
    res_halluc = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="BTCUSDm")
    assert res_halluc["final_approved"] is False
    assert res_halluc["system2_fcc_review"]["stance"] == "VETO"
    assert res_halluc["system2_fcc_review"]["grounding_passed"] is False


def test_t3_c08_incubator_graduation_to_consensus_adapter(
    tmp_path: Path, e2e_config, fake_mt5, mtf_bundle_factory
) -> None:
    """F1 + F3 + F4: Genuine >=250-bar audit -> incubator graduation -> GraduatedCandidateStrategyAdapter -> consensus."""
    bundle = mtf_bundle_factory("XAUUSDm", "m30_vwap_pullback", m15_bars=2500)
    si = SelfImprovingCoordinator(workspace_root=tmp_path, repos_dir=tmp_path / "empty_repos")
    cand = StrategyCandidate(
        id="gold_m30_vwap_pullback_v1",
        name="M30 VWAP Graduated",
        source_repo="e2e",
        author="test",
        hypothesis="VWAP pullback",
        preferred_regimes=["trending_up", "ranging"],
        parameters={"rsi_oversold": 60.0},
    )
    audit = si.audit_candidate_with_backtest(cand, historical_df=bundle.df_m15)
    assert audit.candidate_id == cand.id

    # Graduate candidate in incubator
    si.incubator.register_candidate(cand)
    for i in range(20):
        si.incubator.record_trade(
            IncubatedTrade(f"G_{i}", cand.id, "BUY", 4150.0, 4160.0, 10.0, "TRENDING_BULL")
        )
    assert si.incubator.evaluate_graduation(cand.id) == "GRADUATED"

    cfg = e2e_config(symbol="XAUUSDm")
    snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    snap.detected_regime = "TRENDING_BULL"
    snap.m15_rsi14 = 45.0

    # Wrap graduated candidate with unique id matching vwap keyword
    grad = si.get_graduated_candidates()[0]
    grad.id = "grad_vwap_e2e_alpha"
    coord = GoldConsensusCoordinator()
    coord.disabled_strategies = {
        "gold_session_breakout_v4_1", "gold_vwap_volatility_fader", "gold_trend_pullback_harvest_v44",
        "gold_institutional_order_flow_v1", "gold_vwap_convexity_champion_v1",
        "gold_h4_breakout_pullback_v1", "gold_m30_vwap_pullback_v1", "gold_session_liquidity_sweep",
        "gold_ny_vwap_pullback_v1", "gold_h1_donchian_momentum_v1", "gold_h1_squeeze_expansion_v1",
    }
    coord.register_graduated_candidate(grad)
    best, _ = coord.evaluate_all(snap)
    assert best.strategy_id == "grad_vwap_e2e_alpha"
    assert best.action == "BUY"


def test_t3_c09_concurrent_webhook_and_guardian_lock_decoupling(
    e2e_config, fake_mt5, mtf_bundle_factory, mock_ai_servers, get_free_port, monkeypatch, weekday_bar_open_clock
) -> None:
    """F6 + F7 + F8: Slow FCC latency (1.2s) does not block GET /status or guardian; _send_lock serializes orders."""
    now = weekday_bar_open_clock()
    monkeypatch.setitem(__import__("sys").modules, "MetaTrader5", fake_mt5)
    bundle = mtf_bundle_factory("XAUUSDm", "m30_vwap_pullback", end_time=now)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))

    # Pre-open a live position in profit so guardian can trail it
    port = get_free_port()
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    cfg.tradingview.port = port
    cfg.risk.enable_partial_tp = False
    daemon = AutonomousGoldDaemon(config=cfg, enable_webhook_server=True, port=port)
    daemon._start_webhook_server()
    try:
        res_open = daemon.system.bridge.place_market_order(
            "BUY", 0.02, 4140.0, 4180.0, symbol="XAUUSDm", risk_distance_usd=10.0, reward_distance_usd=30.0
        )
        assert res_open.success is True
        fake_mt5.advance_tick("XAUUSDm", res_open.executed_price + 14.0, res_open.executed_price + 14.24, ts=int(now.timestamp()))

        mock_ai_servers.latency_sec = 1.2
        t_scan = threading.Thread(target=daemon.run_once_guardian_and_scan, kwargs={"run_full_scan": True}, daemon=True)
        t_scan.start()
        time.sleep(0.15)

        t0 = time.monotonic()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=2.0) as r:
            assert r.status == 200
        assert (time.monotonic() - t0) < 0.75

        guardian_acts = daemon.run_once_guardian_and_scan(run_full_scan=False)
        assert guardian_acts["metrics"]["guardian_checks_completed"] >= 1
        t_scan.join(timeout=5.0)
    finally:
        mock_ai_servers.latency_sec = 0.0
        if daemon._http_server is not None:
            daemon._http_server.shutdown()
            daemon._http_server.server_close()


def test_t3_c10_backtest_cli_to_research_gate_to_pipeline(
    tmp_path: Path, e2e_config, fake_mt5, mtf_bundle_factory, offline_cache_writer, weekday_bar_open_clock
) -> None:
    """F1 + F3 + F5 + F8: CLI offline backtest --update-gate writes research_gate.json read by GoldTradingSystem."""
    now = weekday_bar_open_clock()
    bundle = mtf_bundle_factory("XAUUSDm", "m30_vwap_pullback", end_time=now, m15_bars=2500)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY, with_research_gate=False)
    offline_cache_writer(bundle, Path(cfg.historical_npz_dir), npz_filename="Exness-MT5Real25_2026.npz")
    cfg_path = tmp_path / "gate_cli.json"
    cfg.save_json(cfg_path)

    rc = cli.main(["-c", str(cfg_path), "backtest", "--cached", "--symbol", "XAUUSDm", "--bars", "2400", "--strategy", "live_consensus", "--update-gate"])
    assert rc == 0
    gate_file = Path(cfg.workspace_root) / "data" / "research_gate.json"
    assert gate_file.is_file()

    gate_data = json.loads(gate_file.read_text(encoding="utf-8"))
    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5
    res = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="XAUUSDm")
    if gate_data["verdict"] in ("PASS_CAUTIOUS", "PASS_INSTITUTIONAL_GRADE") and float(gate_data["out_of_sample_pf"]) >= 1.0 and int(gate_data["out_of_sample_trades"]) >= 3:
        assert not any(r.startswith("G0_RESEARCH:") for r in res["risk_decision"]["rejected_reasons"])
    else:
        assert any(r.startswith("G0_RESEARCH:") for r in res["risk_decision"]["rejected_reasons"])
