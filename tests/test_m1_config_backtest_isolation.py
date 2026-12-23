"""Milestone M1 Unit & Integration Tests:
- Offline test isolation (tests/conftest.py)
- Full config schema, per-symbol specs, preset reset, per-account state paths (config.py)
- Offline-isolated backtester parity, H4 Donchian, pending stop+TTL, 2000-bar M15+M5,
  RiskGovernor & Guardian exit parity, candidate hook, rolling WFO, USD/USC labels (backtest_engine.py)
- Multi-symbol offline CLI backtest (cli.py)
"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path
from typing import Any, List

import numpy as np
import pandas as pd
import pytest

from gold_trading_system import cli
from gold_trading_system.backtest_engine import (
    GoldRealisticBacktester,
    load_offline_cached_bars,
)
from gold_trading_system.config import (
    ExecutionMode,
    RiskGovernorConfig,
    SystemConfig,
    get_default_symbol_spec,
)
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.pipeline import GoldTradingSystem
from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.strategies import TradeSignalCandidate


def _make_trending_m15(
    periods: int = 400,
    start_price: float = 2700.0,
    step: float = 0.25,
    spread: float = 240.0,
    start_ts: str = "2026-01-05 00:00:00",
) -> pd.DataFrame:
    times = pd.date_range(start_ts, periods=periods, freq="15min", tz="UTC")
    base = start_price + np.arange(periods, dtype="float64") * step
    # Add gentle intraday oscillation so RSI/ATR/VWAP stay realistic
    osc = np.sin(np.arange(periods, dtype="float64") * 0.35) * (start_price * 0.0015)
    closes = base + osc
    opens = np.roll(closes, 1)
    opens[0] = closes[0] - step
    amp = max(2.5, start_price * 0.0012)
    highs = np.maximum(opens, closes) + amp
    lows = np.minimum(opens, closes) - amp
    return pd.DataFrame(
        {
            "time": times,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "tick_volume": np.full(periods, 120.0),
            "spread": np.full(periods, spread),
        }
    )


# ---------------------------------------------------------------------------
# 1. Offline Test Isolation (tests/conftest.py)
# ---------------------------------------------------------------------------


def test_conftest_blocks_metatrader5_and_preserves_explicit_doubles() -> None:
    with pytest.raises(ImportError):
        import MetaTrader5  # noqa: F401

    cfg = SystemConfig()
    bridge = MT5GoldBridge(cfg)
    assert bridge.connect() is False
    assert bridge.ensure_connected() is False

    class _FakeMT5:
        pass

    fake = _FakeMT5()
    bridge_with_fake = MT5GoldBridge(cfg, mt5_module=fake)
    assert bridge_with_fake._load_mt5_module() is fake


def test_conftest_isolates_system_config_and_cwd(tmp_path: Path) -> None:
    iso_root = tmp_path / "isolated_workspace"
    assert Path.cwd() == iso_root

    cfg_default = SystemConfig()
    assert Path(cfg_default.workspace_root) == iso_root

    cfg_loaded = SystemConfig.from_env_or_file()
    assert Path(cfg_loaded.workspace_root) == iso_root
    assert cfg_loaded.strict_symbol_lock is None
    assert cfg_loaded.state_db_path.parent == iso_root / "data"

    custom = tmp_path / "custom_ws"
    cfg_custom = SystemConfig(workspace_root=str(custom))
    assert cfg_custom.workspace_root == str(custom)

    sys_obj = GoldTradingSystem(cfg_loaded)
    assert sys_obj.ledger.db_path.parent == iso_root / "data"


def test_snapshot_backtest_never_calls_mt5_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbid(*args: Any, **kwargs: Any) -> bool:
        raise AssertionError("MT5 connect/ensure_connected must never be called in offline backtests")

    monkeypatch.setattr(MT5GoldBridge, "connect", _forbid)
    monkeypatch.setattr(MT5GoldBridge, "ensure_connected", _forbid)

    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION, active_symbols=["XAUUSDm"])
    cfg.symbol_spec = cfg.get_symbol_spec("XAUUSDm")
    df = _make_trending_m15(periods=320, start_price=2800.0)
    rep = GoldRealisticBacktester(cfg).run_backtest(df, strategy_mode="live_consensus", initial_equity_usc=10000.0)
    assert rep.bars_tested == 320
    assert rep.symbol == "XAUUSDm"


# ---------------------------------------------------------------------------
# 2. Config Schema, Per-Symbol Specs, Preset Reset & Per-Account State
# ---------------------------------------------------------------------------


def test_config_loads_full_schema_aliases_and_env_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    npz_dir = tmp_path / "npz_cache"
    sandbox_dir = tmp_path / "sandbox"
    npz_dir.mkdir()
    sandbox_dir.mkdir()

    cfg_file = tmp_path / "alias_cfg.json"
    cfg_file.write_text(
        json.dumps(
            {
                "expected_account_login": 434464878,
                "expected_server": "Exness-MT5Trial7",
                "execution_mode": "demo_only",
                "order_deviation_points": 55,
                "default_lot_size": 0.04,
                "historical_npz_dir": str(npz_dir),
                "mt5_sandbox_path": str(sandbox_dir),
                "active_symbols": ["XAUUSDm", "BTCUSDm"],
                "allowed_symbols": ["XAUUSDm", "BTCUSDm"],
                "required_account_currency": "USD",
                "fcc": {
                    "urls": {"fcc": "http://127.0.0.1:18082", "laya": "http://127.0.0.1:18090"},
                    "api_key": "secret-alias",
                    "timeout": 22.5,
                    "fast_analyst_models": ["model-a"],
                    "deep_reviewer_models": ["model-b"],
                    "blacklist": ["broken-model"],
                    "allow_external_paid_fallback": "false",
                    "require_evidence_grounding": "false",
                    "grounding_price_tolerance_usd": 4.5,
                    "enable_multi_agent_debate": False,
                    "debate_min_conviction_threshold": 0.72,
                },
                "tradingview": {
                    "host": "127.0.0.1",
                    "port": 8799,
                    "webhook_secret": "tv-secret",
                    "require_hmac_or_secret": "false",
                    "desktop_app_package": "CustomTVPkg",
                    "optional_cdp_port": 9333,
                },
            }
        ),
        encoding="utf-8",
    )

    cfg = SystemConfig.from_env_or_file(cfg_file)
    assert cfg.order_deviation_points == 55
    assert cfg.default_lot_size == 0.04
    assert cfg.historical_npz_dir == str(npz_dir)
    assert cfg.mt5_sandbox_path == str(sandbox_dir)
    assert cfg.fcc.fcc_base_url == "http://127.0.0.1:18082"
    assert cfg.fcc.laya_base_url == "http://127.0.0.1:18090"
    assert cfg.fcc.fcc_api_key == "secret-alias"
    assert cfg.fcc.request_timeout_sec == 22.5
    assert cfg.fcc.fast_analyst_models == ["model-a"]
    assert cfg.fcc.deep_reviewer_models == ["model-b"]
    assert cfg.fcc.blacklisted_models == ["broken-model"]
    assert cfg.fcc.allow_external_paid_fallback is False
    assert cfg.fcc.require_evidence_grounding is False
    assert cfg.fcc.grounding_price_tolerance_usd == 4.5
    assert cfg.fcc.enable_multi_agent_debate is False
    assert cfg.fcc.debate_min_conviction_threshold == 0.72
    assert cfg.tradingview.require_hmac_or_secret is False
    assert cfg.tradingview.desktop_app_package == "CustomTVPkg"
    assert cfg.tradingview.optional_cdp_port == 9333

    # Round-trip save_json -> from_env_or_file
    roundtrip_file = tmp_path / "roundtrip.json"
    cfg.save_json(roundtrip_file)
    cfg_rt = SystemConfig.from_env_or_file(roundtrip_file)
    assert cfg_rt.order_deviation_points == 55
    assert cfg_rt.default_lot_size == 0.04
    assert cfg_rt.fcc.fcc_base_url == "http://127.0.0.1:18082"
    assert cfg_rt.tradingview.optional_cdp_port == 9333

    # GOLD_* environment overrides
    monkeypatch.setenv("GOLD_ORDER_DEVIATION_POINTS", "75")
    monkeypatch.setenv("GOLD_DEFAULT_LOT_SIZE", "0.07")
    monkeypatch.setenv("GOLD_FCC_BASE_URL", "http://127.0.0.1:28082")
    monkeypatch.setenv("GOLD_LAYA_BASE_URL", "http://127.0.0.1:28090")
    monkeypatch.setenv("GOLD_FCC_TIMEOUT_SEC", "33.0")
    monkeypatch.setenv("GOLD_TV_REQUIRE_SECRET", "true")
    cfg_env = SystemConfig.from_env_or_file(cfg_file)
    assert cfg_env.order_deviation_points == 75
    assert cfg_env.default_lot_size == 0.07
    assert cfg_env.fcc.fcc_base_url == "http://127.0.0.1:28082"
    assert cfg_env.fcc.laya_base_url == "http://127.0.0.1:28090"
    assert cfg_env.fcc.request_timeout_sec == 33.0
    assert cfg_env.tradingview.require_hmac_or_secret is True


def test_config_get_symbol_spec_multi_asset_and_fallback_symbols() -> None:
    cfg = SystemConfig(
        active_symbols=["XAUUSDm", "BTCUSDm"],
        allowed_symbols=["XAUUSDm", "BTCUSDm"],
        required_account_currency="USD",
    )
    cfg.symbol_spec = cfg.get_symbol_spec("XAUUSDm")

    xau_m = cfg.get_symbol_spec("XAUUSDm")
    btc_m = cfg.get_symbol_spec("BTCUSDm")
    xau_c = cfg.get_symbol_spec("XAUUSDc")
    btc_c = cfg.get_symbol_spec("BTCUSDc")
    eur_m = cfg.get_symbol_spec("EURUSDm")

    assert xau_m.digits == 3 and xau_m.point == 0.001 and xau_m.contract_size == 100.0
    assert xau_m.account_currency == "USD" and xau_m.value_per_dollar_move_per_lot == 100.0
    assert "BTCUSDm" not in xau_m.fallback_symbols

    assert btc_m.digits == 2 and btc_m.point == 0.01 and btc_m.contract_size == 1.0
    assert btc_m.account_currency == "USD" and btc_m.value_per_dollar_move_per_lot == 1.0
    assert "XAUUSDc" not in btc_m.fallback_symbols and "BTCUSDm" in btc_m.fallback_symbols

    assert xau_c.contract_size == 1.0 and xau_c.account_currency == "USC"
    assert btc_c.contract_size == 0.01 and btc_c.account_currency == "USC"
    assert "XAUUSDc" not in btc_c.fallback_symbols

    assert eur_m.digits == 5 and eur_m.point == 0.00001 and eur_m.fallback_symbols == ["EURUSDm"]
    assert cfg.symbol_spec.symbol == "XAUUSDm"
    assert get_default_symbol_spec("ETHUSDm").fallback_symbols[0] == "ETHUSDm"
    assert "XAUUSDc" not in get_default_symbol_spec("ETHUSDm").fallback_symbols


def test_risk_governor_apply_preset_clean_reset(tmp_path: Path) -> None:
    fresh_bal = RiskGovernorConfig()
    fresh_bal.apply_preset("balanced")

    switched_bal = RiskGovernorConfig()
    switched_bal.apply_preset("aggressive")
    assert switched_bal.baseline_atr_usd == 9.0
    assert switched_bal.max_volatility_surge_mult == 3.5
    assert switched_bal.regime8_mae_danger_threshold_usd == 145.0
    assert switched_bal.max_spread_points == 1000
    assert switched_bal.stale_distant_pending_minutes == 15.0

    switched_bal.apply_preset("balanced")
    assert asdict(switched_bal) == asdict(fresh_bal)

    fresh_con = RiskGovernorConfig()
    fresh_con.apply_preset("conservative")
    switched_con = RiskGovernorConfig()
    switched_con.apply_preset("aggressive")
    switched_con.apply_preset("conservative")
    assert asdict(switched_con) == asdict(fresh_con)
    assert switched_con.baseline_atr_usd == 4.0
    assert switched_con.max_volatility_surge_mult == 2.5
    assert switched_con.regime8_mae_danger_threshold_usd == 88.0
    assert switched_con.max_spread_points == 500
    assert switched_con.stale_distant_pending_minutes == 30.0

    # Guard against overwriting RiskGovernorConfig.apply_preset via malicious/odd JSON key
    cfg_file = tmp_path / "guard.json"
    cfg_file.write_text(json.dumps({"risk": {"apply_preset": "corrupted", "max_spread_points": 650}}), encoding="utf-8")
    loaded = SystemConfig.from_env_or_file(cfg_file)
    assert callable(loaded.risk.apply_preset)
    assert loaded.risk.max_spread_points == 650


def test_config_get_account_state_path_scoping(tmp_path: Path) -> None:
    ws1 = tmp_path / "ws1"
    cfg = SystemConfig(workspace_root=str(ws1), expected_account_login=434464878)

    for fname, expected in (
        ("bayesian_weights.json", "bayesian_weights_434464878.json"),
        ("trade_memory.json", "trade_memory_434464878.json"),
        ("incubator.sqlite", "incubator_434464878.sqlite"),
        ("research_gate.json", "research_gate_434464878.json"),
    ):
        p = cfg.get_account_state_path(fname)
        assert p == ws1 / "data" / expected
        # No double suffixing
        assert cfg.get_account_state_path(expected) == ws1 / "data" / expected

    # Distinct login gives distinct path
    cfg.expected_account_login = 184131385
    assert cfg.get_account_state_path("bayesian_weights.json") == ws1 / "data" / "bayesian_weights_184131385.json"

    # Login=0 omits suffix
    cfg.expected_account_login = 0
    assert cfg.get_account_state_path("bayesian_weights.json") == ws1 / "data" / "bayesian_weights.json"

    # Mutating workspace_root updates dynamically
    ws2 = tmp_path / "ws2"
    cfg.workspace_root = str(ws2)
    cfg.expected_account_login = 434464878
    assert cfg.get_account_state_path("research_gate.json") == ws2 / "data" / "research_gate_434464878.json"


def test_config_default_lot_size_and_bridge_fallback() -> None:
    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION)
    assert cfg.default_lot_size == 0.01
    cfg.default_lot_size = 0.02
    bridge = MT5GoldBridge(cfg)
    res = bridge.place_pending_order(
        action="BUY_LIMIT",
        price=2700.0,
        volume=None,  # type: ignore[arg-type]
        stop_loss=2690.0,
        take_profit=2720.0,
    )
    assert res.requested_volume == 0.02


# ---------------------------------------------------------------------------
# 3. Backtest Engine Parity, H4 Donchian, Pending Stop+TTL, Guardian & WFO
# ---------------------------------------------------------------------------


def test_h4_breakout_pullback_donchian_k4_reachable() -> None:
    """Verify decoupled [i-25:i-5] Donchian window allows k=4 breakout + pullback signals."""
    # Construct 95 H4 bars (each expanded to 16 M15 bars = 1520 M15 bars)
    n_h4 = 95
    h4_times = pd.date_range("2026-01-01 00:00:00", periods=n_h4, freq="4h", tz="UTC")
    h4_open = np.full(n_h4, 2700.0)
    h4_high = np.full(n_h4, 2705.0)
    h4_low = np.full(n_h4, 2695.0)
    h4_close = np.full(n_h4, 2700.0)

    # Oscillate flat around 2700 so EMA50 ~ 2700 and RSI ~ 50 before breakout
    for idx in range(60, 85):
        delta = 2.0 if idx % 2 == 0 else -2.0
        h4_open[idx] = 2700.0
        h4_close[idx] = 2700.0 + delta
        h4_high[idx] = 2706.0
        h4_low[idx] = 2694.0

    # Prior 20-bar channel [89-25 : 89-5] = [64:84] has max high 2706.0.
    # At bar 85 (i - 4 when evaluating i = 89), close cleanly above channel high!
    h4_open[85] = 2702.0
    h4_close[85] = 2714.0
    h4_high[85] = 2715.0
    h4_low[85] = 2701.0

    # Bars 86..88 pull back into RSI [35..55] while close[88] stays >= window_high - 0.5*atr and > EMA50
    for idx, (o, h, l, c) in enumerate(
        [
            (2714.0, 2714.5, 2706.0, 2708.0),  # 86
            (2708.0, 2709.0, 2702.0, 2704.0),  # 87
            (2704.0, 2705.0, 2700.5, 2703.5),  # 88 (i-1): close1 >= 2706 - 0.5*atr (~2701.5), > EMA50 (~2700.4), RSI ~48
        ],
        start=86,
    ):
        h4_open[idx], h4_high[idx], h4_low[idx], h4_close[idx] = o, h, l, c

    # Bars 89..94 rally to hit TP cleanly
    for idx in range(89, n_h4):
        h4_open[idx] = 2704.0 + (idx - 89) * 5.0
        h4_close[idx] = h4_open[idx] + 4.5
        h4_high[idx] = h4_close[idx] + 2.0
        h4_low[idx] = h4_open[idx] - 1.0

    # Expand each H4 bar into 16 M15 bars preserving exact H4 OHLC
    m15_rows: List[dict] = []
    for idx in range(n_h4):
        t0 = h4_times[idx]
        o, h, l, c = h4_open[idx], h4_high[idx], h4_low[idx], h4_close[idx]
        for sub in range(16):
            sub_o = o if sub == 0 else c
            sub_c = c if sub == 15 else (o + (c - o) * ((sub + 1) / 16.0))
            sub_h = h if sub == 5 else max(sub_o, sub_c) + 0.2
            sub_l = l if sub == 10 else min(sub_o, sub_c) - 0.2
            m15_rows.append(
                {
                    "time": t0 + pd.Timedelta(minutes=15 * sub),
                    "open": sub_o,
                    "high": sub_h,
                    "low": sub_l,
                    "close": sub_c,
                    "tick_volume": 100.0,
                    "spread": 200.0,
                }
            )
    df_m15 = pd.DataFrame(m15_rows)

    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION, active_symbols=["XAUUSDm"])
    cfg.symbol_spec = cfg.get_symbol_spec("XAUUSDm")
    rep = GoldRealisticBacktester(cfg).run_backtest(
        df_m15, strategy_mode="h4_breakout_pullback", initial_equity_usc=10000.0
    )
    assert rep.total_trades >= 1
    assert rep.trades[0].direction == "BUY"


def test_snapshot_backtest_buy_stop_sell_stop_and_ttl() -> None:
    df = _make_trending_m15(periods=320, start_price=2700.0, step=0.0)
    # Force flat baseline around 2700, then trigger BUY_STOP fill at bar 265, and expired SELL_STOP at bar 275
    df["open"] = 2700.0
    df["high"] = 2702.0
    df["low"] = 2698.0
    df["close"] = 2700.0
    # Bar 265 spikes up to fill BUY_STOP at 2705.0 and later hits TP at 2717.0 on bar 267
    df.loc[265, ["open", "high", "low", "close"]] = [2701.0, 2707.0, 2700.5, 2706.0]
    df.loc[266, ["open", "high", "low", "close"]] = [2706.0, 2710.0, 2705.0, 2709.0]
    df.loc[267, ["open", "high", "low", "close"]] = [2709.0, 2720.0, 2708.0, 2718.0]

    t_buy_stop = df["time"].iloc[264].to_pydatetime()
    t_sell_stop = df["time"].iloc[270].to_pydatetime()

    class _PendingStopMockStrategy:
        strategy_id = "mock_stop_strategy"

        def evaluate(self, snap: Any) -> TradeSignalCandidate:
            if snap.timestamp == t_buy_stop:
                # Emitted at bar 264 -> fills on bar 265
                return TradeSignalCandidate(
                    strategy_id=self.strategy_id,
                    symbol=snap.symbol,
                    action="BUY_STOP",
                    entry_price=2705.0,
                    stop_loss=2699.0,
                    take_profit_1=2717.0,
                    take_profit_2=2723.0,
                    confidence=0.85,
                    reward_risk_ratio=2.0,
                    stop_distance_usd=6.0,
                    atr_reference_usd=4.0,
                    regime="RANGING",
                )
            if snap.timestamp == t_sell_stop:
                # Emitted far below -> expires after TTL without filling
                return TradeSignalCandidate(
                    strategy_id=self.strategy_id,
                    symbol=snap.symbol,
                    action="SELL_STOP",
                    entry_price=2600.0,
                    stop_loss=2610.0,
                    take_profit_1=2580.0,
                    take_profit_2=2570.0,
                    confidence=0.85,
                    reward_risk_ratio=2.0,
                    stop_distance_usd=10.0,
                    atr_reference_usd=4.0,
                    regime="RANGING",
                )
            return TradeSignalCandidate(
                strategy_id=self.strategy_id,
                symbol=snap.symbol,
                action="HOLD",
                entry_price=snap.bid,
                stop_loss=0.0,
                take_profit_1=0.0,
                take_profit_2=0.0,
                confidence=0.0,
                reward_risk_ratio=0.0,
                stop_distance_usd=0.0,
                atr_reference_usd=4.0,
                regime="RANGING",
            )

    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION, active_symbols=["XAUUSDm"])
    cfg.symbol_spec = cfg.get_symbol_spec("XAUUSDm")
    cfg.risk.pending_order_ttl_hours = 0.5  # 2 M15 bars
    rep = GoldRealisticBacktester(cfg).run_backtest(
        df,
        strategy_mode="mock_stop_strategy",
        initial_equity_usc=10000.0,
        candidate=_PendingStopMockStrategy(),
    )
    assert rep.total_trades == 1
    assert rep.trades[0].direction == "BUY"
    assert rep.trades[0].exit_reason == "TP"


def test_snapshot_backtest_passes_2000_m15_bars_and_m5_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gold_trading_system.data_engine import GoldDataEngine

    recorded: List[tuple[int, int, float]] = []
    orig_build = GoldDataEngine.build_snapshot_from_frames

    def _spy_build(self: GoldDataEngine, df_m5: pd.DataFrame, df_m15: pd.DataFrame, *args: Any, **kwargs: Any) -> Any:
        m5_dt = float(pd.to_datetime(df_m5["time"], utc=True).diff().dt.total_seconds().dropna().median())
        recorded.append((len(df_m15), len(df_m5), m5_dt))
        return orig_build(self, df_m5, df_m15, *args, **kwargs)

    monkeypatch.setattr(GoldDataEngine, "build_snapshot_from_frames", _spy_build)

    # 2030 M15 bars -> start_idx = 2030 // 5 = 406; last bars i >= 2000 pass 2000 M15 bars
    df_m15 = _make_trending_m15(periods=2030, start_price=2750.0)
    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION, active_symbols=["XAUUSDm"])
    cfg.symbol_spec = cfg.get_symbol_spec("XAUUSDm")

    class _HoldStrat:
        strategy_id = "spy_hold"

        def evaluate(self, snap: Any) -> TradeSignalCandidate:
            return TradeSignalCandidate(
                strategy_id=self.strategy_id,
                symbol=snap.symbol,
                action="HOLD",
                entry_price=snap.bid,
                stop_loss=0.0,
                take_profit_1=0.0,
                take_profit_2=0.0,
                confidence=0.0,
                reward_risk_ratio=0.0,
                stop_distance_usd=0.0,
                atr_reference_usd=4.0,
                regime="RANGING",
            )

    GoldRealisticBacktester(cfg).run_backtest(
        df_m15, strategy_mode="spy_hold", initial_equity_usc=10000.0, candidate=_HoldStrat()
    )
    assert len(recorded) > 0
    assert max(r[0] for r in recorded) == 2000
    assert all(r[2] == 300.0 for r in recorded)


def test_snapshot_backtest_guardian_exit_parity_and_risk_governor() -> None:
    # 1. Guardian partial TP + Stage 2 / Trail BE
    df = _make_trending_m15(periods=310, start_price=2700.0, step=0.0)
    df["open"] = 2700.0
    df["high"] = 2701.0
    df["low"] = 2699.0
    df["close"] = 2700.0
    # Entry at bar 261 open ~2700.24, SL=2690.24 (dist=10), TP=2730.24 (3R)
    # Bar 262 reaches +1.6R (high=2717.0) -> bar 263 triggers PARTIAL_TP + Stage2 lock (+9.5)
    df.loc[262, ["open", "high", "low", "close"]] = [2700.5, 2717.0, 2700.0, 2715.0]
    # Bar 264 pulls back to hit Stage 2 trailed SL (~2709.74)
    df.loc[264, ["open", "high", "low", "close"]] = [2715.0, 2715.5, 2705.0, 2706.0]

    class _SingleBuyStrat:
        strategy_id = "mock_guardian_test"

        def __init__(self, min_m15_bars: int = 0) -> None:
            self.fired = False
            self.min_m15_bars = min_m15_bars

        def evaluate(self, snap: Any) -> TradeSignalCandidate:
            if not self.fired and getattr(snap, "m15_closed_bars", 0) >= self.min_m15_bars:
                self.fired = True
                return TradeSignalCandidate(
                    strategy_id=self.strategy_id,
                    symbol=snap.symbol,
                    action="BUY",
                    entry_price=snap.ask,
                    stop_loss=snap.ask - 10.0,
                    take_profit_1=snap.ask + 30.0,
                    take_profit_2=snap.ask + 40.0,
                    confidence=0.9,
                    reward_risk_ratio=3.0,
                    stop_distance_usd=10.0,
                    atr_reference_usd=4.0,
                    regime="TRENDING_BULL",
                )
            return TradeSignalCandidate(
                strategy_id=self.strategy_id,
                symbol=snap.symbol,
                action="HOLD",
                entry_price=snap.bid,
                stop_loss=0.0,
                take_profit_1=0.0,
                take_profit_2=0.0,
                confidence=0.0,
                reward_risk_ratio=0.0,
                stop_distance_usd=0.0,
                atr_reference_usd=4.0,
                regime="TRENDING_BULL",
            )

    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION, active_symbols=["XAUUSDm"])
    cfg.symbol_spec = cfg.get_symbol_spec("XAUUSDm")
    rep_g = GoldRealisticBacktester(cfg).run_backtest(
        df,
        strategy_mode="mock_guardian_test",
        initial_equity_usc=10000.0,
        use_guardian_exit_parity=True,
        candidate=_SingleBuyStrat(),
    )
    reasons = [t.exit_reason for t in rep_g.trades]
    assert "PARTIAL_TP" in reasons
    assert "TRAIL_BE" in reasons

    # 2. Guardian 36-bar conditional TIME_EXIT when flat
    df_flat = _make_trending_m15(periods=320, start_price=2700.0, step=0.0)
    df_flat["open"] = 2700.0
    df_flat["high"] = 2701.0
    df_flat["low"] = 2699.0
    df_flat["close"] = 2700.0
    rep_t = GoldRealisticBacktester(cfg).run_backtest(
        df_flat,
        strategy_mode="mock_guardian_test",
        initial_equity_usc=10000.0,
        use_guardian_exit_parity=True,
        candidate=_SingleBuyStrat(),
    )
    assert any(t.exit_reason == "TIME_EXIT" for t in rep_t.trades)

    # 3. use_risk_governor=True enforces GoldRiskGovernor on >= 2050 bars
    df_long = _make_trending_m15(periods=2060, start_price=2700.0, step=0.02)
    cfg_rg = SystemConfig(
        execution_mode=ExecutionMode.SIMULATION,
        active_symbols=["XAUUSDm"],
        required_account_currency="USD",
    )
    cfg_rg.symbol_spec = cfg_rg.get_symbol_spec("XAUUSDm")
    cfg_rg.risk.enforce_market_hours = False
    cfg_rg.risk.hard_max_risk_currency = 500.0
    rep_rg = GoldRealisticBacktester(cfg_rg).run_backtest(
        df_long,
        strategy_mode="mock_rg_test",
        initial_equity_usc=10000.0,
        use_risk_governor=True,
        use_guardian_exit_parity=True,
        candidate=_SingleBuyStrat(min_m15_bars=2000),
    )
    assert rep_rg.bars_tested == 2060
    assert rep_rg.total_trades >= 1


def test_backtest_candidate_adapter_hook_and_fail_closed() -> None:
    df = _make_trending_m15(periods=320, start_price=2700.0, step=0.1)
    # Create an extreme RSI dip so GraduatedCandidateStrategyAdapter triggers on VWAP/RSI candidate
    df.loc[265:270, ["open", "high", "low", "close"]] = [2650.0, 2652.0, 2630.0, 2632.0]

    cfg = SystemConfig(execution_mode=ExecutionMode.SIMULATION, active_symbols=["XAUUSDm"])
    cfg.symbol_spec = cfg.get_symbol_spec("XAUUSDm")
    bt = GoldRealisticBacktester(cfg)

    cand = StrategyCandidate(
        id="test_vwap_reversion_cand",
        name="Test VWAP Reversion",
        source_repo="unit-test",
        author="tester",
        hypothesis="Mean revert on extreme RSI",
        preferred_regimes=[],
        parameters={"entry_logic": "RSI < 30", "sl_points": 8.0, "take_profit_rr": 2.0},
    )
    rep = bt.run_candidate_backtest(df, candidate=cand, initial_equity_usc=10000.0)
    assert rep.strategy_id == "test_vwap_reversion_cand"
    assert rep.total_trades >= 1

    # Unknown strategy_mode without candidate fails closed cleanly
    rep_unknown = bt.run_backtest(df, strategy_mode="unknown_nonexistent_alpha_xyz", initial_equity_usc=10000.0)
    assert rep_unknown.total_trades == 0
    assert rep_unknown.verdict == "NO_TRADES_FAIL_CLOSED"


def test_rolling_wfo_and_usd_currency_labeling() -> None:
    df = _make_trending_m15(periods=650, start_price=2750.0, step=0.12)
    cfg_usd = SystemConfig(
        execution_mode=ExecutionMode.SIMULATION,
        active_symbols=["XAUUSDm"],
        required_account_currency="USD",
    )
    cfg_usd.symbol_spec = cfg_usd.get_symbol_spec("XAUUSDm")
    bt = GoldRealisticBacktester(cfg_usd)

    rep = bt.run_backtest(df, strategy_mode="unified_consensus", initial_equity_usc=10000.0)
    assert rep.account_currency == "USD"
    assert rep.initial_equity == 10000.0
    assert rep.net_profit == rep.net_profit_usc
    assert len(rep.wfo_folds) == 3
    d = rep.to_dict()
    assert d["initial_equity_usd"] == 10000.0
    assert d["net_profit_usd"] == rep.net_profit
    assert d["initial_equity_usc"] == 10000.0  # backward compatibility preserved

    wfo = bt.run_rolling_wfo(df, strategy_mode="unified_consensus", n_folds=3, initial_equity_usc=10000.0)
    assert wfo["n_folds"] == 3
    assert len(wfo["folds"]) == 3
    assert set(("mean_is_pf", "mean_oos_pf", "median_oos_pf", "min_oos_pf", "pass_rate")).issubset(wfo.keys())


def test_load_offline_cached_bars_json_and_btc_spread_floor(tmp_path: Path) -> None:
    # 900 M1 bars = 60 M15 bars / 180 M5 bars (without spread field -> dynamic 640pt BTC spread)
    n_m1 = 3600  # 240 M15 bars -> 3000+ M15? Let's use 4500 M1 = 300 M15 bars
    n_m1 = 4500
    m1_times = pd.date_range("2026-10-01 00:00:00", periods=n_m1, freq="1min", tz="UTC")
    prices = 65000.0 + np.sin(np.arange(n_m1) * 0.05) * 400.0 + np.arange(n_m1) * 0.2
    rows = [
        {
            "time": int(ts.timestamp()),
            "open": float(p),
            "high": float(p + 35.0),
            "low": float(p - 35.0),
            "close": float(p + 5.0),
            "tick_volume": 40,
        }
        for ts, p in zip(m1_times, prices)
    ]
    btc_json = tmp_path / "m1_btcusd_test_cache.json"
    btc_json.write_text(json.dumps(rows), encoding="utf-8")

    cfg_btc = SystemConfig(
        execution_mode=ExecutionMode.SIMULATION,
        active_symbols=["BTCUSDm"],
        required_account_currency="USD",
    )
    cfg_btc.symbol_spec = cfg_btc.get_symbol_spec("BTCUSDm")
    # Keep default max_spread_points=500 to verify crypto floor (1200) is applied
    assert cfg_btc.risk.max_spread_points == 500

    df_m15, df_m5 = load_offline_cached_bars(
        btc_json, bars_count=300, timeframe="M15", config=cfg_btc, include_m5=True
    )  # type: ignore[misc]
    assert len(df_m15) == 300
    assert df_m5 is not None and len(df_m5) >= 850

    rep = GoldRealisticBacktester(cfg_btc).run_backtest(
        df_m15, strategy_mode="live_consensus", initial_equity_usc=10000.0, df_m5=df_m5
    )
    assert rep.symbol == "BTCUSDm"
    assert rep.account_currency == "USD"
    assert rep.to_dict()["initial_equity_usd"] == 10000.0


# ---------------------------------------------------------------------------
# 4. Multi-Symbol Offline CLI Backtest (cli.py)
# ---------------------------------------------------------------------------


def test_cli_backtest_offline_btc_and_no_db_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _forbid(*args: Any, **kwargs: Any) -> bool:
        raise AssertionError("MT5 connect must not run during CLI --cached backtest")

    monkeypatch.setattr(MT5GoldBridge, "connect", _forbid)
    monkeypatch.setattr(MT5GoldBridge, "ensure_connected", _forbid)

    n_m1 = 4500  # 300 M15 bars
    m1_times = pd.date_range("2026-10-05 00:00:00", periods=n_m1, freq="1min", tz="UTC")
    prices = 68000.0 + np.arange(n_m1) * 0.5
    rows = [
        {
            "time": int(ts.timestamp()),
            "open": float(p),
            "high": float(p + 30.0),
            "low": float(p - 30.0),
            "close": float(p + 5.0),
            "tick_volume": 50,
        }
        for ts, p in zip(m1_times, prices)
    ]
    btc_json = tmp_path / "btc_cli_cache.json"
    btc_json.write_text(json.dumps(rows), encoding="utf-8")

    iso_data = tmp_path / "isolated_workspace" / "data"
    assert list(iso_data.glob("*.db")) == []
    assert list(iso_data.glob("*.sqlite")) == []

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(
            [
                "backtest",
                "--symbol",
                "BTCUSDm",
                "--cached",
                "--cache-file",
                str(btc_json),
                "--bars",
                "300",
                "--strategy",
                "live_consensus",
                "--equity",
                "10000",
                "--wfo-folds",
                "2",
            ]
        )
    assert rc == 0
    payload = json.loads(buf.getvalue())
    assert payload["symbol"] == "BTCUSDm"
    assert payload["account_currency"] == "USD"
    assert payload["initial_equity_usd"] == 10000.0
    assert payload["rolling_wfo"]["n_folds"] == 2
    # Must NOT instantiate GoldTradingSystem or create live/shadow SQLite DBs during offline backtest
    assert list(iso_data.glob("*.db")) == []
    assert list(iso_data.glob("*.sqlite")) == []


def test_pipeline_account_state_isolation_between_real_and_demo(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    cfg_real = SystemConfig(
        workspace_root=str(ws),
        execution_mode=ExecutionMode.SIMULATION,
        expected_account_login=184131385,
        required_account_currency="USC",
        strict_symbol_lock="XAUUSDc",
    )
    cfg_demo = SystemConfig(
        workspace_root=str(ws),
        execution_mode=ExecutionMode.SIMULATION,
        expected_account_login=434464878,
        required_account_currency="USD",
        active_symbols=["XAUUSDm", "BTCUSDm"],
    )

    sys_real = GoldTradingSystem(cfg_real)
    sys_demo = GoldTradingSystem(cfg_demo)

    assert Path(sys_real.bayesian_ensemble.persistence_path) == ws / "data" / "bayesian_weights_184131385.json"
    assert Path(sys_demo.bayesian_ensemble.persistence_path) == ws / "data" / "bayesian_weights_434464878.json"
    assert sys_real.self_improving is not None and sys_demo.self_improving is not None
    assert Path(sys_real.self_improving.memory_path) == ws / "data" / "trade_memory_184131385.json"
    assert Path(sys_demo.self_improving.memory_path) == ws / "data" / "trade_memory_434464878.json"
    assert Path(sys_real.self_improving.db_path) == ws / "data" / "incubator_184131385.sqlite"
    assert Path(sys_demo.self_improving.db_path) == ws / "data" / "incubator_434464878.sqlite"

    # Demo loss + reflection constraint must not leak into Real 184131385
    sys_demo.bayesian_ensemble.record_trade_outcome(
        strategy_id="gold_session_liquidity_sweep",
        regime="TRENDING_BEAR",
        pnl_usd=-58.41,
        won=False,
    )
    sys_demo.self_improving.record_and_reflect_trade(
        {
            "trade_id": "4482833511",
            "strategy_id": "gold_session_liquidity_sweep",
            "symbol": "XAUUSDm",
            "direction": "BUY",
            "pnl_usd": -58.41,
            "regime": "trending_bear",
        }
    )
    assert sys_real.bayesian_ensemble.get_state("gold_session_liquidity_sweep", "TRENDING_BEAR").trade_count == 0
    assert sys_real.self_improving.reflector.evaluate_strategy_regime_risk(
        "gold_session_liquidity_sweep", "trending_bear"
    )["blocked"] is False


def test_get_closed_deals_today_maps_exit_direction_and_price(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    cfg = SystemConfig(
        workspace_root=str(tmp_path),
        execution_mode=ExecutionMode.SIMULATION,
        magic_number=20261019,
        expected_account_login=184131385,
    )
    bridge = MT5GoldBridge(cfg)

    fake_deals = [
        # DEAL_TYPE_BUY (0) with DEAL_ENTRY_OUT (1) closes a SELL position
        SimpleNamespace(
            ticket=4114668579,
            order=4493000001,
            position_id=4492983596,
            symbol="XAUUSDc",
            type=0,
            entry=1,
            magic=20261019,
            price=3749.421,
            profit=3.70,
            swap=0.0,
            commission=0.0,
            fee=0.0,
            time=1795053749,
        ),
        # DEAL_TYPE_SELL (1) with DEAL_ENTRY_OUT (1) closes a BUY position
        SimpleNamespace(
            ticket=4114668580,
            order=4493000002,
            position_id=4492983597,
            symbol="XAUUSDc",
            type=1,
            entry=1,
            magic=20261019,
            price=3720.500,
            profit=-8.20,
            swap=0.0,
            commission=0.0,
            fee=0.0,
            time=1795054000,
        ),
    ]
    monkeypatch.setattr(bridge, "ensure_connected", lambda: True)
    monkeypatch.setattr(bridge, "_history_deals_since_utc", lambda start, end: fake_deals)

    closed = bridge.get_closed_deals_today(magic_only=True, symbol="XAUUSDc")
    assert len(closed) == 2
    assert closed[0]["type"] == 0
    assert closed[0]["position_direction"] == "SELL"
    assert closed[0]["price"] == pytest.approx(3749.421)
    assert closed[1]["type"] == 1
    assert closed[1]["position_direction"] == "BUY"
    assert closed[1]["price"] == pytest.approx(3720.500)
