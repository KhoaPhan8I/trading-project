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
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set, Tuple

from gold_trading_system.config import BrokerCheckState, ExecutionMode, RiskGovernorConfig
from gold_trading_system.data_engine import MultiTimeframeGoldSnapshot
from gold_trading_system.mt5_bridge import AccountSnapshot, MT5GoldBridge
from gold_trading_system.strategies import TradeSignalCandidate


@dataclass
class PortfolioRiskState:
    """Mutable session/daily risk state tracked across executions."""

    daily_realized_pnl_currency: float = 0.0
    peak_equity_currency: float = 1000.0
    current_equity_currency: float = 1000.0
    consecutive_losses: int = 0
    cooldown_until_ts: float = 0.0
    manual_halt_reason: str = ""
    seen_signal_ids: Set[str] = field(default_factory=set)
    open_shadow_positions: int = 0
    open_directions: Set[str] = field(default_factory=set)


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


class GoldRiskGovernor:
    """Fail-closed 10-Stage Risk Governor for XAUUSD."""

    def __init__(self, config: RiskGovernorConfig, bridge: MT5GoldBridge) -> None:
        self.config = config
        self.bridge = bridge

    def calculate_safe_lot_size(
        self,
        equity: float,
        entry_price: float,
        stop_loss: float,
        action: str,
        symbol: str,
        regime8_mae_usd: float = 45.0,
    ) -> Tuple[float, float, float]:
        """Compute deterministic lot size immune to `trade_tick_value == 0.0`.

        Returns `(approved_lot, actual_risk_currency, regime8_dimmer_factor)`.
        """
        stop_dist = abs(float(entry_price) - float(stop_loss))
        if stop_dist <= 0.0 or equity <= 0.0:
            return 0.0, 0.0, 1.0

        # Regime8 volatility dimmer (from orca/dca-bot Track D/F):
        # If 8-week trailing MAE exceeds $88, scale down risk by 50%.
        dimmer = 1.0
        if regime8_mae_usd >= self.config.regime8_mae_danger_threshold_usd:
            dimmer = 0.50

        target_risk_curr = min(
            equity * (self.config.risk_per_trade_pct / 100.0) * dimmer,
            self.config.hard_max_risk_currency,
        )

        # Calculate exact loss for 0.01 lot over `stop_dist` via MT5 bridge (order_calc_profit safe)
        sl_price = (
            entry_price - stop_dist if action.upper() == "BUY" else entry_price + stop_dist
        )
        loss_per_001 = abs(
            self.bridge.calculate_profit_for_move(
                lot=0.01,
                price_open=entry_price,
                price_close=sl_price,
                direction=action,
                symbol=symbol,
            )
        )
        if loss_per_001 <= 0.0:
            loss_per_001 = 0.01 * self.bridge.config.symbol_spec.value_per_dollar_move_per_lot * stop_dist

        raw_units_of_001 = target_risk_curr / max(loss_per_001, 1e-6)
        lot_from_risk = math.floor(raw_units_of_001) * 0.01

        # Anti-annihilation equity ceiling: max 0.01 lot per `equity_per_min_lot` ($10 USC/USD)
        max_lot_by_equity = math.floor(equity / max(self.config.equity_per_min_lot, 1.0)) * 0.01

        lot = min(lot_from_risk, max_lot_by_equity, self.config.hard_max_lot)
        # Permit 0.01 min lot when equity ceiling allows it and 0.01 lot risk <= 2.5% of equity (and <= hard_max_risk_currency)
        max_min_lot_risk = min(equity * 0.025, self.config.hard_max_risk_currency)
        if lot < 0.01 and max_lot_by_equity >= 0.01 and loss_per_001 <= max_min_lot_risk:
            lot = 0.01

        lot = round(max(0.0, lot), 2)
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

        if candidate.action not in ("BUY", "SELL"):
            return RiskGateDecision(
                approved=False,
                target_execution_venue="BLOCKED",
                approved_lot=0.0,
                risk_amount_currency=0.0,
                risk_pct_of_equity=0.0,
                reward_risk_ratio=0.0,
                regime8_dimmer_factor=1.0,
                passed_gates=[],
                rejected_reasons=["Signal action is HOLD (no trade requested)."],
            )

        equity = max(account.effective_equity, 0.0)

        # Gate 1: Manual Halt / Loss-Streak Cooldown / Daily Loss / Max Drawdown / Daily Target Lock
        if portfolio_state.manual_halt_reason:
            rejected.append(f"G1_HALT: Manual halt active ({portfolio_state.manual_halt_reason}).")
        if portfolio_state.cooldown_until_ts > now:
            rejected.append("G1_COOLDOWN: Consecutive loss cooldown active.")
        if portfolio_state.consecutive_losses >= self.config.max_consecutive_losses:
            rejected.append(
                f"G1_LOSS_STREAK: Consecutive losses ({portfolio_state.consecutive_losses}) >= max ({self.config.max_consecutive_losses})."
            )
        if equity > 0:
            daily_loss_pct = (-portfolio_state.daily_realized_pnl_currency / equity) * 100.0
            if daily_loss_pct >= self.config.max_daily_loss_pct:
                rejected.append(
                    f"G1_DAILY_LOSS: Daily loss {daily_loss_pct:.2f}% >= limit {self.config.max_daily_loss_pct:.2f}%."
                )
            daily_gain_pct = (portfolio_state.daily_realized_pnl_currency / equity) * 100.0
            if daily_gain_pct >= self.config.daily_profit_target_pct:
                rejected.append(
                    f"G1_DAILY_TARGET_LOCKED: Daily profit target reached ({daily_gain_pct:.2f}% >= {self.config.daily_profit_target_pct:.2f}%). Standing down."
                )
        if portfolio_state.peak_equity_currency > 0:
            dd_pct = (
                (portfolio_state.peak_equity_currency - equity)
                / portfolio_state.peak_equity_currency
            ) * 100.0
            if dd_pct >= self.config.max_drawdown_pct:
                rejected.append(
                    f"G1_MAX_DRAWDOWN: Drawdown {dd_pct:.2f}% >= limit {self.config.max_drawdown_pct:.2f}%."
                )
        if not rejected:
            passed.append("G1_CIRCUIT_BREAKERS_OK")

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
            combined_dirs = set(portfolio_state.open_directions) | set(account.open_directions)
        else:
            total_open = account.open_positions_count + portfolio_state.open_shadow_positions
            combined_dirs = set(portfolio_state.open_directions) | set(account.open_directions)

        opposing_dir = "SELL" if candidate.action == "BUY" else "BUY"
        if opposing_dir in combined_dirs:
            rejected.append(
                f"G3_DIRECTIONAL_CONFLICT: Existing open {opposing_dir} position conflicts with new {candidate.action} signal (hedging forbidden)."
            )
        elif total_open >= self.config.max_open_positions:
            rejected.append(
                f"G3_EXPOSURE_CAP: Open positions ({total_open}) >= max_open_positions ({self.config.max_open_positions})."
            )
        elif (
            mode in (ExecutionMode.DEMO_ONLY, ExecutionMode.LIVE_UNLOCKED)
            and account.total_open_volume >= self.config.max_total_open_lots
        ):
            rejected.append(
                f"G3_VOLUME_CAP: Total open volume ({account.total_open_volume:.2f} lot) >= max_total_open_lots ({self.config.max_total_open_lots:.2f} lot)."
            )
        else:
            passed.append(f"G3_EXPOSURE_OK({total_open}/{self.config.max_open_positions})")

        # Gate 4: Live Spread & Rollover Liquidity Gate
        if snapshot.spread_points > self.config.max_spread_points:
            rejected.append(
                f"G4_SPREAD_TOO_WIDE: Spread {snapshot.spread_points} pts > max {self.config.max_spread_points} pts."
            )
        else:
            passed.append(f"G4_SPREAD_OK({snapshot.spread_points}pts)")

        # Gate 5: Mandatory Hard Stop-Loss & ATR Stop Width Gate
        stop_dist = abs(candidate.entry_price - candidate.stop_loss)
        if candidate.stop_loss <= 0.0 or stop_dist < self.config.min_stop_distance_usd:
            rejected.append(
                f"G5_INVALID_SL: Mandatory hard SL missing or too tight ({stop_dist:.2f} USD < {self.config.min_stop_distance_usd:.2f} USD)."
            )
        elif (
            candidate.atr_reference_usd > 0
            and stop_dist > self.config.max_stop_atr_mult * candidate.atr_reference_usd
        ):
            rejected.append(
                f"G5_SL_TOO_WIDE: Stop distance {stop_dist:.2f} USD > {self.config.max_stop_atr_mult}x ATR ({candidate.atr_reference_usd:.2f})."
            )
        else:
            passed.append(f"G5_STOP_LOSS_OK({stop_dist:.2f}USD)")

        # Gate 6: Minimum Reward:Risk Floor
        tp_dist = abs(candidate.take_profit_1 - candidate.entry_price)
        rr = round(tp_dist / max(stop_dist, 1e-6), 2)
        if rr < self.config.min_rr_ratio:
            rejected.append(
                f"G6_RR_FLOOR: Reward:Risk {rr:.2f} < minimum {self.config.min_rr_ratio:.2f}."
            )
        else:
            passed.append(f"G6_RR_OK({rr:.2f})")

        # Gate 7: Exness Swap-Long & Wednesday 3x Rollover Guard
        if (
            self.config.enforce_swap_long_rollover_guard
            and candidate.action == "BUY"
            and snapshot.swap_long_points < -200.0
        ):
            ts_dt = snapshot.timestamp
            if ts_dt.weekday() == 2 and ts_dt.hour >= 21:
                rejected.append(
                    f"G7_WEDNESDAY_3X_SWAP_LONG: Blocked late Wednesday BUY entry before 3x negative swap rollover ({snapshot.swap_long_points} pts/day)."
                )
            elif ts_dt.hour >= self.config.rollover_blackout_start_hour:
                warnings.append(
                    f"G7_SWAP_WARNING: Long position near rollover carries negative swap ({snapshot.swap_long_points} pts/day)."
                )
                passed.append("G7_SWAP_CHECKED_WITH_WARNING")
            else:
                passed.append("G7_SWAP_OK")
        else:
            passed.append("G7_SWAP_OK")

        # Gate 8 & 9: Deterministic Safe Position Sizing & Equity Ceiling
        lot, actual_risk, dimmer = self.calculate_safe_lot_size(
            equity=equity,
            entry_price=candidate.entry_price,
            stop_loss=candidate.stop_loss,
            action=candidate.action,
            symbol=candidate.symbol,
            regime8_mae_usd=snapshot.regime8_mae_usd,
        )
        if lot < 0.01:
            rejected.append(
                f"G8_INSUFFICIENT_EQUITY_FOR_MIN_LOT: Equity {equity:.2f} {account.currency} insufficient for safe 0.01 lot with {stop_dist:.2f} USD stop."
            )
        else:
            passed.append(f"G8_LOT_SIZING_OK({lot:.2f}lot,risk={actual_risk:.2f})")

        # Gate 10: Execution Venue & Live Account Protection Lock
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
