"""Tier 2 E2E Tests: Boundary & Corner Cases across F1–F8 (43 tests)."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from gold_trading_system.alpha_mutator import AlphaMutator
from gold_trading_system.autonomous_daemon import AutonomousGoldDaemon
from gold_trading_system.backtest_engine import GoldRealisticBacktester
from gold_trading_system.bayesian_ensemble import BayesianStrategyWeightTracker
from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.data_engine import GoldDataEngine, detect_liquidity_sweeps
from gold_trading_system.fcc_agents import FCCAgentHub
from gold_trading_system.market_ontology import MarketOntologyRegistry
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.overfit_verifier import OverfitVerifier
from gold_trading_system.pipeline import GoldTradingSystem, ShadowLedgerDB
from gold_trading_system.research_gate import live_entry_blocked, write_research_gate
from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.risk_governor import (
    GoldRiskGovernor,
    PortfolioRiskState,
    loss_streak_pause_end,
)
from gold_trading_system.self_improving_coordinator import SelfImprovingCoordinator
from gold_trading_system.strategies import (
    GoldConsensusCoordinator,
    GoldSessionBreakoutStrategy,
    GraduatedCandidateStrategyAdapter,
    TradeSignalCandidate,
)
from gold_trading_system.strategy_incubator import PaperPosition, StrategyIncubator
from gold_trading_system.trade_reflector import TradeReflector


# ===========================================================================
# F1: Config & Isolation Boundaries (5 tests)
# ===========================================================================


def test_t2_f1_missing_json_falls_back_safely_and_r2_isolated(tmp_path: Path) -> None:
    cfg = SystemConfig.from_env_or_file(tmp_path / "does_not_exist.json")
    assert str(tmp_path) in cfg.workspace_root
    assert str(tmp_path) in cfg.historical_npz_dir
    assert str(tmp_path) in cfg.mt5_terminal_path
    assert "e2e_state.db" in str(cfg.state_db_path)

    # Confirm R2 isolation blocks live ports & MetaTrader5
    with pytest.raises(ModuleNotFoundError):
        import MetaTrader5  # noqa: F401
    for live_port in (8082, 8090, 8788, 8789):
        with pytest.raises(ConnectionRefusedError):
            urllib.request.urlopen(f"http://127.0.0.1:{live_port}/health", timeout=0.5)


def test_t2_f1_invalid_preset_raises_value_error(e2e_config) -> None:
    cfg = e2e_config()
    with pytest.raises(ValueError):
        cfg.risk.apply_preset("hyper_yolo_invalid")


def test_t2_f1_aggressive_to_balanced_resets_all_overrides(e2e_config) -> None:
    cfg = e2e_config()
    cfg.risk.apply_preset("aggressive")
    assert cfg.risk.baseline_atr_usd == pytest.approx(9.0)
    assert cfg.risk.max_volatility_surge_mult == pytest.approx(3.5)

    cfg.risk.apply_preset("balanced")
    assert cfg.risk.baseline_atr_usd == pytest.approx(4.0)
    assert cfg.risk.max_volatility_surge_mult == pytest.approx(2.5)
    assert cfg.risk.regime8_mae_danger_threshold_usd == pytest.approx(88.0)
    assert cfg.risk.max_spread_points == 500
    assert cfg.risk.stale_distant_pending_minutes == pytest.approx(30.0)


def test_t2_f1_cent_vs_standard_symbol_precision(e2e_config) -> None:
    cfg = e2e_config()
    btc_c = cfg.get_symbol_spec("BTCUSDc")
    btc_m = cfg.get_symbol_spec("BTCUSDm")
    xau_c = cfg.get_symbol_spec("XAUUSDc")
    xau_m = cfg.get_symbol_spec("XAUUSDm")

    assert btc_c.contract_size == pytest.approx(0.01)
    assert btc_c.account_currency == "USC"
    assert btc_m.contract_size == pytest.approx(1.0)
    assert btc_m.account_currency == "USD"
    assert xau_c.contract_size == pytest.approx(1.0)
    assert xau_c.account_currency == "USC"
    assert xau_m.contract_size == pytest.approx(100.0)
    assert xau_m.account_currency == "USD"


def test_t2_f1_per_account_state_path_isolates_demo_vs_real(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    demo = SystemConfig(workspace_root=str(ws), expected_account_login=434464878)
    real = SystemConfig(workspace_root=str(ws), expected_account_login=184131385)
    for fname in ("bayesian_weights.json", "trade_memory.json", "incubator.sqlite", "research_gate.json"):
        assert demo.get_account_state_path(fname) != real.get_account_state_path(fname)


# ===========================================================================
# F2: DataEngine Quality & Edge Boundaries (5 tests)
# ===========================================================================


def test_t2_f2_empty_nan_nonmonotonic_stale_sets_quality_false(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="XAUUSDm")
    engine = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5))

    # 1. Empty M15
    snap_empty = engine.build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15.iloc[0:0], bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    assert snap_empty.data_quality_ok is False

    # 2. NaN in close
    df_nan = bundle.df_m15.copy()
    df_nan.loc[df_nan.index[-2], "close"] = np.nan
    snap_nan = engine.build_snapshot_from_frames(
        bundle.df_m5, df_nan, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    assert snap_nan.data_quality_ok is False

    # 3. Non-monotonic timestamps
    df_nonmono = bundle.df_m15.copy()
    t_a, t_b = df_nonmono.loc[df_nonmono.index[-2], "time"], df_nonmono.loc[df_nonmono.index[-3], "time"]
    df_nonmono.loc[df_nonmono.index[-2], "time"] = t_b
    df_nonmono.loc[df_nonmono.index[-3], "time"] = t_a
    snap_mono = engine.build_snapshot_from_frames(
        bundle.df_m5, df_nonmono, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    assert snap_mono.data_quality_ok is False

    # 4. Stale bars (quote is 72h ahead of bars)
    stale_quote = SimpleNamespace(**{**bundle.quote.__dict__, "timestamp": bundle.end_time + timedelta(hours=72)})
    snap_stale = engine.build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=stale_quote, symbol="XAUUSDm",
    )
    assert snap_stale.data_quality_ok is False


def test_t2_f2_m15_close_vs_quote_divergence_sets_quality_false(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="BTCUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="BTCUSDm")
    engine = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5))

    divergent_quote = SimpleNamespace(
        **{
            **bundle.quote.__dict__,
            "bid": round(bundle.quote.bid * 1.35, 2),
            "ask": round(bundle.quote.bid * 1.35 + 11.5, 2),
        }
    )
    snap = engine.build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=divergent_quote, symbol="BTCUSDm",
    )
    assert snap.data_quality_ok is False


def test_t2_f2_midnight_utc_vwap_floor_and_btc_rolling(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    midnight_dt = datetime(2026, 10, 14, 0, 15, 0, tzinfo=timezone.utc)
    bundle = mtf_bundle_factory(symbol="BTCUSDm", scenario="trending_bull", end_time=midnight_dt)
    cfg = e2e_config(symbol="BTCUSDm")
    engine = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5))

    snap = engine.build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="BTCUSDm",
    )
    assert snap.m30_vwap > 0.0
    assert snap.m30_vwap_std > 0.0


def test_t2_f2_liquidity_sweep_one_shot_debounce(mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="liquidity_sweep")
    df = bundle.df_m15.copy()
    # Append 3 quiet bars inside range after the sweep bar so sweep is 4 bars old
    last_row = df.iloc[-1].copy()
    for step in range(1, 4):
        row = last_row.copy()
        row["time"] = last_row["time"] + timedelta(minutes=15 * step)
        row["open"] = float(last_row["close"])
        row["close"] = float(last_row["close"]) + 0.1
        row["high"] = float(row["close"]) + 0.3
        row["low"] = float(row["open"]) - 0.3
        df = pd.concat([df, pd.DataFrame([row])], ignore_index=True)

    box = {"box_valid": 1.0, "box_high": float(df["high"].iloc[-20:-5].max()), "box_low": float(df["low"].iloc[-20:-5].min())}
    res_old = detect_liquidity_sweeps(df, asian_box=box, atr=4.5)
    assert res_old["sweep_detected"] is False


def test_t2_f2_spec_digits_precision_preserved(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="EURUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="EURUSDm")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="EURUSDm",
    )
    # 5-digit FX must NOT be truncated to 3 decimal places
    assert snap.bid == pytest.approx(bundle.quote.bid, abs=1e-5)
    assert round(snap.bid, 3) != snap.bid or round(bundle.quote.bid, 5) == round(bundle.quote.bid, 3)
    assert len(f"{snap.m15_ema50:.5f}".split(".")[1]) == 5


# ===========================================================================
# F3: Strategy Alpha, Consensus & Bayesian Boundaries (5 tests)
# ===========================================================================


def test_t2_f3_consensus_opposing_buy_vs_sell_conflict_attenuation(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="ranging")
    cfg = e2e_config(symbol="XAUUSDm")
    snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    coord = GoldConsensusCoordinator(strategy_weights={"s_buy": 1.0, "s_sell": 1.0})
    coord.register_strategy(SimpleNamespace(
        strategy_id="s_buy",
        evaluate=lambda s: TradeSignalCandidate(
            "s_buy", s.symbol, "BUY", s.ask, s.ask - 8.0, s.ask + 16.0, s.ask + 24.0,
            0.80, 2.0, 8.0, 4.0, s.detected_regime, ["Bull"],
        ),
    ))
    coord.register_strategy(SimpleNamespace(
        strategy_id="s_sell",
        evaluate=lambda s: TradeSignalCandidate(
            "s_sell", s.symbol, "SELL", s.bid, s.bid + 8.0, s.bid - 16.0, s.bid - 24.0,
            0.78, 2.0, 8.0, 4.0, s.detected_regime, ["Bear"],
        ),
    ))
    # Disable built-ins so only our two opposing signals compete
    coord.disabled_strategies = {
        "gold_session_breakout_v4_1", "gold_vwap_volatility_fader", "gold_trend_pullback_harvest_v44",
        "gold_institutional_order_flow_v1", "gold_vwap_convexity_champion_v1",
        "gold_h4_breakout_pullback_v1", "gold_m30_vwap_pullback_v1", "gold_session_liquidity_sweep",
    }
    best, _ = coord.evaluate_all(snap)
    # Conflict attenuation must reduce confidence below unconflicted 0.80 or resolve to HOLD
    assert best.confidence < 0.80 or best.action == "HOLD"


def test_t2_f3_hold_zero_confidence_and_bayes_edge_zero_filtered(e2e_config, fake_mt5, mtf_bundle_factory, tmp_path: Path) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="ranging")
    cfg = e2e_config(symbol="XAUUSDm")
    snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    bpath = tmp_path / "b.json"
    coord = GoldConsensusCoordinator(bayesian_persistence_path=str(bpath))
    # Drive dead_strat edge to 0.0 via consecutive losses
    for _ in range(12):
        coord.bayesian_tracker.record_outcome("dead_strat", snap.detected_regime, pnl_usd=-10.0, won=False, symbol="XAUUSDm")
    assert coord.bayesian_tracker.get_edge_multiplier("dead_strat", snap.detected_regime, symbol="XAUUSDm") == 0.0

    coord.disabled_strategies = {
        "gold_session_breakout_v4_1", "gold_vwap_volatility_fader", "gold_trend_pullback_harvest_v44",
        "gold_institutional_order_flow_v1", "gold_vwap_convexity_champion_v1",
        "gold_h4_breakout_pullback_v1", "gold_m30_vwap_pullback_v1", "gold_session_liquidity_sweep",
    }
    coord.register_strategy(SimpleNamespace(
        strategy_id="dead_strat",
        evaluate=lambda s: TradeSignalCandidate(
            "dead_strat", s.symbol, "BUY", s.ask, s.ask - 8.0, s.ask + 16.0, s.ask + 24.0,
            0.85, 2.0, 8.0, 4.0, s.detected_regime, ["Should be filtered"],
        ),
    ))
    best, all_cands = coord.evaluate_all(snap)
    assert best.action == "HOLD"
    assert best.confidence == 0.0
    for c in all_cands:
        if c.action == "HOLD":
            assert c.confidence == 0.0


def test_t2_f3_bayesian_rewards_high_rr_positive_expectancy() -> None:
    tracker = BayesianStrategyWeightTracker()
    # Strategy A: 35% WR at 3.0R -> positive expectancy (+0.40R)
    for i in range(20):
        won = (i % 20) < 7
        tracker.record_outcome("high_rr_strat", "TRENDING_BULL", pnl_usd=(30.0 if won else -10.0), won=won, symbol="XAUUSDm", r_multiple=(3.0 if won else -1.0))
    # Strategy B: 60% WR at 0.3R -> negative expectancy (-0.22R)
    for i in range(20):
        won = (i % 5) < 3
        tracker.record_outcome("low_rr_strat", "TRENDING_BULL", pnl_usd=(3.0 if won else -10.0), won=won, symbol="XAUUSDm", r_multiple=(0.3 if won else -1.0))

    mult_a = tracker.get_edge_multiplier("high_rr_strat", "TRENDING_BULL", symbol="XAUUSDm")
    mult_b = tracker.get_edge_multiplier("low_rr_strat", "TRENDING_BULL", symbol="XAUUSDm")
    assert mult_a > mult_b


def test_t2_f3_session_breakout_suppressed_on_btc_24_7(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="BTCUSDm", scenario="asian_breakout")
    cfg = e2e_config(symbol="BTCUSDm")
    snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="BTCUSDm",
    )
    cand = GoldSessionBreakoutStrategy().evaluate(snap)
    assert cand.action == "HOLD"


def test_t2_f3_graduated_adapter_normalizes_regime_names(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="ranging")
    cfg = e2e_config(symbol="XAUUSDm")
    snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    snap.detected_regime = "RANGING_MEAN_REVERT"
    snap.m15_rsi14 = 20.0
    cand_model = StrategyCandidate(
        id="custom_vwap_alpha",
        name="Custom VWAP",
        source_repo="e2e",
        author="test",
        hypothesis="VWAP mean reversion",
        preferred_regimes=["ranging"],
        parameters={"rsi_oversold": 25.0},
    )
    adapter = GraduatedCandidateStrategyAdapter(cand_model)
    sig = adapter.evaluate(snap)
    assert sig.action == "BUY"


# ===========================================================================
# F4: Self-Improvement & Reflection Boundaries (5 tests)
# ===========================================================================


def test_t2_f4_audit_fails_closed_on_missing_or_short_history(tmp_path: Path, mtf_bundle_factory) -> None:
    coord = SelfImprovingCoordinator(workspace_root=tmp_path, repos_dir=tmp_path / "empty_repos")
    cand = StrategyCandidate(
        id="no_data_alpha", name="No Data Alpha", source_repo="e2e", author="test",
        hypothesis="None", preferred_regimes=["TRENDING_BULL"], parameters={},
    )
    res_none = coord.audit_candidate_with_backtest(cand, historical_df=None)
    assert res_none.passed_gate is False
    assert res_none.out_sample_pf < 1.0

    short_df = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull").df_m15.iloc[-100:]
    res_short = coord.audit_candidate_with_backtest(cand, historical_df=short_df)
    assert res_short.passed_gate is False


def test_t2_f4_trade_reflector_sample_floor_and_decay(tmp_path: Path) -> None:
    reflector = TradeReflector(memory_path=tmp_path / "mem.json")
    # Only 2 losses should NOT permanently hard-block before reaching sample floor
    for i in range(2):
        reflector.reflect({
            "trade_id": f"L_{i}", "strategy_id": "gold_h4_breakout_pullback_v1",
            "symbol": "XAUUSDm", "direction": "BUY", "pnl_usd": -10.0, "regime": "TRENDING_BULL",
        })
    eval_2 = reflector.evaluate_strategy_regime_risk("gold_h4_breakout_pullback_v1", "TRENDING_BULL", symbol="XAUUSDm")
    assert eval_2["blocked"] is False


def test_t2_f4_strategy_incubator_btc_pnl_accuracy(tmp_path: Path) -> None:
    inc = StrategyIncubator(db_path=tmp_path / "inc_btc.sqlite")
    cand = StrategyCandidate(
        id="btc_alpha", name="BTC Alpha", source_repo="e2e", author="test",
        hypothesis="BTC", preferred_regimes=["TRENDING_BULL"], parameters={},
    )
    inc.register_candidate(cand)
    pos_kwargs = dict(
        position_id="POS_BTC_1", strategy_id="btc_alpha", direction="BUY",
        entry_price=85000.0, entry_time="2026-10-13T10:00:00Z",
        stop_loss=84500.0, take_profit=86000.0, volume=0.01, regime="TRENDING_BULL",
    )
    if "symbol" in PaperPosition.__dataclass_fields__:
        pos_kwargs["symbol"] = "BTCUSDm"
    inc.open_position(PaperPosition(**pos_kwargs))
    import inspect
    close_params = inspect.signature(inc.close_position).parameters
    close_kwargs = {"symbol": "BTCUSDm"} if "symbol" in close_params else {}
    trade = inc.close_position("POS_BTC_1", exit_price=86000.0, exit_time="2026-10-13T12:00:00Z", **close_kwargs)
    assert trade is not None
    # On BTCUSDm (1.0 contract_size): +1000 * 0.01 * 1.0 = $10.00 (NOT $1000.00!)
    assert trade.pnl_usd == pytest.approx(10.0, abs=0.5)


def test_t2_f4_overfit_verifier_rejects_high_pvalue_permutations(tmp_path: Path) -> None:
    verifier = OverfitVerifier(workspace_root=tmp_path)
    cand = StrategyCandidate(
        id="lucky_noise", name="Lucky Noise", source_repo="e2e", author="test",
        hypothesis="Noise", preferred_regimes=["RANGING_MEAN_REVERT"], parameters={},
    )
    import inspect
    noisy_returns = np.array([-0.01, 0.01, -0.015, 0.012] * 15)
    audit_params = inspect.signature(verifier.audit_candidate).parameters
    extra_kwargs = {}
    for k in ("trade_returns", "returns", "bar_returns"):
        if k in audit_params:
            extra_kwargs[k] = noisy_returns
            break
    res = verifier.audit_candidate(
        cand, in_sample_pf=1.3, out_sample_pf=1.15, n_oos_trades=35,
        max_dd_pct=10.0, observed_sharpe=1.6, n_trials=5, n_observations=250,
        **extra_kwargs,
    )
    assert res.passed_gate is False
    assert res.verdict == "REJECT_OVERFIT"


def test_t2_f4_alpha_mutator_extreme_volatility_caution() -> None:
    mutator = AlphaMutator(random_seed=9)
    cand = StrategyCandidate(
        id="vol_alpha", name="Vol Alpha", source_repo="e2e", author="test",
        hypothesis="Vol", preferred_regimes=[],
        parameters={"vwap_stdev": 2.0, "take_profit_rr": 1.5, "rsi_oversold": 28.0, "rsi_overbought": 72.0},
    )
    adapted = mutator.adapt_to_regime(cand, "EXTREME_VOLATILITY_CAUTION")
    assert adapted.parameters["vwap_stdev"] > 2.0
    assert adapted.parameters["take_profit_rr"] > 1.5


# ===========================================================================
# F5: RiskGovernor & MarketOntology Boundaries (6 tests)
# ===========================================================================


def test_t2_f5_gate0_btc_spread_1150_allowed_and_aggressive_min_rr(
    e2e_config, fake_mt5, mtf_bundle_factory
) -> None:
    reg = MarketOntologyRegistry()
    ok_btc = reg.validate_signal_grounding(
        strategy_id="gold_h4_breakout_pullback_v1", symbol="BTCUSDm", action="BUY",
        entry_price=85000.0, stop_loss=84500.0, take_profit=85800.0,
        current_spread_pts=1150.0, current_time_utc=datetime(2026, 10, 13, 14, 0, tzinfo=timezone.utc),
    )
    assert ok_btc.valid is True, ok_btc.violated_invariants

    bad_btc = reg.validate_signal_grounding(
        strategy_id="gold_h4_breakout_pullback_v1", symbol="BTCUSDm", action="BUY",
        entry_price=85000.0, stop_loss=84500.0, take_profit=85800.0,
        current_spread_pts=2500.0, current_time_utc=datetime(2026, 10, 13, 14, 0, tzinfo=timezone.utc),
    )
    assert bad_btc.valid is False

    # Aggressive preset (min_rr=1.00) must also pass Gate 0 + Gate 6 for R:R = 1.05
    bundle = mtf_bundle_factory("BTCUSDm", "trending_bull", spread_points=1150)
    fake_mt5.load_bundle(bundle)
    cfg = e2e_config(symbol="BTCUSDm", execution_mode=ExecutionMode.DEMO_ONLY, preset="aggressive")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="BTCUSDm",
    )
    cand = TradeSignalCandidate(
        "gold_session_breakout_v4_1", "BTCUSDm", "BUY",
        snap.ask, snap.ask - 500.0, snap.ask + 525.0, snap.ask + 900.0,
        0.85, 1.05, 500.0, snap.m15_atr14, snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    dec = GoldRiskGovernor(cfg.risk, bridge).evaluate(
        cand, snap, bridge.get_account_snapshot(),
        PortfolioRiskState(peak_equity_currency=10000.0, current_equity_currency=10000.0),
        now_ts=snap.timestamp.timestamp(),
    )
    assert dec.approved is True, dec.rejected_reasons


def test_t2_f5_calculate_safe_lot_returns_zero_when_min_lot_over_budget(e2e_config, fake_mt5) -> None:
    cfg = e2e_config(symbol="XAUUSDm")
    cfg.risk.hard_max_risk_currency = 5.0
    cfg.risk.allow_cent_min_lot_bypass = False
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    # 0.01 lot on $20 stop = $20 risk > $5 hard_max_risk_currency -> must return 0.0
    lot_default, _, _ = gov.calculate_safe_lot_size(
        equity=1000.0, entry_price=4150.0, stop_loss=4130.0, action="BUY", symbol="XAUUSDm",
        free_margin=1000.0, agent_suggested_lot=None,
    )
    lot_agent, _, _ = gov.calculate_safe_lot_size(
        equity=1000.0, entry_price=4150.0, stop_loss=4130.0, action="BUY", symbol="XAUUSDm",
        free_margin=1000.0, agent_suggested_lot=0.5,
    )
    assert lot_default == 0.0
    assert lot_agent == 0.0


def test_t2_f5_max_total_open_lots_blocks_excess(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    fake_mt5.load_bundle(bundle)
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    cfg.risk.max_total_open_lots = 0.50
    cfg.risk.max_open_positions = 10
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    acc = bridge.get_account_snapshot()
    # Existing open position on BTCUSDm consuming 0.50 lots
    acc.open_positions = [{"symbol": "BTCUSDm", "direction": "BUY", "volume": 0.50, "price_open": 85000.0, "sl": 84990.0}]
    acc.open_positions_count = 1
    acc.total_open_volume = 0.50

    cand = TradeSignalCandidate(
        "gold_h4_breakout_pullback_v1", "XAUUSDm", "BUY",
        snap.ask, snap.ask - 10.0, snap.ask + 20.0, snap.ask + 30.0,
        0.85, 2.0, 10.0, snap.m15_atr14, snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    dec = GoldRiskGovernor(cfg.risk, bridge).evaluate(
        cand, snap, acc, PortfolioRiskState(peak_equity_currency=10000.0, current_equity_currency=10000.0),
        now_ts=snap.timestamp.timestamp(),
    )
    assert dec.approved is False
    assert any("LOT" in r.upper() or "G3_" in r for r in dec.rejected_reasons)


def test_t2_f5_daily_loss_headroom_subtracts_realized_pnl(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    fake_mt5.load_bundle(bundle)
    cfg = e2e_config(symbol="XAUUSDm")
    cfg.risk.max_daily_loss_pct = 5.0  # $500 on $10k
    cfg.risk.daily_risk_pct_of_balance = 5.0
    cfg.risk.hard_max_risk_currency = 100.0
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    acc = bridge.get_account_snapshot()
    # Realized loss is -$495 -> only $5 headroom left before 5% daily loss cap
    p_state = PortfolioRiskState(
        daily_realized_pnl_currency=-495.0,
        peak_equity_currency=10000.0,
        current_equity_currency=10000.0,
    )
    cand = TradeSignalCandidate(
        "gold_h4_breakout_pullback_v1", "XAUUSDm", "BUY",
        snap.ask, snap.ask - 10.0, snap.ask + 20.0, snap.ask + 30.0,
        0.85, 2.0, 10.0, snap.m15_atr14, snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    dec = GoldRiskGovernor(cfg.risk, bridge).evaluate(cand, snap, acc, p_state, now_ts=snap.timestamp.timestamp())
    assert dec.approved is False


def test_t2_f5_unstopped_open_position_conservative_book_risk(e2e_config, fake_mt5) -> None:
    cfg = e2e_config(symbol="XAUUSDm")
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    gov = GoldRiskGovernor(cfg.risk, bridge)
    acc = bridge.get_account_snapshot()
    acc.open_positions = [
        {"symbol": "XAUUSDm", "direction": "BUY", "volume": 0.10, "price_open": 4150.0, "sl": 0.0}
    ]
    risk_curr, counted = gov._book_risk_currency(acc)
    assert counted >= 1
    assert risk_curr > 0.0


def test_t2_f5_rollover_blackout_and_config_loss_streak_pause(e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    rollover_dt = datetime(2026, 10, 13, 23, 5, 0, tzinfo=timezone.utc)  # Tuesday 23:05 UTC
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull", end_time=rollover_dt)
    fake_mt5.load_bundle(bundle)
    cfg = e2e_config(symbol="XAUUSDm")
    cfg.risk.rollover_blackout_start_hour = 23
    cfg.risk.rollover_blackout_end_minute = 15
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    cand = TradeSignalCandidate(
        "gold_h4_breakout_pullback_v1", "XAUUSDm", "BUY",
        snap.ask, snap.ask - 10.0, snap.ask + 20.0, snap.ask + 30.0,
        0.85, 2.0, 10.0, snap.m15_atr14, snap.detected_regime, timestamp=rollover_dt.isoformat(),
    )
    dec = GoldRiskGovernor(cfg.risk, bridge).evaluate(
        cand, snap, bridge.get_account_snapshot(),
        PortfolioRiskState(peak_equity_currency=10000.0, current_equity_currency=10000.0),
        now_ts=rollover_dt.timestamp(),
    )
    assert dec.approved is False
    assert any(r.startswith("G7_") for r in dec.rejected_reasons)

    # Config-driven loss_streak_pause_end check
    losses = [rollover_dt - timedelta(minutes=30), rollover_dt - timedelta(minutes=15)]
    assert loss_streak_pause_end(losses, limit=4, pause_seconds=180 * 60) is None
    losses.extend([rollover_dt - timedelta(minutes=5), rollover_dt])
    pause = loss_streak_pause_end(losses, limit=4, pause_seconds=180 * 60)
    assert pause == rollover_dt + timedelta(minutes=180)


# ===========================================================================
# F6: MT5 Execution & Guardian Boundaries (6 tests)
# ===========================================================================


def test_t2_f6_no_gold_npz_fallback_for_btcusdm(e2e_config, fake_mt5, mtf_bundle_factory, offline_cache_writer) -> None:
    gold_bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="BTCUSDm")
    offline_cache_writer(gold_bundle, Path(cfg.historical_npz_dir), npz_filename="Exness-MT5Real25_2026.npz")

    # Disconnect fake_mt5 / leave BTCUSDm absent from rates & ticks
    fake_mt5.ticks.pop("BTCUSDm", None)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    df_btc = bridge.fetch_bars("M15", count=100, symbol="BTCUSDm", prefer_live=True)
    quote_btc = bridge.get_live_quote("BTCUSDm")

    assert df_btc.empty
    assert quote_btc is None


def test_t2_f6_order_send_filling_mode_bitmask_and_10030_recovery(e2e_config, fake_mt5, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    fake_mt5.ticks["XAUUSDm"].time = int(now.timestamp())
    # Allow ONLY IOC (1), and make symbol filling_mode advertise IOC (bit 2) + RETURN (bit 4)
    fake_mt5.set_allowed_fill_modes("XAUUSDm", {1})
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)

    res = bridge.place_market_order("BUY", 0.02, 4140.0, 4170.0, symbol="XAUUSDm")
    assert res.success is True
    assert fake_mt5.sent_requests[-1]["type_filling"] == fake_mt5.ORDER_FILLING_IOC


def test_t2_f6_place_market_order_bounded_retry_on_10004_10020_10021(e2e_config, fake_mt5, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    fake_mt5.ticks["XAUUSDm"].time = int(now.timestamp())
    fake_mt5.inject_retcode(fake_mt5.TRADE_RETCODE_REQUOTE)
    fake_mt5.inject_retcode(fake_mt5.TRADE_RETCODE_PRICE_CHANGED)
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)

    res = bridge.place_market_order("BUY", 0.02, 4140.0, 4170.0, symbol="XAUUSDm")
    assert res.success is True
    assert len(fake_mt5.sent_requests) == 3


def test_t2_f6_concurrent_duplicate_same_side_rejected_under_send_lock(e2e_config, fake_mt5, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    fake_mt5.ticks["XAUUSDm"].time = int(now.timestamp())
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(bridge.place_market_order, "BUY", 0.02, 4140.0, 4170.0, "strat1", "XAUUSDm")
        f2 = pool.submit(bridge.place_market_order, "BUY", 0.02, 4140.0, 4170.0, "strat1", "XAUUSDm")
        r1, r2 = f1.result(), f2.result()

    successes = [r for r in (r1, r2) if r.success]
    failures = [r for r in (r1, r2) if not r.success]
    assert len(successes) == 1
    assert len(failures) == 1
    assert len(fake_mt5.positions_get(symbol="XAUUSDm")) == 1


def test_t2_f6_guardian_stops_freeze_level_and_missing_ref_symbol(e2e_config, fake_mt5, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    fake_mt5.ticks["BTCUSDm"].time = int(now.timestamp())
    # Set huge trade_stops_level so tight SL modify would trigger 10016 if unguarded
    fake_mt5.symbols["BTCUSDm"].trade_stops_level = 50000  # $500.00 min distance
    fake_mt5.symbols["BTCUSDm"].trade_freeze_level = 10000
    cfg = e2e_config(symbol="BTCUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    cfg.risk.enable_partial_tp = False
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)

    res = bridge.place_market_order(
        "BUY", 0.02, 84000.0, 87000.0, symbol="BTCUSDm", risk_distance_usd=1000.0, reward_distance_usd=2000.0
    )
    assert res.success is True
    # Remove XAUUSDm symbol_info to verify per-position symbol_info guard doesn't abort BTCUSDm
    fake_mt5.symbols.pop("XAUUSDm", None)
    fake_mt5.advance_tick("BTCUSDm", 85900.0, 85911.50, ts=int(now.timestamp()))  # +0.9R, Stage1 SL=85450 is <$500 from 85900!
    actions = bridge.manage_live_positions(m15_atr_usd=200.0, h1_atr_usd=500.0, symbol="XAUUSDm")
    # Must not emit retcode 10016/10029 failed modifications
    assert all(a["retcode"] not in (10016, 10029) for a in actions)


def test_t2_f6_guardian_restart_no_duplicate_partial_tp(e2e_config, fake_mt5, weekday_bar_open_clock) -> None:
    now = weekday_bar_open_clock()
    fake_mt5.ticks["XAUUSDm"].time = int(now.timestamp())
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    bridge1 = MT5GoldBridge(cfg, mt5_module=fake_mt5)

    res = bridge1.place_market_order(
        "BUY", 0.04, 4140.24, 4180.24, symbol="XAUUSDm", risk_distance_usd=10.0, reward_distance_usd=30.0
    )
    assert res.success is True
    fake_mt5.advance_tick("XAUUSDm", 4166.24, 4166.48, ts=int(now.timestamp()))
    actions1 = bridge1.manage_live_positions(m15_atr_usd=4.0, h1_atr_usd=9.0, symbol="XAUUSDm")
    assert any("PARTIAL_TP" in a["reason"] for a in actions1)

    # Simulate daemon restart with fresh MT5GoldBridge instance
    bridge2 = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    actions2 = bridge2.manage_live_positions(m15_atr_usd=4.0, h1_atr_usd=9.0, symbol="XAUUSDm")
    assert not any("PARTIAL_TP" in a["reason"] for a in actions2)
    assert fake_mt5.positions_get(symbol="XAUUSDm")[0].volume == pytest.approx(0.02)


# ===========================================================================
# F7: Laya/FCC Grounding & Routing Boundaries (5 tests)
# ===========================================================================


def test_t2_f7_verify_evidence_grounding_rejects_hallucinated_btc_price(mock_ai_servers, e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="BTCUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="BTCUSDm")
    snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="BTCUSDm",
    )
    cand = TradeSignalCandidate(
        "gold_h4_breakout_pullback_v1", "BTCUSDm", "BUY",
        snap.ask, snap.ask - 500.0, snap.ask + 1000.0, snap.ask + 1500.0,
        0.85, 2.0, 500.0, snap.m15_atr14, snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    hub = FCCAgentHub(cfg.fcc)
    ok, details = hub.verify_evidence_grounding("Breakout above 99999.00 targets 120000.00.", snap, cand)
    assert ok is False
    assert any("Unverified" in d or "99999" in d for d in details)


def test_t2_f7_malformed_json_and_negated_confirm_prose_veto(mock_ai_servers, e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="XAUUSDm")
    cfg.fcc.enable_multi_agent_debate = False
    snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    cand = TradeSignalCandidate(
        "gold_h4_breakout_pullback_v1", "XAUUSDm", "BUY",
        snap.ask, snap.ask - 10.0, snap.ask + 20.0, snap.ask + 30.0,
        0.85, 2.0, 10.0, snap.m15_atr14, snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    from gold_trading_system.risk_governor import RiskGateDecision
    rd = RiskGateDecision(True, "MT5_DEMO", 0.05, 50.0, 0.5, 2.0, 1.0)
    hub = FCCAgentHub(cfg.fcc)

    mock_ai_servers.fcc_mode = "negated_confirm_prose"
    _, rev1 = hub.review_trade_candidate(snap, cand, rd)
    assert rev1.stance == "VETO"

    mock_ai_servers.fcc_mode = "malformed_json"
    _, rev2 = hub.review_trade_candidate(snap, cand, rd)
    assert rev2.stance == "VETO"


def test_t2_f7_stage1_veto_skips_debate_http_call(mock_ai_servers, e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="XAUUSDm")
    cfg.fcc.enable_multi_agent_debate = True
    snap = GoldDataEngine(MT5GoldBridge(cfg, mt5_module=fake_mt5)).build_snapshot_from_frames(
        bundle.df_m5, bundle.df_m15, bundle.df_h1, bundle.df_h4, bundle.df_d1,
        quote=bundle.quote, symbol="XAUUSDm",
    )
    cand = TradeSignalCandidate(
        "gold_h4_breakout_pullback_v1", "XAUUSDm", "BUY",
        snap.ask, snap.ask - 10.0, snap.ask + 20.0, snap.ask + 30.0,
        0.85, 2.0, 10.0, snap.m15_atr14, snap.detected_regime, timestamp=snap.timestamp.isoformat(),
    )
    from gold_trading_system.risk_governor import RiskGateDecision
    rd = RiskGateDecision(True, "MT5_DEMO", 0.05, 50.0, 0.5, 2.0, 1.0)

    mock_ai_servers.fcc_mode = "veto"
    hub = FCCAgentHub(cfg.fcc)
    _, rev = hub.review_trade_candidate(snap, cand, rd)
    assert rev.stance == "VETO"
    assert not any(r["is_debate"] for r in mock_ai_servers.fcc_requests)


def test_t2_f7_circuit_breaker_trips_on_empty_and_compaction_and_failsover(mock_ai_servers) -> None:
    cfg = mock_ai_servers.make_fcc_config()
    m1, m2 = cfg.fast_analyst_models[0], cfg.fast_analyst_models[1]
    mock_ai_servers.model_behaviors[m1] = "compaction_artifact"
    mock_ai_servers.model_behaviors[m2] = "confirm"
    hub = FCCAgentHub(cfg)

    ok, used, text, _, attempted = hub.call_fcc_messages("Analyze entry=4150.00", lane="fast")
    assert ok is True
    assert used == m2
    assert m1 in hub._tripped_models
    assert attempted == [m1, m2]


def test_t2_f7_laya_unreachable_fallback_aligned_regimes(get_free_port) -> None:
    dead_port = get_free_port()
    hub = FCCAgentHub()
    hub.config.laya_base_url = f"http://127.0.0.1:{dead_port}"

    v_range = hub.evaluate_system1_laya("XAUUSDm @ 4150 | Regime=RANGING_MEAN_REVERT", "BUY")
    assert v_range.reachable is False
    assert v_range.regime_choice == "ranging"

    v_vol = hub.evaluate_system1_laya("BTCUSDm @ 85000 | Regime=EXTREME_VOLATILITY_CAUTION", "BUY")
    assert v_vol.reachable is False
    assert v_vol.regime_choice == "volatile_crash"


# ===========================================================================
# F8: Pipeline, Daemon, Backtest & CLI Boundaries (6 tests)
# ===========================================================================


def test_t2_f8_shadow_ledger_mtm_isolated_btc_and_xau(e2e_workspace, e2e_config, fake_mt5, mtf_bundle_factory) -> None:
    xau_bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="trending_bull")
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.SIMULATION)
    bridge = MT5GoldBridge(cfg, mt5_module=fake_mt5)
    xau_snap = GoldDataEngine(bridge).build_snapshot_from_frames(
        xau_bundle.df_m5, xau_bundle.df_m15, xau_bundle.df_h1, xau_bundle.df_h4, xau_bundle.df_d1,
        quote=xau_bundle.quote, symbol="XAUUSDm",
    )
    ledger = ShadowLedgerDB(e2e_workspace["state_db_path"], initial_equity_usc=10000.0)
    btc_cand = TradeSignalCandidate(
        "gold_h4_breakout_pullback_v1", "BTCUSDm", "BUY",
        85000.0, 84500.0, 86000.0, 87000.0,
        0.85, 2.0, 500.0, 250.0, "TRENDING_BULL",
    )
    ledger.record_shadow_position(btc_cand, 0.01)
    # Updating MTM with XAUUSDm (~4150) must NOT trigger SL on BTCUSDm (84500)!
    res = ledger.mark_to_market_open_positions(xau_snap, bridge)
    assert not any(r.get("status", "").startswith("CLOSED") for r in res)


def test_t2_f8_g0_research_rejection_skips_all_llm_calls(
    e2e_config, fake_mt5, mtf_bundle_factory, mock_ai_servers, weekday_bar_open_clock
) -> None:
    now = weekday_bar_open_clock()
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="m30_vwap_pullback", end_time=now)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY, with_research_gate=False)
    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5

    res = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="XAUUSDm")
    assert res["final_approved"] is False
    assert any(r.startswith("G0_RESEARCH:") for r in res["risk_decision"]["rejected_reasons"])
    assert len(mock_ai_servers.laya_requests) == 0
    assert len(mock_ai_servers.fcc_requests) == 0


def test_t2_f8_debate_suggested_lot_enforces_g8_cumulative_risk(
    e2e_config, fake_mt5, mtf_bundle_factory, mock_ai_servers, weekday_bar_open_clock
) -> None:
    now = weekday_bar_open_clock()
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="m30_vwap_pullback", end_time=now)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))
    mock_ai_servers.suggested_lot_override = 10.0  # Huge oversized lot

    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    cfg.risk.hard_max_risk_currency = 50.0
    cfg.risk.daily_risk_pct_of_balance = 0.25  # $25 cumulative daily budget on $10k
    sys_obj = GoldTradingSystem(cfg)
    sys_obj.bridge._mt5 = fake_mt5

    res = sys_obj.run_trading_cycle(prefer_live_data=True, run_ai_review=True, symbol="XAUUSDm")
    if res["final_approved"]:
        # If approved, lot must have been clamped within $25 budget
        stop_dist = abs(res["selected_candidate"]["entry_price"] - res["selected_candidate"]["stop_loss"])
        assert res["final_lot"] * 100.0 * stop_dist <= 25.0 + 1.0
    else:
        assert any("G8_" in r for r in res["risk_decision"]["rejected_reasons"])


def test_t2_f8_daemon_bad_hmac_400_and_status_responsive_during_slow_llm(
    e2e_config, fake_mt5, mtf_bundle_factory, mock_ai_servers, get_free_port, monkeypatch, weekday_bar_open_clock
) -> None:
    now = weekday_bar_open_clock()
    monkeypatch.setitem(__import__("sys").modules, "MetaTrader5", fake_mt5)
    bundle = mtf_bundle_factory(symbol="XAUUSDm", scenario="m30_vwap_pullback", end_time=now)
    fake_mt5.load_bundle(bundle, tick_time_epoch=int(now.timestamp()))

    port = get_free_port()
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.DEMO_ONLY)
    cfg.tradingview.port = port
    daemon = AutonomousGoldDaemon(config=cfg, enable_webhook_server=True, port=port)
    daemon._start_webhook_server()
    try:
        # Bad HMAC -> HTTP 400
        bad_payload = {"symbol": "XAUUSDm", "action": "BUY", "price": bundle.quote.ask, "timestamp": now.isoformat()}
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/webhook",
            data=json.dumps(bad_payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-TradingView-Signature": "deadbeef"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=5.0)
        assert exc_info.value.code == 400

        # Slow FCC review in background thread must NOT block GET /status
        mock_ai_servers.latency_sec = 1.5
        t_scan = threading.Thread(target=daemon.run_once_guardian_and_scan, kwargs={"run_full_scan": True}, daemon=True)
        t_scan.start()
        time.sleep(0.15)
        t0 = time.monotonic()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=2.0) as r:
            assert r.status == 200
        elapsed = time.monotonic() - t0
        assert elapsed < 0.75, f"/status blocked by slow LLM scan ({elapsed:.2f}s)"
        t_scan.join(timeout=5.0)
    finally:
        mock_ai_servers.latency_sec = 0.0
        if daemon._http_server is not None:
            daemon._http_server.shutdown()
            daemon._http_server.server_close()


def test_t2_f8_backtester_insufficient_data_without_mt5_init(e2e_config, fake_mt5) -> None:
    cfg = e2e_config(symbol="XAUUSDm", execution_mode=ExecutionMode.SIMULATION)
    bt = GoldRealisticBacktester(cfg)
    empty_df = pd.DataFrame(columns=["time", "open", "high", "low", "close", "tick_volume", "spread"])
    rep = bt.run_backtest(empty_df, strategy_mode="live_consensus")
    assert rep.verdict == "INSUFFICIENT_DATA"


def test_t2_f8_research_gate_rejects_low_oos_pf_and_high_dd(tmp_path: Path) -> None:
    rep_low_pf = SimpleNamespace(
        strategy_id="s1", verdict="PASS_CAUTIOUS", profit_factor=1.2, in_sample_pf=1.3,
        out_of_sample_pf=0.85, out_of_sample_trades=10, total_trades=30, max_drawdown_pct=5.0,
        period_start="2026-01-01", period_end="2026-02-01", bars_tested=1000,
    )
    p1 = write_research_gate(tmp_path / "g1", rep_low_pf)
    blk1, rsn1 = live_entry_blocked(p1)
    assert blk1 is True and rsn1.startswith("G0_RESEARCH:")

    rep_high_dd = SimpleNamespace(
        strategy_id="s2", verdict="PASS_CAUTIOUS", profit_factor=1.4, in_sample_pf=1.4,
        out_of_sample_pf=1.2, out_of_sample_trades=10, total_trades=30, max_drawdown_pct=31.5,
        period_start="2026-01-01", period_end="2026-02-01", bars_tested=1000,
    )
    p2 = write_research_gate(tmp_path / "g2", rep_high_dd)
    blk2, rsn2 = live_entry_blocked(p2)
    assert blk2 is True and rsn2.startswith("G0_RESEARCH:")
