"""Comprehensive tests for USC Cent Equity & Open-Position-Aware Dynamic Lot Sizing
and XAUUSDc GitHub Alpha Self-Improving Integration."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from gold_trading_system.config import BrokerCheckState, ExecutionMode, SystemConfig
from gold_trading_system.github_quant_harvester import GlobalQuantHarvester
from gold_trading_system.mt5_bridge import AccountSnapshot, MT5GoldBridge
from gold_trading_system.risk_governor import GoldRiskGovernor
from gold_trading_system.strategies import (
    GraduatedCandidateStrategyAdapter,
)


def _make_usc_config() -> SystemConfig:
    cfg = SystemConfig(
        execution_mode=ExecutionMode.LIVE_UNLOCKED,
        expected_account_login=184131385,
        expected_server="Exness-MT5Real25",
        strict_symbol_lock="XAUUSDc",
        required_account_currency="USC",
        magic_number=20261019,
    )
    cfg.risk.risk_per_trade_pct = 2.65
    cfg.risk.max_risk_per_trade_pct = 3.45
    cfg.risk.allow_agent_dynamic_lot = False
    cfg.risk.enable_open_position_lot_scaling = True
    cfg.risk.open_position_taper_alpha = 0.42
    cfg.risk.locked_position_tail_atr_usd = 1.20
    cfg.risk.enable_nearest_lot_step_rounding = True
    cfg.risk.equity_per_min_lot = 38.0
    cfg.risk.hard_max_risk_currency = 1000.0
    cfg.risk.daily_risk_pct_of_balance = 7.5
    cfg.risk.max_daily_loss_pct = 7.5
    cfg.risk.baseline_atr_usd = 14.0
    cfg.risk.regime8_mae_danger_threshold_usd = 210.0
    cfg.risk.enable_regime_conviction_sizing = True
    cfg.risk.ranging_regime_risk_mult = 0.78
    cfg.risk.aligned_trend_risk_mult = 1.22
    return cfg


def test_usc_lot_scales_proportionally_with_equity_above_legacy_225_ceiling() -> None:
    cfg = _make_usc_config()
    bridge = MT5GoldBridge(cfg)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    lot_2500, risk_2500, _ = gov.calculate_safe_lot_size(
        equity=2567.30,
        entry_price=3625.000,
        stop_loss=3616.000,  # $9.00 SL -> 9 USC per 0.01 lot
        action="BUY",
        symbol="XAUUSDc",
        current_atr=9.0,
        account_currency="USC",
    )
    lot_5000, _, _ = gov.calculate_safe_lot_size(
        equity=5134.60,
        entry_price=3625.000,
        stop_loss=3616.000,
        action="BUY",
        symbol="XAUUSDc",
        current_atr=9.0,
        account_currency="USC",
    )
    lot_10000, _, _ = gov.calculate_safe_lot_size(
        equity=10269.20,
        entry_price=3625.000,
        stop_loss=3616.000,
        action="BUY",
        symbol="XAUUSDc",
        current_atr=9.0,
        account_currency="USC",
    )

    assert lot_2500 >= 0.07, f"Expected meaningful USC Cent lot >= 0.07 on 2567 USC, got {lot_2500}"
    assert risk_2500 > 2567.30 * 0.0225, "Must exceed old hardcoded 2.25% ceiling when configured to 2.65%"
    assert lot_5000 >= lot_2500 * 1.8
    assert lot_10000 >= lot_5000 * 1.8


def test_progressive_open_position_slot_tapering_and_profit_locked_distinction() -> None:
    cfg = _make_usc_config()
    bridge = MT5GoldBridge(cfg)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    common = dict(
        equity=2816.20,
        entry_price=3625.000,
        stop_loss=3616.500,  # $8.50 SL
        action="BUY",
        symbol="XAUUSDc",
        current_atr=9.0,
        account_currency="USC",
    )

    lot_0, _, _ = gov.calculate_safe_lot_size(**common, open_positions_count=0)
    lot_1_locked, _, _ = gov.calculate_safe_lot_size(
        **common, open_positions_count=1, locked_positions_count=1, open_volume_lots=0.08
    )
    lot_1_unlocked, _, _ = gov.calculate_safe_lot_size(
        **common, open_positions_count=1, locked_positions_count=0, open_volume_lots=0.08
    )
    lot_2_unlocked, _, _ = gov.calculate_safe_lot_size(
        **common, open_positions_count=2, locked_positions_count=0, open_volume_lots=0.15
    )
    lot_3_unlocked, _, _ = gov.calculate_safe_lot_size(
        **common, open_positions_count=3, locked_positions_count=0, open_volume_lots=0.20
    )

    assert lot_0 > lot_1_unlocked > lot_2_unlocked >= lot_3_unlocked > 0.0
    assert lot_1_locked >= lot_1_unlocked, "Profit-locked position must taper less severely than an unlocked risk position"


def test_account_wide_foreign_ea_exposure_scales_down_and_caps_volume_headroom() -> None:
    cfg = _make_usc_config()
    bridge = MT5GoldBridge(cfg)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    # Simulate 184131385 where system magic has 0 open positions, while foreign EAs hold 3 positions (0.45 lots)
    acc = AccountSnapshot(
        connected=True,
        login=184131385,
        server="Exness-MT5Real25",
        currency="USC",
        is_real_account=True,
        broker_balance=2816.20,
        broker_equity=2905.00,
        broker_margin_free=2905.00,
        leverage=2000000000,
        trade_allowed_by_terminal=True,
        effective_equity=2816.20,
        effective_balance=2816.20,
        using_shadow_equity=False,
        open_positions_count=0,
        pending_orders_count=0,
        broker_check_state=BrokerCheckState.ABSENT,
        open_positions=[],
        pending_orders=[],
        account_open_positions_count=3,
        account_total_open_volume=0.45,
        account_open_positions=[
            # #1: Profit-locked SELL 0.41 lot (open 3627.22, SL 3626.87 -> locked in profit!)
            {"symbol": "XAUUSDc", "direction": "SELL", "volume": 0.41, "price_open": 3627.220, "sl": 3626.870},
            # #2 & #3: Unlocked BUY 0.02 lots
            {"symbol": "XAUUSDc", "direction": "BUY", "volume": 0.02, "price_open": 3625.582, "sl": 3622.006},
            {"symbol": "XAUUSDc", "direction": "BUY", "volume": 0.02, "price_open": 3625.623, "sl": 3622.006},
        ],
    )
    exp = gov.analyze_open_book_exposure(acc, include_external=True)
    assert exp["open_positions_count"] == 3
    assert exp["locked_positions_count"] == 1
    assert exp["unlocked_positions_count"] == 2
    assert exp["total_committed_volume"] == 0.45
    assert exp["open_book_risk_currency"] > 50.0  # Includes unlocked SL losses + locked tail reserve

    # Now overload account volume to 0.74 lots on 2816.20 USC (max_lot_by_equity = floor(2816.2/38)*0.01 = 0.74)
    lot_exhausted, risk_exhausted, _ = gov.calculate_safe_lot_size(
        equity=2816.20,
        entry_price=3625.000,
        stop_loss=3616.000,
        action="BUY",
        symbol="XAUUSDc",
        account_currency="USC",
        open_positions_count=4,
        open_volume_lots=0.74,
    )
    assert lot_exhausted == 0.0
    assert risk_exhausted == 0.0


def test_get_account_snapshot_respects_foreign_drawdown_without_inflating_paper_gains() -> None:
    cfg = _make_usc_config()

    class _MockMT5:
        def initialize(self, **_kw):
            return True

        def terminal_info(self):
            return SimpleNamespace(trade_allowed=True, connected=True)

        def account_info(self):
            # Foreign EA has -416.20 USC floating loss -> real broker_equity = 2400.00 < balance 2816.20
            return SimpleNamespace(
                login=184131385,
                server="Exness-MT5Real25",
                currency="USC",
                trade_mode=2,
                balance=2816.20,
                equity=2400.00,
                margin_free=2400.00,
                leverage=2000000000,
                trade_allowed=True,
            )

        def positions_get(self, **_kw):
            return [
                SimpleNamespace(
                    ticket=9991,
                    symbol="XAUUSDc",
                    type=0,
                    volume=0.30,
                    price_open=3638.0,
                    price_current=3624.12,
                    sl=3618.0,
                    tp=3660.0,
                    profit=-416.20,
                    swap=0.0,
                    magic=260316,  # Foreign EA magic!
                    comment="ICT3",
                    time=1760000000,
                )
            ]

        def orders_get(self, **_kw):
            return []

    bridge = MT5GoldBridge(cfg, mt5_module=_MockMT5())
    bridge._connected = True
    snap = bridge.get_account_snapshot()

    # System positions remain isolated (0), while account-wide exposure sees the 0.30 lot foreign trade
    # AND effective_equity drops to real broker_equity (2400.00 USC) so lot sizing shrinks safely!
    assert snap.open_positions_count == 0
    assert snap.account_open_positions_count == 1
    assert snap.account_total_open_volume == 0.30
    assert snap.effective_equity == 2400.00


def test_github_xauusdc_curated_alphas_harvest_and_evaluate(tmp_path: Path) -> None:
    harvester = GlobalQuantHarvester(workspace_root=tmp_path)
    cands = harvester.harvest_all(offline=True, scan_local_repos=False)
    ids = {c.id for c in cands}
    assert "github_fvggold_quality_fvg" in ids
    assert "github_smc_ob_fvg_confluence" in ids
    assert "github_quant_bos_structure_xau" in ids

    fvg_cand = next(c for c in cands if c.id == "github_fvggold_quality_fvg")
    adapter = GraduatedCandidateStrategyAdapter(fvg_cand)
    snap = SimpleNamespace(
        symbol="XAUUSDc",
        timestamp=datetime(2026, 11, 24, 14, 0, tzinfo=timezone.utc),
        m15_close=3625.200,
        bid=3625.100,
        ask=3625.260,
        detected_regime="TRENDING_BULL",
        m15_atr14=8.5,
        m15_rsi14=48.0,
        m15_ema50=3622.0,
        m15_ema200=3605.0,
        h4_macro_trend_dir=1,
        vwap=3623.0,
        vwap_std=4.0,
        nearest_bullish_fvg={"top": 3625.500, "bottom": 3623.500},
        nearest_bearish_fvg=None,
        nearest_bullish_ob=None,
        nearest_bearish_ob=None,
    )
    sig = adapter.evaluate(snap)
    assert sig.action == "BUY"
    assert sig.reward_risk_ratio >= 1.70


def test_risk_normalized_slot_tapering_ignores_tiny_foreign_micro_scalps() -> None:
    """A foreign 0.01-0.02 lot scalp (~7 USC risk) must NOT slash our USC lot by -30%."""
    cfg = _make_usc_config()
    cfg.risk.risk_per_trade_pct = 4.2
    cfg.risk.max_risk_per_trade_pct = 6.0
    cfg.risk.equity_per_min_lot = 18.0
    cfg.risk.daily_risk_pct_of_balance = 14.0
    cfg.risk.max_daily_loss_pct = 14.0
    cfg.risk.hard_max_risk_currency = 5000.0
    bridge = MT5GoldBridge(cfg)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    common = dict(
        equity=2816.20,
        entry_price=3640.000,
        stop_loss=3631.500,  # $8.50 SL -> 8.50 USC per 0.01 lot
        action="BUY",
        symbol="XAUUSDc",
        current_atr=9.5,
        account_currency="USC",
    )

    lot_empty, _, _ = gov.calculate_safe_lot_size(**common, open_positions_count=0)
    # 1 tiny foreign 0.02 lot scalp risking only 7.2 USC (vs ~118 USC standard single-trade risk)
    lot_with_micro, _, _ = gov.calculate_safe_lot_size(
        **common,
        open_positions_count=1,
        locked_positions_count=0,
        open_volume_lots=0.02,
        open_book_risk_currency=7.2,
    )
    # 1 full 0.16 lot position risking 136 USC (full slot risk!)
    lot_with_full_pos, _, _ = gov.calculate_safe_lot_size(
        **common,
        open_positions_count=1,
        locked_positions_count=0,
        open_volume_lots=0.16,
        open_book_risk_currency=136.0,
    )

    assert lot_empty >= 0.13, f"Expected >= 0.13 lot on 2816 USC with 4.2% risk, got {lot_empty}"
    assert lot_with_micro >= lot_empty - 0.01, (
        f"Tiny 0.02 lot micro-scalp must not starve lot size: empty={lot_empty}, micro={lot_with_micro}"
    )
    assert lot_with_full_pos < lot_with_micro, (
        f"Full-risk open position must still taper safely: full={lot_with_full_pos} vs micro={lot_with_micro}"
    )


def test_clean_stale_pending_orders_preserves_valid_gold_fvg_limit_gap() -> None:
    """FVG limit orders $18-$24 away on $3,640 Gold must survive until true runaway gap (>= $36)."""
    cfg = _make_usc_config()
    cfg.risk.stale_distant_pending_minutes = 20.0
    cfg.risk.stale_distant_pending_max_gap_usd = 36.0
    canceled_tickets: list[int] = []
    now_epoch = int(datetime.now(timezone.utc).timestamp())

    class _MockMT5Pending:
        ORDER_ACTION_REMOVE = 8
        TRADE_RETCODE_DONE = 10009

        def initialize(self, *_a, **_kw):
            return True

        def terminal_info(self):
            return SimpleNamespace(trade_allowed=True, connected=True)

        def account_info(self):
            return SimpleNamespace(
                login=184131385,
                server="Exness-MT5Real25",
                currency="USC",
                trade_mode=2,
            )

        def orders_get(self, **_kw):
            return [
                # Valid FVG SELL_LIMIT $21.00 above mid (3622 -> 3643), 25 min old -> MUST KEEP!
                SimpleNamespace(
                    ticket=4527696720,
                    symbol="XAUUSDc",
                    magic=20261019,
                    price_open=3643.000,
                    time_setup=now_epoch - 25 * 60,
                ),
                # Runaway stale SELL_LIMIT $48.00 above mid (3622 -> 3670), 55 min old -> MUST CANCEL!
                SimpleNamespace(
                    ticket=4527699999,
                    symbol="XAUUSDc",
                    magic=20261019,
                    price_open=3670.000,
                    time_setup=now_epoch - 55 * 60,
                ),
                # Foreign EA pending order -> NEVER TOUCH!
                SimpleNamespace(
                    ticket=9999999999,
                    symbol="XAUUSDc",
                    magic=260316,
                    price_open=3700.000,
                    time_setup=now_epoch - 500 * 60,
                ),
            ]

        def symbol_info_tick(self, _sym):
            return SimpleNamespace(bid=3621.920, ask=3622.080)

        def order_send(self, req):
            canceled_tickets.append(int(req["order"]))
            return SimpleNamespace(retcode=10009, comment="Done")

    bridge = MT5GoldBridge(cfg, mt5_module=_MockMT5Pending())
    bridge._connected = True
    bridge.clean_stale_pending_orders()

    assert 4527696720 not in canceled_tickets, "Valid $21 FVG limit order must NOT be prematurely canceled!"
    assert 4527699999 in canceled_tickets, "Runaway $48 distant 55-min stale order must be cleaned!"
    assert 9999999999 not in canceled_tickets, "Foreign EA order must NEVER be touched!"


def test_trade_reflector_preserves_full_lot_when_strategy_is_net_profitable(tmp_path: Path) -> None:
    """A single normal stop-loss after a larger win (+278 USC vs -38.9 USC) must NOT halve lot size."""
    from gold_trading_system.trade_reflector import TradeReflector

    reflector = TradeReflector(memory_path=tmp_path / "mem.json")
    reflector.reflect({
        "trade_id": "W1",
        "strategy_id": "gold_institutional_order_flow_v1",
        "symbol": "XAUUSDc",
        "direction": "BUY",
        "pnl_usd": 278.2,
        "regime": "trending_bear",
    })
    reflector.reflect({
        "trade_id": "L1",
        "strategy_id": "gold_institutional_order_flow_v1",
        "symbol": "XAUUSDc",
        "direction": "SELL",
        "pnl_usd": -38.9,
        "regime": "trending_bear",
    })
    res = reflector.evaluate_strategy_regime_risk(
        "gold_institutional_order_flow_v1", "TRENDING_BEAR", symbol="XAUUSDc"
    )
    assert res["blocked"] is False
    assert res["attenuation_factor"] == 1.0


def test_profit_locked_pyramiding_allows_house_money_scale_in_only_never_martingale() -> None:
    """Allow Position #2 on XAUUSDc ONLY when Position #1 SL is strictly locked in profit."""
    from gold_trading_system.risk_governor import PortfolioRiskState, TradeSignalCandidate
    from tests.test_gold_trading_system import _make_sample_snapshot

    cfg = _make_usc_config()
    cfg.risk.allow_profit_locked_pyramiding = True
    cfg.risk.max_open_positions = 3
    cfg.risk.risk_per_trade_pct = 4.2
    cfg.risk.max_risk_per_trade_pct = 6.0
    cfg.risk.equity_per_min_lot = 18.0
    cfg.risk.daily_risk_pct_of_balance = 14.0
    cfg.risk.max_daily_loss_pct = 14.0
    cfg.risk.hard_max_risk_currency = 5000.0
    bridge = MT5GoldBridge(cfg)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    snap = _make_sample_snapshot(regime8_mae_usd=40.0)
    snap.symbol = "XAUUSDc"
    cand = TradeSignalCandidate(
        strategy_id="gold_institutional_order_flow_v1",
        symbol="XAUUSDc",
        action="BUY",
        entry_price=4165.24,
        stop_loss=4156.24,
        take_profit_1=4182.24,
        take_profit_2=4195.24,
        confidence=0.85,
        reward_risk_ratio=1.88,
        stop_distance_usd=9.0,
        atr_reference_usd=9.0,
        regime="TRENDING_BULL",
    )
    pstate = PortfolioRiskState(current_equity_currency=2850.0, peak_equity_currency=2850.0)

    # Case A: Position #1 is NOT locked in profit (SL 4140 < open 4150) -> MUST REJECT (zero Martingale!)
    acc_unlocked = AccountSnapshot(
        connected=True, login=184131385, server="Exness-MT5Real25", currency="USC",
        is_real_account=True, broker_balance=2850.0, broker_equity=2850.0, broker_margin_free=2850.0,
        leverage=2000000000, trade_allowed_by_terminal=True, effective_equity=2850.0, effective_balance=2850.0,
        using_shadow_equity=False, open_positions_count=1, pending_orders_count=0,
        broker_check_state=BrokerCheckState.FOUND,
        open_positions=[{"symbol": "XAUUSDc", "direction": "BUY", "volume": 0.14, "price_open": 4150.0, "sl": 4140.0}],
        account_open_positions_count=1, account_total_open_volume=0.14,
        account_open_positions=[{"symbol": "XAUUSDc", "direction": "BUY", "volume": 0.14, "price_open": 4150.0, "sl": 4140.0}],
    )
    rd_unlocked = gov.evaluate(cand, snap, acc_unlocked, pstate)
    assert not rd_unlocked.approved
    assert any("G3_DUPLICATE_PENDING" in r for r in rd_unlocked.rejected_reasons)

    # Case B: Position #1 IS strictly profit-locked (SL 4154.5 > open 4150.0) and price advanced +$15 -> MUST APPROVE!
    acc_locked = AccountSnapshot(
        connected=True, login=184131385, server="Exness-MT5Real25", currency="USC",
        is_real_account=True, broker_balance=2850.0, broker_equity=3060.0, broker_margin_free=3060.0,
        leverage=2000000000, trade_allowed_by_terminal=True, effective_equity=2850.0, effective_balance=2850.0,
        using_shadow_equity=False, open_positions_count=1, pending_orders_count=0,
        broker_check_state=BrokerCheckState.FOUND,
        open_positions=[{"symbol": "XAUUSDc", "direction": "BUY", "volume": 0.14, "price_open": 4150.0, "sl": 4154.5}],
        account_open_positions_count=1, account_total_open_volume=0.14,
        account_open_positions=[{"symbol": "XAUUSDc", "direction": "BUY", "volume": 0.14, "price_open": 4150.0, "sl": 4154.5}],
    )
    rd_locked = gov.evaluate(cand, snap, acc_locked, pstate)
    assert rd_locked.approved, f"Expected profit-locked pyramid approval, got {rd_locked.rejected_reasons}"
    assert any("G3_PROFIT_LOCKED_PYRAMID_OK" in g for g in rd_locked.passed_gates)
    assert rd_locked.approved_lot >= 0.11


def test_laya_system1_multi_type_protocol_and_cloud_failover(monkeypatch) -> None:
    """Verify Laya /v1/systemone choice+noul+score parsing and automatic cloud failover when local :8090 drops."""
    import io
    import json
    import urllib.error
    import urllib.request
    from gold_trading_system.config import FCCAgentConfig
    from gold_trading_system.fcc_agents import FCCAgentHub

    called_urls: list[tuple[str, str, str]] = []

    def _fake_urlopen(req, timeout=8.0):
        url = req.full_url
        auth = req.headers.get("Authorization", "")
        body = json.loads(req.data.decode("utf-8"))
        called_urls.append((url, auth, str(body.get("model", ""))))
        assert set(body["questions"].keys()) == {"regime", "setup_quality", "fakeout_risk", "conviction_tier"}
        if "127.0.0.1:8090" in url:
            raise urllib.error.URLError("local 8090 offline")
        resp_payload = {
            "model": "laya-rl-agent",
            "routing": {"model": "typed-decisions"},
            "answers": {
                "regime": {"choice": "trending_down", "confidence": 0.72, "probabilities": {"trending_down": 0.78}},
                "setup_quality": {"choice": "high_conviction", "confidence": 0.68},
                "fakeout_risk": {"noul": 0.18},
                "conviction_tier": {"score": 3.25},
            },
        }
        buf = io.BytesIO(json.dumps(resp_payload).encode("utf-8"))
        buf.status = 200  # type: ignore[attr-defined]
        return io.BufferedReader(buf)  # type: ignore[arg-type]

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    hub = FCCAgentHub(
        FCCAgentConfig(
            laya_base_url="http://127.0.0.1:8090",
            laya_cloud_url="https://api.laya.studio",
            laya_api_key="lsk_test_dummy_key",
        )
    )
    verdict = hub.evaluate_system1_laya("Symbol=XAUUSDc Regime=TRENDING_BEAR", proposed_action="SELL")
    assert len(called_urls) == 2
    assert called_urls[0][0] == "http://127.0.0.1:8090/v1/systemone"
    assert called_urls[1] == ("https://api.laya.studio/v1/systemone", "Bearer lsk_test_dummy_key", "typed-decisions")
    assert verdict.reachable is True
    assert verdict.regime_choice == "trending_down"
    assert verdict.setup_quality_choice == "high_conviction"
    assert verdict.fakeout_risk_noul == 0.18
    assert verdict.conviction_tier_score == 3.25
    assert verdict.backend == "typed-decisions"




def test_strict_magic_isolation_ignores_manual_and_other_bot_positions() -> None:
    """Manual (magic=0) and external EA positions never block or inflate the bot's own risk book."""
    from gold_trading_system.risk_governor import PortfolioRiskState, TradeSignalCandidate
    from tests.test_gold_trading_system import _make_sample_snapshot

    cfg = _make_usc_config()
    cfg.risk.daily_risk_pct_of_balance = 14.0
    cfg.risk.max_daily_loss_pct = 14.0
    cfg.risk.hard_max_risk_currency = 5000.0
    bridge = MT5GoldBridge(cfg)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    snap = _make_sample_snapshot(regime8_mae_usd=40.0)
    snap.symbol = "XAUUSDc"
    cand = TradeSignalCandidate(
        strategy_id="gold_institutional_order_flow_v1",
        symbol="XAUUSDc",
        action="BUY_LIMIT",
        entry_price=4161.0,
        stop_loss=4155.0,
        take_profit_1=4173.0,
        take_profit_2=4179.0,
        confidence=0.85,
        reward_risk_ratio=2.0,
        stop_distance_usd=6.0,
        atr_reference_usd=6.0,
        regime="TRENDING_BULL",
    )
    pstate = PortfolioRiskState(current_equity_currency=2850.73, peak_equity_currency=2850.73)
    acc = AccountSnapshot(
        connected=True,
        login=184131385,
        server="Exness-MT5Real25",
        currency="USC",
        is_real_account=True,
        broker_balance=2850.73,
        broker_equity=3349.83,
        broker_margin_free=3349.83,
        leverage=2000000000,
        trade_allowed_by_terminal=True,
        effective_equity=2850.73,
        effective_balance=2850.73,
        using_shadow_equity=False,
        open_positions_count=0,
        pending_orders_count=0,
        total_open_volume=0.0,
        broker_check_state=BrokerCheckState.ABSENT,
        open_positions=[],
        pending_orders=[],
        account_open_positions_count=2,
        account_total_open_volume=0.30,
        account_open_positions=[
            {
                "ticket": 4580213592,
                "symbol": "XAUUSDc",
                "direction": "BUY",
                "volume": 0.10,
                "price_open": 3240.73,
                "sl": 0.0,
                "magic": 0,
            },
            {
                "ticket": 99001,
                "symbol": "XAUUSDc",
                "direction": "SELL",
                "volume": 0.20,
                "price_open": 4166.0,
                "sl": 0.0,
                "magic": 99998,
            },
        ],
    )

    exp = gov.analyze_open_book_exposure(acc)
    assert exp["open_positions_count"] == 0
    assert exp["open_book_risk_currency"] == 0.0

    rd = gov.evaluate(cand, snap, acc, pstate, now_ts=snap.timestamp.timestamp())
    assert rd.approved, f"Expected strict magic isolation approval, got {rd.rejected_reasons}"
    assert not any("G3_AGGREGATE_RISK" in r or "G8_CUMULATIVE_RISK_EXCEEDED" in r for r in rd.rejected_reasons)
    assert rd.approved_lot >= 0.01

def test_clean_stale_pending_orders_backoff_on_market_closed_and_magic_isolation(monkeypatch) -> None:
    """Foreign-magic pending orders are untouched, and 10017/10018 triggers 120s backoff."""
    import time

    cfg = _make_usc_config()
    bridge = MT5GoldBridge(cfg)
    stale_setup = int(time.time()) - 36000
    all_orders = [
        SimpleNamespace(
            ticket=4590439239, symbol="XAUUSDc", magic=123500, type=2,
            volume_current=0.17, price_open=3650.0, sl=0.0, tp=0.0, time_setup=stale_setup,
        ),
        SimpleNamespace(
            ticket=4588517474, symbol="XAUUSDc", magic=0, type=2,
            volume_current=0.10, price_open=3650.0, sl=0.0, tp=0.0, time_setup=stale_setup,
        ),
        SimpleNamespace(
            ticket=4590411076, symbol="XAUUSDc", magic=20261019, type=3,
            volume_current=0.02, price_open=3671.0, sl=3681.0, tp=3652.0, time_setup=stale_setup,
        ),
    ]
    send_calls = []

    class _FakeMT5:
        TRADE_ACTION_REMOVE = 8

        def orders_get(self, ticket=None, **_kw):
            if ticket is not None:
                return [o for o in all_orders if int(o.ticket) == int(ticket)]
            return list(all_orders)

        def order_send(self, req):
            send_calls.append(dict(req))
            return SimpleNamespace(retcode=10017, comment="session closed")

    bridge._mt5 = _FakeMT5()
    bridge._connected = True
    monkeypatch.setattr(bridge, "ensure_connected", lambda: True)

    res1 = bridge.clean_stale_pending_orders(max_age_hours=2.0, magic_only=True)
    assert len(res1) == 1
    assert res1[0][0] == 4590411076
    assert res1[0][1] is False
    assert "10017" in res1[0][2]
    assert len(send_calls) == 1

    # Immediate repeat inside 120s backoff must skip hammering MT5 during market-closed rollover
    res2 = bridge.clean_stale_pending_orders(max_age_hours=2.0, magic_only=True)
    assert res2 == []
    assert len(send_calls) == 1

def test_cent_min_lot_010_promotion_ratio_filters_toxic_wide_sl_and_sizes_clean_entries() -> None:
    """min_lot=0.10 + min_lot_promotion_ratio=0.80 skips toxic wide-SL spikes while sizing normal Cent trades >=0.10."""
    from gold_trading_system.bayesian_ensemble import BayesianDistributionState

    cfg = _make_usc_config()
    cfg.risk.risk_per_trade_pct = 5.0
    cfg.risk.max_risk_per_trade_pct = 7.5
    cfg.risk.min_lot = 0.10
    cfg.risk.hard_max_lot = 1.0
    cfg.risk.min_lot_promotion_ratio = 0.80
    cfg.risk.allow_cent_min_lot_bypass = False
    cfg.risk.daily_risk_pct_of_balance = 18.0
    cfg.risk.max_daily_loss_pct = 18.0
    cfg.risk.baseline_atr_usd = 14.0
    cfg.risk.regime8_mae_danger_threshold_usd = 210.0
    cfg.risk.min_effective_risk_pct = 3.0

    bridge = MT5GoldBridge(cfg)
    gov = GoldRiskGovernor(cfg.risk, bridge)

    # Normal $10 SL on 6,584 USC -> clean lot between 0.25 and 0.40
    normal_lot, normal_risk, _ = gov.calculate_safe_lot_size(
        equity=6584.53,
        entry_price=3732.0,
        stop_loss=3722.0,
        action="BUY",
        symbol="XAUUSDc",
        account_currency="USC",
        regime8_mae_usd=120.0,
        current_atr=12.0,
    )
    assert 0.10 <= normal_lot <= 1.0
    assert 0.25 <= normal_lot <= 0.40
    assert normal_risk > 0.0

    # 3-loss stressed + normal vol (regime8_mae=120): 3.0% floor prevents loss-penalty collapse -> 0.18..0.22 lot
    stressed_norm_vol_lot, stressed_norm_risk, _ = gov.calculate_safe_lot_size(
        equity=6584.53,
        entry_price=3732.0,
        stop_loss=3722.0,
        action="BUY",
        symbol="XAUUSDc",
        account_currency="USC",
        regime8_mae_usd=120.0,
        current_atr=12.0,
        bayesian_win_rate=0.27,
        reward_risk_ratio=2.23,
        bayesian_edge_multiplier=0.50,
        memory_attenuation_factor=0.50,
        regime_risk_mult=0.74,
    )
    assert 0.18 <= stressed_norm_vol_lot <= 0.22
    assert stressed_norm_risk > 0.0

    # 3-loss stressed + high vol (regime8_mae=215): vol_dimmer=0.50 halves 3.0% floor to 1.5% -> 0.10..0.12 lot
    stressed_high_vol_lot, stressed_high_vol_risk, _ = gov.calculate_safe_lot_size(
        equity=6584.53,
        entry_price=3732.0,
        stop_loss=3722.0,
        action="BUY",
        symbol="XAUUSDc",
        account_currency="USC",
        regime8_mae_usd=215.0,
        current_atr=12.0,
        bayesian_win_rate=0.27,
        reward_risk_ratio=2.23,
        bayesian_edge_multiplier=0.50,
        memory_attenuation_factor=0.50,
        regime_risk_mult=0.74,
    )
    assert 0.10 <= stressed_high_vol_lot <= 0.12
    assert stressed_high_vol_risk > 0.0

    # Toxic $47 wide-SL spike with regime8_mae=215 (pure risk lot < 0.08) -> rejected (0.0)
    toxic_lot, toxic_risk, _ = gov.calculate_safe_lot_size(
        equity=6584.53,
        entry_price=3742.0,
        stop_loss=3789.0,
        action="SELL",
        symbol="XAUUSDc",
        account_currency="USC",
        regime8_mae_usd=215.0,
        current_atr=13.0,
    )
    assert toxic_lot == 0.0
    assert toxic_risk == 0.0

    # Verify 3-loss probation does not permanently deadlock Bayesian edge_multiplier to 0.0
    probation = BayesianDistributionState(
        alpha=1.66, beta=4.48, trade_count=3, win_count=0, loss_count=3
    )
    assert probation.edge_multiplier() == 0.50


def test_pipeline_fallback_never_executes_disabled_strategy(tmp_path: Path) -> None:
    """When active strategy is HOLD/rejected, pipeline fallback must never pick a disabled strategy."""
    from gold_trading_system.pipeline import GoldTradingSystem
    from gold_trading_system.strategies import TradeSignalCandidate
    from tests.test_gold_trading_system import _make_sample_snapshot

    cfg = SystemConfig(
        execution_mode=ExecutionMode.SIMULATION,
        workspace_root=str(tmp_path),
        custom_state_db_path=str(tmp_path / "sim.db"),
        disabled_strategies=["gold_vwap_convexity_champion_v1"],
        strategy_weights={"gold_institutional_order_flow_v1": 1.35},
    )
    system = GoldTradingSystem(cfg)
    snap = _make_sample_snapshot()
    system.data_engine.build_snapshot = lambda *a, **k: snap  # type: ignore
    system.scan_universe_opportunities = lambda *a, **k: []  # type: ignore

    hold_active = TradeSignalCandidate(
        strategy_id="gold_institutional_order_flow_v1", symbol="XAUUSDc", action="HOLD",
        entry_price=snap.bid, stop_loss=0.0, take_profit_1=0.0, take_profit_2=0.0,
        confidence=0.0, reward_risk_ratio=0.0, stop_distance_usd=0.0,
        atr_reference_usd=snap.m15_atr14, regime=snap.detected_regime,
    )
    disabled_cand = TradeSignalCandidate(
        strategy_id="gold_vwap_convexity_champion_v1", symbol="XAUUSDc", action="SELL",
        entry_price=snap.bid, stop_loss=snap.bid + 8.0, take_profit_1=snap.bid - 16.0,
        take_profit_2=snap.bid - 22.0, confidence=0.80, reward_risk_ratio=2.0,
        stop_distance_usd=8.0, atr_reference_usd=snap.m15_atr14, regime=snap.detected_regime,
    )
    system.coordinator.evaluate_all = lambda *_a, **_k: (hold_active, [hold_active, disabled_cand])  # type: ignore

    res = system.run_trading_cycle(prefer_live_data=False, run_ai_review=False, symbol="XAUUSDc")
    assert res["selected_candidate"]["strategy_id"] != "gold_vwap_convexity_champion_v1"
    assert res["final_approved"] is False
    assert res["executed_ticket"] == 0
