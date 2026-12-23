"""Tier 1 E2E Tests: Feature Coverage across F1–F8 (44 tests)."""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from gold_trading_system import cli
from gold_trading_system.alpha_mutator import AlphaMutator
from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon
from gold_trading_system.backtest_engine import GoldRealisticBacktester
from gold_trading_system.bayesian_ensemble import BayesianStrategyWeightTracker
from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.data_engine import GoldDataEngine, drop_forming_bar
from gold_trading_system.fcc_agents import FCCAgentHub
from gold_trading_system.market_ontology import MarketOntologyRegistry
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.overfit_verifier import OverfitVerifier
from gold_trading_system.pipeline import GoldTradingSystem, ShadowLedgerDB
from gold_trading_system.research_gate import live_entry_blocked, write_research_gate
from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState, RiskGateDecision
from gold_trading_system.self_improving_coordinator import SelfImprovingCoordinator
from gold_trading_system.strategies import (
    GoldConsensusCoordinator,
    GoldH4BreakoutPullbackStrategy,
    GoldM30VWAPPullbackStrategy,
    GoldSessionBreakoutStrategy,
    TradeSignalCandidate,
)
from gold_trading_system.strategy_incubator import IncubatedTrade, StrategyIncubator
from gold_trading_system.trade_reflector import TradeReflector
from gold_trading_system.tradingview_bridge import TradingViewBridge


# ===========================================================================
# F1: Config & Multi-Symbol Specs (5 tests)
# ===========================================================================


def test_t1_f1_load_full_json_schema(tmp_path: Path, mock_ai_servers) -> None:
    cfg_path = tmp_path / "full_cfg.json"
    npz_dir = tmp_path / "custom_npz"
    npz_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "expected_account_login": 434464878,
        "expected_server": "Exness-MT5Trial7",
        "execution_mode": "demo_only",
        "order_deviation_points": 60,
        "historical_npz_dir": str(npz_dir),
        "default_lot_size": 0.03,
        "active_symbols": ["XAUUSDm", "BTCUSDm"],
        "allowed_symbols": ["XAUUSDm", "BTCUSDm"],
        "required_account_currency": "USD",
        "fcc": {
            "fcc_base_url": mock_ai_servers.fcc_base_url,
            "fcc_api_key": "custom-key",
            "laya_base_url": mock_ai_servers.laya_base_url,
            "request_timeout_sec": 12.0,
        },
        "tradingview": {
            "host": "127.0.0.1",
            "port": 0,
            "webhook_secret": "tv-sec-123",
            "require_hmac_or_secret": False,
            "optional_cdp_port": 9333,
        },
    }
    cfg_path.write_text(json.dumps(payload), encoding="utf-8")

    cfg = SystemConfig.from_env_or_file(cfg_path)
    assert cfg.expected_account_login == 434464878
    assert cfg.execution_mode == ExecutionMode.DEMO_ONLY
    assert cfg.order_deviation_points == 60
    assert cfg.historical_npz_dir == str(npz_dir)
    assert cfg.default_lot_size == pytest.approx(0.03)
    assert cfg.fcc.fcc_base_url == mock_ai_servers.fcc_base_url
    assert cfg.fcc.fcc_api_key == "custom-key"
    assert cfg.fcc.laya_base_url == mock_ai_servers.laya_base_url
    assert cfg.tradingview.require_hmac_or_secret is False
    assert cfg.tradingview.optional_cdp_port == 9333


def test_t1_f1_get_symbol_spec_multi_asset(e2e_config) -> None:
    cfg = e2e_config(symbol="XAUUSDm")
    xau_m = cfg.get_symbol_spec("XAUUSDm")
    btc_m = cfg.get_symbol_spec("BTCUSDm")
    xau_c = cfg.get_symbol_spec("XAUUSDc")
    btc_c = cfg.get_symbol_spec("BTCUSDc")

    assert (xau_m.digits, xau_m.point, xau_m.contract_size, xau_m.account_currency) == (3, 0.001, 100.0, "USD")
    assert (btc_m.digits, btc_m.point, btc_m.contract_size, btc_m.account_currency) == (2, 0.01, 1.0, "USD")
    assert (xau_c.digits, xau_c.point, xau_c.contract_size, xau_c.account_currency) == (3, 0.001, 1.0, "USC")
    assert (btc_c.digits, btc_c.point, btc_c.contract_size, btc_c.account_currency) == (2, 0.01, 0.01, "USC")
    assert btc_m.volume_min == pytest.approx(0.01)
    assert btc_m.volume_step == pytest.approx(0.01)
    assert btc_m.value_per_dollar_move_per_lot == pytest.approx(1.0)


def test_t1_f1_apply_preset_modes(e2e_config) -> None:
    cfg = e2e_config()
    cfg.risk.apply_preset("aggressive")
    assert cfg.risk.preset_mode == "aggressive"
    assert cfg.risk.min_rr_ratio == pytest.approx(1.00)
    assert cfg.risk.max_open_positions == 15

    cfg.risk.apply_preset("conservative")
    assert cfg.risk.preset_mode == "conservative"
    assert cfg.risk.min_rr_ratio == pytest.approx(1.25)
    assert cfg.risk.max_open_positions == 5

    cfg.risk.apply_preset("balanced")
    assert cfg.risk.preset_mode == "balanced"
    assert cfg.risk.min_rr_ratio == pytest.approx(1.10)
    assert cfg.risk.max_open_positions == 10


def test_t1_f1_get_account_state_path_scoping(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    cfg_demo = SystemConfig(workspace_root=str(ws), expected_account_login=434464878)
    cfg_real = SystemConfig(workspace_root=str(ws), expected_account_login=184131385)
    cfg_none = SystemConfig(workspace_root=str(ws), expected_account_login=0)

    p_demo = cfg_demo.get_account_state_path("bayesian_weights.json")
    p_real = cfg_real.get_account_state_path("bayesian_weights.json")
    p_none = cfg_none.get_account_state_path("bayesian_weights.json")

    assert p_demo != p_real
    assert "434464878" in str(p_demo)
    assert "184131385" in str(p_real)
    assert p_none.parent == ws / "data"


def test_t1_f1_save_json_and_roundtrip(tmp_path: Path, e2e_config) -> None:
    cfg = e2e_config(symbol="BTCUSDm", preset="aggressive")
    cfg.default_lot_size = 0.05
    cfg.order_deviation_points = 80
    out_path = tmp_path / "saved_cfg.json"
    cfg.save_json(out_path)

    loaded = SystemConfig.from_env_or_file(out_path)
    assert loaded.active_symbols == ["BTCUSDm"]
    assert loaded.risk.preset_mode == "aggressive"
    assert loaded.default_lot_size == pytest.approx(0.05)
    assert loaded.order_deviation_points == 80
    assert loaded.fcc.fcc_base_url == cfg.fcc.fcc_base_url


# ===========================================================================
# F2: DataEngine MTF Snapshot & Quality Guards (5 tests)
# ===========================================================================


def test_t1_f2_build_snapshot_xau_and_btc(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    for symbol in ("XAUUSDm", "BTCUSDm"):
        bundle = mtf_bundle_factory(symbol=symbol, scenario="trending_bull")
        fake_mt5.load_bundle(bundle)
        cfg = e2e_config(symbol=symbol)
        bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
        engine = GoldDataEngine(bridge)

        snap = engine.build_snapshot_from_frames(
            df_m5=bundle.df_m5,
            df_m15=bundle.df_m15,
            df_h1=bundle.df_h1,
            df_h4=bundle.df_h4,
            df_d1=bundle.df_d1,
            quote=bundle.quote,
            symbol=symbol,
        )
        assert snap.symbol == symbol
        assert snap.data_quality_ok is True
        assert snap.m15_closed_bars >= 2000
        assert snap.detected_regime in (
            "TRENDING_BULL",
            "TRENDING_BEAR",
            "RANGING_MEAN_REVERT",
            "EXTREME_VOLATILITY_CAUTION",
        )


def test_t1_f2_drop_forming_bar_excludes_incomplete(mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull", include_forming_bar=True)
    as_of = bundle.end_time
    cleaned_m15 = drop_forming_bar(bundle.df_m15, 15, as_of)
    assert len(cleaned_m15) == len(bundle.df_m15) - 1

    t_mid = as_of.replace(minute=15, second=0, microsecond=0)
    bundle_m30 = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull", end_time=t_mid)
    last_m30_open = bundle_m30.df_m30["time"].iloc[-1].to_pydatetime()
    cleaned_m30 = drop_forming_bar(bundle_m30.df_m30, 30, t_mid)
    if t_mid < last_m30_open + timedelta(minutes=30):
        assert len(cleaned_m30) == len(bundle_m30.df_m30) - 1


def test_t1_f2_h4_donchian_breakout_prior_to_pullback(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    for symbol in ("XAUUSDm", "BTCUSDm"):
        bundle = mtf_bundle_factory(symbol=symbol, scenario="h4_breakout_pullback")
        cfg = e2e_config(symbol=symbol)
        bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
        engine = GoldDataEngine(bridge)

        snap = engine.build_snapshot_from_frames(
            bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
            quote=bundle.quote, symbol=symbol,
        )
        assert snap.h4_donchian_high_20 > snap.h4_donchian_low_20 > 0.0
        assert snap.h4_breakout_up_detected is True


def test_t1_f2_m30_vwap_asian_fvg_and_sweep_fields(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    cfg = e2e_config(symbol="XAUUSDm")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    engine = GoldDataEngine(bridge)

    vwap_bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="m30_vwap_pullback")
    snap_vwap = engine.build_snapshot_from_frames(
        vwap_bundle.df_m5, vwap_bundle.df_m15, vwap_bundle.df_h1, vwap_bundle.df_h4, vwap_bundle.df_d1,
        quote=vwap_bundle.quote, symbol="XAUUSDm",
    )
    assert snap_vwap.m30_vwap > 0.0
    assert snap_vwap.m30_vwap_std > 0.0

    sweep_bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="liquidity_sweep")
    snap_sweep = engine.build_snapshot_from_frames(
        sweep_bundle.df_m5, sweep_bundle.df_m15, sweep_bundle.df_h1, sweep_bundle.df_h4, sweep_bundle.df_d1,
        quote=sweep_bundle.quote, symbol="XAUUSDm",
    )
    assert snap_sweep.asian_box_valid is True
    assert snap_sweep.liquidity_sweep_detected is True
    assert snap_sweep.liquidity_sweep_reclaimed is True
    assert snap_sweep.liquidity_sweep_side == "SELL_SIDE_SWEPT"


def test_t1_f2_to_compact_state_string_complete(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="BTCUSDm", scenario="h4_breakout_pullback")
    cfg = e2e_config(symbol="BTCUSDm")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="BTCUSDm",
    )
    compact = snap.to_compact_state_string()
    assert "BTCUSDm" in compact
    assert "Regime=" in compact
    assert "FVG=" in compact
    assert "Sweep=" in compact
    assert "M30_VWAP" in compact
    assert "Donchian" in compact


# ===========================================================================
# F3: Strategy Alpha, Consensus & Bayesian Ensemble (6 tests)
# ===========================================================================


def test_t1_f3_h4_breakout_pullback_fires_xau_and_btc(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    for symbol in ("XAUUSDm", "BTCUSDm"):
        bundle = mtf_bundle_factory(symbol=symbol, scenario="h4_breakout_pullback")
        cfg = e2e_config(symbol=symbol)
        bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
        snap = GoldDataEngine(bridge).build_snapshot_from_frames(
            bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
            quote=bundle.quote, symbol=symbol,
        )
        cand = GoldH4BreakoutPullbackStrategy().evaluate(snap)
        assert cand.action == "BUY"
        assert cand.stop_loss < cand.entry_price < cand.take_profit_1
        assert cand.reward_risk_ratio >= 1.5


def test_t1_f3_m30_vwap_pullback_candle_confirmation(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    for symbol in ("XAUUSDm", "BTCUSDm"):
        bundle = mtf_bundle_factory(symbol=symbol, scenario="m30_vwap_pullback")
        cfg = e2e_config(symbol=symbol)
        bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
        snap = GoldDataEngine(bridge).build_snapshot_from_frames(
            bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
            quote=bundle.quote, symbol=symbol,
        )
        cand = GoldM30VWAPPullbackStrategy().evaluate(snap)
        assert snap.m30_close > snap.m30_open
        assert cand.action == "BUY"
        assert cand.stop_loss < cand.entry_price < cand.take_profit_1


def test_t1_f3_session_breakout_emits_pending_stop_gold(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="asian_breakout")
    cfg = e2e_config(symbol="XAUUSDm")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    cand = GoldSessionBreakoutStrategy().evaluate(snap)
    assert cand.action in ("BUY_STOP", "SELL_STOP")
    if cand.action == "BUY_STOP":
        assert cand.stop_loss < cand.entry_price < cand.take_profit_1
    else:
        assert cand.take_profit_1 < cand.entry_price < cand.stop_loss


def test_t1_f3_consensus_directional_voting_with_weights(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="m30_vwap_pullback")
    cfg = e2e_config(symbol="XAUUSDm")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    coord = GoldConsensusCoordinator(
        strategy_weights={
            "gold_m30_vwap_pullback_v1": 1.2,
            "gold_h4_breakout_pullback_v1": 1.1,
            "gold_trend_pullback_harvest_v44": 1.0,
        }
    )
    agreeing_strat = SimpleNamespace(
        strategy_id="extra_agree_alpha",
        evaluate=lambda s: TradeSignalCandidate(
            strategy_id="extra_agree_alpha",
            symbol=s.symbol,
            action="BUY",
            entry_price=s.ask,
            stop_loss=round(s.ask - 8.0, 3),
            take_profit_1=round(s.ask + 16.0, 3),
            take_profit_2=round(s.ask + 24.0, 3),
            confidence=0.80,
            reward_risk_ratio=2.0,
            stop_distance_usd=8.0,
            atr_reference_usd=s.m15_atr14,
            regime=s.detected_regime,
            rationale=["Confirming trend alignment."],
        ),
    )
    coord.register_strategy(agreeing_strat)
    best, _ = coord.evaluate_all(snap)
    assert best.action == "BUY"
    assert "consensus" in best.strategy_id.lower() or any("Confirmed by" in r for r in best.rationale)


def test_t1_f3_bayesian_tracker_symbol_regime_r_expectancy(tmp_path: Path) -> None:
    path = tmp_path / "bayes.json"
    tracker = BayesianStrategyWeightTracker(persistence_path=str(path))
    tracker.record_outcome("gold_h4_breakout_pullback_v1", "TRENDING_BULL", pnl_usd=30.0, won=True, symbol="BTCUSDm", r_multiple=2.5)
    tracker.record_outcome("gold_h4_breakout_pullback_v1", "TRENDING_BULL", pnl_usd=25.0, won=True, symbol="BTCUSDm", r_multiple=2.0)
    tracker.record_outcome("gold_h4_breakout_pullback_v1", "TRENDING_BULL", pnl_usd=-10.0, won=False, symbol="XAUUSDm", r_multiple=-1.0)
    tracker.record_outcome("gold_h4_breakout_pullback_v1", "TRENDING_BULL", pnl_usd=-10.0, won=False, symbol="XAUUSDm", r_multiple=-1.0)

    mult_btc = tracker.get_edge_multiplier("gold_h4_breakout_pullback_v1", "TRENDING_BULL", symbol="BTCUSDm")
    mult_xau = tracker.get_edge_multiplier("gold_h4_breakout_pullback_v1", "TRENDING_BULL", symbol="XAUUSDm")
    assert mult_btc > mult_xau

    reloaded = BayesianStrategyWeightTracker(persistence_path=str(path))
    assert reloaded.get_edge_multiplier("gold_h4_breakout_pullback_v1", "TRENDING_BULL", symbol="BTCUSDm") == pytest.approx(mult_btc)


def test_t1_f3_consensus_wires_resolve_consensus(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="m30_vwap_pullback")
    cfg = e2e_config(symbol="XAUUSDm")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    coord = GoldConsensusCoordinator()
    with patch.object(coord.bayesian_tracker, "resolve_consensus", wraps=coord.bayesian_tracker.resolve_consensus) as spy:
        best, _ = coord.evaluate_all(snap)
        assert best.action != "HOLD"
        assert spy.call_count >= 1


# ===========================================================================
# F4: Self-Improvement, Reflection & Incubator (5 tests)
# ===========================================================================


def test_t1_f4_trade_reflector_vwap_pullback_and_symbol_scope(tmp_path: Path) -> None:
    reflector = TradeReflector(memory_path=tmp_path / "mem.json")
    lesson = reflector.reflect(
        {
            "trade_id": "T1",
            "strategy_id": "gold_m30_vwap_pullback_v1",
            "symbol": "BTCUSDm",
            "direction": "BUY",
            "pnl_usd": -12.0,
            "regime": "TRENDING_BULL",
        }
    )
    assert "Mean reversion" not in lesson.summary
    assert not any("mean-reversion" in c.lower() for c in lesson.actionable_constraints)

    for idx in range(5):
        reflector.reflect(
            {
                "trade_id": f"BTC_L_{idx}",
                "strategy_id": "gold_h4_breakout_pullback_v1",
                "symbol": "BTCUSDm",
                "direction": "BUY",
                "pnl_usd": -15.0,
                "regime": "RANGING_MEAN_REVERT",
            }
        )
    xau_eval = reflector.evaluate_strategy_regime_risk("gold_h4_breakout_pullback_v1", "RANGING_MEAN_REVERT", symbol="XAUUSDm")
    btc_eval = reflector.evaluate_strategy_regime_risk("gold_h4_breakout_pullback_v1", "RANGING_MEAN_REVERT", symbol="BTCUSDm")
    assert xau_eval["blocked"] is False
    assert btc_eval["total_trades"] >= 5


def test_t1_f4_overfit_verifier_invokes_monte_carlo(tmp_path: Path) -> None:
    verifier = OverfitVerifier(workspace_root=tmp_path)
    cand = StrategyCandidate(
        id="mc_test_alpha",
        name="MC Test Alpha",
        source_repo="e2e",
        author="test",
        hypothesis="test",
        preferred_regimes=["TRENDING_BULL"],
        parameters={},
    )
    import inspect
    import gold_trading_system.overfit_verifier as mod_ov

    returns = np.full(60, 0.015)
    audit_params = inspect.signature(verifier.audit_candidate).parameters
    extra_kwargs = {}
    for k in ("trade_returns", "returns", "bar_returns"):
        if k in audit_params:
            extra_kwargs[k] = returns
            break
    with patch.object(mod_ov, "monte_carlo_bar_permutation", wraps=mod_ov.monte_carlo_bar_permutation) as spy_mc:
        res = verifier.audit_candidate(
            cand,
            in_sample_pf=1.6,
            out_sample_pf=1.45,
            n_oos_trades=35,
            max_dd_pct=8.0,
            observed_sharpe=2.1,
            n_trials=5,
            n_observations=250,
            **extra_kwargs,
        )
        assert res.passed_gate is True
        assert spy_mc.call_count >= 1


def test_t1_f4_self_improving_audit_uses_genuine_backtest(tmp_path: Path, mtf_bundle_factory) -> None:
    coord = SelfImprovingCoordinator(workspace_root=tmp_path, repos_dir=tmp_path / "empty_repos")
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="m30_vwap_pullback")
    cand = StrategyCandidate(
        id="gold_m30_vwap_pullback_v1",
        name="M30 VWAP Pullback",
        source_repo="internal",
        author="test",
        hypothesis="VWAP pullback",
        preferred_regimes=["TRENDING_BULL"],
        parameters={},
    )
    with patch.object(coord.backtester, "run_backtest", wraps=coord.backtester.run_backtest) as spy_bt:
        res = coord.audit_candidate_with_backtest(cand, historical_df=bundle.df_m15)
        assert spy_bt.call_count >= 1
        assert res.candidate_id == cand.id


def test_t1_f4_strategy_incubator_symbol_aware_graduation(tmp_path: Path) -> None:
    inc = StrategyIncubator(db_path=tmp_path / "inc.sqlite", graduation_min_trades=20, graduation_min_pf=1.15)
    cand = StrategyCandidate(
        id="grad_vwap_alpha",
        name="Graduated VWAP Alpha",
        source_repo="e2e",
        author="test",
        hypothesis="VWAP edge",
        preferred_regimes=["TRENDING_BULL"],
        parameters={"rsi_oversold": 30.0},
    )
    inc.register_candidate(cand)
    for i in range(20):
        inc.record_trade(
            IncubatedTrade(
                trade_id=f"T_{i}",
                strategy_id=cand.id,
                direction="BUY",
                entry_price=85000.0,
                exit_price=85200.0 if i % 4 != 0 else 84900.0,
                pnl_usd=2.0 if i % 4 != 0 else -1.0,
                regime="TRENDING_BULL",
            )
        )
    status = inc.evaluate_graduation(cand.id)
    assert status == "GRADUATED"
    assert any(c.id == cand.id for c in inc.list_graduated_candidates())


def test_t1_f4_alpha_mutator_adapt_to_regime_canonical() -> None:
    mutator = AlphaMutator(random_seed=7)
    cand = StrategyCandidate(
        id="base_alpha",
        name="Base Alpha",
        source_repo="e2e",
        author="test",
        hypothesis="Base",
        preferred_regimes=[],
        parameters={"take_profit_rr": 1.5, "vwap_stdev": 2.0, "rsi_oversold": 28.0, "rsi_overbought": 72.0},
    )
    bull_cand = mutator.adapt_to_regime(cand, "TRENDING_BULL")
    range_cand = mutator.adapt_to_regime(cand, "RANGING_MEAN_REVERT")
    assert bull_cand.parameters["take_profit_rr"] > cand.parameters["take_profit_rr"]
    assert range_cand.parameters["take_profit_rr"] < cand.parameters["take_profit_rr"]


# ===========================================================================
# F5: RiskGovernor 10-Gate & Market Ontology (6 tests)
# ===========================================================================


def test_t1_f5_market_ontology_gate0_valid_xau_and_btc() -> None:
    reg = MarketOntologyRegistry()
    for symbol, spread, entry, sl, tp in (
        ("XAUUSDm", 240, 4150.0, 4140.0, 4166.0),
        ("BTCUSDm", 1150, 85000.0, 84500.0, 85800.0),
    ):
        res = reg.validate_signal_grounding(
            strategy_id="gold_h4_breakout_pullback_v1",
            symbol=symbol,
            action="BUY",
            entry_price=entry,
            stop_loss=sl,
            take_profit=tp,
            current_spread_pts=spread,
            current_time_utc=datetime(2026, 10, 13, 14, 0, tzinfo=timezone.utc),
        )
        assert res.valid is True, res.violated_invariants


def test_t1_f5_risk_governor_evaluate_approves_g0_to_g10(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    fake_mt5.load_bundle(bundle)
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    cand = TradeSignalCandidate(
        strategy_id="gold_h4_breakout_pullback_v1",
        symbol="XAUUSDm",
        action="BUY",
        entry_price=snap.ask,
        stop_loss=round(snap.ask - 10.0, 3),
        take_profit_1=round(snap.ask + 20.0, 3),
        take_profit_2=round(snap.ask + 30.0, 3),
        confidence=0.85,
        reward_risk_ratio=2.0,
        stop_distance_usd=10.0,
        atr_reference_usd=snap.m15_atr14,
        regime=snap.detected_regime,
        timestamp=snap.timestamp.isoformat(),
    )
    gov = GoldRiskGovernor(cfg.risk, bridge)
    acc = bridge.get_account_snapshot()
    p_state = PortfolioRiskState(peak_equity_currency=10000.0, current_equity_currency=10000.0)
    dec = gov.evaluate(cand, snap, acc, p_state, now_ts=snap.timestamp.timestamp())
    assert dec.approved is True, dec.rejected_reasons
    assert dec.target_execution_venue == "MT5_DEMO"
    assert dec.approved_lot >= 0.01


def test_t1_f5_calculate_safe_lot_size_limits(e2e_config, fake_mt5) -> None:
    cfg = e2e_config(symbol="XAUUSDm")
    cfg.risk.hard_max_risk_currency = 50.0
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    lot, risk_curr, _ = gov.calculate_safe_lot_size(
        equity=10000.0,
        entry_price=4150.0,
        stop_loss=4140.0,
        action="BUY",
        symbol="XAUUSDm",
        free_margin=10000.0,
    )
    assert lot >= 0.01
    assert risk_curr <= cfg.risk.hard_max_risk_currency + 1e-6


def test_t1_f5_risk_governor_blocks_g1_cooldown_and_daily_loss(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    fake_mt5.load_bundle(bundle)
    cfg = e2e_config(symbol="XAUUSDm")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    cand = TradeSignalCandidate(
        strategy_id="gold_h4_breakout_pullback_v1",
        symbol="XAUUSDm",
        action="BUY",
        entry_price=snap.ask,
        stop_loss=round(snap.ask - 10.0, 3),
        take_profit_1=round(snap.ask + 20.0, 3),
        take_profit_2=round(snap.ask + 30.0, 3),
        confidence=0.85,
        reward_risk_ratio=2.0,
        stop_distance_usd=10.0,
        atr_reference_usd=snap.m15_atr14,
        regime=snap.detected_regime,
        timestamp=snap.timestamp.isoformat(),
    )
    gov = GoldRiskGovernor(cfg.risk, bridge)
    acc = bridge.get_account_snapshot()
    now_ts = snap.timestamp.timestamp()

    dec_cd = gov.evaluate(cand, snap, acc, PortfolioRiskState(cooldown_until_ts=now_ts + 600.0), now_ts=now_ts)
    assert dec_cd.approved is False
    assert any(r.startswith("G1_COOLDOWN:") for r in dec_cd.rejected_reasons)

    dec_dl = gov.evaluate(
        cand, snap, acc, PortfolioRiskState(daily_realized_pnl_currency=-600.0, peak_equity_currency=10000.0, current_equity_currency=10000.0), now_ts=now_ts
    )
    assert dec_dl.approved is False
    assert any(r.startswith("G1_DAILY_LOSS:") for r in dec_dl.rejected_reasons)


def test_t1_f5_risk_governor_blocks_g5_sl_and_g6_rr_floor(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    fake_mt5.load_bundle(bundle)
    cfg = e2e_config(symbol="XAUUSDm")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    gov = GoldRiskGovernor(cfg.risk, bridge)
    acc = bridge.get_account_snapshot()
    p_state = PortfolioRiskState(peak_equity_currency=10000.0, current_equity_currency=10000.0)

    bad_sl = TradeSignalCandidate(
        strategy_id="gold_h4_breakout_pullback_v1", symbol="XAUUSDm", action="BUY",
        entry_price=snap.ask, stop_loss=0.0, take_profit_1=snap.ask + 20.0, take_profit_2=snap.ask + 30.0,
        confidence=0.8, reward_risk_ratio=2.0, stop_distance_usd=0.0, atr_reference_usd=snap.m15_atr14,
        regime=snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    dec_sl = gov.evaluate(bad_sl, snap, acc, p_state, now_ts=snap.timestamp.timestamp())
    assert dec_sl.approved is False
    assert any(r.startswith("G5_INVALID_SL:") for r in dec_sl.rejected_reasons)

    bad_rr = TradeSignalCandidate(
        strategy_id="gold_h4_breakout_pullback_v1", symbol="XAUUSDm", action="BUY",
        entry_price=snap.ask, stop_loss=snap.ask - 10.0, take_profit_1=snap.ask + 5.0, take_profit_2=snap.ask + 10.0,
        confidence=0.8, reward_risk_ratio=0.5, stop_distance_usd=10.0, atr_reference_usd=snap.m15_atr14,
        regime=snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    dec_rr = gov.evaluate(bad_rr, snap, acc, p_state, now_ts=snap.timestamp.timestamp())
    assert dec_rr.approved is False
    assert any(r.startswith("G6_RR_FLOOR:") for r in dec_rr.rejected_reasons)


def test_t1_f5_risk_governor_blocks_g10_login_and_real_in_demo(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    fake_mt5.load_bundle(bundle)
    fake_mt5.account.trade_mode = fake_mt5.ACCOUNT_TRADE_MODE_REAL
    fake_mt5.account.login = 999999
    fake_mt5.allow_login_switch = False

    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY, login=434464878)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    cand = TradeSignalCandidate(
        strategy_id="gold_h4_breakout_pullback_v1", symbol="XAUUSDm", action="BUY",
        entry_price=snap.ask, stop_loss=snap.ask - 10.0, take_profit_1=snap.ask + 20.0, take_profit_2=snap.ask + 30.0,
        confidence=0.85, reward_risk_ratio=2.0, stop_distance_usd=10.0, atr_reference_usd=snap.m15_atr14,
        regime=snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    gov = GoldRiskGovernor(cfg.risk, bridge)
    acc = bridge.get_account_snapshot()
    dec = gov.evaluate(cand, snap, acc, PortfolioRiskState(), now_ts=snap.timestamp.timestamp())
    assert dec.approved is False
    assert any(r.startswith("G10_REAL_ACCOUNT_BLOCKED:") for r in dec.rejected_reasons)
    assert any(r.startswith("G10_ACCOUNT_LOGIN_MISMATCH:") for r in dec.rejected_reasons)


# ===========================================================================
# F6: MT5 Execution & Live Position Guardian (6 tests)
# ===========================================================================


def test_t1_f6_bridge_connected_property_and_account_snapshot(e2e_config, fake_mt5) -> None:
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    assert bridge.connected is False
    acc = bridge.get_account_snapshot()
    assert bridge.connected is True
    assert acc.connected is True
    assert acc.login == 434464878
    assert acc.currency == "USD"
    assert acc.broker_balance == pytest.approx(10000.0)


def test_t1_f6_place_market_order_lock_and_state(e2e_config, fake_mt5, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    fake_mt5.ticks["XAUUSDm"].time = int(now.timestamp())
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)

    res = bridge.place_market_order(
        action="BUY", volume=0.04, stop_loss=4140.0, take_profit=4170.0,
        strategy_id="gold_h4_breakout_pullback_v1", symbol="XAUUSDm",
        risk_distance_usd=10.0, reward_distance_usd=20.0,
    )
    assert res.success is True
    assert res.order_ticket > 0
    assert len(fake_mt5.positions_get(symbol="XAUUSDm")) == 1
    assert any(d.entry == fake_mt5.DEAL_ENTRY_IN for d in fake_mt5._deals)


def test_t1_f6_place_pending_order_step_and_stops(e2e_config, fake_mt5, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    fake_mt5.ticks["BTCUSDm"].time = int(now.timestamp())
    fake_mt5.symbols["BTCUSDm"].volume_step = 0.05
    fake_mt5.symbols["BTCUSDm"].volume_min = 0.05
    cfg = e2e_config(symbol="BTCUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)

    res = bridge.place_pending_order(
        action="BUY_STOP", price=85400.0, volume=0.07, stop_loss=84800.0, take_profit=86600.0, symbol="BTCUSDm",
    )
    assert res.success is True
    assert res.executed_volume == pytest.approx(0.05)
    orders = bridge.get_pending_orders(symbol="BTCUSDm")
    assert len(orders) == 1
    assert orders[0]["type"] == "BUY_STOP"


def test_t1_f6_get_closed_deals_today_enriched_48h(e2e_config, fake_mt5, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    fake_mt5.ticks["XAUUSDm"].time = int(now.timestamp())
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)

    res = bridge.place_market_order("BUY", 0.02, 4140.0, 4170.0, symbol="XAUUSDm")
    assert res.success is True
    # Exit deal 26 hours ago (within 48h window, outside 00:00 UTC today)
    fake_mt5.advance_tick("XAUUSDm", 4171.0, 4171.24, ts=int((now - timedelta(hours=26)).timestamp()))

    deals = bridge.get_closed_deals_today(magic_only=True, symbol="XAUUSDm")
    assert len(deals) == 1
    d = deals[0]
    for key in ("deal_ticket", "order_ticket", "position_id", "symbol", "type", "price", "entry_price", "profit", "time", "comment"):
        assert key in d, f"Missing enriched deal key '{key}'"
    assert d["entry_price"] > 0.0


def test_t1_f6_guardian_partial_tp_at_1_5r_persisted(e2e_config, fake_mt5, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    fake_mt5.ticks["XAUUSDm"].time = int(now.timestamp())
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)

    res = bridge.place_market_order(
        "BUY", 0.04, 4140.24, 4180.24, symbol="XAUUSDm", risk_distance_usd=10.0, reward_distance_usd=30.0
    )
    assert res.success is True
    fake_mt5.advance_tick("XAUUSDm", 4166.24, 4166.48, ts=int(now.timestamp()))
    actions = bridge.manage_live_positions(m15_atr_usd=4.0, h1_atr_usd=9.0, symbol="XAUUSDm")
    assert any("PARTIAL_TP" in a["reason"] for a in actions)
    pos = fake_mt5.positions_get(symbol="XAUUSDm")[0]
    assert pos.volume == pytest.approx(0.02)
    assert res.order_ticket in bridge._partial_tp_tickets


def test_t1_f6_guardian_stage1_stage2_and_pure_tp_sl(e2e_config, fake_mt5, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    fake_mt5.ticks["XAUUSDm"].time = int(now.timestamp())
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    cfg.risk.enable_partial_tp = False
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)

    res = bridge.place_market_order(
        "BUY", 0.02, 4140.24, 4180.24, symbol="XAUUSDm", risk_distance_usd=10.0, reward_distance_usd=30.0
    )
    assert res.success is True
    fake_mt5.advance_tick("XAUUSDm", 4164.50, 4164.74, ts=int(now.timestamp()))
    actions = bridge.manage_live_positions(m15_atr_usd=4.0, h1_atr_usd=9.0, symbol="XAUUSDm")
    assert any("STAGE2" in a["reason"] for a in actions)

    cfg.risk.breakout_trail_mode = "pure_tp_sl"
    res2 = bridge.place_market_order("BUY", 0.02, 4140.0, 4180.0, strategy_id="gold_session_breakout_v4_1", symbol="XAUUSDm")
    if res2.success:
        fake_mt5.positions_get(ticket=res2.order_ticket)[0].comment = "GTS:gold_sessio"
        actions2 = bridge.manage_live_positions(m15_atr_usd=4.0, h1_atr_usd=9.0, symbol="XAUUSDm")
        assert not any(a["ticket"] == res2.order_ticket and "STAGE" in a["reason"] for a in actions2)


# ===========================================================================
# F7: Laya/FCC Grounding & Routing (5 tests)
# ===========================================================================


def test_t1_f7_check_health_lightweight(mock_ai_servers) -> None:
    hub = FCCAgentHub(mock_ai_servers.make_fcc_config())
    health = hub.check_health()
    assert health["fcc_healthy"] is True
    assert health["laya_system1_healthy"] is True
    assert health["fcc_discovered_models_count"] == 2
    assert len(mock_ai_servers.laya_requests) == 0


def test_t1_f7_evaluate_system1_laya_http_xau_and_btc(mock_ai_servers, e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    hub = FCCAgentHub(mock_ai_servers.make_fcc_config())
    for idx, symbol in enumerate(("XAUUSDm", "BTCUSDm"), start=1):
        bundle = mtf_bundle_factory(symbol=symbol, scenario="trending_bull")
        cfg = e2e_config(symbol=symbol)
        snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
            bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
            quote=bundle.quote, symbol=symbol,
        )
        verdict = hub.evaluate_system1_laya(snap.to_compact_state_string(), "BUY")
        assert verdict.reachable is True
        assert verdict.setup_quality_choice == "high_conviction"
        assert len(mock_ai_servers.laya_requests) == idx
        assert symbol in mock_ai_servers.laya_requests[-1]["body"]["state"]


def test_t1_f7_review_trade_candidate_reuses_system1_verdict(mock_ai_servers, e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="XAUUSDm")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    cand = TradeSignalCandidate(
        strategy_id="gold_h4_breakout_pullback_v1", symbol="XAUUSDm", action="BUY",
        entry_price=snap.ask, stop_loss=snap.ask - 10.0, take_profit_1=snap.ask + 20.0, take_profit_2=snap.ask + 30.0,
        confidence=0.85, reward_risk_ratio=2.0, stop_distance_usd=10.0, atr_reference_usd=snap.m15_atr14,
        regime=snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    hub = FCCAgentHub(cfg.fcc)
    sys1 = hub.evaluate_system1_laya(snap.to_compact_state_string(), "BUY")
    assert len(mock_ai_servers.laya_requests) == 1

    rd = RiskGateDecision(
        approved=True, target_execution_venue="MT5_DEMO", approved_lot=0.05,
        risk_amount_currency=50.0, risk_pct_of_equity=0.5, reward_risk_ratio=2.0, regime8_dimmer_factor=1.0,
    )
    _, sys2 = hub.review_trade_candidate(snap, cand, rd, system1_verdict=sys1)
    assert len(mock_ai_servers.laya_requests) == 1
    assert sys2.stance == "CONFIRM"
    assert sys2.grounding_passed is True


def test_t1_f7_verify_evidence_grounding_btc_and_xau_levels(mock_ai_servers, e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    hub = FCCAgentHub(mock_ai_servers.make_fcc_config())
    for sym, scen in (("BTCUSDm", "h4_breakout_pullback"), ("XAUUSDm", "h4_breakout_pullback")):
        bundle = mtf_bundle_factory(symbol=sym, scenario=scen)
        cfg = e2e_config(symbol=sym)
        snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
            bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
            quote=bundle.quote, symbol=sym,
        )
        cand = TradeSignalCandidate(
            strategy_id="gold_h4_breakout_pullback_v1", symbol=sym, action="BUY",
            entry_price=snap.ask, stop_loss=snap.ask * 0.99, take_profit_1=snap.ask * 1.02, take_profit_2=snap.ask * 1.03,
            confidence=0.85, reward_risk_ratio=2.0, stop_distance_usd=snap.ask * 0.01, atr_reference_usd=snap.h4_atr14,
            regime=snap.detected_regime, timestamp=snap.timestamp.isoformat(),
        )
        ok, _ = hub.verify_evidence_grounding(
            f"Entry near {snap.ask:.2f}, H4 Donchian high {snap.h4_donchian_high_20:.2f}, M30 VWAP {snap.m30_vwap:.2f}.",
            snap,
            cand,
        )
        assert ok is True


def test_t1_f7_conduct_multi_agent_debate_with_capital_context(mock_ai_servers, e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="BTCUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="BTCUSDm")
    snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="BTCUSDm",
    )
    cand = TradeSignalCandidate(
        strategy_id="gold_m30_vwap_pullback_v1", symbol="BTCUSDm", action="BUY",
        entry_price=snap.ask, stop_loss=snap.ask - 400.0, take_profit_1=snap.ask + 800.0, take_profit_2=snap.ask + 1200.0,
        confidence=0.85, reward_risk_ratio=2.0, stop_distance_usd=400.0, atr_reference_usd=snap.m15_atr14,
        regime=snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    hub = FCCAgentHub(cfg.fcc)
    sys1 = hub.evaluate_system1_laya(snap.to_compact_state_string(), "BUY")
    rd = RiskGateDecision(
        approved=True, target_execution_venue="MT5_DEMO", approved_lot=0.05,
        risk_amount_currency=20.0, risk_pct_of_equity=0.2, reward_risk_ratio=2.0, regime8_dimmer_factor=1.0,
    )
    import inspect
    debate_params = inspect.signature(hub.conduct_multi_agent_debate).parameters
    extra_debate = {}
    if "account_equity" in debate_params:
        extra_debate["account_equity"] = 10000.0
    if "account_currency" in debate_params:
        extra_debate["account_currency"] = "USD"
    debate = hub.conduct_multi_agent_debate(snap, cand, rd, sys1, **extra_debate)
    assert debate is not None
    assert debate.arbitrator_stance == "CONFIRM"
    debate_req = [r for r in mock_ai_servers.fcc_requests if r["is_debate"]][-1]
    assert "10000" in debate_req["prompt"]
    assert "USD" in debate_req["prompt"]


# ===========================================================================
# F8: Pipeline, Daemon Cycle, Webhook & Offline CLI/Backtest (6 tests)
# ===========================================================================


def test_t1_f8_run_trading_cycle_e2e_xau_and_btc(
    e2e_config, fake_mt5, mtf_bundle_factory, weekday_bar_open_clock
) -> None:
    now = weekday_bar_open_clock()
    for symbol in ("XAUUSDm", "BTCUSDm"):
        bundle = mtf_bundle_factory(symbol=symbol, scenario="m30_vwap_pullback", end_time=now)
        fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))
        cfg = e2e_config(symbol=symbol, execution_mode=ExecutionMode.DEMO_ONLY, preset="balanced")
        sys_obj = GoldTradingSystem(cfg)
        sys_obj.bridge._mt5 = fake_mt5

        res = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol=symbol)
        assert res["symbol"] == symbol
        assert res["final_approved"] is True
        assert res["executed_ticket"] > 0


def test_t1_f8_shadow_ledger_mtm_closes_tp1(e2e_workspace, e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.SIMULATION)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    ledger = ShadowLedgerDB(e2e_workspace["state_db_path"], initial_equity_usc=1000.0)
    cand = TradeSignalCandidate(
        strategy_id="gold_m30_vwap_pullback_v1", symbol="XAUUSDm", action="BUY",
        entry_price=snap.bid, stop_loss=snap.bid - 10.0, take_profit_1=snap.bid + 10.0, take_profit_2=snap.bid + 20.0,
        confidence=0.85, reward_risk_ratio=1.0, stop_distance_usd=10.0, atr_reference_usd=5.0,
        regime=snap.detected_regime,
    )
    ledger.record_shadow_position(cand, 0.01)
    snap.bid = cand.take_profit_1 + 0.5
    closed = ledger.mark_to_market_open_positions(snap, bridge)
    assert len(closed) == 1
    assert closed[0]["status"] == "CLOSED_TP1"
    assert closed[0]["realized_pnl_usc"] > 0.0


def test_t1_f8_daemon_http_status_and_hmac_webhook(
    e2e_config, fake_mt5, mtf_bundle_factory, get_free_port, monkeypatch, weekday_bar_open_clock
) -> None:
    now = weekday_bar_open_clock()
    monkeypatch.setitem(__import__("sys").modules, "MetaTrader5", fake_mt5)
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull", end_time=now)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))

    port = get_free_port()
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    cfg.tradingview.port = port
    daemon = AutonomousGoldDaemon(config=cfg, enable_webhook_server=True, port=port)
    daemon._start_webhook_server()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=5.0) as r:
            assert r.status == 200
            st = json.loads(r.read().decode("utf-8"))
            assert st["mt5_account"]["login"] == 434464878

        payload = {
            "symbol": "XAUUSDm",
            "action": "BUY",
            "strategy": "tv_pine_v6",
            "price": bundle.quote.ask,
            "sl": round(bundle.quote.ask - 10.0, 3),
            "tp1": round(bundle.quote.ask + 20.0, 3),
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
            assert resp.status == 200
            body = json.loads(resp.read().decode("utf-8"))
            assert body["accepted_by_bridge"] is True
            assert body["final_approved"] is True
    finally:
        if daemon._http_server is not None:
            daemon._http_server.shutdown()
            daemon._http_server.server_close()


def test_t1_f8_tradingview_bridge_validates_alert(e2e_config, fake_mt5, mtf_bundle_factory, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull", end_time=now)
    cfg = e2e_config(symbol="XAUUSDm")
    snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    tv = TradingViewBridge(cfg.tradingview, workspace_root=cfg.workspace_root)
    payload = {
        "secret": cfg.tradingview.webhook_secret,
        "symbol": "XAUUSDm",
        "action": "BUY",
        "price": snap.ask,
        "sl": snap.ask - 10.0,
        "tp1": snap.ask + 20.0,
        "timestamp": now.isoformat(),
    }
    ok, cand, errs = tv.validate_and_parse_alert(payload, snap)
    assert ok is True, errs
    assert cand is not None
    assert cand.action == "BUY"


def test_t1_f8_backtester_offline_xau_and_btc_with_stops(e2e_config, mtf_bundle_factory) -> None:
    for symbol in ("XAUUSDm", "BTCUSDm"):
        bundle = mtf_bundle_factory(symbol=symbol, scenario="m30_vwap_pullback", m15_bars=2500)
        cfg = e2e_config(symbol=symbol, execution_mode=ExecutionMode.SIMULATION)
        bt = GoldRealisticBacktester(cfg)
        rep = bt.run_backtest(bundle.df_m15, strategy_mode="live_consensus", initial_equity_usc=10000.0)
        assert rep.bars_tested == len(bundle.df_m15)
        assert rep.symbol == symbol
        assert rep.verdict != "INSUFFICIENT_DATA"


def test_t1_f8_cli_offline_backtest_and_research_gate(
    tmp_path: Path, e2e_config, mtf_bundle_factory, offline_cache_writer
) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="m30_vwap_pullback", m15_bars=2500)
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.SIMULATION, with_research_gate=False)
    offline_cache_writer(bundle, Path(cfg.historical_npz_dir), npz_filename="Exness-MT5Real25_2026.npz")
    cfg_path = tmp_path / "cli_cfg.json"
    cfg.save_json(cfg_path)

    rc = cli.main(["-c", str(cfg_path), "backtest", "--cached", "--symbol", "XAUUSDm", "--bars", "2400", "--strategy", "live_consensus"])
    assert rc == 0

    gate_report = SimpleNamespace(
        strategy_id="live_consensus", verdict="PASS_INSTITUTIONAL_GRADE",
        profit_factor=1.5, in_sample_pf=1.6, out_of_sample_pf=1.4,
        out_of_sample_trades=10, total_trades=30, max_drawdown_pct=8.0,
        period_start="2026-01-01", period_end="2026-10-01", bars_tested=2400,
    )
    gate_path = write_research_gate(Path(cfg.workspace_root), gate_report)
    blocked, reason = live_entry_blocked(gate_path)
    assert blocked is False, reason
