"""Configuration & transparent risk parameters for the Unified Gold Trading System.

All thresholds are explicit, auditable, and configurable via JSON or environment
variables. Supports `LIVE_UNLOCKED` for 100% autonomous MT5 execution as well as
`READ_ONLY_LIVE`, `DEMO_ONLY`, and `SIMULATION`.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional


def _parse_bool(value: Any) -> bool:
    """Parse booleans cleanly from bool, numeric, or string values."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("1", "true", "yes", "y", "on"):
            return True
        if s in ("0", "false", "no", "n", "off", ""):
            return False
        raise ValueError(f"Cannot parse boolean from string value {value!r}")
    return bool(value)


def _dedup_symbols(items: List[str]) -> List[str]:
    seen: set[str] = set()
    out: List[str] = []
    for item in items:
        s = str(item).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


class ExecutionMode(str, Enum):
    """Execution mode governing whether orders are sent to the live MT5 terminal."""

    SIMULATION = "simulation"
    # Connects to live MT5 in read-only mode and routes executions to SQLite Shadow Account:
    READ_ONLY_LIVE = "read_only_live"
    # Permits order placement ONLY if MT5 account trade_mode == ACCOUNT_TRADE_MODE_DEMO:
    DEMO_ONLY = "demo_only"
    # Full 100% autonomous live execution on MT5 with 10-stage risk governor & trailing lock:
    LIVE_UNLOCKED = "live_unlocked"


class BrokerCheckState(str, Enum):
    """Three-state broker reconciliation model (ported from forex-gold).

    A broker that could not be asked has NOT said no:
    - FOUND: Broker confirms open position/order exists -> adopt, never resend.
    - ABSENT: Reachable broker confirms no position/order exists -> safe to proceed.
    - UNKNOWN: Disconnected or API returned None -> BLOCK order placement.
    """

    FOUND = "found"
    ABSENT = "absent"
    UNKNOWN = "unknown"


@dataclass
class BrokerSymbolSpec:
    """Verified broker contract specification for multi-symbol trading on Exness Cent (`USC`)."""

    symbol: str = "XAUUSDc"
    fallback_symbols: List[str] = field(
        default_factory=lambda: ["XAUUSDc", "XAUUSDm", "XAUUSD", "GOLD"]
    )
    digits: int = 3
    point: float = 0.001
    contract_size: float = 1.0
    # On Exness Cent (`USC`), 1 lot = 1 oz = 100 USC per $1.00 move for Gold
    account_currency: str = "USC"
    value_per_dollar_move_per_lot: float = 100.0
    volume_min: float = 0.01
    volume_max: float = 200.0
    volume_step: float = 0.01
    filling_mode: int = 3
    swap_long_points: float = -516.5
    swap_short_points: float = 0.0
    swap_rollover_3days_weekday: int = 2  # Wednesday (0=Monday .. 2=Wednesday in Python)


def get_default_symbol_spec(symbol: str) -> BrokerSymbolSpec:
    """Return verified default broker specifications by symbol class for Exness (Cent and Standard/Trial)."""
    sym = symbol.upper()
    is_cent = sym.endswith("C")
    if "XAU" in sym or "GOLD" in sym:
        return BrokerSymbolSpec(
            symbol=symbol,
            fallback_symbols=_dedup_symbols([symbol, "XAUUSDc", "XAUUSDm", "XAUUSD", "GOLD"]),
            digits=3,
            point=0.001,
            contract_size=1.0 if is_cent else 100.0,
            account_currency="USC" if is_cent else "USD",
            value_per_dollar_move_per_lot=100.0,
            volume_min=0.01,
            volume_max=200.0,
            volume_step=0.01,
            swap_long_points=-516.5,
            swap_short_points=0.0,
        )
    elif "BTC" in sym:
        return BrokerSymbolSpec(
            symbol=symbol,
            fallback_symbols=_dedup_symbols([symbol, "BTCUSDm", "BTCUSDc", "BTCUSD"]),
            digits=2,
            point=0.01,
            contract_size=0.01 if is_cent else 1.0,
            account_currency="USC" if is_cent else "USD",
            value_per_dollar_move_per_lot=1.0,
            volume_min=0.01,
            volume_max=100.0 if is_cent else 200.0,
            volume_step=0.01,
            swap_long_points=-20.0,
            swap_short_points=-20.0,
        )
    elif "ETH" in sym:
        return BrokerSymbolSpec(
            symbol=symbol,
            fallback_symbols=_dedup_symbols([symbol, "ETHUSDm", "ETHUSDc", "ETHUSD"]),
            digits=2,
            point=0.01,
            contract_size=0.1 if is_cent else 1.0,
            account_currency="USC" if is_cent else "USD",
            value_per_dollar_move_per_lot=10.0 if is_cent else 1.0,
            volume_min=0.10 if is_cent else 0.01,
            volume_max=100.0,
            volume_step=0.01,
            swap_long_points=-10.0,
            swap_short_points=-10.0,
        )
    elif "JPY" in sym:
        return BrokerSymbolSpec(
            symbol=symbol,
            fallback_symbols=[symbol],
            digits=3,
            point=0.001,
            contract_size=1000.0 if is_cent else 100000.0,
            account_currency="USC" if is_cent else "USD",
            value_per_dollar_move_per_lot=1000.0 if is_cent else 100000.0,
            volume_min=0.01,
            volume_max=200.0,
            volume_step=0.01,
            swap_long_points=-15.0,
            swap_short_points=5.0,
        )
    else:
        # Standard Forex 5-digit pairs (EURUSDc/EURUSDm, GBPUSDc/GBPUSDm, etc.)
        return BrokerSymbolSpec(
            symbol=symbol,
            fallback_symbols=[symbol],
            digits=5,
            point=0.00001,
            contract_size=1000.0 if is_cent else 100000.0,
            account_currency="USC" if is_cent else "USD",
            value_per_dollar_move_per_lot=1000.0 if is_cent else 100000.0,
            volume_min=0.01,
            volume_max=200.0,
            volume_step=0.01,
            swap_long_points=-8.0,
            swap_short_points=2.0,
        )


def compute_effective_hard_max_lot(
    risk_cfg: Any, equity: float, broker_max_lot: float = 200.0
) -> float:
    """Compute effective max lot ceiling with optional equity-tiered scaling."""
    base_cap = max(0.01, float(getattr(risk_cfg, "hard_max_lot", 1.0) or 1.0))
    broker_cap = max(0.01, float(broker_max_lot or 200.0))
    if not bool(getattr(risk_cfg, "enable_equity_tiered_max_lot", False)):
        return min(base_cap, broker_cap)
    base_eq = max(
        100.0, float(getattr(risk_cfg, "equity_tier_base_currency", 6500.0) or 6500.0)
    )
    tier_cap = max(
        base_cap, float(getattr(risk_cfg, "equity_tier_max_lot_cap", 200.0) or 200.0)
    )
    eq_val = max(0.0, float(equity or 0.0))
    if eq_val <= base_eq:
        return min(base_cap, broker_cap)
    scaled = round((eq_val / base_eq) * base_cap, 2)
    return min(broker_cap, tier_cap, max(base_cap, scaled))


def compute_effective_max_total_open_lots(
    risk_cfg: Any, equity: float, broker_max_lot: float = 200.0
) -> float:
    """Compute effective portfolio open-volume ceiling with equity-tiered scaling."""
    base_total = float(getattr(risk_cfg, "max_total_open_lots", 0.0) or 0.0)
    if base_total <= 0.0:
        return 0.0
    if not bool(getattr(risk_cfg, "enable_equity_tiered_max_lot", False)):
        return base_total
    base_eq = max(
        100.0, float(getattr(risk_cfg, "equity_tier_base_currency", 6500.0) or 6500.0)
    )
    tier_cap = float(getattr(risk_cfg, "equity_tier_max_lot_cap", 200.0) or 200.0)
    broker_cap = max(0.01, float(broker_max_lot or 200.0))
    eq_val = max(0.0, float(equity or 0.0))
    if eq_val <= base_eq:
        return base_total
    scaled = round((eq_val / base_eq) * base_total, 2)
    return min(broker_cap * 2.0, tier_cap * 2.0, max(base_total, scaled))


def compute_effective_hard_max_risk_currency(risk_cfg: Any, equity: float) -> float:
    """Scale currency risk cap with equity when equity-tiered compounding is enabled."""
    base_risk_curr = max(1.0, float(getattr(risk_cfg, "hard_max_risk_currency", 50.0) or 50.0))
    if not bool(getattr(risk_cfg, "enable_equity_tiered_max_lot", False)):
        return base_risk_curr
    base_eq = max(
        100.0, float(getattr(risk_cfg, "equity_tier_base_currency", 6500.0) or 6500.0)
    )
    eq_val = max(0.0, float(equity or 0.0))
    if eq_val <= base_eq:
        return base_risk_curr
    return round(max(base_risk_curr, (eq_val / base_eq) * base_risk_curr), 2)


@dataclass
class RiskGovernorConfig:
    """Deterministic 10-Stage Risk Governor thresholds with dynamic agent sizing authority."""

    risk_per_trade_pct: float = 0.85
    # Maximum single-trade risk ceiling (% of equity) after Kelly / regime conviction boosts
    max_risk_per_trade_pct: float = 2.25
    # Relax rigid ceilings: allow Agent to dynamically scale lots up to free margin safety limit
    min_lot: float = 0.01
    equity_per_min_lot: float = 5.0
    hard_max_lot: float = 100.0  # Default class ceiling; overridden by system_config.json
    allow_agent_dynamic_lot: bool = True
    # Open-position-aware dynamic lot sizing (progressive slot tapering + open volume headroom + book risk scaling)
    enable_open_position_lot_scaling: bool = True
    open_position_taper_alpha: float = 0.42
    locked_position_tail_atr_usd: float = 1.20
    enable_nearest_lot_step_rounding: bool = False
    allow_profit_locked_pyramiding: bool = False
    max_free_margin_utilization_pct: float = 50.0  # Max 50% free margin per trade to prevent margin call
    hard_max_risk_currency: float = 50.0
    min_account_equity_for_live: float = 10.0
    max_daily_loss_pct: float = 5.0
    max_drawdown_pct: float = 12.0
    daily_profit_target_pct: float = 5.0
    max_consecutive_losses: int = 4
    loss_streak_cooldown_minutes: int = 180
    post_loss_cooldown_minutes: int = 0
    # Soft circuit breakers: never stand the book down. Cooldown / daily-loss / drawdown states
    # shrink the lot (floored at min_lot) instead of rejecting, and the daily profit lock is lifted.
    soft_circuit_breakers: bool = False
    # The post-loss cooldown is a self-expiring entry filter with measured edge (5000-bar XAUUSDc
    # A/B: PF 1.62 kept vs 1.23 throttled), so soft mode keeps it as a short pause by default.
    soft_keep_cooldown_hard: bool = True
    soft_cooldown_lot_factor: float = 0.5
    soft_daily_loss_lot_factor: float = 0.25
    soft_trailing_dd_lot_factor: float = 0.5
    soft_max_dd_lot_factor: float = 0.25
    # Book-risk floor (% of equity) so an exhausted daily budget still admits throttled entries.
    soft_min_budget_pct_of_equity: float = 1.0
    # Regime-conviction dynamic risk allocation: attenuate risk in choppy ranging regimes (0.72x)
    # and concentrate risk into dual-timeframe H4+M15 aligned trends (1.22x, hard-capped at 2.25%).
    enable_regime_conviction_sizing: bool = False
    ranging_regime_risk_mult: float = 0.72
    aligned_trend_risk_mult: float = 1.22
    # Institutional London/NY session conviction & anti-martingale loss-streak shield
    enable_session_conviction_sizing: bool = False
    prime_session_risk_mult: float = 1.18
    off_session_risk_mult: float = 0.68
    single_loss_streak_risk_mult: float = 1.0
    max_open_positions: int = 10  # Scaled up for multi-symbol diversification
    max_total_open_lots: float = 5.0
    # Aggregate worst-case loss across the whole book (positions + resting orders). Ten trades each
    # risking 0.85% added up to 8.95% of balance on 2026-10-21 without any single gate noticing.
    # 3.0% of balance, matching half of max_daily_loss_pct so one bad bar cannot spend the daily cap.
    daily_risk_pct_of_balance: float = 3.0
    max_controlled_dca_positions: int = 4
    max_spread_points: int = 500
    min_rr_ratio: float = 1.10
    min_stop_distance_usd: float = 0.50
    max_stop_atr_mult: float = 3.0
    max_signal_age_sec: int = 180
    # Block new Long positions near rollover (21:00-23:59 server time) especially on Wednesday
    # due to heavy negative swap_long (-516.5 points/day)
    enforce_swap_long_rollover_guard: bool = True
    rollover_blackout_start_hour: int = 23
    rollover_blackout_end_minute: int = 15
    # Macro Economic News Blackout & Pre-Event Caution Guard (CPI, NFP, FOMC, PCE, etc.)
    enable_macro_event_guard: bool = True
    macro_pre_event_blackout_minutes: int = 20
    macro_post_event_blackout_minutes: int = 15
    macro_caution_window_minutes: int = 60
    macro_caution_risk_mult: float = 0.50
    # Regime8 8-week trailing MAE threshold from orca/dca-bot empirical research ($88-$90)
    regime8_mae_danger_threshold_usd: float = 88.0
    # Live position guardian parameters (2-stage progressive profit lock)
    enable_live_position_guardian: bool = True
    # Breakout exit mode: "pure_tp_sl" (fixed Asian Box ratio TP 2.0x / SL 1.5x) or "trailing_tight"
    breakout_trail_mode: str = "pure_tp_sl"
    # Adaptive minimum lot risk threshold for Cent accounts
    allow_cent_min_lot_bypass: bool = True
    # Minimum ratio of `min_lot` required for pure risk-based lot before promoting up to `min_lot`.
    # 0.80 with min_lot=0.10 skips toxic wide-SL setups whose pure risk lot is < 0.08.
    min_lot_promotion_ratio: float = 0.0
    reflector_loss_streak_block_threshold: int = 3
    min_effective_risk_pct: float = 0.0
    # Strictly isolated: only manage system trades matching system magic_number
    adopt_orphan_manual_positions: bool = False
    stage1_trigger_r: float = 0.85
    stage1_lock_r: float = 0.45
    stage2_trigger_r: float = 1.35
    stage2_lock_r: float = 0.95
    trailing_atr_mult: float = 1.10
    # Dynamic Breakeven Stop & Partial Take Profit (1.0R / 1.5R)
    enable_dynamic_breakeven: bool = True
    breakeven_trigger_r: float = 1.0
    breakeven_offset_r: float = 0.05
    enable_partial_tp: bool = True
    partial_tp_trigger_r: float = 1.5
    partial_tp_ratio: float = 0.50
    # Dynamic volatility protection & circuit breaker thresholds
    enable_dynamic_volatility_scaling: bool = True
    baseline_atr_usd: float = 4.0
    max_volatility_surge_mult: float = 2.5
    # Price-normalized ATR volatility scaling & CPPI / House-Money geometric compounding controls
    enable_price_normalized_volatility_scaling: bool = False
    atr_reference_price: float = 2350.0
    enable_house_money_kelly: bool = False
    house_money_base_equity: float = 0.0
    house_money_max_risk_pct: float = 6.5
    enable_cppi_drawdown_taper: bool = False
    cppi_taper_start_pct: float = 10.0
    cppi_floor_dd_pct: float = 34.0
    cppi_min_risk_scale: float = 0.32
    # Equity-tiered hard max lot (keeps small base lots bounded while unlocking x10-x100 scaling)
    enable_equity_tiered_max_lot: bool = False
    equity_tier_base_currency: float = 6500.0
    equity_tier_max_lot_cap: float = 200.0
    # Single-Core-Risk & strict profit-locked pyramid controls
    max_unlocked_positions: int = 0
    min_pyramid_lock_r: float = 0.0
    h1_trailing_atr_mult: float = 2.4
    time_exit_m15_bars: int = 36
    h1_time_exit_m15_bars: int = 480
    max_spread_to_stop_ratio: float = 0.20
    max_volatility_expansion_ratio: float = 2.5
    intraday_trailing_drawdown_pct: float = 8.0
    max_slippage_points: int = 50
    # Multi-symbol portfolio correlation protection
    max_correlated_positions: int = 3
    # Market session & trading hours protection (blocks weekend & rollover orders)
    enforce_market_hours: bool = True
    # Automated pending order lifecycle management (TTL & distant auto-replace)
    pending_order_ttl_hours: float = 8.0
    auto_cancel_stale_pending_orders: bool = True
    stale_distant_pending_minutes: float = 30.0
    stale_distant_pending_max_gap_usd: float = 35.0
    # Entry cadence limits (balanced/aggressive presets scale daily slots across sessions)
    max_daily_entries: int = 2
    post_exit_cooldown_minutes: int = 120
    allow_midbar_entries: bool = False
    # Automatic fallback to Shadow Paper Ledger when live broker equity is below minimum
    fallback_to_shadow_on_low_equity: bool = True
    # Aggressiveness preset mode: "conservative", "balanced", "aggressive"
    preset_mode: str = "balanced"

    def apply_preset(self, mode: str) -> None:
        """Apply operational aggressiveness presets cleanly, resetting all preset-controlled fields."""
        m = mode.strip().lower()
        presets: Dict[str, Dict[str, Any]] = {
            "aggressive": {
                "preset_mode": "aggressive",
                "risk_per_trade_pct": 1.25,
                "daily_risk_pct_of_balance": 5.0,
                "min_rr_ratio": 1.00,
                "max_stop_atr_mult": 3.5,
                "max_volatility_surge_mult": 3.5,
                "baseline_atr_usd": 9.0,
                "regime8_mae_danger_threshold_usd": 145.0,
                "max_open_positions": 15,
                "pending_order_ttl_hours": 2.0,
                "stale_distant_pending_minutes": 15.0,
                "max_spread_points": 1000,
                "max_daily_entries": 8,
                "post_exit_cooldown_minutes": 15,
                "allow_midbar_entries": True,
            },
            "conservative": {
                "preset_mode": "conservative",
                "risk_per_trade_pct": 0.50,
                "daily_risk_pct_of_balance": 2.0,
                "min_rr_ratio": 1.25,
                "max_stop_atr_mult": 2.5,
                "max_volatility_surge_mult": 2.5,
                "baseline_atr_usd": 4.0,
                "regime8_mae_danger_threshold_usd": 88.0,
                "max_open_positions": 5,
                "pending_order_ttl_hours": 12.0,
                "stale_distant_pending_minutes": 30.0,
                "max_spread_points": 500,
                "max_daily_entries": 2,
                "post_exit_cooldown_minutes": 120,
                "allow_midbar_entries": False,
            },
            "balanced": {
                "preset_mode": "balanced",
                "risk_per_trade_pct": 0.85,
                "daily_risk_pct_of_balance": 3.0,
                "min_rr_ratio": 1.10,
                "max_stop_atr_mult": 3.0,
                "max_volatility_surge_mult": 2.5,
                "baseline_atr_usd": 4.0,
                "regime8_mae_danger_threshold_usd": 88.0,
                "max_open_positions": 10,
                "pending_order_ttl_hours": 8.0,
                "stale_distant_pending_minutes": 30.0,
                "max_spread_points": 500,
                "max_daily_entries": 4,
                "post_exit_cooldown_minutes": 60,
                "allow_midbar_entries": False,
            },
        }
        if m not in presets:
            raise ValueError(
                f"Unknown preset mode '{mode}'. Choose 'conservative', 'balanced', or 'aggressive'."
            )
        for attr, val in presets[m].items():
            setattr(self, attr, val)


@dataclass
class FCCAgentConfig:
    """Configuration for Local FCC Server (`:8082`) and Laya System-1 (`:8090`)."""

    fcc_base_url: str = "http://127.0.0.1:8082"
    fcc_api_key: str = "public"
    laya_base_url: str = "http://127.0.0.1:8090"
    laya_cloud_url: str = "https://api.laya.studio"
    laya_api_key: str = ""
    # 18s killed every lane on a realistic ~8.4k-char reviewer prompt (live probe 2026-10-21):
    # nemotron timed out at 18.0s, the one that answered took 12.7s. Timeout must sit above
    # the slowest answering lane, not above the fastest.
    request_timeout_sec: float = 40.0
    # Owner-mandated default lane; verified live on :8082 (HTTP 200).
    default_model: str = "anthropic/opencode_zen/deepseek-v4.1-flash-free"
    # Re-probed on an 8.4k-char payload 2026-10-21. beam-free and gemini-3.8-low return HTTP 200
    # with EMPTY content at that size, nemotron exceeds even 18s, glm-5.3 is 429. Only
    # flash-medium produced text, so it leads both lanes instead of hiding at the back.
    fast_analyst_models: List[str] = field(
        default_factory=lambda: [
            "anthropic/opencode_zen/deepseek-v4.1-flash-free",
            "anthropic/kilo/nvidia/nemotron-3.5-lightning:free",
            "anthropic/kilo/reflection/beam-free",
            "anthropic/kilo/nvidia/nemotron-3.5-super-vl:free",
            "anthropic/antigravity/gemini-3.8-flash-medium",
        ]
    )
    deep_reviewer_models: List[str] = field(
        default_factory=lambda: [
            "anthropic/opencode_zen/deepseek-v4.1-flash-free",
            "anthropic/kilo/reflection/beam-free",
            "anthropic/kilo/nvidia/nemotron-3.5-lightning:free",
            "anthropic/kilo/nvidia/nemotron-3.5-super-vl:free",
            "anthropic/antigravity/gemini-3.8-flash-high",
        ]
    )
    # Empirically broken/timeout lanes automatically excluded by default
    blacklisted_models: List[str] = field(
        default_factory=lambda: [
            "anthropic/antigravity/claude-sonnet-4-6",
            "anthropic/intern/deepseek-v4-flash-0731",
            "anthropic/zcode/glm-5.3-flash",
            "anthropic/opencode_zen/big-pickle",
            "anthropic/opencode_zen/glm-5.3-flash-free",
        ]
    )
    # Strictly forbid silent fallback to external paid APIs
    allow_external_paid_fallback: bool = False
    require_evidence_grounding: bool = True
    grounding_price_tolerance_usd: float = 2.50
    # Multi-agent debate settings (Bull Researcher vs Bear Skeptic vs Chief Arbitrator)
    enable_multi_agent_debate: bool = True
    debate_min_conviction_threshold: float = 0.60


@dataclass
class TradingViewBridgeConfig:
    """Configuration for TradingView Desktop & Local Alert/Webhook Bridge."""

    host: str = "127.0.0.1"
    port: int = 8788
    webhook_secret: str = "xauusd-local-bridge-2026"
    require_hmac_or_secret: bool = True
    desktop_app_package: str = "31178TradingViewInc.TradingView_3.4.1.0_x64__q4jpyh43s5mv6"
    optional_cdp_port: int = 9222
    smc_feed_path: str = ""
    smc_feed_max_age_sec: int = 900


@dataclass
class SystemConfig:
    """Top-level configuration for the Unified Gold Trading System."""

    workspace_root: str = field(
        default_factory=lambda: str(Path(__file__).resolve().parent.parent)
    )
    mt5_terminal_path: str = r"C:\Program Files\MetaTrader 5 - Pro\terminal64.exe"
    mt5_sandbox_path: str = r"C:\Users\khoa phan\orca\dca-bot\bt_sandbox"
    historical_npz_dir: str = r"C:\Users\khoa phan\orca\dca-bot\research_tracks\trackD\bars_cache"
    expected_account_login: int = 184131385
    expected_server: str = "Exness-MT5Real25"
    account_password: Optional[str] = None
    magic_number: int = 20261019
    order_deviation_points: int = 35
    default_lot_size: float = 0.01
    order_comment: Optional[str] = None
    execution_mode: ExecutionMode = ExecutionMode.LIVE_UNLOCKED
    shadow_initial_equity_usc: float = 1000.0
    active_symbols: List[str] = field(default_factory=lambda: ["XAUUSDc"])
    allowed_symbols: List[str] = field(default_factory=list)
    strict_symbol_lock: Optional[str] = None
    required_account_currency: Optional[str] = None
    symbol_spec: BrokerSymbolSpec = field(default_factory=BrokerSymbolSpec)
    symbol_specs: Dict[str, BrokerSymbolSpec] = field(default_factory=dict)
    risk: RiskGovernorConfig = field(default_factory=RiskGovernorConfig)
    fcc: FCCAgentConfig = field(default_factory=FCCAgentConfig)
    tradingview: TradingViewBridgeConfig = field(default_factory=TradingViewBridgeConfig)
    custom_state_db_path: Optional[str] = None
    disabled_strategies: List[str] = field(default_factory=list)
    strategy_weights: Dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if (
            self.active_symbols
            and self.symbol_spec.symbol == "XAUUSDc"
            and "XAUUSDc" not in self.active_symbols
            and (not self.allowed_symbols or "XAUUSDc" not in self.allowed_symbols)
        ):
            self.symbol_spec = get_default_symbol_spec(self.active_symbols[0])
            if self.required_account_currency:
                self.symbol_spec.account_currency = str(self.required_account_currency).strip().upper()
        if self.symbol_spec and self.symbol_spec.symbol:
            if self.symbol_spec.symbol not in self.symbol_specs:
                self.symbol_specs[self.symbol_spec.symbol] = self.symbol_spec
        for sym in _dedup_symbols(list(self.active_symbols) + list(self.allowed_symbols)):
            if sym not in self.symbol_specs:
                self.symbol_specs[sym] = get_default_symbol_spec(sym)

    def get_symbol_spec(self, symbol: str) -> BrokerSymbolSpec:
        """Resolve per-symbol BrokerSymbolSpec cleanly across multi-asset configs."""
        if not symbol or not str(symbol).strip():
            return self.symbol_spec
        sym = str(symbol).strip()
        if sym in self.symbol_specs:
            return self.symbol_specs[sym]
        sym_upper = sym.upper()
        for k, v in self.symbol_specs.items():
            if str(k).strip().upper() == sym_upper:
                return v
        if self.symbol_spec and self.symbol_spec.symbol.strip().upper() == sym_upper:
            return self.symbol_spec
        spec = get_default_symbol_spec(sym)
        self.symbol_specs[sym] = spec
        return spec

    def get_account_state_path(self, filename: str) -> Path:
        """Return an account-scoped state file path under `<workspace_root>/data/`."""
        raw_path = Path(filename)
        if raw_path.is_absolute():
            parent_dir = raw_path.parent
        elif raw_path.parent == Path("."):
            parent_dir = Path(self.workspace_root) / "data"
        else:
            parent_dir = Path(self.workspace_root) / raw_path.parent

        login = int(self.expected_account_login or 0)
        if login:
            login_str = str(login)
            if raw_path.stem.endswith(f"_{login_str}"):
                out_name = raw_path.name
            else:
                out_name = f"{raw_path.stem}_{login_str}{raw_path.suffix}"
        else:
            out_name = raw_path.name

        target = parent_dir / out_name
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    @property
    def state_db_path(self) -> Path:
        if self.custom_state_db_path:
            p = Path(self.custom_state_db_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            return p
        db_name = (
            f"gold_trading_state_{self.expected_account_login}.db"
            if self.expected_account_login
            else "gold_trading_state.db"
        )
        p = Path(self.workspace_root) / "data" / db_name
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def to_dict(self) -> Dict:
        data = asdict(self)
        data["execution_mode"] = self.execution_mode.value
        return data

    def save_json(self, path: str | Path) -> None:
        import tempfile

        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(self.to_dict(), indent=2)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=f".{target.stem}_", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                if os.path.exists(tmp_name):
                    os.remove(tmp_name)
            except OSError:
                pass
            raise

    @classmethod
    def from_env_or_file(cls, config_path: Optional[str | Path] = None) -> "SystemConfig":
        cfg = cls()
        default_cfg_file = Path(cfg.workspace_root) / "config" / "system_config.json"
        chosen_path = Path(config_path) if config_path else default_cfg_file
        raw_risk_keys: set[str] = set()
        if chosen_path.exists():
            raw = json.loads(chosen_path.read_text(encoding="utf-8"))
            if "workspace_root" in raw and str(raw["workspace_root"]).strip():
                cfg.workspace_root = str(raw["workspace_root"]).strip()
            if "expected_account_login" in raw:
                cfg.expected_account_login = int(raw["expected_account_login"] or 0)
            if "expected_server" in raw:
                cfg.expected_server = str(raw["expected_server"]).strip()
            if "account_password" in raw and raw["account_password"] is not None:
                cfg.account_password = str(raw["account_password"])
            if "magic_number" in raw:
                cfg.magic_number = int(raw["magic_number"])
            if "order_deviation_points" in raw:
                cfg.order_deviation_points = int(raw["order_deviation_points"])
            if "default_lot_size" in raw:
                cfg.default_lot_size = float(raw["default_lot_size"])
            if "order_comment" in raw and raw["order_comment"] is not None:
                cfg.order_comment = str(raw["order_comment"]).strip()
            if "historical_npz_dir" in raw and str(raw["historical_npz_dir"]).strip():
                cfg.historical_npz_dir = str(raw["historical_npz_dir"]).strip()
            if "mt5_sandbox_path" in raw and str(raw["mt5_sandbox_path"]).strip():
                cfg.mt5_sandbox_path = str(raw["mt5_sandbox_path"]).strip()
            if "execution_mode" in raw:
                cfg.execution_mode = ExecutionMode(raw["execution_mode"])
            if "shadow_initial_equity_usc" in raw:
                cfg.shadow_initial_equity_usc = float(raw["shadow_initial_equity_usc"])
            if "active_symbols" in raw and isinstance(raw["active_symbols"], list):
                cfg.active_symbols = [str(s).strip() for s in raw["active_symbols"] if str(s).strip()]
            if "allowed_symbols" in raw and isinstance(raw["allowed_symbols"], list):
                cfg.allowed_symbols = [str(s).strip() for s in raw["allowed_symbols"] if str(s).strip()]
            if "strict_symbol_lock" in raw and raw["strict_symbol_lock"] is not None and str(raw["strict_symbol_lock"]).strip():
                cfg.strict_symbol_lock = str(raw["strict_symbol_lock"]).strip()
            if "required_account_currency" in raw and raw["required_account_currency"] is not None and str(raw["required_account_currency"]).strip():
                cfg.required_account_currency = str(raw["required_account_currency"]).strip().upper()
            if "preset_mode" in raw:
                cfg.risk.apply_preset(str(raw["preset_mode"]))
            if "risk" in raw and isinstance(raw["risk"], dict):
                raw_risk_keys = set(raw["risk"].keys())
                if "preset_mode" in raw["risk"] and "preset_mode" not in raw:
                    cfg.risk.apply_preset(str(raw["risk"]["preset_mode"]))
                for k, v in raw["risk"].items():
                    if k == "preset_mode":
                        continue
                    if hasattr(cfg.risk, k) and not callable(getattr(cfg.risk, k)):
                        setattr(cfg.risk, k, v)
            if "custom_state_db_path" in raw and raw["custom_state_db_path"] is not None and str(raw["custom_state_db_path"]).strip():
                cfg.custom_state_db_path = str(raw["custom_state_db_path"]).strip()
            if "mt5_terminal_path" in raw and str(raw["mt5_terminal_path"]).strip():
                cfg.mt5_terminal_path = str(raw["mt5_terminal_path"]).strip()
            if "tradingview" in raw and isinstance(raw["tradingview"], dict):
                tv = raw["tradingview"]
                if "host" in tv:
                    cfg.tradingview.host = str(tv["host"]).strip()
                if "port" in tv:
                    cfg.tradingview.port = int(tv["port"])
                if "webhook_secret" in tv:
                    cfg.tradingview.webhook_secret = str(tv["webhook_secret"])
                if "require_hmac_or_secret" in tv:
                    cfg.tradingview.require_hmac_or_secret = _parse_bool(tv["require_hmac_or_secret"])
                if "desktop_app_package" in tv and str(tv["desktop_app_package"]).strip():
                    cfg.tradingview.desktop_app_package = str(tv["desktop_app_package"]).strip()
                if "optional_cdp_port" in tv:
                    cfg.tradingview.optional_cdp_port = int(tv["optional_cdp_port"])
            if "fcc" in raw and isinstance(raw["fcc"], dict):
                fcc_raw = raw["fcc"]
                urls_raw = fcc_raw.get("urls") if isinstance(fcc_raw.get("urls"), dict) else {}
                fcc_url = (
                    fcc_raw.get("fcc_base_url")
                    or fcc_raw.get("base_url")
                    or fcc_raw.get("fcc_url")
                    or urls_raw.get("fcc")
                    or urls_raw.get("fcc_base_url")
                )
                if fcc_url:
                    cfg.fcc.fcc_base_url = str(fcc_url).strip()
                laya_url = (
                    fcc_raw.get("laya_base_url")
                    or fcc_raw.get("laya_url")
                    or urls_raw.get("laya")
                    or urls_raw.get("laya_base_url")
                )
                if laya_url:
                    cfg.fcc.laya_base_url = str(laya_url).strip()
                api_key = fcc_raw.get("fcc_api_key") if "fcc_api_key" in fcc_raw else fcc_raw.get("api_key")
                if api_key is not None:
                    cfg.fcc.fcc_api_key = str(api_key)
                timeout_val = (
                    fcc_raw.get("request_timeout_sec")
                    or fcc_raw.get("timeout_seconds")
                    or fcc_raw.get("timeout_sec")
                    or fcc_raw.get("timeout")
                )
                if timeout_val is not None:
                    cfg.fcc.request_timeout_sec = float(timeout_val)
                if isinstance(fcc_raw.get("fast_analyst_models"), list):
                    cfg.fcc.fast_analyst_models = [str(m).strip() for m in fcc_raw["fast_analyst_models"] if str(m).strip()]
                if isinstance(fcc_raw.get("deep_reviewer_models"), list):
                    cfg.fcc.deep_reviewer_models = [str(m).strip() for m in fcc_raw["deep_reviewer_models"] if str(m).strip()]
                bl = fcc_raw.get("blacklisted_models") if "blacklisted_models" in fcc_raw else fcc_raw.get("blacklist")
                if isinstance(bl, list):
                    cfg.fcc.blacklisted_models = [str(m).strip() for m in bl if str(m).strip()]
                if "allow_external_paid_fallback" in fcc_raw:
                    cfg.fcc.allow_external_paid_fallback = _parse_bool(fcc_raw["allow_external_paid_fallback"])
                if "require_evidence_grounding" in fcc_raw:
                    cfg.fcc.require_evidence_grounding = _parse_bool(fcc_raw["require_evidence_grounding"])
                if "grounding_price_tolerance_usd" in fcc_raw:
                    cfg.fcc.grounding_price_tolerance_usd = float(fcc_raw["grounding_price_tolerance_usd"])
                if "enable_multi_agent_debate" in fcc_raw:
                    cfg.fcc.enable_multi_agent_debate = _parse_bool(fcc_raw["enable_multi_agent_debate"])
                if "debate_min_conviction_threshold" in fcc_raw:
                    cfg.fcc.debate_min_conviction_threshold = float(fcc_raw["debate_min_conviction_threshold"])
            if "symbol_specs" in raw and isinstance(raw["symbol_specs"], dict):
                spec_fields = set(BrokerSymbolSpec.__dataclass_fields__.keys())
                for sym_key, spec_val in raw["symbol_specs"].items():
                    if isinstance(spec_val, dict):
                        filtered = {k: v for k, v in spec_val.items() if k in spec_fields}
                        if "symbol" not in filtered:
                            filtered["symbol"] = str(sym_key)
                        cfg.symbol_specs[str(sym_key)] = BrokerSymbolSpec(**filtered)
            if "symbol_spec" in raw and isinstance(raw["symbol_spec"], dict):
                spec_fields = set(BrokerSymbolSpec.__dataclass_fields__.keys())
                filtered = {k: v for k, v in raw["symbol_spec"].items() if k in spec_fields}
                if filtered:
                    cfg.symbol_spec = BrokerSymbolSpec(**filtered)
                    cfg.symbol_specs.setdefault(cfg.symbol_spec.symbol, cfg.symbol_spec)
            if "disabled_strategies" in raw and isinstance(raw["disabled_strategies"], list):
                cfg.disabled_strategies = [str(s).strip() for s in raw["disabled_strategies"]]
            if "strategy_weights" in raw and isinstance(raw["strategy_weights"], dict):
                cfg.strategy_weights = {str(k).strip(): float(v) for k, v in raw["strategy_weights"].items()}

        env_ws = os.getenv("GOLD_WORKSPACE_ROOT")
        if env_ws and env_ws.strip():
            cfg.workspace_root = env_ws.strip()
        env_state_db = os.getenv("GOLD_STATE_DB_PATH")
        if env_state_db:
            cfg.custom_state_db_path = env_state_db.strip()
        env_terminal = os.getenv("GOLD_MT5_TERMINAL_PATH")
        if env_terminal:
            cfg.mt5_terminal_path = env_terminal.strip()
        env_sandbox = os.getenv("GOLD_MT5_SANDBOX_PATH")
        if env_sandbox and env_sandbox.strip():
            cfg.mt5_sandbox_path = env_sandbox.strip()
        env_npz_dir = os.getenv("GOLD_HISTORICAL_NPZ_DIR")
        if env_npz_dir and env_npz_dir.strip():
            cfg.historical_npz_dir = env_npz_dir.strip()
        env_dev_pts = os.getenv("GOLD_ORDER_DEVIATION_POINTS")
        if env_dev_pts and env_dev_pts.strip():
            cfg.order_deviation_points = int(env_dev_pts.strip())
        env_def_lot = os.getenv("GOLD_DEFAULT_LOT_SIZE")
        if env_def_lot and env_def_lot.strip():
            cfg.default_lot_size = float(env_def_lot.strip())
        env_webhook_port = os.getenv("GOLD_WEBHOOK_PORT")
        if env_webhook_port:
            cfg.tradingview.port = int(env_webhook_port.strip())
        env_webhook_secret = os.getenv("GOLD_WEBHOOK_SECRET")
        if env_webhook_secret is not None and env_webhook_secret != "":
            cfg.tradingview.webhook_secret = env_webhook_secret
        env_tv_req = os.getenv("GOLD_TV_REQUIRE_SECRET")
        if env_tv_req is not None and env_tv_req.strip():
            cfg.tradingview.require_hmac_or_secret = _parse_bool(env_tv_req)
        env_fcc_url = os.getenv("GOLD_FCC_BASE_URL")
        if env_fcc_url and env_fcc_url.strip():
            cfg.fcc.fcc_base_url = env_fcc_url.strip()
        env_fcc_key = os.getenv("GOLD_FCC_API_KEY")
        if env_fcc_key is not None and env_fcc_key != "":
            cfg.fcc.fcc_api_key = env_fcc_key
        env_laya_url = os.getenv("GOLD_LAYA_BASE_URL")
        if env_laya_url and env_laya_url.strip():
            cfg.fcc.laya_base_url = env_laya_url.strip()
        env_laya_key = os.getenv("GOLD_LAYA_API_KEY") or os.getenv("LAYA_API_KEY")
        if env_laya_key and env_laya_key.strip():
            cfg.fcc.laya_api_key = env_laya_key.strip()
        env_fcc_timeout = os.getenv("GOLD_FCC_TIMEOUT_SEC")
        if env_fcc_timeout and env_fcc_timeout.strip():
            cfg.fcc.request_timeout_sec = float(env_fcc_timeout.strip())
        env_login = os.getenv("GOLD_ACCOUNT_LOGIN")
        if env_login:
            cfg.expected_account_login = int(env_login)
        env_server = os.getenv("GOLD_ACCOUNT_SERVER")
        if env_server:
            cfg.expected_server = str(env_server).strip()
        env_pwd = os.getenv("GOLD_ACCOUNT_PASSWORD")
        if env_pwd:
            cfg.account_password = str(env_pwd)
        env_magic = os.getenv("GOLD_MAGIC_NUMBER")
        if env_magic:
            cfg.magic_number = int(env_magic)
        env_mode = os.getenv("GOLD_EXECUTION_MODE")
        if env_mode:
            cfg.execution_mode = ExecutionMode(env_mode)
        env_symbols = os.getenv("GOLD_ACTIVE_SYMBOLS")
        if env_symbols:
            cfg.active_symbols = [s.strip() for s in env_symbols.split(",") if s.strip()]
        env_preset = os.getenv("GOLD_RISK_PRESET")
        if env_preset:
            cfg.risk.apply_preset(env_preset)
        env_strict_sym = os.getenv("GOLD_STRICT_SYMBOL_LOCK")
        if env_strict_sym and env_strict_sym.strip():
            cfg.strict_symbol_lock = env_strict_sym.strip()
        env_req_ccy = os.getenv("GOLD_REQUIRED_ACCOUNT_CURRENCY")
        if env_req_ccy and env_req_ccy.strip():
            cfg.required_account_currency = env_req_ccy.strip().upper()
        if cfg.strict_symbol_lock:
            cfg.active_symbols = [cfg.strict_symbol_lock]
            cfg.allowed_symbols = [cfg.strict_symbol_lock]
        elif cfg.allowed_symbols:
            cfg.active_symbols = [s for s in cfg.active_symbols if s in cfg.allowed_symbols] or list(cfg.allowed_symbols)
        for sym in _dedup_symbols(list(cfg.active_symbols) + list(cfg.allowed_symbols)):
            if sym not in cfg.symbol_specs:
                cfg.symbol_specs[sym] = get_default_symbol_spec(sym)
        if cfg.active_symbols:
            primary = cfg.active_symbols[0]
            cfg.symbol_spec = cfg.get_symbol_spec(primary)
            cfg.symbol_specs[primary] = cfg.symbol_spec
        if cfg.required_account_currency == "USD":
            if "hard_max_risk_currency" not in raw_risk_keys:
                cfg.risk.hard_max_risk_currency = max(cfg.risk.hard_max_risk_currency, 500.0)
            if "allow_cent_min_lot_bypass" not in raw_risk_keys:
                cfg.risk.allow_cent_min_lot_bypass = False
            if "equity_per_min_lot" not in raw_risk_keys:
                cfg.risk.equity_per_min_lot = max(cfg.risk.equity_per_min_lot, 20.0)
        return cfg
