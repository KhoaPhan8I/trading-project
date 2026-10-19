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
from typing import Dict, List, Optional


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
    """Verified broker contract specification for Gold on Exness-MT5Real25 (`XAUUSDc`)."""

    symbol: str = "XAUUSDc"
    fallback_symbols: List[str] = field(
        default_factory=lambda: ["XAUUSDc", "XAUUSDm", "XAUUSD", "GOLD"]
    )
    digits: int = 3
    point: float = 0.001
    contract_size: float = 1.0
    # On Exness Cent (`USC`), 1 lot = 1 oz = 100 USC per $1.00 move (0.01 lot = 1.0 USC / $1 move)
    account_currency: str = "USC"
    value_per_dollar_move_per_lot: float = 100.0
    volume_min: float = 0.01
    volume_max: float = 200.0
    volume_step: float = 0.01
    filling_mode: int = 3
    swap_long_points: float = -516.5
    swap_short_points: float = 0.0
    swap_rollover_3days_weekday: int = 2  # Wednesday (0=Monday .. 2=Wednesday in Python)


@dataclass
class RiskGovernorConfig:
    """Deterministic 10-Stage Risk Governor thresholds for XAUUSD."""

    risk_per_trade_pct: float = 0.85
    # Hard ceiling: max 0.01 lot per 10.0 USC/USD of equity (prevents over-leverage wipeout)
    equity_per_min_lot: float = 10.0
    hard_max_lot: float = 0.15
    hard_max_risk_currency: float = 20.0
    min_account_equity_for_live: float = 20.0
    max_daily_loss_pct: float = 3.0
    max_drawdown_pct: float = 8.0
    daily_profit_target_pct: float = 2.5
    max_consecutive_losses: int = 3
    loss_streak_cooldown_minutes: int = 120
    max_open_positions: int = 2
    max_total_open_lots: float = 0.30
    max_controlled_dca_positions: int = 4
    max_spread_points: int = 350  # 350 points = $0.35 on 3-digit XAUUSDc
    min_rr_ratio: float = 1.15
    min_stop_distance_usd: float = 1.50
    max_stop_atr_mult: float = 2.50
    max_signal_age_sec: int = 180
    # Block new Long positions near rollover (21:00-23:59 server time) especially on Wednesday
    # due to heavy negative swap_long (-516.5 points/day)
    enforce_swap_long_rollover_guard: bool = True
    rollover_blackout_start_hour: int = 23
    rollover_blackout_end_minute: int = 15
    # Regime8 8-week trailing MAE threshold from orca/dca-bot empirical research ($88-$90)
    regime8_mae_danger_threshold_usd: float = 88.0
    # Live position guardian parameters (2-stage progressive profit lock)
    enable_live_position_guardian: bool = True
    adopt_orphan_manual_positions: bool = True
    stage1_trigger_r: float = 0.85
    stage1_lock_r: float = 0.45
    stage2_trigger_r: float = 1.35
    stage2_lock_r: float = 0.95
    trailing_atr_mult: float = 1.10


@dataclass
class FCCAgentConfig:
    """Configuration for Local FCC Server (`:8082`) and Laya System-1 (`:8090`)."""

    fcc_base_url: str = "http://127.0.0.1:8082"
    fcc_api_key: str = "public"
    laya_base_url: str = "http://127.0.0.1:8090"
    request_timeout_sec: float = 18.0
    # Empirically verified fast & deep model lanes on FCC v7.0.0 (2026-10-19)
    fast_analyst_models: List[str] = field(
        default_factory=lambda: [
            "anthropic/antigravity/claude-sonnet-4-6",
            "anthropic/antigravity/gemini-3.8-flash-low",
            "anthropic/opencode_zen/big-pickle",
            "anthropic/intern/glm-5.3",
        ]
    )
    deep_reviewer_models: List[str] = field(
        default_factory=lambda: [
            "anthropic/antigravity/claude-sonnet-4-6",
            "anthropic/opencode_zen/big-pickle",
            "anthropic/intern/glm-5.3",
        ]
    )
    # Empirically broken/timeout lanes automatically excluded by default
    blacklisted_models: List[str] = field(
        default_factory=lambda: [
            "anthropic/intern/deepseek-v4-flash-0731",
            "anthropic/zcode/glm-5.3-flash",
        ]
    )
    # Strictly forbid silent fallback to external paid APIs
    allow_external_paid_fallback: bool = False
    require_evidence_grounding: bool = True
    grounding_price_tolerance_usd: float = 2.50


@dataclass
class TradingViewBridgeConfig:
    """Configuration for TradingView Desktop & Local Alert/Webhook Bridge."""

    host: str = "127.0.0.1"
    port: int = 8788
    webhook_secret: str = "xauusd-local-bridge-2026"
    require_hmac_or_secret: bool = True
    desktop_app_package: str = "31178TradingViewInc.TradingView_3.4.1.0_x64__q4jpyh43s5mv6"
    optional_cdp_port: int = 9222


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
    magic_number: int = 20261019
    order_deviation_points: int = 35
    execution_mode: ExecutionMode = ExecutionMode.LIVE_UNLOCKED
    shadow_initial_equity_usc: float = 1000.0
    symbol_spec: BrokerSymbolSpec = field(default_factory=BrokerSymbolSpec)
    risk: RiskGovernorConfig = field(default_factory=RiskGovernorConfig)
    fcc: FCCAgentConfig = field(default_factory=FCCAgentConfig)
    tradingview: TradingViewBridgeConfig = field(default_factory=TradingViewBridgeConfig)

    @property
    def state_db_path(self) -> Path:
        p = Path(self.workspace_root) / "data" / "gold_trading_state.db"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def to_dict(self) -> Dict:
        data = asdict(self)
        data["execution_mode"] = self.execution_mode.value
        return data

    def save_json(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def from_env_or_file(cls, config_path: Optional[str | Path] = None) -> "SystemConfig":
        cfg = cls()
        default_cfg_file = Path(cfg.workspace_root) / "config" / "system_config.json"
        chosen_path = Path(config_path) if config_path else default_cfg_file
        if chosen_path.exists():
            raw = json.loads(chosen_path.read_text(encoding="utf-8"))
            if "execution_mode" in raw:
                cfg.execution_mode = ExecutionMode(raw["execution_mode"])
            if "shadow_initial_equity_usc" in raw:
                cfg.shadow_initial_equity_usc = float(raw["shadow_initial_equity_usc"])
        env_mode = os.getenv("GOLD_EXECUTION_MODE")
        if env_mode:
            cfg.execution_mode = ExecutionMode(env_mode)
        return cfg
