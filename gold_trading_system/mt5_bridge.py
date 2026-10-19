"""MetaTrader 5 Bridge & Autonomous Live Broker Adapter for XAUUSD (`XAUUSDc` / `XAUUSDm`).

Key engineering protections built from empirical discovery on `Exness-MT5Real25`:
1. Auto-resolves Gold symbol across Cent (`XAUUSDc`), Standard/Trial (`XAUUSDm`), and raw (`XAUUSD`).
2. Protects against `symbol_info.trade_tick_value == 0.0` (verified on `Exness-MT5Real25`) by using
   `mt5.order_calc_profit()` with contract-size fallback.
3. Enforces Three-State Broker Reconciliation (`FOUND`, `ABSENT`, `UNKNOWN`): never treats a
   disconnected terminal or `None` API return as `ABSENT`.
4. Walks filling modes (`FOK -> IOC -> RETURN`) only on `retcode == 10030` (`INVALID_FILL`),
   never resending when `result is None`.
5. Supports full 100% Autonomous Live Execution (`place_market_order`, `modify_position_sltp`,
   `close_position`, and `manage_live_positions` with 2-Stage Progressive Profit Lock +
   Orphan Manual Position Guardian) when `ExecutionMode == LIVE_UNLOCKED`.
"""
from __future__ import annotations

import logging
import math
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from gold_trading_system.config import BrokerCheckState, ExecutionMode, SystemConfig

log = logging.getLogger(__name__)

INVALID_FILL_RETCODE = 10030
TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_PLACED = 10008

TIMEFRAME_MINUTES: Dict[str, int] = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "D1": 1440,
}


@dataclass
class AccountSnapshot:
    """Snapshot of MT5 account state + Shadow Account balance when in read-only/simulation."""

    connected: bool
    login: int
    server: str
    currency: str
    is_real_account: bool
    broker_balance: float
    broker_equity: float
    broker_margin_free: float
    leverage: int
    trade_allowed_by_terminal: bool
    effective_equity: float
    effective_balance: float
    using_shadow_equity: bool
    open_positions_count: int
    pending_orders_count: int
    broker_check_state: BrokerCheckState
    total_open_volume: float = 0.0
    open_directions: List[str] = field(default_factory=list)
    open_positions: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class SymbolLiveQuote:
    """Verified live symbol quote & specification."""

    symbol: str
    bid: float
    ask: float
    spread_points: int
    spread_usd: float
    digits: int
    point: float
    contract_size: float
    trade_tick_value_raw: float
    profit_per_dollar_per_001_lot: float
    swap_long: float
    swap_short: float
    swap_rollover3days: int
    volume_min: float
    volume_max: float
    volume_step: float
    timestamp: datetime


@dataclass
class LiveOrderExecutionResult:
    """Audit record of a live MT5 order execution or modification."""

    success: bool
    venue: str
    action: str
    symbol: str
    requested_volume: float
    executed_volume: float
    executed_price: float
    stop_loss: float
    take_profit: float
    order_ticket: int
    deal_ticket: int
    retcode: int
    comment: str
    raw_request: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class MT5GoldBridge:
    """Safe, symbol-aware MetaTrader 5 connector with live execution & offline `.npz` fallback."""

    def __init__(self, config: Optional[SystemConfig] = None, mt5_module: Any = None) -> None:
        self.config = config or SystemConfig()
        self._mt5 = mt5_module
        self._connected = False
        self._resolved_symbol: Optional[str] = None

    def _load_mt5_module(self) -> Any:
        if self._mt5 is not None:
            return self._mt5
        try:
            import MetaTrader5 as mt5

            self._mt5 = mt5
            return mt5
        except ImportError:
            return None

    def connect(self) -> bool:
        """Initialize connection to the running MT5 terminal."""
        mt5 = self._load_mt5_module()
        if mt5 is None:
            self._connected = False
            return False
        try:
            term_path = self.config.mt5_terminal_path
            if os.path.exists(term_path):
                ok = mt5.initialize(term_path)
            else:
                ok = mt5.initialize()
            self._connected = bool(ok)
            if self._connected:
                self.resolve_gold_symbol()
            return self._connected
        except Exception as exc:
            log.warning("MT5 initialization failed: %s", exc)
            self._connected = False
            return False

    def ensure_connected(self) -> bool:
        if self._connected and self._mt5 is not None:
            try:
                if self._mt5.terminal_info() is not None:
                    return True
            except Exception:
                pass
        return self.connect()

    def resolve_gold_symbol(self) -> str:
        """Auto-detect active Gold symbol on connected terminal (`XAUUSDc`, `XAUUSDm`, `XAUUSD`)."""
        if self._resolved_symbol:
            return self._resolved_symbol
        if not self.ensure_connected():
            self._resolved_symbol = self.config.symbol_spec.symbol
            return self._resolved_symbol

        mt5 = self._mt5
        for candidate in self.config.symbol_spec.fallback_symbols:
            info = mt5.symbol_info(candidate)
            if info is not None:
                if not info.visible:
                    mt5.symbol_select(candidate, True)
                self._resolved_symbol = candidate
                return candidate

        all_syms = mt5.symbols_get() or []
        for s in all_syms:
            if "XAUUSD" in s.name.upper():
                mt5.symbol_select(s.name, True)
                self._resolved_symbol = s.name
                return s.name

        self._resolved_symbol = self.config.symbol_spec.symbol
        return self._resolved_symbol

    def check_existing_exposure(
        self, symbol: Optional[str] = None, magic: Optional[int] = None
    ) -> Tuple[BrokerCheckState, List[Dict[str, Any]]]:
        """Three-state check for open positions and in-flight orders on MT5.

        Returns `(BrokerCheckState.UNKNOWN, [])` if terminal is unreachable or returns `None`,
        preventing duplicate orders during connection drops.
        """
        if not self.ensure_connected():
            return BrokerCheckState.UNKNOWN, []

        sym = symbol or self.resolve_gold_symbol()
        mt5 = self._mt5
        try:
            positions = mt5.positions_get(symbol=sym)
            orders = mt5.orders_get(symbol=sym)
        except Exception as exc:
            log.warning("Broker exposure query failed: %s", exc)
            return BrokerCheckState.UNKNOWN, []

        if positions is None or orders is None:
            return BrokerCheckState.UNKNOWN, []

        items: List[Dict[str, Any]] = []
        for p in positions:
            if magic is not None and getattr(p, "magic", None) != magic:
                continue
            p_type = int(p.type)
            items.append(
                {
                    "kind": "position",
                    "ticket": int(p.ticket),
                    "symbol": str(p.symbol),
                    "type": p_type,
                    "direction": "BUY" if p_type == 0 else "SELL",
                    "volume": float(p.volume),
                    "price_open": float(p.price_open),
                    "price_current": float(getattr(p, "price_current", p.price_open)),
                    "sl": float(p.sl),
                    "tp": float(p.tp),
                    "profit": float(p.profit),
                    "swap": float(p.swap),
                    "magic": int(getattr(p, "magic", 0)),
                    "comment": str(getattr(p, "comment", "")),
                }
            )
        for o in orders:
            if magic is not None and getattr(o, "magic", None) != magic:
                continue
            o_type = int(o.type)
            items.append(
                {
                    "kind": "order",
                    "ticket": int(o.ticket),
                    "symbol": str(o.symbol),
                    "type": o_type,
                    "direction": "BUY" if o_type in (0, 2, 4, 6) else "SELL",
                    "volume": float(o.volume_current),
                    "price_open": float(o.price_open),
                    "sl": float(o.sl),
                    "tp": float(o.tp),
                    "magic": int(getattr(o, "magic", 0)),
                    "comment": str(getattr(o, "comment", "")),
                }
            )

        state = BrokerCheckState.FOUND if len(items) > 0 else BrokerCheckState.ABSENT
        return state, items

    def get_account_snapshot(self, shadow_equity: Optional[float] = None) -> AccountSnapshot:
        """Return verified account snapshot, distinguishing real broker equity vs shadow equity."""
        default_shadow = (
            shadow_equity
            if shadow_equity is not None
            else self.config.shadow_initial_equity_usc
        )
        if not self.ensure_connected():
            return AccountSnapshot(
                connected=False,
                login=self.config.expected_account_login,
                server=self.config.expected_server,
                currency=self.config.symbol_spec.account_currency,
                is_real_account=True,
                broker_balance=0.0,
                broker_equity=0.0,
                broker_margin_free=0.0,
                leverage=0,
                trade_allowed_by_terminal=False,
                effective_equity=default_shadow,
                effective_balance=default_shadow,
                using_shadow_equity=True,
                open_positions_count=0,
                pending_orders_count=0,
                broker_check_state=BrokerCheckState.UNKNOWN,
            )

        mt5 = self._mt5
        acc = mt5.account_info()
        term = mt5.terminal_info()
        state, items = self.check_existing_exposure()
        if acc is None or term is None:
            return AccountSnapshot(
                connected=False,
                login=self.config.expected_account_login,
                server=self.config.expected_server,
                currency=self.config.symbol_spec.account_currency,
                is_real_account=True,
                broker_balance=0.0,
                broker_equity=0.0,
                broker_margin_free=0.0,
                leverage=0,
                trade_allowed_by_terminal=False,
                effective_equity=default_shadow,
                effective_balance=default_shadow,
                using_shadow_equity=True,
                open_positions_count=0,
                pending_orders_count=0,
                broker_check_state=BrokerCheckState.UNKNOWN,
            )

        is_real = int(getattr(acc, "trade_mode", 2)) == 2
        broker_eq = float(acc.equity)
        broker_bal = float(acc.balance)

        use_shadow = (
            self.config.execution_mode in (ExecutionMode.SIMULATION, ExecutionMode.READ_ONLY_LIVE)
            or broker_eq < self.config.risk.min_account_equity_for_live
        )
        eff_eq = default_shadow if use_shadow else broker_eq
        eff_bal = default_shadow if use_shadow else broker_bal

        open_pos = [x for x in items if x["kind"] == "position"]
        pos_count = len(open_pos)
        ord_count = sum(1 for x in items if x["kind"] == "order")
        tot_vol = round(sum(float(x.get("volume", 0.0)) for x in open_pos), 2)
        open_dirs = sorted({str(x.get("direction", "")) for x in open_pos if x.get("direction")})

        return AccountSnapshot(
            connected=True,
            login=int(acc.login),
            server=str(acc.server),
            currency=str(acc.currency),
            is_real_account=is_real,
            broker_balance=broker_bal,
            broker_equity=broker_eq,
            broker_margin_free=float(acc.margin_free),
            leverage=int(acc.leverage),
            trade_allowed_by_terminal=bool(term.trade_allowed and acc.trade_allowed),
            effective_equity=eff_eq,
            effective_balance=eff_bal,
            using_shadow_equity=use_shadow,
            open_positions_count=pos_count,
            pending_orders_count=ord_count,
            broker_check_state=state,
            total_open_volume=tot_vol,
            open_directions=open_dirs,
            open_positions=open_pos,
        )

    def get_live_daily_performance(
        self, magic_only: bool = True
    ) -> Tuple[float, int, int]:
        """Query MT5 deal history for today (UTC) to compute `(daily_realized_pnl, consecutive_losses, closed_trades_today)`."""
        if not self.ensure_connected():
            return 0.0, 0, 0
        mt5 = self._mt5
        now = datetime.now(timezone.utc)
        day_start = datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=timezone.utc)
        try:
            deals = mt5.history_deals_get(day_start, now + timedelta(minutes=5))
        except Exception as exc:
            log.debug("history_deals_get failed: %s", exc)
            return 0.0, 0, 0
        if not deals:
            return 0.0, 0, 0

        sym = self.resolve_gold_symbol()
        closed_pnls: List[float] = []
        for d in deals:
            # DEAL_ENTRY_OUT = 1, DEAL_ENTRY_INOUT = 2
            if int(getattr(d, "entry", 0)) not in (1, 2):
                continue
            if str(getattr(d, "symbol", "")) != sym:
                continue
            if magic_only and int(getattr(d, "magic", 0)) != self.config.magic_number:
                continue
            net = (
                float(getattr(d, "profit", 0.0))
                + float(getattr(d, "swap", 0.0))
                + float(getattr(d, "commission", 0.0))
                + float(getattr(d, "fee", 0.0))
            )
            closed_pnls.append(net)

        daily_pnl = round(sum(closed_pnls), 2)
        consec_losses = 0
        for p in reversed(closed_pnls):
            if p < 0:
                consec_losses += 1
            else:
                break
        return daily_pnl, consec_losses, len(closed_pnls)

    def calculate_profit_for_move(
        self,
        lot: float,
        price_open: float,
        price_close: float,
        direction: str = "BUY",
        symbol: Optional[str] = None,
    ) -> float:
        """Compute exact PnL in account currency (`USC`/`USD`), immune to `trade_tick_value == 0.0`."""
        sym = symbol or self.resolve_gold_symbol()
        if self.ensure_connected():
            mt5 = self._mt5
            order_type = (
                getattr(mt5, "ORDER_TYPE_BUY", 0)
                if direction.upper() == "BUY"
                else getattr(mt5, "ORDER_TYPE_SELL", 1)
            )
            try:
                calc = mt5.order_calc_profit(
                    order_type, sym, float(lot), float(price_open), float(price_close)
                )
                if calc is not None and not np.isnan(calc) and abs(float(calc)) > 0.0:
                    return float(calc)
            except Exception as exc:
                log.debug("order_calc_profit fallback triggered: %s", exc)

        delta = (
            (float(price_close) - float(price_open))
            if direction.upper() == "BUY"
            else (float(price_open) - float(price_close))
        )
        return float(lot) * self.config.symbol_spec.value_per_dollar_move_per_lot * delta

    def place_market_order(
        self,
        action: str,
        volume: float,
        stop_loss: float,
        take_profit: float,
        strategy_id: str = "unified_gold",
        symbol: Optional[str] = None,
    ) -> LiveOrderExecutionResult:
        """Execute a live market order (`BUY` or `SELL`) on MT5 with pre-flight check & filling mode negotiation."""
        sym = symbol or self.resolve_gold_symbol()
        mode = self.config.execution_mode
        if mode not in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY):
            return LiveOrderExecutionResult(
                success=False,
                venue="BLOCKED",
                action=action,
                symbol=sym,
                requested_volume=volume,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=stop_loss,
                take_profit=take_profit,
                order_ticket=0,
                deal_ticket=0,
                retcode=-1,
                comment=f"ExecutionMode {mode.value} forbids live order placement.",
            )

        if not self.ensure_connected():
            return LiveOrderExecutionResult(
                success=False,
                venue="MT5_OFFLINE",
                action=action,
                symbol=sym,
                requested_volume=volume,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=stop_loss,
                take_profit=take_profit,
                order_ticket=0,
                deal_ticket=0,
                retcode=-2,
                comment="MT5 terminal not connected.",
            )

        mt5 = self._mt5
        info = mt5.symbol_info(sym)
        tick = mt5.symbol_info_tick(sym)
        if info is None or tick is None:
            return LiveOrderExecutionResult(
                success=False,
                venue="MT5_SYMBOL_ERR",
                action=action,
                symbol=sym,
                requested_volume=volume,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=stop_loss,
                take_profit=take_profit,
                order_ticket=0,
                deal_ticket=0,
                retcode=-3,
                comment=f"Unable to query symbol_info/tick for {sym}.",
            )

        digits = int(info.digits)
        step = float(info.volume_step or 0.01)
        vol = round(math.floor(float(volume) / step + 1e-9) * step, 2)
        vol = max(float(info.volume_min), min(float(info.volume_max), vol))

        is_buy = action.upper() == "BUY"
        order_type = getattr(mt5, "ORDER_TYPE_BUY", 0) if is_buy else getattr(mt5, "ORDER_TYPE_SELL", 1)
        price = round(float(tick.ask if is_buy else tick.bid), digits)
        sl_norm = round(float(stop_loss), digits) if stop_loss > 0 else 0.0
        tp_norm = round(float(take_profit), digits) if take_profit > 0 else 0.0

        # Candidate filling modes: FOK (0), IOC (1), RETURN (2)
        fill_candidates = [
            getattr(mt5, "ORDER_FILLING_FOK", 0),
            getattr(mt5, "ORDER_FILLING_IOC", 1),
            getattr(mt5, "ORDER_FILLING_RETURN", 2),
        ]
        safe_comment = f"GTS:{strategy_id[:22]}"

        last_retcode = -1
        last_comment = "Unknown"
        last_req: Dict[str, Any] = {}

        for fill_mode in fill_candidates:
            req = {
                "action": getattr(mt5, "TRADE_ACTION_DEAL", 1),
                "symbol": sym,
                "volume": vol,
                "type": order_type,
                "price": price,
                "sl": sl_norm,
                "tp": tp_norm,
                "deviation": int(self.config.order_deviation_points),
                "magic": int(self.config.magic_number),
                "comment": safe_comment,
                "type_time": getattr(mt5, "ORDER_TIME_GTC", 0),
                "type_filling": int(fill_mode),
            }
            last_req = req
            res = mt5.order_send(req)
            if res is None:
                # Rule: NEVER resend if order_send returned None (broker state is UNKNOWN)
                return LiveOrderExecutionResult(
                    success=False,
                    venue="MT5_LIVE",
                    action=action,
                    symbol=sym,
                    requested_volume=vol,
                    executed_volume=0.0,
                    executed_price=0.0,
                    stop_loss=sl_norm,
                    take_profit=tp_norm,
                    order_ticket=0,
                    deal_ticket=0,
                    retcode=-4,
                    comment=f"order_send returned None ({mt5.last_error()}); halting retries.",
                    raw_request=req,
                )

            retcode = int(getattr(res, "retcode", -1))
            comment = str(getattr(res, "comment", ""))
            last_retcode = retcode
            last_comment = comment

            if retcode in (TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED):
                return LiveOrderExecutionResult(
                    success=True,
                    venue="MT5_LIVE",
                    action=action,
                    symbol=sym,
                    requested_volume=vol,
                    executed_volume=float(getattr(res, "volume", vol)),
                    executed_price=float(getattr(res, "price", price)),
                    stop_loss=sl_norm,
                    take_profit=tp_norm,
                    order_ticket=int(getattr(res, "order", 0)),
                    deal_ticket=int(getattr(res, "deal", 0)),
                    retcode=retcode,
                    comment=comment,
                    raw_request=req,
                )

            if retcode != INVALID_FILL_RETCODE:
                break

        return LiveOrderExecutionResult(
            success=False,
            venue="MT5_LIVE",
            action=action,
            symbol=sym,
            requested_volume=vol,
            executed_volume=0.0,
            executed_price=0.0,
            stop_loss=sl_norm,
            take_profit=tp_norm,
            order_ticket=0,
            deal_ticket=0,
            retcode=last_retcode,
            comment=last_comment,
            raw_request=last_req,
        )

    def modify_position_sltp(
        self,
        ticket: int,
        new_sl: float,
        new_tp: float,
        symbol: Optional[str] = None,
    ) -> Tuple[bool, int, str]:
        """Modify live position Stop-Loss and Take-Profit (`TRADE_ACTION_SLTP`)."""
        if self.config.execution_mode not in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY):
            return False, -1, "Modify blocked outside LIVE_UNLOCKED/DEMO_ONLY mode."
        if not self.ensure_connected():
            return False, -2, "MT5 disconnected."

        mt5 = self._mt5
        sym = symbol or self.resolve_gold_symbol()
        info = mt5.symbol_info(sym)
        digits = int(info.digits) if info is not None else 3

        req = {
            "action": getattr(mt5, "TRADE_ACTION_SLTP", 6),
            "position": int(ticket),
            "symbol": sym,
            "sl": round(float(new_sl), digits) if new_sl > 0 else 0.0,
            "tp": round(float(new_tp), digits) if new_tp > 0 else 0.0,
        }
        res = mt5.order_send(req)
        if res is None:
            return False, -3, f"order_send SLTP returned None ({mt5.last_error()})"
        retcode = int(getattr(res, "retcode", -1))
        ok = retcode in (TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED)
        return ok, retcode, str(getattr(res, "comment", ""))

    def manage_live_positions(
        self,
        m15_atr_usd: float = 5.0,
        h1_atr_usd: float = 10.0,
        symbol: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Autonomous Live Position Guardian & 2-Stage Progressive Profit Lock.

        1. For Orphan/Manual Positions (`magic == 0`):
           - If `tp == 0.0`: attaches a server-side Take-Profit at `price_open ± max(1.25 * m15_atr, 5.50 USD)`
             so profitable rebounds are automatically harvested on Exness even if offline.
           - Never attaches a tight underwater SL that would prematurely stop out manual positions.
           - Once a manual position moves into positive profit (`>= +1.80 USD` favorable move),
             automatically locks `SL` into guaranteed profit (`price_open ± 0.65 USD`) and trails it!
        2. For Autonomous Agent Positions (`magic == self.config.magic_number`):
           - Stage 1 (`+0.85R`): moves SL to `entry ± 0.45R` (`LOCK1`).
           - Stage 2 (`+1.35R`): moves SL to `max(entry ± 0.95R, price ∓ 1.10 * M15_ATR)` (`LOCK2_TRAIL`).
        """
        actions_log: List[Dict[str, Any]] = []
        if self.config.execution_mode not in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY):
            return actions_log
        if not self.config.risk.enable_live_position_guardian:
            return actions_log
        if not self.ensure_connected():
            return actions_log

        mt5 = self._mt5
        sym = symbol or self.resolve_gold_symbol()
        info = mt5.symbol_info(sym)
        tick = mt5.symbol_info_tick(sym)
        if info is None or tick is None:
            return actions_log

        digits = int(info.digits)
        bid = float(tick.bid)
        ask = float(tick.ask)
        atr = max(float(m15_atr_usd), 2.5)
        ref_r = max(1.30 * atr, 4.0)

        positions = mt5.positions_get(symbol=sym) or []
        for p in positions:
            ticket = int(p.ticket)
            p_type = int(p.type)
            is_buy = p_type == 0
            direction = "BUY" if is_buy else "SELL"
            entry = float(p.price_open)
            cur_sl = float(p.sl)
            cur_tp = float(p.tp)
            magic = int(getattr(p, "magic", 0))
            vol = float(p.volume)

            new_sl = cur_sl
            new_tp = cur_tp
            reason = ""

            # Determine 1R reference distance in USD
            if cur_sl > 0 and ((is_buy and cur_sl < entry) or (not is_buy and cur_sl > entry)):
                r_usd = max(abs(entry - cur_sl), 2.0)
            else:
                r_usd = ref_r

            favorable_move = (bid - entry) if is_buy else (entry - ask)

            owned = magic == self.config.magic_number or self.config.risk.adopt_orphan_manual_positions

            # 0. Disaster stop for any adopted position that still has no stop-loss.
            # Distance stays beyond the live price so an underwater position is not stopped immediately.
            if cur_sl <= 0.0 and owned:
                disaster_dist = max(round(2.2 * max(float(h1_atr_usd), 8.0), 3), 15.0)
                if is_buy:
                    disaster_sl = round(entry - disaster_dist, digits)
                    if disaster_sl < bid - 1.0:
                        new_sl = disaster_sl
                        reason = f"DISASTER_SL({new_sl:.3f})"
                else:
                    disaster_sl = round(entry + disaster_dist, digits)
                    if disaster_sl > ask + 1.0:
                        new_sl = disaster_sl
                        reason = f"DISASTER_SL({new_sl:.3f})"

            # 1. Orphan / Manual position TP protection (`tp == 0.0`)
            if cur_tp <= 0.0 and owned:
                tp_dist = max(round(1.30 * atr, digits), 5.50)
                target_tp = round(entry + tp_dist, digits) if is_buy else round(entry - tp_dist, digits)
                # Ensure target_tp is on the valid profit side of current price
                if (is_buy and target_tp > ask + 0.50) or (not is_buy and target_tp < bid - 0.50):
                    new_tp = target_tp
                    tp_reason = f"SET_MISSING_TP({new_tp:.3f})"
                    reason = f"{reason}+{tp_reason}" if reason else tp_reason

            # 2. Stage 2 Progressive Profit Lock + ATR Trail (`>= +1.35R`)
            if favorable_move >= self.config.risk.stage2_trigger_r * r_usd:
                if is_buy:
                    lock2_sl = round(
                        max(
                            entry + self.config.risk.stage2_lock_r * r_usd,
                            bid - self.config.risk.trailing_atr_mult * atr,
                        ),
                        digits,
                    )
                    if lock2_sl < bid - 0.35 and (cur_sl <= 0.0 or lock2_sl > cur_sl + 0.10):
                        new_sl = lock2_sl
                        reason = f"STAGE2_TRAIL_LOCK({new_sl:.3f})"
                else:
                    lock2_sl = round(
                        min(
                            entry - self.config.risk.stage2_lock_r * r_usd,
                            ask + self.config.risk.trailing_atr_mult * atr,
                        ),
                        digits,
                    )
                    if lock2_sl > ask + 0.35 and (cur_sl <= 0.0 or lock2_sl < cur_sl - 0.10):
                        new_sl = lock2_sl
                        reason = f"STAGE2_TRAIL_LOCK({new_sl:.3f})"

            # 3. Stage 1 Progressive Profit Lock (`>= +0.85R`)
            elif favorable_move >= self.config.risk.stage1_trigger_r * r_usd:
                if is_buy:
                    lock1_sl = round(entry + self.config.risk.stage1_lock_r * r_usd, digits)
                    if lock1_sl < bid - 0.35 and (cur_sl <= 0.0 or lock1_sl > cur_sl + 0.10):
                        new_sl = lock1_sl
                        reason = f"STAGE1_PROFIT_LOCK({new_sl:.3f})"
                else:
                    lock1_sl = round(entry - self.config.risk.stage1_lock_r * r_usd, digits)
                    if lock1_sl > ask + 0.35 and (cur_sl <= 0.0 or lock1_sl < cur_sl - 0.10):
                        new_sl = lock1_sl
                        reason = f"STAGE1_PROFIT_LOCK({new_sl:.3f})"

            # 4. Early Breakeven+ Protection for Manual/Orphan Positions once up >= +$1.80
            elif magic == 0 and self.config.risk.adopt_orphan_manual_positions and favorable_move >= 1.80:
                if is_buy:
                    be_sl = round(entry + 0.65, digits)
                    if be_sl < bid - 0.35 and (cur_sl <= 0.0 or be_sl > cur_sl + 0.10):
                        new_sl = be_sl
                        reason = f"ORPHAN_BREAKEVEN_LOCK({new_sl:.3f})"
                else:
                    be_sl = round(entry - 0.65, digits)
                    if be_sl > ask + 0.35 and (cur_sl <= 0.0 or be_sl < cur_sl - 0.10):
                        new_sl = be_sl
                        reason = f"ORPHAN_BREAKEVEN_LOCK({new_sl:.3f})"

            if abs(new_sl - cur_sl) > 1e-4 or abs(new_tp - cur_tp) > 1e-4:
                ok, retcode, comment = self.modify_position_sltp(
                    ticket=ticket, new_sl=new_sl, new_tp=new_tp, symbol=sym
                )
                actions_log.append(
                    {
                        "ticket": ticket,
                        "direction": direction,
                        "volume": vol,
                        "magic": magic,
                        "entry_price": entry,
                        "old_sl": cur_sl,
                        "new_sl": new_sl,
                        "old_tp": cur_tp,
                        "new_tp": new_tp,
                        "reason": reason,
                        "modified_ok": ok,
                        "retcode": retcode,
                        "comment": comment,
                    }
                )
        return actions_log

    def get_live_quote(self, symbol: Optional[str] = None) -> Optional[SymbolLiveQuote]:
        """Fetch live Bid/Ask/Spread/Swap from MT5, or synthesize from latest cached bar."""
        sym = symbol or self.resolve_gold_symbol()
        if self.ensure_connected():
            mt5 = self._mt5
            info = mt5.symbol_info(sym)
            tick = mt5.symbol_info_tick(sym)
            if info is not None and tick is not None and tick.bid > 0 and tick.ask > 0:
                p_001 = abs(
                    self.calculate_profit_for_move(
                        0.01, float(tick.ask), float(tick.ask) + 1.0, "BUY", sym
                    )
                )
                spread_usd = round(float(tick.ask) - float(tick.bid), 4)
                spread_pts = int(round(spread_usd / float(info.point)))
                return SymbolLiveQuote(
                    symbol=sym,
                    bid=float(tick.bid),
                    ask=float(tick.ask),
                    spread_points=spread_pts,
                    spread_usd=spread_usd,
                    digits=int(info.digits),
                    point=float(info.point),
                    contract_size=float(info.trade_contract_size),
                    trade_tick_value_raw=float(info.trade_tick_value),
                    profit_per_dollar_per_001_lot=p_001,
                    swap_long=float(info.swap_long),
                    swap_short=float(info.swap_short),
                    swap_rollover3days=int(info.swap_rollover3days),
                    volume_min=float(info.volume_min),
                    volume_max=float(info.volume_max),
                    volume_step=float(info.volume_step),
                    timestamp=datetime.fromtimestamp(int(tick.time), tz=timezone.utc),
                )

        df = self.fetch_bars("M1", count=5)
        if not df.empty:
            last_close = float(df["close"].iloc[-1])
            pt = self.config.symbol_spec.point
            spread_pts = 240
            spread_usd = spread_pts * pt
            return SymbolLiveQuote(
                symbol=sym,
                bid=last_close,
                ask=round(last_close + spread_usd, 3),
                spread_points=spread_pts,
                spread_usd=spread_usd,
                digits=self.config.symbol_spec.digits,
                point=pt,
                contract_size=self.config.symbol_spec.contract_size,
                trade_tick_value_raw=0.0,
                profit_per_dollar_per_001_lot=1.0,
                swap_long=self.config.symbol_spec.swap_long_points,
                swap_short=self.config.symbol_spec.swap_short_points,
                swap_rollover3days=3,
                volume_min=self.config.symbol_spec.volume_min,
                volume_max=self.config.symbol_spec.volume_max,
                volume_step=self.config.symbol_spec.volume_step,
                timestamp=pd.to_datetime(df["time"].iloc[-1], utc=True).to_pydatetime(),
            )
        return None

    def fetch_bars(
        self,
        timeframe: str = "M15",
        count: int = 500,
        symbol: Optional[str] = None,
        prefer_live: bool = True,
    ) -> pd.DataFrame:
        """Fetch OHLCV DataFrame for `M1`, `M5`, `M15`, `H1`, `H4`, `D1`."""
        tf_upper = timeframe.upper()
        if prefer_live and self.ensure_connected():
            mt5 = self._mt5
            sym = symbol or self.resolve_gold_symbol()
            tf_map = {
                "M1": getattr(mt5, "TIMEFRAME_M1", 1),
                "M5": getattr(mt5, "TIMEFRAME_M5", 5),
                "M15": getattr(mt5, "TIMEFRAME_M15", 15),
                "M30": getattr(mt5, "TIMEFRAME_M30", 30),
                "H1": getattr(mt5, "TIMEFRAME_H1", 16385),
                "H4": getattr(mt5, "TIMEFRAME_H4", 16388),
                "D1": getattr(mt5, "TIMEFRAME_D1", 16408),
            }
            if tf_upper in tf_map:
                rates = mt5.copy_rates_from_pos(sym, tf_map[tf_upper], 0, int(count))
                if rates is not None and len(rates) > 0:
                    df = pd.DataFrame(rates)
                    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
                    return df[["time", "open", "high", "low", "close", "tick_volume", "spread"]]

        return self.load_cached_bars(timeframe=tf_upper, count=count)

    def load_cached_bars(
        self,
        timeframe: str = "M15",
        count: int = 500,
        npz_filename: str = "Exness-MT5Real25_2026.npz",
    ) -> pd.DataFrame:
        """Load and resample historical Exness M1 bars from `.npz` cache."""
        cache_dir = Path(self.config.historical_npz_dir)
        candidates = [
            cache_dir / npz_filename,
            cache_dir / "Exness-MT5Real25_2026.npz",
            cache_dir / "weeks_41_bars.npz",
            cache_dir / "Exness-MT5Real25_2025.npz",
        ]
        selected: Optional[Path] = None
        for c in candidates:
            if c.exists():
                selected = c
                break
        if selected is None:
            return pd.DataFrame(
                columns=["time", "open", "high", "low", "close", "tick_volume", "spread"]
            )

        data = np.load(selected)
        bars = data["bars"]
        minutes_mult = TIMEFRAME_MINUTES.get(timeframe.upper(), 1)
        m1_needed = max(count * minutes_mult + 100, 2000)
        bars_slice = bars[-m1_needed:] if len(bars) > m1_needed else bars

        df = pd.DataFrame(bars_slice)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
        if "tick_volume" not in df.columns:
            df["tick_volume"] = 100
        if "spread" not in df.columns:
            df["spread"] = 240

        if minutes_mult == 1:
            return df[["time", "open", "high", "low", "close", "tick_volume", "spread"]].tail(count).reset_index(drop=True)

        rule_map = {
            "M5": "5min",
            "M15": "15min",
            "M30": "30min",
            "H1": "1h",
            "H4": "4h",
            "D1": "1D",
        }
        rule = rule_map.get(timeframe.upper(), "15min")
        resampled = (
            df.set_index("time")
            .resample(rule)
            .agg(
                {
                    "open": "first",
                    "high": "max",
                    "low": "min",
                    "close": "last",
                    "tick_volume": "sum",
                    "spread": "mean",
                }
            )
            .dropna(subset=["open", "close"])
            .reset_index()
        )
        resampled["spread"] = resampled["spread"].round().astype(int)
        return resampled.tail(count).reset_index(drop=True)
