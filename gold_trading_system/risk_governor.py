"""10-Stage Deterministic Gold Risk Governor (`risk_governor.py`).

Synthesizes battle-tested risk protections from:
- `forex-gold/backend/src/services/risk/governor.py` (Fail-closed pause gate, R:R floor,
  max ATR stop width, daily profit target lock, loss-streak cooldown, 3-state broker check)
- `orca/dca-bot` (`184131385` post-mortem: mandatory hard SL, max `0.01 lot / $10` equity ceiling,
  `regime8` 8-week trailing MAE dimmer)
- `Exness-MT5Real25` empirical audit (`order_calc_profit` safe sizing when `trade_tick_value == 0.0`,
  `swap_long = -516.5` Wednesday 3x rollover guard).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Set, Tuple

from gold_trading_system.config import (
    BrokerCheckState,
    ExecutionMode,
    RiskGovernorConfig,
    compute_effective_hard_max_lot,
    compute_effective_hard_max_risk_currency,
    compute_effective_max_total_open_lots,
)
from gold_trading_system.data_engine import M15_HISTORY_BARS, MultiTimeframeGoldSnapshot
from gold_trading_system.market_ontology import market_ontology_registry
from gold_trading_system.mt5_bridge import AccountSnapshot, MT5GoldBridge
from gold_trading_system.strategies import TradeSignalCandidate


def loss_streak_pause_end(
    loss_times_oldest_first: Sequence[datetime],
    limit: int = 3,
    pause_seconds: int = 16 * 15 * 60,
) -> Optional[datetime]:
    """Pause end after each group of `limit` losses, matching the backtest's 16-bar reset.

    The returned time is the end of the latest completed group. A caller blocks
    only while `now` is still before that time. Two losses do not pause.
    """
    count = 0
    pause_end: Optional[datetime] = None
    for raw in loss_times_oldest_first:
        ts = raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
        ts = ts.astimezone(timezone.utc)
        count += 1
        if count >= limit:
            pause_end = ts + timedelta(seconds=pause_seconds)
            count = 0
    return pause_end


def account_equity_peak(equity: float, daily_realized_pnl: float, broker_balance: float) -> float:
    """Highest account mark the live drawdown gate can see.

    Current equity hides an open loss. Broker balance is the flat mark, and
    subtracting today's realized result restores the level before that result.
    """
    equity = float(equity)
    return max(equity, equity - float(daily_realized_pnl), float(broker_balance))


@dataclass
class PortfolioRiskState:
    """Mutable session/daily risk state tracked across executions."""

    daily_realized_pnl_currency: float = 0.0
    peak_equity_currency: float = 1000.0
    current_equity_currency: float = 1000.0
    initial_equity_currency: float = 0.0
    consecutive_losses: int = 0
    cooldown_until_ts: float = 0.0
    manual_halt_reason: str = ""
    seen_signal_ids: Set[str] = field(default_factory=set)
    open_shadow_positions: int = 0
    open_directions: Set[str] = field(default_factory=set)
    open_directions_by_symbol: Dict[str, Set[str]] = field(default_factory=dict)


@dataclass
class RiskGateDecision:
    """Detailed audit verdict from the 10-Stage Risk Governor."""

    approved: bool
    target_execution_venue: str  # "SHADOW_PAPER", "MT5_DEMO", "MT5_LIVE", or "BLOCKED"
    approved_lot: float
    risk_amount_currency: float
    risk_pct_of_equity: float
    reward_risk_ratio: float
    regime8_dimmer_factor: float
    passed_gates: List[str] = field(default_factory=list)
    rejected_reasons: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict:
        return asdict(self)


def bar_open_block(now: datetime) -> str:
    """Backtest fills at the M15 open. A later tick in the same bar is a different trade."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    seconds_into_bar = (now.minute % 15) * 60 + now.second
    if seconds_into_bar >= 120:
        return "G_PACE: Entry is past the M15 open. The tested fill is the bar open."
    return ""


def evaluate_entry_pace(
    entries_today: int,
    seconds_since_exit: Optional[float],
    magic_position_open: bool,
    max_entries_today: int = 2,
    min_cooldown_seconds: float = 8 * 15 * 60,
) -> str:
    """Configurable entry cadence gate matching backtest or multi-session demo parameters."""
    if magic_position_open:
        return "G_PACE: A system position is already open."
    if entries_today >= max(1, int(max_entries_today)):
        return f"G_PACE: Daily system entry limit reached ({entries_today}/{max_entries_today})."
    if seconds_since_exit is not None and seconds_since_exit < max(0.0, float(min_cooldown_seconds)):
        return f"G_PACE: Last system exit is inside cooldown ({int(seconds_since_exit)}s < {int(min_cooldown_seconds)}s)."
    return ""


def entry_pace_block(
    entries_today: int,
    seconds_since_exit: Optional[float],
    magic_position_open: bool,
) -> str:
    """Match the backtest: one open system position, two entries a day, eight M15 bars after an exit."""
    if magic_position_open:
        return "G_PACE: A system position is already open."
    if entries_today >= 2:
        return "G_PACE: Two system entries already taken today."
    if seconds_since_exit is not None and seconds_since_exit < 8 * 15 * 60:
        return "G_PACE: Last system exit is inside the eight-bar cooldown."
    return ""


class GoldRiskGovernor:
    """Fail-closed 10-Stage Risk Governor for XAUUSD."""

    def __init__(
        self,
        config: RiskGovernorConfig,
        bridge: MT5GoldBridge,
        trade_reflector: Optional[Any] = None,
        macro_calendar: Optional[Any] = None,
    ) -> None:
        self.config = config
        self.bridge = bridge
        self.trade_reflector = trade_reflector
        self.macro_calendar = macro_calendar

    def set_trade_reflector(self, trade_reflector: Any) -> None:
        """Attach or update TradeReflector instance for post-mortem memory gating."""
        self.trade_reflector = trade_reflector

    def set_macro_calendar(self, macro_calendar: Any) -> None:
        """Attach or update MacroCalendarGuard instance for Tier-1 USD event gating."""
        self.macro_calendar = macro_calendar

    def _book_risk_currency(self, account: AccountSnapshot) -> Tuple[float, int]:
        """Sum of worst-case loss to the stop for open positions and resting orders.

        Strictly isolated to the bot's own `magic_number` (`open_positions` /
        `pending_orders`) unless `adopt_orphan_manual_positions` is explicitly True.
        For unstopped open positions (`sl <= 0`), estimates a conservative synthetic stop
        so naked exposure is never silently counted as zero risk.
        """
        exp = self.analyze_open_book_exposure(account)
        return exp["open_book_risk_currency"], exp["risk_bearing_items_count"]

    def analyze_open_book_exposure(
        self, account: AccountSnapshot, include_external: Optional[bool] = None
    ) -> Dict[str, Any]:
        """Analyze active positions and resting orders for lot sizing and risk caps.

        Strictly isolates the bot's own `magic_number` book (`open_positions` /
        `pending_orders`) by default; only includes manual or other-EA positions
        when `include_external=True` or `adopt_orphan_manual_positions=True`.
        """
        use_external = (
            bool(getattr(self.config, "adopt_orphan_manual_positions", False))
            if include_external is None
            else bool(include_external)
        )
        sys_magic = getattr(getattr(self.bridge, "config", None), "magic_number", None)

        if use_external:
            pos_rows = list(
                getattr(account, "account_open_positions", None)
                or getattr(account, "open_positions", [])
                or []
            )
            ord_rows = list(
                getattr(account, "account_pending_orders", None)
                or getattr(account, "pending_orders", [])
                or []
            )
        else:
            raw_pos = list(getattr(account, "open_positions", []) or [])
            raw_ord = list(getattr(account, "pending_orders", []) or [])
            pos_rows = [
                r
                for r in raw_pos
                if isinstance(r, dict)
                and (sys_magic is None or r.get("magic") is None or int(r["magic"]) == int(sys_magic))
            ]
            ord_rows = [
                r
                for r in raw_ord
                if isinstance(r, dict)
                and (sys_magic is None or r.get("magic") is None or int(r["magic"]) == int(sys_magic))
            ]

        unlocked_positions = 0
        locked_positions = 0
        pending_count = 0
        open_positions_lots = 0.0
        pending_orders_lots = 0.0
        total_risk = 0.0
        risk_bearing_count = 0
        tail_atr_usd = max(0.0, float(getattr(self.config, "locked_position_tail_atr_usd", 1.20) or 0.0))

        for row in pos_rows:
            if not isinstance(row, dict):
                continue
            sym = row.get("symbol")
            direction = str(row.get("direction", "")).upper()
            try:
                entry = float(row.get("price_open", 0.0) or 0.0)
                stop = float(row.get("sl", 0.0) or 0.0)
                volume = float(row.get("volume", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if not sym or direction not in ("BUY", "SELL") or entry <= 0 or volume <= 0:
                continue

            open_positions_lots += volume
            has_real_stop = stop > 0.0
            eval_stop = stop
            if not has_real_stop:
                sym_up = str(sym).upper()
                if any(k in sym_up for k in ("BTC", "ETH", "SOL", "XRP")):
                    est_dist = max(entry * 0.03, 500.0)
                elif "XAU" in sym_up or "GOLD" in sym_up:
                    est_dist = max(entry * 0.015, 25.0)
                else:
                    est_dist = max(entry * 0.01, 0.005)
                eval_stop = entry - est_dist if direction == "BUY" else entry + est_dist

            pnl_at_sl = self.bridge.calculate_profit_for_move(volume, entry, eval_stop, direction, sym)
            if pnl_at_sl < -1e-6:
                unlocked_positions += 1
                total_risk += -pnl_at_sl
                risk_bearing_count += 1
            else:
                # Stop-loss is already at breakeven or locked in profit; reserve minor gap-slippage tail only
                locked_positions += 1
                if tail_atr_usd > 0.0 and ("XAU" in str(sym).upper() or "GOLD" in str(sym).upper()):
                    adv_stop = entry - tail_atr_usd if direction == "BUY" else entry + tail_atr_usd
                    tail_loss = abs(self.bridge.calculate_profit_for_move(volume, entry, adv_stop, direction, sym))
                    total_risk += tail_loss

        for row in ord_rows:
            if not isinstance(row, dict):
                continue
            sym = row.get("symbol")
            raw_dir = str(row.get("direction", "")).upper()
            direction = "BUY" if "BUY" in raw_dir else ("SELL" if "SELL" in raw_dir else "")
            try:
                entry = float(row.get("price_open", 0.0) or 0.0)
                stop = float(row.get("sl", 0.0) or 0.0)
                volume = float(row.get("volume", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if not sym or not direction or entry <= 0 or volume <= 0:
                continue

            pending_count += 1
            pending_orders_lots += volume
            eval_stop = stop
            if eval_stop <= 0.0:
                sym_up = str(sym).upper()
                if any(k in sym_up for k in ("BTC", "ETH", "SOL", "XRP")):
                    est_dist = max(entry * 0.03, 500.0)
                elif "XAU" in sym_up or "GOLD" in sym_up:
                    est_dist = max(entry * 0.015, 25.0)
                else:
                    est_dist = max(entry * 0.01, 0.005)
                eval_stop = entry - est_dist if direction == "BUY" else entry + est_dist
            pnl_at_sl = self.bridge.calculate_profit_for_move(volume, entry, eval_stop, direction, sym)
            if pnl_at_sl < -1e-6:
                total_risk += -pnl_at_sl
                risk_bearing_count += 1

        # Fallback if AccountSnapshot only populated scalar counts/volume without row dicts (e.g. unit test mocks)
        total_pos_count = unlocked_positions + locked_positions
        if use_external:
            scalar_pos_cnt = max(
                int(getattr(account, "account_open_positions_count", 0) or 0),
                int(getattr(account, "open_positions_count", 0) or 0),
            )
            scalar_pend_cnt = max(
                int(getattr(account, "account_pending_orders_count", 0) or 0),
                int(getattr(account, "pending_orders_count", 0) or 0),
            )
            scalar_open_vol = max(
                float(getattr(account, "account_total_open_volume", 0.0) or 0.0),
                float(getattr(account, "total_open_volume", 0.0) or 0.0),
            )
        else:
            scalar_pos_cnt = int(getattr(account, "open_positions_count", 0) or 0)
            scalar_pend_cnt = int(getattr(account, "pending_orders_count", 0) or 0)
            scalar_open_vol = float(getattr(account, "total_open_volume", 0.0) or 0.0)
        if total_pos_count == 0 and scalar_pos_cnt > 0:
            unlocked_positions = scalar_pos_cnt
            total_pos_count = scalar_pos_cnt
        if pending_count == 0 and scalar_pend_cnt > 0:
            pending_count = scalar_pend_cnt

        eff_open_vol = round(max(open_positions_lots, scalar_open_vol) + pending_orders_lots, 4)
        eff_slots = round(float(unlocked_positions) + 0.35 * float(locked_positions) + 0.50 * float(pending_count), 3)

        return {
            "open_positions_count": total_pos_count,
            "unlocked_positions_count": unlocked_positions,
            "locked_positions_count": locked_positions,
            "pending_orders_count": pending_count,
            "effective_open_slots": eff_slots,
            "open_positions_volume": round(max(open_positions_lots, scalar_open_vol), 4),
            "pending_orders_volume": round(pending_orders_lots, 4),
            "total_committed_volume": eff_open_vol,
            "open_book_risk_currency": round(total_risk, 2),
            "risk_bearing_items_count": risk_bearing_count,
        }

    @staticmethod
    def _get_usd_stance(symbol: str, action: str) -> Optional[str]:
        """Determine directional USD stance (USD_LONG vs USD_SHORT) for currency correlation protection.

        - For USD-quoted pairs (XAUUSD, EURUSD, GBPUSD, AUDUSD, NZDUSD, BTCUSD, ETHUSD):
          BUY -> Short USD (USD_SHORT)
          SELL -> Long USD (USD_LONG)
        - For USD-base pairs (USDJPY, USDCAD, USDCHF):
          BUY -> Long USD (USD_LONG)
          SELL -> Short USD (USD_SHORT)
        - Non-USD crosses (e.g. EURGBP, EURJPY): returns None.
        """
        if not symbol:
            return None
        sym = symbol.upper()
        act = action.strip().upper().split("_")[0]
        if act not in ("BUY", "SELL"):
            return None
        if "USD" not in sym:
            return None
        if sym.startswith("USD"):
            return "USD_LONG" if act == "BUY" else "USD_SHORT"
        else:
            return "USD_SHORT" if act == "BUY" else "USD_LONG"

    def calculate_safe_lot_size(
        self,
        equity: float,
        entry_price: float,
        stop_loss: float,
        action: str,
        symbol: str,
        regime8_mae_usd: float = 45.0,
        agent_suggested_lot: Optional[float] = None,
        free_margin: Optional[float] = None,
        current_atr: Optional[float] = None,
        bayesian_win_rate: Optional[float] = None,
        reward_risk_ratio: Optional[float] = None,
        bayesian_edge_multiplier: Optional[float] = None,
        memory_attenuation_factor: float = 1.0,
        account_currency: Optional[str] = None,
        regime_risk_mult: float = 1.0,
        open_positions_count: int = 0,
        locked_positions_count: int = 0,
        pending_orders_count: int = 0,
        open_book_risk_currency: float = 0.0,
        open_volume_lots: float = 0.0,
        remaining_risk_budget_currency: Optional[float] = None,
    ) -> Tuple[float, float, float]:
        """Compute deterministic lot size proportional to account equity and active open positions.

        Accounts for:
        1. Account currency & broker contract spec (`USC` Cent vs `USD` Standard).
        2. Progressive open-position slot tapering (unlocked vs profit-locked positions + pendings).
        3. Remaining portfolio risk budget (`remaining_risk_budget_currency` after `open_book_risk_currency`).
        4. Account-wide open volume / effective leverage headroom (`equity_per_min_lot` & `max_total_open_lots` minus `open_volume_lots`).
        5. Regime8 MAE, ATR surge, Bayesian Kelly edge, and free-margin guards.

        Returns `(approved_lot, actual_risk_currency, regime8_dimmer_factor)`.
        """
        stop_dist = abs(float(entry_price) - float(stop_loss))
        if stop_dist <= 0.0 or equity <= 0.0 or memory_attenuation_factor <= 0.0:
            return 0.0, 0.0, 1.0

        sym_upper = (symbol or "").upper()
        is_gold = "XAU" in sym_upper or "GOLD" in sym_upper
        is_crypto = any(k in sym_upper for k in ("BTC", "ETH", "SOL", "XRP"))

        # Separate volatility dimming (`vol_dimmer`) from loss-memory attenuation (`mem_dimmer`)
        # so an anti-compounding risk floor can prevent loss-penalty starvation without overriding
        # volatility-spike protection.
        vol_dimmer = 1.0
        mem_dimmer = 1.0
        regime8_thresh = (
            max(entry_price * 0.045, 500.0)
            if is_crypto
            else (
                self.config.regime8_mae_danger_threshold_usd
                if is_gold
                else max(entry_price * 0.015, 0.015)
            )
        )
        if regime8_mae_usd >= regime8_thresh:
            vol_dimmer = 0.50

        # Memory attenuation factor from TradeReflector post-mortem lessons
        if 0.0 < memory_attenuation_factor < 1.0:
            mem_dimmer = float(memory_attenuation_factor)

        # Dynamic ATR-based volatility scaling:
        # Scale down risk when volatility surges above asset-appropriate baseline ATR
        if (
            self.config.enable_dynamic_volatility_scaling
            and current_atr is not None
            and current_atr > 0.0
        ):
            if is_gold:
                base_atr = self.config.baseline_atr_usd
            elif is_crypto:
                base_atr = max(entry_price * 0.0055, self.config.baseline_atr_usd * (entry_price / 2350.0))
            else:
                base_atr = max(self.config.baseline_atr_usd * (entry_price / 2350.0), 0.00015)
            if current_atr > base_atr:
                vol_scalar = max(0.25, min(1.0, base_atr / current_atr))
                vol_dimmer = vol_dimmer * vol_scalar

        dimmer = vol_dimmer * mem_dimmer

        # Progressive open-position slot tapering (risk-normalized when active book risk is known):
        # Unprotected positions count up to 1.0 slot; breakeven/profit-locked count 0.35 slot; pending orders 0.50 slot.
        # When open_book_risk_currency > 0, weight slots by actual risk share relative to a standard single-trade risk
        # so tiny 0.01-0.02 lot external scalps do not artificially starve lot allocation.
        unlocked_cnt = max(0, int(open_positions_count) - max(0, int(locked_positions_count)))
        raw_open_slots = (
            float(unlocked_cnt)
            + 0.35 * float(max(0, int(locked_positions_count)))
            + 0.50 * float(max(0, int(pending_orders_count)))
        )
        eff_open_slots = raw_open_slots
        if float(open_book_risk_currency or 0.0) > 0.0 and equity > 0.0:
            ref_trade_risk = max(equity * (max(0.25, float(self.config.risk_per_trade_pct)) / 100.0), 1.0)
            risk_weighted_slots = float(open_book_risk_currency) / ref_trade_risk
            eff_open_slots = min(raw_open_slots, max(0.08 * unlocked_cnt, risk_weighted_slots))
        slot_mult = 1.0
        if getattr(self.config, "enable_open_position_lot_scaling", True) and eff_open_slots > 0.0:
            taper_alpha = max(0.0, float(getattr(self.config, "open_position_taper_alpha", 0.42)))
            slot_mult = max(0.25, 1.0 / (1.0 + taper_alpha * eff_open_slots))

        # Retrieve dynamic broker spec for symbol
        spec = self.bridge.get_symbol_spec(symbol)
        action_up = action.strip().upper()
        is_buy = action_up in ("BUY", "BUY_LIMIT", "BUY_STOP")
        sl_price = (
            entry_price - stop_dist if is_buy else entry_price + stop_dist
        )

        # Loss calculation per 0.01 lot via MT5 bridge
        loss_per_001 = abs(
            self.bridge.calculate_profit_for_move(
                lot=0.01,
                price_open=entry_price,
                price_close=sl_price,
                direction="BUY" if is_buy else "SELL",
                symbol=symbol,
            )
        )
        if loss_per_001 <= 0.0:
            loss_per_001 = 0.01 * spec.value_per_dollar_move_per_lot * stop_dist

        min_lot_cfg = max(float(getattr(self.config, "min_lot", 0.01)), spec.volume_min)
        max_lot_cfg = min(float(self.config.hard_max_lot), spec.volume_max)
        max_lot_by_equity = math.floor(equity / max(self.config.equity_per_min_lot, 1.0)) * 0.01
        max_total_open_cfg = float(getattr(self.config, "max_total_open_lots", max_lot_cfg) or max_lot_cfg)
        portfolio_lot_ceiling = min(max_lot_cfg, max_total_open_cfg, max_lot_by_equity)

        has_open_vol = float(open_volume_lots or 0.0) > 0.0
        available_lot_headroom = (
            round(max(0.0, portfolio_lot_ceiling - float(open_volume_lots)), 2)
            if has_open_vol
            else min(max_lot_cfg, max_lot_by_equity)
        )
        if available_lot_headroom < min_lot_cfg and has_open_vol:
            return 0.0, 0.0, dimmer

        effective_risk_cap_curr = float(self.config.hard_max_risk_currency)
        if remaining_risk_budget_currency is not None:
            if remaining_risk_budget_currency <= 0.0:
                return 0.0, 0.0, dimmer
            effective_risk_cap_curr = min(effective_risk_cap_curr, float(remaining_risk_budget_currency))

        # If Agent dynamic sizing is enabled and agent supplied a positive suggested_lot:
        if self.config.allow_agent_dynamic_lot and agent_suggested_lot is not None and agent_suggested_lot > 0.0:
            raw_lot = float(agent_suggested_lot) * dimmer * slot_mult
            min_volume_limit = min_lot_cfg
            max_volume_limit = min(max_lot_cfg, available_lot_headroom) if available_lot_headroom >= min_lot_cfg else max_lot_cfg
            eff_ccy_agent = (
                (account_currency or spec.account_currency or "USC")
                .strip()
                .upper()
            )
            allow_cent_bypass_agent = bool(getattr(self.config, "allow_cent_min_lot_bypass", False)) and (
                eff_ccy_agent == "USC"
            )
            clamped_lot = min(max(raw_lot, min_volume_limit), max_volume_limit)

            # Snap to broker volume step
            steps = round((clamped_lot - spec.volume_min) / max(spec.volume_step, 1e-6))
            lot = round(spec.volume_min + steps * spec.volume_step, 2)
            lot = max(min_volume_limit, min(lot, max_volume_limit))

            # Free Margin Safety Guard: Ensure required margin does not exceed configured % of free margin
            avail_margin = free_margin if free_margin is not None and free_margin > 0.0 else equity
            if avail_margin > 0.0 and self.config.max_free_margin_utilization_pct > 0.0:
                max_allowed_margin = avail_margin * (self.config.max_free_margin_utilization_pct / 100.0)
                req_margin = self.bridge.calculate_margin_for_order(symbol, action, lot, entry_price)
                if req_margin > max_allowed_margin and req_margin > 0.0:
                    scale = max_allowed_margin / req_margin
                    scaled_lot = math.floor((lot * scale) / spec.volume_step) * spec.volume_step
                    if scaled_lot < min_volume_limit and not allow_cent_bypass_agent:
                        return 0.0, 0.0, dimmer
                    lot = round(max(min_volume_limit, min(scaled_lot, max_volume_limit)), 2)

            # Max risk currency & remaining portfolio risk budget protection
            loss_for_lot = abs(
                self.bridge.calculate_profit_for_move(
                    lot=lot,
                    price_open=entry_price,
                    price_close=sl_price,
                    direction=action,
                    symbol=symbol,
                )
            )
            if loss_for_lot <= 0.0:
                loss_for_lot = (lot / 0.01) * loss_per_001

            if loss_for_lot > effective_risk_cap_curr and loss_for_lot > 0.0:
                scale_risk = effective_risk_cap_curr / loss_for_lot
                scaled_lot = math.floor((lot * scale_risk) / spec.volume_step) * spec.volume_step
                if scaled_lot < min_volume_limit and not allow_cent_bypass_agent:
                    return 0.0, 0.0, dimmer
                lot = round(max(min_volume_limit, min(scaled_lot, max_volume_limit)), 2)
                loss_for_lot = (lot / 0.01) * loss_per_001

            actual_risk = round(loss_for_lot, 2)
            return lot, actual_risk, dimmer

        # Fractional Bayesian Kelly Criterion Position Sizing:
        # Formula: f* = (p * b - (1 - p)) / b
        # where p is Bayesian posterior expected win rate, b is reward-to-risk ratio.
        # Scaled by conservative kappa = 0.35 (quarter/third Kelly) to maximize compound growth while preventing ruin.
        base_risk_pct = max(0.10, float(self.config.risk_per_trade_pct) * max(0.10, float(regime_risk_mult)))
        cfg_max_risk_pct = max(
            float(getattr(self.config, "max_risk_per_trade_pct", 2.25) or 2.25),
            float(self.config.risk_per_trade_pct),
        )
        if bayesian_win_rate is not None and bayesian_win_rate > 0.0:
            b_ratio = max(1.0, float(reward_risk_ratio or self.config.min_rr_ratio or 1.5))
            p_win = max(0.01, min(0.99, float(bayesian_win_rate)))
            raw_kelly = (p_win * b_ratio - (1.0 - p_win)) / b_ratio
            fractional_kelly = max(0.0, raw_kelly * 0.35)

            if fractional_kelly <= 0.0:
                # Negative or zero statistical edge: attenuate risk to defense floor
                effective_risk_pct = max(0.20, base_risk_pct * 0.25)
            else:
                # Positive statistical edge: scale risk smoothly around regime-adjusted risk_per_trade_pct
                target_pct = fractional_kelly * 100.0
                if bayesian_edge_multiplier is not None and bayesian_edge_multiplier > 0.0:
                    target_pct *= bayesian_edge_multiplier
                # Only boost above base_risk_pct when edge multiplier > 1.02 or aligned trend regime > 1.0,
                # otherwise anchor ceiling to base_risk_pct (or 1.35x when base_risk_pct <= 2.25% for Kelly scaling)
                allow_kelly_boost = (
                    float(self.config.risk_per_trade_pct) <= 2.25
                    or (bayesian_edge_multiplier is not None and float(bayesian_edge_multiplier) > 1.02)
                    or float(regime_risk_mult) > 1.0
                )
                boost_mult = 1.35 if allow_kelly_boost else 1.0
                kelly_ceiling = min(cfg_max_risk_pct, max(0.35, base_risk_pct * boost_mult))
                effective_risk_pct = max(0.35, min(kelly_ceiling, target_pct))
        else:
            effective_risk_pct = min(cfg_max_risk_pct, base_risk_pct)

        loss_adj_risk_pct = effective_risk_pct * mem_dimmer
        floor_risk_pct = float(getattr(self.config, "min_effective_risk_pct", 0.0) or 0.0)
        if floor_risk_pct > 0.0 and mem_dimmer > 0.0:
            loss_adj_risk_pct = max(
                loss_adj_risk_pct,
                min(floor_risk_pct, float(self.config.risk_per_trade_pct)),
            )
        raw_target_risk_curr = equity * (loss_adj_risk_pct / 100.0) * vol_dimmer * slot_mult
        target_risk_curr = min(raw_target_risk_curr, effective_risk_cap_curr)
        raw_units_of_001 = target_risk_curr / max(loss_per_001, 1e-6)
        floor_units = math.floor(raw_units_of_001)
        if getattr(self.config, "enable_nearest_lot_step_rounding", False):
            nearest_units = round(raw_units_of_001)
            if (
                nearest_units > floor_units
                and (nearest_units * loss_per_001) <= min(effective_risk_cap_curr, raw_target_risk_curr * 1.12)
            ):
                floor_units = nearest_units
        lot_from_risk = floor_units * 0.01

        lot = min(lot_from_risk, available_lot_headroom, max_lot_cfg)
        eff_ccy = (
            (account_currency or spec.account_currency or "USC")
            .strip()
            .upper()
        )
        allow_cent_bypass = bool(getattr(self.config, "allow_cent_min_lot_bypass", False)) and (
            eff_ccy == "USC"
        )
        max_min_lot_risk = min(
            equity * (0.35 if allow_cent_bypass else 0.15),
            effective_risk_cap_curr,
        )
        promo_ratio = max(
            0.0,
            min(1.0, float(getattr(self.config, "min_lot_promotion_ratio", 0.0) or 0.0)),
        )
        can_promote_min = (
            (lot >= (min_lot_cfg * promo_ratio) - 1e-9) if promo_ratio > 0.0 else True
        )
        loss_per_min_lot = (min_lot_cfg / 0.01) * loss_per_001
        if (
            lot < min_lot_cfg
            and can_promote_min
            and available_lot_headroom >= min_lot_cfg
            and loss_per_min_lot <= max_min_lot_risk
        ):
            lot = min_lot_cfg
        elif lot >= min_lot_cfg:
            lot = max(min_lot_cfg, min(lot, max_lot_cfg))
        else:
            return 0.0, 0.0, dimmer

        # Snap to broker volume step
        steps = round((lot - spec.volume_min) / max(spec.volume_step, 1e-6))
        lot = round(spec.volume_min + steps * spec.volume_step, 2)
        lot = max(min_lot_cfg, min(lot, max_lot_cfg, available_lot_headroom)) if lot >= min_lot_cfg else 0.0
        if lot < min_lot_cfg:
            return 0.0, 0.0, dimmer
        actual_risk = round((lot / 0.01) * loss_per_001, 2) if lot > 0 else 0.0
        return lot, actual_risk, dimmer

    def evaluate(
        self,
        candidate: TradeSignalCandidate,
        snapshot: MultiTimeframeGoldSnapshot,
        account: AccountSnapshot,
        portfolio_state: PortfolioRiskState,
        now_ts: Optional[float] = None,
    ) -> RiskGateDecision:
        """Run all 10 deterministic risk gates before any order can be executed."""
        passed: List[str] = []
        rejected: List[str] = []
        warnings: List[str] = []
        now = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()

        action_up = candidate.action.strip().upper()
        allowed_actions = {"BUY", "SELL", "BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"}
        if action_up not in allowed_actions:
            return RiskGateDecision(
                approved=False,
                target_execution_venue="BLOCKED",
                approved_lot=0.0,
                risk_amount_currency=0.0,
                risk_pct_of_equity=0.0,
                reward_risk_ratio=0.0,
                regime8_dimmer_factor=1.0,
                passed_gates=[],
                rejected_reasons=["G_SIGNAL_HOLD: Signal action is HOLD (no trade requested)."]
                if action_up == "HOLD"
                else [f"G_SIGNAL_INVALID: Signal action {candidate.action} is not an actionable order."],
            )

        equity = max(account.effective_equity, 0.0)

        # Gate 0: Market Ontology Semantic Grounding & Certified Invariant Audit
        strat_id = getattr(candidate, "strategy_id", getattr(candidate, "strategy_name", "unknown"))
        ontology_res = market_ontology_registry.validate_signal_grounding(
            strategy_id=strat_id,
            symbol=candidate.symbol or snapshot.symbol,
            action=candidate.action,
            entry_price=candidate.entry_price,
            stop_loss=candidate.stop_loss,
            take_profit=candidate.take_profit_1,
            current_spread_pts=snapshot.spread_points,
            current_time_utc=snapshot.timestamp,
            min_rr_override=self.config.min_rr_ratio,
        )
        if not ontology_res.valid:
            for inv in ontology_res.violated_invariants:
                rejected.append(f"G0_ONTOLOGY_INVARIANT: {inv}")
        else:
            passed.append(f"G0_ONTOLOGY_GROUNDED({len(ontology_res.grounded_entity_ids)} entities)")

        sys_cfg = getattr(self.bridge, "config", None)
        strict_sym = getattr(sys_cfg, "strict_symbol_lock", None) if sys_cfg is not None else None
        allowed_syms = getattr(sys_cfg, "allowed_symbols", None) or [] if sys_cfg is not None else []
        cand_sym = (candidate.symbol or snapshot.symbol or "").strip()
        if strict_sym:
            if cand_sym != strict_sym:
                rejected.append(
                    f"G0_SYMBOL_LOCK_VIOLATION: Candidate symbol '{cand_sym}' violates strict lock '{strict_sym}'."
                )
            elif snapshot.symbol and snapshot.symbol.strip() != strict_sym:
                rejected.append(
                    f"G0_SYMBOL_LOCK_VIOLATION: Snapshot symbol '{snapshot.symbol}' violates strict lock '{strict_sym}'."
                )
        elif allowed_syms:
            if cand_sym not in allowed_syms:
                rejected.append(
                    f"G0_SYMBOL_LOCK_VIOLATION: Candidate symbol '{cand_sym}' not in allowed_symbols {allowed_syms}."
                )

        # Gate 1: Manual Halt / Loss-Streak Cooldown / Daily Loss / Max Drawdown / Daily Target Lock
        if portfolio_state.manual_halt_reason:
            rejected.append(f"G1_HALT: Manual halt active ({portfolio_state.manual_halt_reason}).")
        soft = bool(getattr(self.config, "soft_circuit_breakers", False))
        soft_throttle = 1.0

        def _breaker(code: str, msg: str, factor: float) -> None:
            nonlocal soft_throttle
            if soft:
                f = max(0.0, min(1.0, float(factor)))
                soft_throttle *= f
                warnings.append(f"{code}_THROTTLED({f:.2f}x): {msg}")
            else:
                rejected.append(f"{code}: {msg}")

        if portfolio_state.cooldown_until_ts > now and soft and getattr(self.config, "soft_keep_cooldown_hard", True):
            rejected.append("G1_COOLDOWN: Post-loss cooldown active (auto-resumes on expiry).")
        elif portfolio_state.cooldown_until_ts > now:
            _breaker(
                "G1_COOLDOWN",
                "Consecutive loss cooldown active.",
                getattr(self.config, "soft_cooldown_lot_factor", 0.5),
            )
        if equity > 0:
            daily_loss_pct = (-portfolio_state.daily_realized_pnl_currency / equity) * 100.0
            if daily_loss_pct >= self.config.max_daily_loss_pct:
                _breaker(
                    "G1_DAILY_LOSS",
                    f"Daily loss {daily_loss_pct:.2f}% >= limit {self.config.max_daily_loss_pct:.2f}%.",
                    getattr(self.config, "soft_daily_loss_lot_factor", 0.25),
                )
            daily_gain_pct = (portfolio_state.daily_realized_pnl_currency / equity) * 100.0
            if not soft and daily_gain_pct >= self.config.daily_profit_target_pct:
                rejected.append(
                    f"G1_DAILY_TARGET_LOCKED: Daily profit target reached ({daily_gain_pct:.2f}% >= {self.config.daily_profit_target_pct:.2f}%). Standing down."
                )
        if portfolio_state.peak_equity_currency > 0:
            dd_pct = (
                (portfolio_state.peak_equity_currency - equity)
                / portfolio_state.peak_equity_currency
            ) * 100.0
            if dd_pct >= self.config.max_drawdown_pct:
                _breaker(
                    "G1_MAX_DRAWDOWN",
                    f"Drawdown {dd_pct:.2f}% >= limit {self.config.max_drawdown_pct:.2f}%.",
                    getattr(self.config, "soft_max_dd_lot_factor", 0.25),
                )
            elif dd_pct >= self.config.intraday_trailing_drawdown_pct:
                _breaker(
                    "G1_INTRADAY_TRAILING_DRAWDOWN",
                    f"Trailing drawdown {dd_pct:.2f}% >= limit {self.config.intraday_trailing_drawdown_pct:.2f}%.",
                    getattr(self.config, "soft_trailing_dd_lot_factor", 0.5),
                )
        if not rejected:
            passed.append(
                "G1_CIRCUIT_BREAKERS_OK"
                if soft_throttle >= 1.0
                else f"G1_SOFT_BREAKERS_THROTTLE({soft_throttle:.2f}x)"
            )

        # Gate 1B: Institutional Trade Memory & Strategy Regime Risk Audit
        memory_attenuation_factor = 1.0
        if self.trade_reflector is not None:
            cand_regime = getattr(candidate, "regime", None) or getattr(snapshot, "detected_regime", "ranging")
            cand_sym_ref = candidate.symbol or snapshot.symbol
            streak_limit = max(1, int(getattr(self.config, "reflector_loss_streak_block_threshold", 3) or 3))
            try:
                reflector_eval = self.trade_reflector.evaluate_strategy_regime_risk(
                    strat_id,
                    cand_regime,
                    symbol=cand_sym_ref,
                    streak_block_threshold=streak_limit,
                )
            except TypeError:
                try:
                    reflector_eval = self.trade_reflector.evaluate_strategy_regime_risk(
                        strat_id, cand_regime, symbol=cand_sym_ref
                    )
                except TypeError:
                    reflector_eval = self.trade_reflector.evaluate_strategy_regime_risk(strat_id, cand_regime)
            if reflector_eval.get("blocked", False):
                rejected.append(
                    f"G1_MEMORY_BLOCKED: TradeReflector blocked strategy '{strat_id}' in '{cand_regime}' regime. Reason: {reflector_eval.get('reason')}"
                )
            else:
                passed.append(
                    f"G1_MEMORY_AUDIT_OK(attenuation={reflector_eval.get('attenuation_factor', 1.0)})"
                )
                memory_attenuation_factor = float(reflector_eval.get("attenuation_factor", 1.0))
                if memory_attenuation_factor < 1.0:
                    warnings.append(
                        f"G1_MEMORY_ATTENUATION: Strategy '{strat_id}' lot attenuated by {memory_attenuation_factor:.2f}x due to historical memory: {reflector_eval.get('reason')}"
                    )

        # Gate 2: Signal Freshness & Duplicate Idempotency
        if candidate.signal_id in portfolio_state.seen_signal_ids:
            rejected.append(f"G2_DUPLICATE_SIGNAL: Signal {candidate.signal_id} already processed.")
        else:
            passed.append("G2_IDEMPOTENCY_OK")

        # Gate 3: Three-State Broker Reconciliation & Exposure Cap
        mode = self.bridge.config.execution_mode
        if mode in (ExecutionMode.DEMO_ONLY, ExecutionMode.LIVE_UNLOCKED):
            if account.broker_check_state == BrokerCheckState.UNKNOWN:
                rejected.append(
                    "G3_BROKER_STATE_UNKNOWN: Broker exposure state is UNKNOWN (cannot verify open orders)."
                )
            total_open = account.open_positions_count
        else:
            total_open = account.open_positions_count + portfolio_state.open_shadow_positions

        target_sym = candidate.symbol or snapshot.symbol
        symbol_open_dirs = set()
        open_pos_list = getattr(account, "open_positions", []) or []
        if open_pos_list:
            for pos in open_pos_list:
                if isinstance(pos, dict) and pos.get("symbol") == target_sym:
                    d = pos.get("direction")
                    if d:
                        symbol_open_dirs.add(str(d).upper())
        else:
            # Fallback for legacy snapshots lacking per-position symbol breakdown:
            # Only apply legacy global open_directions if candidate matches primary snapshot symbol.
            # In LIVE_UNLOCKED / DEMO_ONLY with live equity, never mix shadow_positions directions into live Gate 3.
            if not candidate.symbol or candidate.symbol in (snapshot.symbol, "XAUUSDc", "XAUUSDm", "XAUUSD"):
                use_shadow_dirs = (
                    mode not in (ExecutionMode.DEMO_ONLY, ExecutionMode.LIVE_UNLOCKED)
                    or getattr(account, "using_shadow_equity", False)
                )
                if use_shadow_dirs:
                    by_sym = getattr(portfolio_state, "open_directions_by_symbol", None) or {}
                    if by_sym:
                        shadow_dirs = set(by_sym.get(target_sym, set()))
                    else:
                        shadow_dirs = set(portfolio_state.open_directions)
                    symbol_open_dirs = shadow_dirs | set(account.open_directions)
                else:
                    symbol_open_dirs = set(account.open_directions)

        # Resting orders are exposure too. On 2026-10-21 the raw-direction check let the
        # daemon hold BUY_LIMIT and SELL_LIMIT on GBPCHFc simultaneously, then re-stack six
        # SELL orders on one pair. Positions and pending orders are counted together.
        pending_total = int(getattr(account, "pending_orders_count", 0) or 0)
        if mode in (ExecutionMode.DEMO_ONLY, ExecutionMode.LIVE_UNLOCKED):
            # Each pending order becomes a position when price arrives, so it must consume a slot.
            # Without this the daemon opened a fresh symbol every 25s cycle.
            total_open += pending_total
        pending_list = [
            o for o in (getattr(account, "pending_orders", []) or [])
            if isinstance(o, dict) and o.get("symbol") == target_sym
        ]
        symbol_pending_dirs = {
            str(o.get("direction", "")).upper() for o in pending_list if o.get("direction")
        }
        is_buy = action_up in ("BUY", "BUY_LIMIT", "BUY_STOP")
        opposing_dir = "SELL" if is_buy else "BUY"
        # Live defect 2026-10-21: the universe scan nominates a fresh entry every cycle (the
        # pending order it just queued is a different action, so G2's market-order idempotency
        # key never sees it) and the daemon stacked six same-level SELL_LIMITs on GBPCHFc.
        # One live entry per symbol-side; let it work before adding more of the same thesis.
        side_key = action_up.split("_")[0]
        same_side_exposure = side_key in (symbol_open_dirs | symbol_pending_dirs)
        pyramid_ok = False
        if (
            same_side_exposure
            and bool(getattr(self.config, "allow_profit_locked_pyramiding", False))
            and not symbol_pending_dirs
            and open_pos_list
            and total_open < self.config.max_open_positions
        ):
            sym_positions = [
                p for p in open_pos_list
                if isinstance(p, dict) and str(p.get("symbol", "")).upper() == target_sym.upper()
            ]
            min_step_dist = max(0.8 * float(candidate.atr_reference_usd or snapshot.m15_atr14 or 5.0), 4.0)
            if sym_positions and all(
                str(p.get("direction", "")).upper() == side_key
                and (
                    (side_key == "BUY" and float(p.get("sl") or 0.0) > float(p.get("price_open") or 0.0) > 0.0)
                    or (side_key == "SELL" and 0.0 < float(p.get("sl") or 0.0) < float(p.get("price_open") or 0.0))
                )
                and abs(float(candidate.entry_price) - float(p.get("price_open") or 0.0)) >= min_step_dist
                for p in sym_positions
            ):
                same_side_exposure = False
                pyramid_ok = True
        if opposing_dir in symbol_open_dirs or opposing_dir in symbol_pending_dirs:
            where = "open position" if opposing_dir in symbol_open_dirs else "pending order"
            rejected.append(
                f"G3_DIRECTIONAL_CONFLICT: Existing {opposing_dir} {where} on {target_sym} conflicts with new {candidate.action} signal (hedging forbidden)."
            )
        elif same_side_exposure:
            rejected.append(
                f"G3_DUPLICATE_PENDING: {target_sym} already carries {side_key} exposure "
                "(resting order and/or open position); a new entry would only stack the same thesis."
            )
        elif total_open >= self.config.max_open_positions:
            rejected.append(
                f"G3_EXPOSURE_CAP: Open positions ({total_open}) >= max_open_positions ({self.config.max_open_positions})."
            )
        else:
            if pyramid_ok:
                passed.append(f"G3_PROFIT_LOCKED_PYRAMID_OK({total_open + 1}/{self.config.max_open_positions})")
            # Per-trade risk is capped at 0.85%, but ten independent trades add up: on
            # 2026-10-21 the live book risked 298.47 USC = 8.95% of balance while every single
            # order looked compliant. `max_total_open_lots` never caught it (5.0 lot ceiling).
            book_risk, book_risk_n = self._book_risk_currency(account)
            risk_budget = (
                (account.effective_balance or account.effective_equity or 0.0)
                * self.config.daily_risk_pct_of_balance
                / 100.0
            )
            cand_stance = self._get_usd_stance(target_sym, candidate.action)
            correlated_count = 0
            if cand_stance:
                for pos in (getattr(account, "open_positions", []) or []):
                    if isinstance(pos, dict):
                        p_sym = pos.get("symbol", "")
                        p_act = pos.get("direction", "")
                        if self._get_usd_stance(p_sym, p_act) == cand_stance:
                            correlated_count += 1
                for pend in (getattr(account, "pending_orders", []) or []):
                    if isinstance(pend, dict):
                        o_sym = pend.get("symbol", "")
                        o_act = pend.get("direction", "")
                        if self._get_usd_stance(o_sym, o_act) == cand_stance:
                            correlated_count += 1

            if book_risk_n and book_risk > risk_budget:
                rejected.append(
                    f"G3_AGGREGATE_RISK: Open book risks {book_risk:.2f} {account.currency} across {book_risk_n} position(s)/order(s) "
                    f">= budget {risk_budget:.2f} {account.currency} ({self.config.daily_risk_pct_of_balance:.1f}% of balance)."
                )
            else:
                open_lots_pos = sum(
                    float(p.get("volume", 0.0) or 0.0)
                    for p in (getattr(account, "open_positions", []) or [])
                    if isinstance(p, dict)
                )
                open_lots_pend = sum(
                    float(o.get("volume", 0.0) or 0.0)
                    for o in (getattr(account, "pending_orders", []) or [])
                    if isinstance(o, dict)
                )
                total_open_lots = max(
                    float(getattr(account, "total_open_volume", 0.0) or 0.0),
                    open_lots_pos,
                ) + open_lots_pend
                min_lot_req = float(getattr(self.config, "min_lot", 0.01))
                max_total_lots = float(getattr(self.config, "max_total_open_lots", 0.0) or 0.0)
                if max_total_lots > 0.0 and (total_open_lots + min_lot_req) > (max_total_lots + 1e-9):
                    rejected.append(
                        f"G3_MAX_TOTAL_OPEN_LOTS: Current open/pending volume {total_open_lots:.2f} lots + min_lot {min_lot_req:.2f} "
                        f"exceeds max_total_open_lots ({max_total_lots:.2f})."
                    )
                elif (
                    cand_stance
                    and correlated_count >= self.config.max_correlated_positions
                ):
                    rejected.append(
                        f"G3_CORRELATION_LIMIT: Stance {cand_stance} has {correlated_count} open/pending exposures "
                        f">= limit {self.config.max_correlated_positions} (portfolio currency concentration protection)."
                    )
                else:
                    passed.append(f"G3_EXPOSURE_OK({total_open}/{self.config.max_open_positions})")

        # Gate 4: Live Spread & Rollover Liquidity Gate
        # A snapshot whose own quality flag is False carries stale/zeroed quotes (seen on FX
        # symbols: spread_usd 0.0, m5_atr 0.0). Sizing and stops derived from it are fiction.
        sym_name = (candidate.symbol or snapshot.symbol).upper()
        is_gold_sym = "XAU" in sym_name or "GOLD" in sym_name
        is_crypto_sym = "BTC" in sym_name or "ETH" in sym_name
        effective_max_spread = (
            max(self.config.max_spread_points, 1200)
            if is_crypto_sym
            else self.config.max_spread_points
        )
        if not getattr(snapshot, "data_quality_ok", True):
            rejected.append(
                f"G4_DATA_QUALITY: Snapshot for {snapshot.symbol} failed data-quality checks "
                f"(bid={snapshot.bid}, m15_atr={snapshot.m15_atr14}, closed_bars={snapshot.m15_closed_bars}); quotes are not tradeable."
            )
        elif snapshot.spread_points > effective_max_spread:
            rejected.append(
                f"G4_SPREAD_TOO_WIDE: Spread {snapshot.spread_points} pts > max {effective_max_spread} pts."
            )
        else:
            # Check Spread-to-Stop Ratio (cost degradation guard)
            stop_dist = abs(candidate.entry_price - candidate.stop_loss)
            spread_usd = getattr(snapshot, "spread_usd", 0.0)
            if spread_usd <= 0:
                spread_usd = (
                    (snapshot.ask - snapshot.bid)
                    if (snapshot.ask > snapshot.bid > 0)
                    else (snapshot.spread_points * (0.01 if is_gold_sym or is_crypto_sym else 0.0001))
                )
            max_spread_ratio = getattr(self.config, "max_spread_to_stop_ratio", 0.20)
            if stop_dist > 0 and (spread_usd / stop_dist) > max_spread_ratio:
                rejected.append(
                    f"G4_SPREAD_RATIO_EXCESSIVE: Spread ${spread_usd:.3f} is {(spread_usd / stop_dist) * 100:.1f}% "
                    f"of stop distance ${stop_dist:.3f} (limit {max_spread_ratio * 100:.0f}%)."
                )

            # Check Volatility Expansion Ratio (M15 ATR vs H1 ATR baseline)
            h1_atr = getattr(snapshot, "h1_atr14", 0.0)
            max_exp = getattr(self.config, "max_volatility_expansion_ratio", 2.5)
            if h1_atr > 0 and snapshot.m15_atr14 > 0 and (snapshot.m15_atr14 / h1_atr) > max_exp:
                rejected.append(
                    f"G4_VOLATILITY_EXPANSION_SPIKE: M15 ATR {snapshot.m15_atr14:.2f} is "
                    f"{(snapshot.m15_atr14 / h1_atr):.2f}x H1 ATR {h1_atr:.2f} (limit {max_exp:.1f}x)."
                )

            if (
                self.config.enable_dynamic_volatility_scaling
                and snapshot.m15_atr14 > 0
            ):
                if is_gold_sym:
                    base_atr = self.config.baseline_atr_usd
                elif is_crypto_sym:
                    base_atr = max(
                        candidate.entry_price * 0.0055,
                        self.config.baseline_atr_usd * (candidate.entry_price / 2350.0),
                    )
                else:
                    base_atr = max(
                        self.config.baseline_atr_usd * (candidate.entry_price / 2350.0),
                        0.00015,
                    )
                surge_limit = base_atr * self.config.max_volatility_surge_mult
                if snapshot.m15_atr14 > surge_limit:
                    rejected.append(
                        f"G4_VOLATILITY_SURGE: M15 ATR {snapshot.m15_atr14:.2f} exceeds surge threshold {surge_limit:.2f} ({self.config.max_volatility_surge_mult}x baseline {base_atr:.2f})."
                    )

            if not any(r.startswith("G4_") for r in rejected):
                passed.append(f"G4_SPREAD_OK({snapshot.spread_points}pts)")

        # Gate 5: Mandatory Hard Stop-Loss & ATR Stop Width Gate
        stop_dist = abs(candidate.entry_price - candidate.stop_loss)
        is_gold = "XAU" in candidate.symbol.upper() or "GOLD" in candidate.symbol.upper()
        effective_min_stop = (
            self.config.min_stop_distance_usd
            if is_gold
            else max(self.config.min_stop_distance_usd * (candidate.entry_price / 2350.0), 0.00015)
        )
        if candidate.stop_loss <= 0.0 or stop_dist < effective_min_stop:
            rejected.append(
                f"G5_INVALID_SL: Mandatory hard SL missing or too tight ({stop_dist:.5f} < {effective_min_stop:.5f})."
            )
        elif (
            candidate.atr_reference_usd > 0
            and stop_dist > self.config.max_stop_atr_mult * candidate.atr_reference_usd
        ):
            rejected.append(
                f"G5_SL_TOO_WIDE: Stop distance {stop_dist:.5f} > {self.config.max_stop_atr_mult}x ATR ({candidate.atr_reference_usd:.5f})."
            )
        else:
            passed.append(f"G5_STOP_LOSS_OK({stop_dist:.5f})")

        # Gate 6: Minimum Reward:Risk Floor
        tp_dist = abs(candidate.take_profit_1 - candidate.entry_price)
        rr = round(tp_dist / max(stop_dist, 1e-6), 2)
        if rr < self.config.min_rr_ratio:
            rejected.append(
                f"G6_RR_FLOOR: Reward:Risk {rr:.2f} < minimum {self.config.min_rr_ratio:.2f}."
            )
        else:
            passed.append(f"G6_RR_OK({rr:.2f})")

        # Gate 7: Exness Swap-Long, Wednesday 3x Rollover & Daily Rollover Blackout Guard
        ts_dt = snapshot.timestamp
        if ts_dt.tzinfo is None:
            ts_dt = ts_dt.replace(tzinfo=timezone.utc)
        else:
            ts_dt = ts_dt.astimezone(timezone.utc)
        blackout_start_h = int(getattr(self.config, "rollover_blackout_start_hour", 23))
        blackout_end_m = int(getattr(self.config, "rollover_blackout_end_minute", 15))
        in_rollover_blackout = (
            not is_crypto_sym
            and ts_dt.hour == blackout_start_h
            and ts_dt.minute <= blackout_end_m
        )
        if in_rollover_blackout:
            rejected.append(
                f"G7_ROLLOVER_BLACKOUT: Blocked entry during daily rollover blackout window "
                f"({ts_dt.strftime('%H:%M')} UTC, start={blackout_start_h:02d}:00, end_min={blackout_end_m:02d})."
            )
        elif (
            self.config.enforce_swap_long_rollover_guard
            and is_buy
            and snapshot.swap_long_points < -200.0
        ):
            if ts_dt.weekday() == 2 and ts_dt.hour >= 20:
                rejected.append(
                    f"G7_WEDNESDAY_3X_SWAP_LONG: Blocked late Wednesday BUY entry before 3x negative swap rollover ({snapshot.swap_long_points} pts/day)."
                )
            elif ts_dt.hour >= blackout_start_h:
                warnings.append(
                    f"G7_SWAP_WARNING: Long position near rollover carries negative swap ({snapshot.swap_long_points} pts/day)."
                )
                passed.append("G7_SWAP_CHECKED_WITH_WARNING")
            else:
                passed.append("G7_SWAP_OK")
        else:
            passed.append("G7_SWAP_OK")

        # Gate 7B: USD Tier-1 Macro News Blackout & Caution Attenuation
        macro_risk_mult = 1.0
        if self.macro_calendar is not None and getattr(self.config, "enable_macro_event_guard", True):
            try:
                m_assess = self.macro_calendar.evaluate(
                    now_utc=ts_dt,
                    pre_blackout_minutes=int(getattr(self.config, "macro_pre_event_blackout_minutes", 20)),
                    post_blackout_minutes=int(getattr(self.config, "macro_post_event_blackout_minutes", 15)),
                    caution_window_minutes=int(getattr(self.config, "macro_caution_window_minutes", 60)),
                    caution_risk_mult=float(getattr(self.config, "macro_caution_risk_mult", 0.50)),
                )
                if getattr(m_assess, "blackout_active", False):
                    rejected.append(f"G7_MACRO_EVENT_BLACKOUT: {m_assess.reason}")
                elif getattr(m_assess, "caution_active", False):
                    macro_risk_mult = float(getattr(m_assess, "risk_multiplier", 0.50) or 0.50)
                    warnings.append(f"G7_MACRO_EVENT_CAUTION: {m_assess.reason}")
                    passed.append(f"G7_MACRO_CAUTION({macro_risk_mult:.2f}x)")
                else:
                    passed.append(f"G7_MACRO_CLEAR({getattr(m_assess, 'feed_status', 'OK')})")
            except Exception:
                passed.append("G7_MACRO_UNVERIFIED")

        if snapshot.m15_closed_bars < M15_HISTORY_BARS:
            rejected.append(
                f"G_HISTORY: Closed M15 bars {snapshot.m15_closed_bars} < {M15_HISTORY_BARS}. EMA200 is outside the tested window."
            )
        else:
            passed.append(f"G_HISTORY_OK({snapshot.m15_closed_bars})")

        # Gate 8 & 9: Deterministic Safe Position Sizing & Equity Ceiling
        effective_free_margin = (
            equity
            if (
                account.using_shadow_equity
                or (
                    mode == ExecutionMode.LIVE_UNLOCKED
                    and account.broker_equity < self.config.min_account_equity_for_live
                    and getattr(self.config, "fallback_to_shadow_on_low_equity", True)
                )
            )
            else account.broker_margin_free
        )
        bayesian_wr = candidate.metrics.get("bayesian_win_rate") if candidate.metrics else None
        bayesian_em = candidate.metrics.get("bayesian_edge_multiplier") if candidate.metrics else None
        regime_risk_mult = 1.0
        if getattr(self.config, "enable_regime_conviction_sizing", False):
            det_reg = str(getattr(snapshot, "detected_regime", "") or "").upper()
            macro_dir = int(getattr(snapshot, "h4_macro_trend_dir", 0) or 0)
            cand_is_buy = "BUY" in str(candidate.action or "").upper()
            if det_reg == "RANGING_MEAN_REVERT":
                regime_risk_mult = float(getattr(self.config, "ranging_regime_risk_mult", 0.72))
            elif (det_reg == "TRENDING_BULL" and cand_is_buy and macro_dir == 1) or (
                det_reg == "TRENDING_BEAR" and (not cand_is_buy) and macro_dir == -1
            ):
                regime_risk_mult = float(getattr(self.config, "aligned_trend_risk_mult", 1.22))
        if getattr(self.config, "enable_session_conviction_sizing", False):
            if 7 <= ts_dt.hour <= 20:
                regime_risk_mult *= float(getattr(self.config, "prime_session_risk_mult", 1.18))
            else:
                regime_risk_mult *= float(getattr(self.config, "off_session_risk_mult", 0.68))
        streak_mult = float(getattr(self.config, "single_loss_streak_risk_mult", 1.0) or 1.0)
        if streak_mult < 1.0 and int(getattr(portfolio_state, "consecutive_losses", 0) or 0) >= 1:
            regime_risk_mult *= max(0.35, streak_mult)
        if macro_risk_mult < 1.0:
            regime_risk_mult *= max(0.25, macro_risk_mult)
        book_exp = self.analyze_open_book_exposure(account)
        book_risk = float(book_exp["open_book_risk_currency"])
        risk_budget = (
            (account.effective_balance or account.effective_equity or 0.0)
            * self.config.daily_risk_pct_of_balance
            / 100.0
        )
        realized_loss_today = max(0.0, -float(portfolio_state.daily_realized_pnl_currency or 0.0))
        daily_loss_cap = equity * (self.config.max_daily_loss_pct / 100.0) if equity > 0 else risk_budget
        remaining_daily_headroom = max(0.0, daily_loss_cap - realized_loss_today)
        effective_budget = (
            min(risk_budget, remaining_daily_headroom)
            if risk_budget > 0
            else remaining_daily_headroom
        )
        allow_cent_bypass = bool(getattr(self.config, "allow_cent_min_lot_bypass", False)) and (
            str(getattr(account, "currency", "")).upper() == "USC"
        )
        if soft and equity > 0:
            soft_floor = equity * float(getattr(self.config, "soft_min_budget_pct_of_equity", 1.0)) / 100.0
            effective_budget = max(effective_budget, min(risk_budget or soft_floor, soft_floor))

        rem_risk_for_sizing: Optional[float] = None
        if risk_budget > 0 or realized_loss_today > 0:
            rem_risk_for_sizing = max(0.0, effective_budget - book_risk)
            if allow_cent_bypass and realized_loss_today <= 0.0 and effective_budget > 0 and rem_risk_for_sizing <= 0.0:
                spec_g8 = self.bridge.get_symbol_spec(candidate.symbol)
                min_l_g8 = max(float(getattr(self.config, "min_lot", 0.01)), spec_g8.volume_min)
                rem_risk_for_sizing = min_l_g8 * spec_g8.value_per_dollar_move_per_lot * stop_dist

        lot, actual_risk, dimmer = self.calculate_safe_lot_size(
            equity=equity,
            entry_price=candidate.entry_price,
            stop_loss=candidate.stop_loss,
            action=candidate.action,
            symbol=candidate.symbol,
            regime8_mae_usd=snapshot.regime8_mae_usd,
            agent_suggested_lot=getattr(candidate, "suggested_lot", None),
            free_margin=effective_free_margin,
            current_atr=snapshot.m15_atr14,
            bayesian_win_rate=bayesian_wr,
            reward_risk_ratio=candidate.reward_risk_ratio,
            bayesian_edge_multiplier=bayesian_em,
            memory_attenuation_factor=memory_attenuation_factor * soft_throttle,
            account_currency=account.currency,
            regime_risk_mult=regime_risk_mult,
            open_positions_count=int(book_exp["open_positions_count"]),
            locked_positions_count=int(book_exp["locked_positions_count"]),
            pending_orders_count=int(book_exp["pending_orders_count"]),
            open_book_risk_currency=book_risk,
            open_volume_lots=float(book_exp["total_committed_volume"]),
            remaining_risk_budget_currency=rem_risk_for_sizing,
        )
        min_lot_cfg = float(getattr(self.config, "min_lot", 0.01))
        if allow_cent_bypass and realized_loss_today <= 0.0 and effective_budget > 0 and lot >= min_lot_cfg:
            effective_budget = max(effective_budget, book_risk + actual_risk)

        if lot < min_lot_cfg:
            if (
                rem_risk_for_sizing is not None
                and rem_risk_for_sizing <= 0.0
                and (book_risk > 0.0 or realized_loss_today > 0.0)
            ):
                rejected.append(
                    f"G8_CUMULATIVE_RISK_EXCEEDED: Open book risk {book_risk:.2f} {account.currency} + realized loss today {realized_loss_today:.2f} leaves 0.00 remaining from budget {effective_budget:.2f} {account.currency}."
                )
            elif float(book_exp["total_committed_volume"]) > 0.0 and (
                math.floor(equity / max(self.config.equity_per_min_lot, 1.0)) * 0.01
                - float(book_exp["total_committed_volume"])
                < min_lot_cfg
            ):
                rejected.append(
                    f"G8_OPEN_VOLUME_HEADROOM_EXHAUSTED: Active account volume {book_exp['total_committed_volume']:.2f} lots leaves insufficient equity lot headroom on {equity:.2f} {account.currency}."
                )
            else:
                rejected.append(
                    f"G8_INSUFFICIENT_EQUITY_FOR_MIN_LOT: Equity {equity:.2f} {account.currency} insufficient for safe {min_lot_cfg:.2f} lot with {stop_dist:.2f} USD stop."
                )
        else:
            if (risk_budget > 0 or realized_loss_today > 0) and (book_risk + actual_risk) > effective_budget + 1e-6:
                rejected.append(
                    f"G8_CUMULATIVE_RISK_EXCEEDED: Candidate risk {actual_risk:.2f} {account.currency} + open book risk {book_risk:.2f} {account.currency} = {book_risk + actual_risk:.2f} exceeds remaining daily budget {effective_budget:.2f} {account.currency} (realized loss today {realized_loss_today:.2f})."
                )
            else:
                passed.append(
                    f"G8_LOT_SIZING_OK({lot:.2f}lot,risk={actual_risk:.2f},open_pos={book_exp['open_positions_count']},open_lots={book_exp['total_committed_volume']:.2f})"
                )

        # Gate 10: Execution Venue & Live Account Protection Lock
        req_ccy = (
            (getattr(sys_cfg, "required_account_currency", None) or "").strip().upper()
            if sys_cfg is not None
            else ""
        )
        expected_login = int(getattr(sys_cfg, "expected_account_login", 0) or 0) if sys_cfg is not None else 0
        if req_ccy:
            live_ccy = str(getattr(account, "currency", "") or "").strip().upper()
            if live_ccy != req_ccy:
                rejected.append(
                    f"G10_ACCOUNT_CURRENCY_MISMATCH: Account currency '{live_ccy or 'UNKNOWN'}' != required '{req_ccy}'."
                )
        if expected_login and (
            req_ccy
            or strict_sym
            or mode in (ExecutionMode.DEMO_ONLY, ExecutionMode.LIVE_UNLOCKED)
        ):
            live_login = int(getattr(account, "login", 0) or 0)
            if live_login != expected_login:
                rejected.append(
                    f"G10_ACCOUNT_LOGIN_MISMATCH: Account login {live_login} != expected {expected_login}."
                )

        venue = "SHADOW_PAPER"
        if mode in (ExecutionMode.SIMULATION, ExecutionMode.READ_ONLY_LIVE):
            venue = "SHADOW_PAPER"
            if account.is_real_account and account.broker_equity < self.config.min_account_equity_for_live:
                warnings.append(
                    f"Live MT5 account {account.login} has broker_equity={account.broker_equity:.2f} {account.currency} (< {self.config.min_account_equity_for_live}); executing in SHADOW_PAPER ledger."
                )
            passed.append(f"G10_VENUE_LOCKED({venue})")
        elif mode == ExecutionMode.DEMO_ONLY:
            if account.is_real_account:
                rejected.append(
                    f"G10_REAL_ACCOUNT_BLOCKED: Account {account.login} on {account.server} is a REAL account; DEMO_ONLY mode forbids live orders."
                )
            else:
                venue = "MT5_DEMO"
                passed.append("G10_VENUE_DEMO_OK")
        elif mode == ExecutionMode.LIVE_UNLOCKED:
            if account.broker_equity < self.config.min_account_equity_for_live:
                if getattr(self.config, "fallback_to_shadow_on_low_equity", True):
                    venue = "SHADOW_PAPER"
                    warnings.append(
                        f"Live broker equity ({account.broker_equity:.2f} {account.currency}) < minimum required "
                        f"({self.config.min_account_equity_for_live:.2f}); falling back to SHADOW_PAPER ledger for forward testing."
                    )
                    passed.append("G10_VENUE_SHADOW_FALLBACK_LOW_EQUITY")
                else:
                    rejected.append(
                        f"G10_LIVE_EQUITY_TOO_LOW: Live broker equity ({account.broker_equity:.2f} {account.currency}) < minimum required ({self.config.min_account_equity_for_live:.2f})."
                    )
            else:
                venue = "MT5_LIVE"
                passed.append("G10_VENUE_LIVE_UNLOCKED")

        approved = len(rejected) == 0
        risk_pct = round((actual_risk / equity) * 100.0, 3) if equity > 0 else 0.0
        return RiskGateDecision(
            approved=approved,
            target_execution_venue=venue if approved else "BLOCKED",
            approved_lot=lot if approved else 0.0,
            risk_amount_currency=actual_risk if approved else 0.0,
            risk_pct_of_equity=risk_pct if approved else 0.0,
            reward_risk_ratio=rr,
            regime8_dimmer_factor=dimmer,
            passed_gates=passed,
            rejected_reasons=rejected,
            warnings=warnings,
        )

    def validate_execution_slippage(
        self,
        symbol: str,
        requested_price: float,
        executed_price: float,
    ) -> Tuple[bool, float, str]:
        """Verify whether execution price slippage is within max_slippage_points."""
        spec = self.bridge.get_symbol_spec(symbol)
        pt = spec.point if spec.point > 0 else 0.001
        slippage_points = abs(executed_price - requested_price) / pt
        if slippage_points > self.config.max_slippage_points:
            return (
                False,
                slippage_points,
                f"Slippage {slippage_points:.1f} pts exceeds maximum allowed {self.config.max_slippage_points} pts on {symbol}.",
            )
        return True, slippage_points, "Slippage OK"
