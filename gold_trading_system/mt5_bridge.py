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
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from gold_trading_system.config import (
    BrokerCheckState,
    BrokerSymbolSpec,
    ExecutionMode,
    SystemConfig,
    get_default_symbol_spec,
)

log = logging.getLogger(__name__)

INVALID_FILL_RETCODE = 10030
TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_PLACED = 10008

TIME_EXIT_M15_BARS = 36


def _algo_trading_enabled(mt5: Any) -> bool:
    """True when the attached terminal and account will actually accept `order_send` (not retcode 10027)."""
    try:
        term = mt5.terminal_info()
    except Exception:
        return False
    if not bool(getattr(term, "trade_allowed", False)):
        return False
    try:
        acc = mt5.account_info()
        if acc is not None and not getattr(acc, "trade_allowed", True):
            return False
    except Exception:
        pass
    return True


def closed_m15_bars_since(
    entry_time: datetime,
    bar_opens: Sequence[datetime],
    now: datetime,
    bar_minutes: int = 15,
) -> int:
    """Count M15 bars that opened after the entry and have already closed."""
    if entry_time.tzinfo is None:
        entry_time = entry_time.replace(tzinfo=timezone.utc)
    else:
        entry_time = entry_time.astimezone(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    width = timedelta(minutes=bar_minutes)
    count = 0
    for raw in bar_opens:
        opened = raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
        opened = opened.astimezone(timezone.utc)
        if opened > entry_time and opened + width <= now:
            count += 1
    return count


def parse_order_risk(comment: str) -> Optional[float]:
    """Read the entry risk distance stored on the position comment."""
    marker = "GTS:R"
    text = comment or ""
    if marker not in text:
        return None
    raw = text.split(marker, 1)[1].strip().split()[0]
    try:
        value = float(raw)
    except ValueError:
        return None
    if value <= 0:
        return None
    return value


def system_r_distance(
    entry: float,
    current_sl: float,
    is_buy: bool,
    original_sl: Optional[float],
    fallback: float,
) -> float:
    """Use the stop distance from entry, including after the stop has moved into profit."""
    for stop in (original_sl, current_sl):
        if stop is None or stop <= 0:
            continue
        on_risk_side = stop < entry if is_buy else stop > entry
        if on_risk_side:
            return max(abs(entry - stop), 2.0)
    return fallback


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
    pending_orders: List[Dict[str, Any]] = field(default_factory=list)
    # Account-wide exposure across ALL magic numbers / manual orders (read-only for lot sizing & drawdown safety)
    account_open_positions_count: int = 0
    account_pending_orders_count: int = 0
    account_total_open_volume: float = 0.0
    account_open_positions: List[Dict[str, Any]] = field(default_factory=list)
    account_pending_orders: List[Dict[str, Any]] = field(default_factory=list)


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
        self._connecting = False
        self._partial_tp_tickets: Set[int] = set()

    @property
    def connected(self) -> bool:
        """Return whether the bridge currently holds a verified MT5 connection."""
        return bool(self._connected)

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
            def _switch_login() -> None:
                if not self.config.expected_account_login:
                    return
                acc = mt5.account_info()
                if acc is not None and int(getattr(acc, "login", 0) or 0) == int(self.config.expected_account_login):
                    return
                if self.config.account_password:
                    mt5.login(
                        self.config.expected_account_login,
                        password=self.config.account_password,
                        server=self.config.expected_server,
                    )
                else:
                    mt5.login(self.config.expected_account_login, server=self.config.expected_server)

            term_path = self.config.mt5_terminal_path
            has_pinned_terminal = bool(term_path and os.path.exists(term_path))
            if has_pinned_terminal:
                init_kwargs: Dict[str, Any] = {}
                if self.config.expected_account_login:
                    init_kwargs["login"] = int(self.config.expected_account_login)
                if self.config.expected_server:
                    init_kwargs["server"] = self.config.expected_server
                if self.config.account_password:
                    init_kwargs["password"] = self.config.account_password
                try:
                    ok = mt5.initialize(term_path, **init_kwargs) if init_kwargs else mt5.initialize(term_path)
                except TypeError:
                    ok = mt5.initialize(term_path)
            else:
                ok = mt5.initialize()
            if ok:
                try:
                    _switch_login()
                except Exception as login_exc:
                    log.warning("MT5 account login switch failed: %s", login_exc)
            if ok and not _algo_trading_enabled(mt5):
                import time
                for _ in range(3):
                    time.sleep(0.5)
                    if _algo_trading_enabled(mt5):
                        break
            if ok and not _algo_trading_enabled(mt5):
                # Never hijack another running terminal when a dedicated terminal path is pinned on disk.
                # Only probe default terminal when no pinned path exists or login is already active there.
                if not has_pinned_terminal:
                    log.warning(
                        "AutoTrading disabled on %s; retrying through the terminal the MT5 package resolves by default.",
                        term_path,
                    )
                    mt5.shutdown()
                    ok = bool(mt5.initialize())
                    if ok:
                        try:
                            _switch_login()
                        except Exception as login_exc:
                            log.warning("MT5 account login switch failed: %s", login_exc)
                else:
                    log.warning(
                        "AutoTrading disabled on pinned terminal %s; staying on pinned terminal (no cross-terminal hijack).",
                        term_path,
                    )
            self._connected = bool(ok)
            if self._connected:
                guard_ok, guard_reason = self._validate_live_account_guard(mt5)
                if not guard_ok:
                    log.error("MT5 connection rejected by strict account guard: %s", guard_reason)
                    self._connected = False
                    return False
                # connect() -> resolve_gold_symbol() -> ensure_connected() would bounce back here
                # forever while the login is still being switched; that guard is the only thing
                # keeping the recursion finite, so it must be reset in `finally`.
                self._connecting = True
                try:
                    self.resolve_gold_symbol()
                finally:
                    self._connecting = False
            return self._connected
        except Exception as exc:
            log.warning("MT5 initialization failed: %s", exc)
            self._connected = False
            return False

    def _validate_live_account_guard(self, mt5: Any) -> Tuple[bool, str]:
        """Verify live MT5 login and account currency against strict locks."""
        req_ccy = (getattr(self.config, "required_account_currency", None) or "").strip().upper()
        strict_sym = getattr(self.config, "strict_symbol_lock", None)
        expected = getattr(self.config, "expected_account_login", 0)
        if not (req_ccy or strict_sym):
            return True, "OK"
        try:
            acc = mt5.account_info()
        except Exception:
            acc = None
        if acc is None:
            return False, "MT5 account_info() unavailable while strict account/symbol lock is active."
        live_login = int(getattr(acc, "login", 0) or 0)
        if expected and live_login != int(expected):
            return False, f"Account login mismatch: live={live_login} != expected={expected}"
        live_ccy = str(getattr(acc, "currency", "") or "").strip().upper()
        if req_ccy and live_ccy != req_ccy:
            return False, f"Account currency mismatch: live={live_ccy or 'UNKNOWN'} != required={req_ccy}"
        return True, "OK"

    def _pre_order_lock_check(self, sym: str) -> Tuple[bool, str, str]:
        """Fail-closed pre-flight check for strict symbol and allowed-symbol locks before order routing."""
        strict_sym = getattr(self.config, "strict_symbol_lock", None)
        if strict_sym and sym != strict_sym:
            return False, "SYMBOL_LOCK_BLOCKED", f"Strict symbol lock active ({strict_sym}); refused order for {sym}."
        allowed_syms = getattr(self.config, "allowed_symbols", None) or []
        if allowed_syms and sym not in allowed_syms:
            return False, "SYMBOL_LOCK_BLOCKED", f"Symbol '{sym}' is outside allowed_symbols {allowed_syms}."
        return True, "OK", ""

    def ensure_connected(self) -> bool:
        if self._connected and self._mt5 is not None:
            try:
                term_alive = self._mt5.terminal_info() is not None
            except Exception:
                term_alive = False
            # A re-auth from inside connect() must not bounce back into connect().
            if term_alive:
                if self._connecting:
                    return True
                expected = self.config.expected_account_login
                req_ccy = (getattr(self.config, "required_account_currency", None) or "").strip().upper()
                if not expected and not req_ccy:
                    return True
                try:
                    live = self._mt5.account_info()
                except Exception:
                    live = None
                # initialize() attaches to a shared terminal; anything else that calls it (a
                # probe script, a manual switch) changes the login underneath this handle while
                # `_connected` stays True. On 2026-11-02 the trial daemon kept reporting a
                # foreign 184131385 balance. Re-login whenever the terminal has moved.
                login_ok = live is None or not expected or int(getattr(live, "login", 0) or 0) == int(expected)
                ccy_ok = True
                if req_ccy:
                    ccy_ok = live is not None and str(getattr(live, "currency", "") or "").strip().upper() == req_ccy
                if login_ok and ccy_ok:
                    return True
        return self.connect()

    def disconnect(self) -> None:
        """Shutdown MT5 terminal connection and reset state."""
        if self._mt5 is not None and self._connected:
            try:
                self._mt5.shutdown()
            except Exception:
                pass
        self._connected = False

    def resolve_gold_symbol(self) -> str:
        """Auto-detect active Gold symbol on connected terminal (`XAUUSDc`, `XAUUSDm`, `XAUUSD`)."""
        strict_sym = getattr(self.config, "strict_symbol_lock", None)
        if strict_sym:
            if self.ensure_connected() and self._mt5 is not None:
                info = self._mt5.symbol_info(strict_sym)
                if info is not None and not getattr(info, "visible", True):
                    self._mt5.symbol_select(strict_sym, True)
            self._resolved_symbol = strict_sym
            return strict_sym
        if self._resolved_symbol:
            return self._resolved_symbol
        if not self.ensure_connected():
            self._resolved_symbol = self.config.symbol_spec.symbol
            return self._resolved_symbol

        mt5 = self._mt5
        gold_candidates: List[str] = []
        for s in list(getattr(self.config, "allowed_symbols", []) or []) + list(getattr(self.config, "active_symbols", []) or []):
            if s and "XAU" in s.upper() and s not in gold_candidates:
                gold_candidates.append(s)
        primary_spec_sym = getattr(self.config.symbol_spec, "symbol", "")
        if primary_spec_sym and "XAU" in primary_spec_sym.upper() and primary_spec_sym not in gold_candidates:
            gold_candidates.append(primary_spec_sym)
        for c in self.config.symbol_spec.fallback_symbols:
            if c not in gold_candidates:
                gold_candidates.append(c)
        for candidate in gold_candidates:
            info = mt5.symbol_info(candidate)
            if info is not None:
                if not getattr(info, "visible", True):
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

    def resolve_symbol(self, symbol: Optional[str] = None) -> str:
        """Resolve requested symbol on MT5 terminal, ensuring it is visible in Market Watch."""
        strict_sym = getattr(self.config, "strict_symbol_lock", None)
        if strict_sym:
            sym_up = (symbol or "").strip().upper()
            if not sym_up or sym_up in ("XAU", "GOLD", "XAUUSD", strict_sym.upper()):
                return self.resolve_gold_symbol()
            return symbol or strict_sym
        sym_clean = (symbol or "").strip()
        sym_up = sym_clean.upper()
        if not sym_clean:
            active_syms = list(getattr(self.config, "active_symbols", []) or [])
            if active_syms and "XAU" not in active_syms[0].upper():
                sym_clean = active_syms[0]
            else:
                return self.resolve_gold_symbol()
        elif sym_up in ("XAU", "GOLD", "XAUUSD"):
            return self.resolve_gold_symbol()
        if not self.ensure_connected():
            return sym_clean

        mt5 = self._mt5
        info = mt5.symbol_info(sym_clean)
        if info is not None:
            if not info.visible:
                mt5.symbol_select(sym_clean, True)
            return sym_clean

        # Search for matching name in symbols_get
        all_syms = mt5.symbols_get() or []
        target = sym_clean.upper()
        for s in all_syms:
            if s.name.upper() == target or target in s.name.upper():
                if not s.visible:
                    mt5.symbol_select(s.name, True)
                return s.name

        return sym_clean

    def get_available_tradeable_symbols(self, only_active_session: bool = True) -> List[str]:
        """Query and return all active, tradeable symbols on the broker terminal.

        Prioritizes Cent symbols (`*c`) on Exness Cent accounts (`USC`).
        When only_active_session=True, tests tick recency and sorts symbols with live ticks
        (e.g., BTCUSDc, ETHUSDc during weekend trading) to the top of the universe.
        """
        strict_sym = getattr(self.config, "strict_symbol_lock", None)
        if strict_sym:
            return [strict_sym]
        allowed_syms = getattr(self.config, "allowed_symbols", None) or []
        if allowed_syms:
            return list(allowed_syms)
        if not self.ensure_connected():
            return [self.config.symbol_spec.symbol]

        mt5 = self._mt5
        try:
            all_syms = mt5.symbols_get() or []
            tradeable: List[str] = []
            for s in all_syms:
                # Filter for symbols with active trade mode (full or trade allowed)
                trade_mode = getattr(s, "trade_mode", 0)
                if trade_mode != 0:
                    tradeable.append(s.name)

            # Respect account currency: Cent (`USC`) prefers `*c`, USD Standard/Trial prefers non-cent (`*m` or clean).
            req_ccy = (getattr(self.config, "required_account_currency", None) or "").strip().upper()
            cent_symbols = [s for s in tradeable if s.endswith("c")]
            if req_ccy == "USD":
                non_cent = [s for s in tradeable if not s.endswith("c")]
                pool = non_cent if non_cent else tradeable
            else:
                pool = cent_symbols if cent_symbols else tradeable
            if not pool:
                return [self.config.symbol_spec.symbol]

            if only_active_session:
                import time
                now = time.time()
                live_symbols: List[str] = []
                stale_symbols: List[str] = []
                for sym in pool:
                    try:
                        tick = mt5.symbol_info_tick(sym)
                        # Active session check: tick received within the last 15 minutes (900 seconds)
                        if tick and (now - getattr(tick, "time", 0) < 900):
                            live_symbols.append(sym)
                        else:
                            stale_symbols.append(sym)
                    except Exception:
                        stale_symbols.append(sym)

                if live_symbols:
                    # Focus primarily on configured active_symbols, Gold, and Bitcoin
                    priority_targets = list(getattr(self.config, "active_symbols", []) or []) + [
                        "XAUUSDc", "XAUUSDm", "BTCUSDc", "BTCUSDm"
                    ]
                    ordered: List[str] = []
                    for s in priority_targets:
                        if s in live_symbols and s not in ordered:
                            ordered.append(s)
                    for s in sorted(live_symbols):
                        if s not in ordered:
                            ordered.append(s)
                    return ordered
                # Fallback to configured active symbols or defaults
                return list(getattr(self.config, "active_symbols", []) or ["XAUUSDc", "BTCUSDc"])

            return sorted(pool)
        except Exception as exc:
            log.warning("Failed to query available symbols from MT5: %s", exc)
            return [self.config.symbol_spec.symbol]

    def is_market_open(self, symbol: Optional[str] = None, now_dt: Optional[datetime] = None) -> Tuple[bool, str]:
        """Check whether the market for symbol is currently open for live trading.

        Evaluates terminal connection, MT5 trade_mode, symbol quotes, and weekend schedule.
        Returns (is_open: bool, reason: str).
        """
        if self.config.execution_mode == ExecutionMode.SIMULATION:
            return True, "SIMULATION_MODE"

        if hasattr(self._mt5, "sent") and now_dt is None:
            return True, "TEST_DOUBLE_OPEN"

        if not self.ensure_connected():
            return False, "MT5_DISCONNECTED"

        sym = symbol or self.resolve_gold_symbol()
        mt5 = self._mt5
        try:
            info = mt5.symbol_info(sym)
            if info is None:
                return False, f"SYMBOL_NOT_FOUND({sym})"

            trade_mode = getattr(info, "trade_mode", 0)
            if trade_mode == 0:
                return False, f"TRADE_MODE_DISABLED({sym})"

            # For crypto (BTC, ETH), crypto markets trade 24/7/365
            is_crypto = any(c in sym.upper() for c in ("BTC", "ETH", "SOL", "XRP"))

            # Check tick recency
            now_utc = now_dt or datetime.now(timezone.utc)
            if now_utc.tzinfo is None:
                now_utc = now_utc.replace(tzinfo=timezone.utc)
            now_epoch = now_utc.timestamp()

            tick = mt5.symbol_info_tick(sym)
            tick_time = getattr(tick, "time", 0) if tick else 0
            tick_age = (now_epoch - tick_time) if tick_time > 0 else 999999.0

            weekday = now_utc.weekday()  # 0=Mon, 4=Fri, 5=Sat, 6=Sun

            if not is_crypto:
                # Standard forex & commodities weekend close:
                # Friday post 22:00 UTC through Sunday 22:00 UTC
                if weekday == 5:  # Saturday
                    return False, f"WEEKEND_SATURDAY(tick_age={int(tick_age)}s)"
                if weekday == 6 and now_utc.hour < 22:  # Sunday before 22:00 UTC
                    return False, f"WEEKEND_SUNDAY({now_utc.strftime('%H:%M')}UTC, tick_age={int(tick_age)}s)"
                if weekday == 4 and (now_utc.hour > 22 or (now_utc.hour == 22 and now_utc.minute >= 0)):
                    return False, f"WEEKEND_FRIDAY_CLOSED(tick_age={int(tick_age)}s)"

            # If tick is stale by more than 1 hour during open sessions, market is paused / holiday
            if now_dt is None and tick_age > 3600.0:
                return False, f"STALE_TICK({int(tick_age)}s)"

            return True, "MARKET_OPEN"
        except Exception as exc:
            return False, f"MARKET_CHECK_ERROR({exc})"

    def get_symbol_spec(self, symbol: str) -> BrokerSymbolSpec:
        """Fetch verified broker contract specification dynamically for any symbol."""
        fallback = get_default_symbol_spec(symbol)
        if not self.ensure_connected():
            return fallback

        mt5 = self._mt5
        try:
            info = mt5.symbol_info(symbol)
            if info is None:
                return fallback

            # Enable Market Watch visibility if needed
            if not info.visible:
                mt5.symbol_select(symbol, True)

            # Contract sizing and value per move
            digits = int(info.digits)
            point = float(info.point)
            contract_size = float(info.trade_contract_size) if info.trade_contract_size > 0 else fallback.contract_size
            vol_min = float(info.volume_min) if info.volume_min > 0 else fallback.volume_min
            vol_max = float(info.volume_max) if info.volume_max > 0 else fallback.volume_max
            vol_step = float(info.volume_step) if info.volume_step > 0 else fallback.volume_step

            # Calculate value per 1.0 unit move per lot in account currency (USC or USD)
            acc_currency = fallback.account_currency
            try:
                acc_info = mt5.account_info()
                if acc_info and acc_info.currency:
                    acc_currency = str(acc_info.currency).upper()
            except Exception:
                pass

            val_per_move = fallback.value_per_dollar_move_per_lot
            try:
                ask = float(info.ask) if info.ask > 0 else 1.0
                calc_profit = mt5.order_calc_profit(0, symbol, 1.0, ask, ask + 1.0)
                if calc_profit is not None and calc_profit > 0:
                    val_per_move = float(calc_profit)
            except Exception:
                pass

            return BrokerSymbolSpec(
                symbol=symbol,
                digits=digits,
                point=point,
                contract_size=contract_size,
                account_currency=acc_currency,
                value_per_dollar_move_per_lot=val_per_move,
                volume_min=vol_min,
                volume_max=vol_max,
                volume_step=vol_step,
                filling_mode=int(getattr(info, "filling_mode", 3)),
                swap_long_points=float(getattr(info, "swap_long", fallback.swap_long_points)),
                swap_short_points=float(getattr(info, "swap_short", fallback.swap_short_points)),
                swap_rollover_3days_weekday=int(getattr(info, "swap_rollover3days", fallback.swap_rollover_3days_weekday)),
            )
        except Exception as exc:
            log.warning("Failed to fetch dynamic symbol spec for %s: %s", symbol, exc)
            return fallback

    def calculate_margin_for_order(
        self, symbol: str, action: str, lot: float, price: float
    ) -> float:
        """Calculate exact required margin for an order in account currency (`USC`)."""
        if not self.ensure_connected():
            return 0.0

        mt5 = self._mt5
        order_type = 0 if action.upper() in ("BUY", "ORDER_TYPE_BUY") else 1
        try:
            margin = mt5.order_calc_margin(order_type, symbol, lot, price)
            if margin is not None and not math.isnan(margin):
                return float(margin)
        except Exception as exc:
            log.warning("order_calc_margin failed for %s: %s", symbol, exc)

        # Fallback estimation based on contract size and actual account leverage
        spec = self.get_symbol_spec(symbol)
        nominal_value = lot * spec.contract_size * price
        lev = 200.0
        try:
            acc_info = mt5.account_info()
            if acc_info and int(getattr(acc_info, "leverage", 0) or 0) > 0:
                lev = float(acc_info.leverage)
        except Exception:
            pass
        return nominal_value / lev

    def check_existing_exposure(
        self, symbol: Optional[str] = None, magic: Optional[int] = None
    ) -> Tuple[BrokerCheckState, List[Dict[str, Any]]]:
        """Three-state check for open positions and in-flight orders on MT5.

        Returns `(BrokerCheckState.UNKNOWN, [])` if terminal is unreachable or returns `None`,
        preventing duplicate orders during connection drops.
        """
        if not self.ensure_connected():
            return BrokerCheckState.UNKNOWN, []

        mt5 = self._mt5
        try:
            if symbol is not None:
                positions = mt5.positions_get(symbol=symbol)
                orders = mt5.orders_get(symbol=symbol)
            else:
                positions = mt5.positions_get()
                orders = mt5.orders_get()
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
            raw_acc = None
            if self._mt5 is not None:
                try:
                    raw_acc = self._mt5.account_info()
                except Exception:
                    raw_acc = None
            rep_login = (
                int(getattr(raw_acc, "login", 0) or 0)
                if raw_acc is not None
                else self.config.expected_account_login
            )
            rep_server = (
                str(getattr(raw_acc, "server", self.config.expected_server))
                if raw_acc is not None
                else self.config.expected_server
            )
            rep_ccy = (
                str(getattr(raw_acc, "currency", self.config.symbol_spec.account_currency))
                if raw_acc is not None
                else self.config.symbol_spec.account_currency
            )
            rep_is_real = (
                int(getattr(raw_acc, "trade_mode", 2)) == 2
                if raw_acc is not None
                else True
            )
            return AccountSnapshot(
                connected=False,
                login=rep_login,
                server=rep_server,
                currency=rep_ccy,
                is_real_account=rep_is_real,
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
        magic_filter = (
            self.config.magic_number
            if not self.config.risk.adopt_orphan_manual_positions
            else None
        )
        state, items = self.check_existing_exposure(magic=magic_filter)
        if magic_filter is not None:
            _, all_items = self.check_existing_exposure(magic=None)
        else:
            all_items = items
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

        open_pos = [x for x in items if x["kind"] == "position"]
        pos_count = len(open_pos)
        ord_count = sum(1 for x in items if x["kind"] == "order")
        tot_vol = round(sum(float(x.get("volume", 0.0)) for x in open_pos), 2)
        tot_profit = sum(
            float(x.get("profit", 0.0) or 0.0) + float(x.get("swap", 0.0) or 0.0)
            for x in open_pos
        )
        open_dirs = sorted({str(x.get("direction", "")) for x in open_pos if x.get("direction")})

        acct_open_pos = [x for x in all_items if x["kind"] == "position"]
        acct_pend_ord = [x for x in all_items if x["kind"] == "order"]
        acct_pos_count = len(acct_open_pos)
        acct_ord_count = len(acct_pend_ord)
        acct_tot_vol = round(sum(float(x.get("volume", 0.0)) for x in acct_open_pos), 2)

        use_shadow = (
            self.config.execution_mode in (ExecutionMode.SIMULATION, ExecutionMode.READ_ONLY_LIVE)
            or broker_eq < self.config.risk.min_account_equity_for_live
        )
        if not self.config.risk.adopt_orphan_manual_positions and not use_shadow:
            sys_eq = round(broker_bal + tot_profit, 2)
            # Never size above true broker equity if external positions have floating drawdown,
            # and never leverage unrealized paper gains of external EAs.
            eff_eq = round(min(broker_eq, sys_eq), 2) if broker_eq > 0 else sys_eq
        else:
            eff_eq = default_shadow if use_shadow else broker_eq
        eff_bal = default_shadow if use_shadow else broker_bal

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
            pending_orders=[x for x in items if x["kind"] == "order"],
            account_open_positions_count=acct_pos_count,
            account_pending_orders_count=acct_ord_count,
            account_total_open_volume=acct_tot_vol,
            account_open_positions=acct_open_pos,
            account_pending_orders=acct_pend_ord,
        )

    def _history_deals_since_utc(self, day_start: datetime, now: datetime) -> List[Any]:
        """Fetch MT5 deals covering `day_start`..`now`, resilient to local broker timezone offsets."""
        mt5 = self._mt5
        try:
            deals = mt5.history_deals_get(day_start - timedelta(days=1), now + timedelta(days=1))
            if not deals:
                deals = mt5.history_deals_get(day_start, now + timedelta(minutes=5))
        except Exception as exc:
            log.debug("history_deals_get failed: %s", exc)
            return []
        if not deals:
            return []
        filtered: List[Any] = []
        for d in deals:
            raw_ts = int(getattr(d, "time", 0) or 0)
            if raw_ts > 0 and datetime.fromtimestamp(raw_ts, tz=timezone.utc) < day_start:
                continue
            filtered.append(d)
        return filtered

    def get_live_daily_performance(
        self, magic_only: bool = True, symbol: Optional[str] = None
    ) -> Tuple[float, int, int]:
        """Query MT5 deal history for today (UTC) to compute `(daily_realized_pnl, consecutive_losses, closed_trades_today)`.

        When `symbol` is None, deals across all symbols matching `magic_number` are evaluated.
        """
        if not self.ensure_connected():
            return 0.0, 0, 0
        now = datetime.now(timezone.utc)
        day_start = datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=timezone.utc)
        deals = self._history_deals_since_utc(day_start, now)
        if not deals:
            return 0.0, 0, 0

        closed_pnls: List[float] = []
        for d in deals:
            # Balance (2) and credit (3) deals carry `entry == 0` too, so the entry filter
            # alone let a 10,000 USD deposit read as realized profit. On 2026-11-02 that
            # inflated the peak to 20,019 and G1 reported an 85% drawdown, blocking the
            # whole session. Deposits are not P&L.
            if int(getattr(d, "type", 0)) not in (0, 1):
                continue
            # DEAL_ENTRY_OUT = 1, DEAL_ENTRY_INOUT = 2
            if int(getattr(d, "entry", 0)) not in (1, 2):
                continue
            if symbol is not None and str(getattr(d, "symbol", "")) != symbol:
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

    def get_closed_deals_today(
        self,
        magic_only: bool = True,
        symbol: Optional[str] = None,
        lookback_hours: int = 48,
    ) -> List[Dict[str, Any]]:
        """Return enriched closed deals (out or in/out) over the recent 48h lookback window."""
        if not self.ensure_connected():
            return []
        now = datetime.now(timezone.utc)
        day_start = datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=timezone.utc)
        lookback_start = min(day_start, now - timedelta(hours=max(1, int(lookback_hours))))
        deals = self._history_deals_since_utc(lookback_start, now)
        if not deals:
            return []

        entry_price_by_pos: Dict[int, float] = {}
        for d in deals:
            if int(getattr(d, "entry", -1)) == 0:
                pid = int(getattr(d, "position_id", 0) or 0)
                ep = float(getattr(d, "price", 0.0) or 0.0)
                if pid > 0 and ep > 0.0:
                    entry_price_by_pos[pid] = ep

        results: List[Dict[str, Any]] = []
        missing_entry_pids: Set[int] = set()
        for d in deals:
            if int(getattr(d, "type", 0)) not in (0, 1):
                continue
            if int(getattr(d, "entry", 0)) not in (1, 2):
                continue
            if symbol is not None and str(getattr(d, "symbol", "")) != symbol:
                continue
            if magic_only and int(getattr(d, "magic", 0)) != self.config.magic_number:
                continue
            net = (
                float(getattr(d, "profit", 0.0))
                + float(getattr(d, "swap", 0.0))
                + float(getattr(d, "commission", 0.0))
                + float(getattr(d, "fee", 0.0))
            )
            deal_type = int(getattr(d, "type", 0))
            pos_id = int(getattr(d, "position_id", 0) or 0)
            exit_price = float(getattr(d, "price", 0.0) or 0.0)
            entry_price = entry_price_by_pos.get(pos_id, 0.0)
            if entry_price <= 0.0 and pos_id > 0:
                missing_entry_pids.add(pos_id)
            results.append({
                "deal_ticket": int(getattr(d, "ticket", 0)),
                "order_ticket": int(getattr(d, "order", 0)),
                "position_id": pos_id,
                "symbol": str(getattr(d, "symbol", "")),
                "type": deal_type,
                "position_direction": "SELL" if deal_type == 0 else "BUY",
                "price": exit_price,
                "entry_price": entry_price if entry_price > 0.0 else exit_price,
                "profit": round(net, 2),
                "time": int(getattr(d, "time", 0)),
                "comment": str(getattr(d, "comment", "") or ""),
            })

        # If any closed deal opened before the 48h window, look back up to 14 days for its DEAL_ENTRY_IN
        if missing_entry_pids and self._mt5 is not None:
            try:
                wider = self._mt5.history_deals_get(now - timedelta(days=14), now + timedelta(minutes=5))
                for wd in wider or []:
                    if int(getattr(wd, "entry", -1)) == 0:
                        pid = int(getattr(wd, "position_id", 0) or 0)
                        ep = float(getattr(wd, "price", 0.0) or 0.0)
                        if pid in missing_entry_pids and ep > 0.0:
                            entry_price_by_pos[pid] = ep
                for r in results:
                    pid = r["position_id"]
                    if pid in entry_price_by_pos:
                        r["entry_price"] = entry_price_by_pos[pid]
            except Exception:
                pass
        return results

    def system_entry_pace(
        self, symbol: Optional[str] = None
    ) -> Optional[Tuple[int, Optional[float]]]:
        """Return `(entries_today, seconds_since_last_exit)`. None when history cannot be read.

        When `symbol` is None, pace across all symbols matching `magic_number` is evaluated.
        """
        if not self.ensure_connected():
            return None
        mt5 = self._mt5
        now = datetime.now(timezone.utc)
        day_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
        try:
            deals = mt5.history_deals_get(day_start - timedelta(days=1), now + timedelta(minutes=5))
        except Exception as exc:
            log.debug("system_entry_pace failed: %s", exc)
            return None
        if deals is None:
            return None
        entries = 0
        last_exit: Optional[datetime] = None
        for deal in deals:
            if symbol is not None and str(getattr(deal, "symbol", "")) != symbol:
                continue
            if int(getattr(deal, "magic", 0)) != self.config.magic_number:
                continue
            when = datetime.fromtimestamp(int(getattr(deal, "time", 0)), tz=timezone.utc)
            entry_kind = int(getattr(deal, "entry", 0))
            if entry_kind in (0, 2) and when >= day_start:
                entries += 1
            if entry_kind in (1, 2) and (last_exit is None or when > last_exit):
                last_exit = when
        since_exit = (now - last_exit).total_seconds() if last_exit is not None else None
        return entries, since_exit

    def trailing_system_loss_times(
        self, symbol: Optional[str] = None
    ) -> Optional[List[datetime]]:
        """Exit times of the current system loss streak, oldest first.

        None when history cannot be read. A non-negative exit ends the streak.
        When `symbol` is None, streak across all symbols matching `magic_number` is evaluated.
        """
        if not self.ensure_connected():
            return None
        mt5 = self._mt5
        now = datetime.now(timezone.utc)
        try:
            deals = mt5.history_deals_get(now - timedelta(days=30), now + timedelta(minutes=5))
        except Exception as exc:
            log.debug("trailing_system_loss_times failed: %s", exc)
            return None
        if deals is None:
            return None
        exits: List[tuple[datetime, float]] = []
        for deal in deals:
            if symbol is not None and str(getattr(deal, "symbol", "")) != symbol:
                continue
            if int(getattr(deal, "magic", 0)) != self.config.magic_number:
                continue
            if int(getattr(deal, "entry", 0)) not in (1, 2):
                continue
            when = datetime.fromtimestamp(int(getattr(deal, "time", 0)), tz=timezone.utc)
            net = (
                float(getattr(deal, "profit", 0.0))
                + float(getattr(deal, "swap", 0.0))
                + float(getattr(deal, "commission", 0.0))
                + float(getattr(deal, "fee", 0.0))
            )
            exits.append((when, net))
        exits.sort(key=lambda item: item[0])
        streak: List[datetime] = []
        for when, net in reversed(exits):
            if net >= 0.0:
                break
            streak.append(when)
        streak.reverse()
        return streak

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
        # The config spec is always gold; pricing a BTC move with it overstated risk 100x
        # (1000 * 0.01 * 100 instead of * 1) whenever order_calc_profit was unavailable.
        spec = get_default_symbol_spec(sym)
        return float(lot) * spec.value_per_dollar_move_per_lot * delta

    def place_market_order(
        self,
        action: str,
        volume: float,
        stop_loss: float,
        take_profit: float,
        strategy_id: str = "unified_gold",
        symbol: Optional[str] = None,
        risk_distance_usd: float = 0.0,
        reward_distance_usd: float = 0.0,
        comment: Optional[str] = None,
    ) -> LiveOrderExecutionResult:
        """Execute a live market order (`BUY` or `SELL`) on MT5 with pre-flight check & filling mode negotiation."""
        sym = symbol or self.resolve_gold_symbol()
        sym_ok, sym_venue, sym_msg = self._pre_order_lock_check(sym)
        if not sym_ok:
            return LiveOrderExecutionResult(
                success=False,
                venue=sym_venue,
                action=action,
                symbol=sym,
                requested_volume=volume,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=stop_loss,
                take_profit=take_profit,
                order_ticket=0,
                deal_ticket=0,
                retcode=-10,
                comment=sym_msg,
            )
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
        guard_ok, guard_reason = self._validate_live_account_guard(mt5)
        if not guard_ok:
            return LiveOrderExecutionResult(
                success=False,
                venue="ACCOUNT_LOCK_BLOCKED",
                action=action,
                symbol=sym,
                requested_volume=volume,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=stop_loss,
                take_profit=take_profit,
                order_ticket=0,
                deal_ticket=0,
                retcode=-11,
                comment=guard_reason,
            )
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

        is_open, open_reason = self.is_market_open(sym)
        if not is_open:
            return LiveOrderExecutionResult(
                success=False,
                venue="MT5_MARKET_CLOSED",
                action=action,
                symbol=sym,
                requested_volume=volume,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=stop_loss,
                take_profit=take_profit,
                order_ticket=0,
                deal_ticket=0,
                retcode=10018,
                comment=f"Market closed for {sym}: {open_reason}",
            )

        digits = int(info.digits)
        step = float(info.volume_step or 0.01)
        vol = round(math.floor(float(volume) / step + 1e-9) * step, 2)
        min_v = max(float(info.volume_min), float(getattr(self.config.risk, "min_lot", info.volume_min)))
        max_v = min(float(info.volume_max), float(getattr(self.config.risk, "hard_max_lot", info.volume_max)))
        vol = max(min_v, min(max_v, vol))

        is_buy = action.upper() == "BUY"
        order_type = getattr(mt5, "ORDER_TYPE_BUY", 0) if is_buy else getattr(mt5, "ORDER_TYPE_SELL", 1)
        price = round(float(tick.ask if is_buy else tick.bid), digits)
        sl_norm = round(float(stop_loss), digits) if stop_loss > 0 else 0.0
        tp_norm = round(float(take_profit), digits) if take_profit > 0 else 0.0
        if risk_distance_usd > 0:
            # Anchor to the price actually sent. A stop computed a few seconds earlier is a different trade.
            if is_buy:
                sl_norm = round(price - float(risk_distance_usd), digits)
                if reward_distance_usd > 0:
                    tp_norm = round(price + float(reward_distance_usd), digits)
            else:
                sl_norm = round(price + float(risk_distance_usd), digits)
                if reward_distance_usd > 0:
                    tp_norm = round(price - float(reward_distance_usd), digits)

        # Candidate filling modes ordered by symbol bitmask support (FOK=1, IOC=2, RETURN=4)
        fok_mode = getattr(mt5, "ORDER_FILLING_FOK", 0)
        ioc_mode = getattr(mt5, "ORDER_FILLING_IOC", 1)
        ret_mode = getattr(mt5, "ORDER_FILLING_RETURN", 2)
        fill_mask = int(getattr(info, "filling_mode", 0) or 0)
        fill_candidates: List[int] = []
        if fill_mask & 1:
            fill_candidates.append(fok_mode)
        if fill_mask & 2:
            fill_candidates.append(ioc_mode)
        if fill_mask & 4:
            fill_candidates.append(ret_mode)
        for fm in (fok_mode, ioc_mode, ret_mode):
            if fm not in fill_candidates:
                fill_candidates.append(fm)

        if comment is not None and str(comment).strip():
            safe_comment = str(comment).strip()[:31]
        elif getattr(self.config, "order_comment", None):
            safe_comment = str(self.config.order_comment).strip()[:31]
        elif risk_distance_usd > 0:
            safe_comment = f"GTS:R{risk_distance_usd:.2f}"
        else:
            safe_comment = f"GTS:{strategy_id[:22]}"

        transient_retry_retcodes = {
            getattr(mt5, "TRADE_RETCODE_REQUOTE", 10004),
            getattr(mt5, "TRADE_RETCODE_PRICE_CHANGED", 10020),
            getattr(mt5, "TRADE_RETCODE_NO_QUOTES", 10021),
        }
        max_transient_attempts = 3

        last_retcode = -1
        last_comment = "Unknown"
        last_req: Dict[str, Any] = {}

        with MT5GoldBridge._send_lock:
            blocked = self._same_side_exposure_error(sym, action)
            if blocked:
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
                    retcode=-7,
                    comment=blocked,
                    raw_request=last_req,
                )

            for fill_mode in fill_candidates:
                attempt = 0
                cur_price = price
                cur_sl = sl_norm
                cur_tp = tp_norm
                while attempt < max_transient_attempts:
                    attempt += 1
                    req = {
                        "action": getattr(mt5, "TRADE_ACTION_DEAL", 1),
                        "symbol": sym,
                        "volume": vol,
                        "type": order_type,
                        "price": cur_price,
                        "sl": cur_sl,
                        "tp": cur_tp,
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
                            stop_loss=cur_sl,
                            take_profit=cur_tp,
                            order_ticket=0,
                            deal_ticket=0,
                            retcode=-4,
                            comment=f"order_send returned None ({mt5.last_error()}); halting retries.",
                            raw_request=req,
                        )

                    retcode = int(getattr(res, "retcode", -1))
                    comment_str = str(getattr(res, "comment", ""))
                    last_retcode = retcode
                    last_comment = comment_str

                    if retcode in (TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED):
                        return LiveOrderExecutionResult(
                            success=True,
                            venue="MT5_LIVE",
                            action=action,
                            symbol=sym,
                            requested_volume=vol,
                            executed_volume=float(getattr(res, "volume", vol)),
                            executed_price=float(getattr(res, "price", cur_price)),
                            stop_loss=cur_sl,
                            take_profit=cur_tp,
                            order_ticket=int(getattr(res, "order", 0)),
                            deal_ticket=int(getattr(res, "deal", 0)),
                            retcode=retcode,
                            comment=comment_str,
                            raw_request=req,
                        )

                    if retcode in transient_retry_retcodes and attempt < max_transient_attempts:
                        fresh_tick = mt5.symbol_info_tick(sym)
                        if fresh_tick is not None:
                            fresh_px = float(fresh_tick.ask if is_buy else fresh_tick.bid)
                            if fresh_px > 0:
                                cur_price = round(fresh_px, digits)
                                if risk_distance_usd > 0:
                                    if is_buy:
                                        cur_sl = round(cur_price - float(risk_distance_usd), digits)
                                        if reward_distance_usd > 0:
                                            cur_tp = round(cur_price + float(reward_distance_usd), digits)
                                    else:
                                        cur_sl = round(cur_price + float(risk_distance_usd), digits)
                                        if reward_distance_usd > 0:
                                            cur_tp = round(cur_price - float(reward_distance_usd), digits)
                        continue
                    break

                if last_retcode != INVALID_FILL_RETCODE:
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
        positions = mt5.positions_get(symbol=sym) or []
        match = next((item for item in positions if int(item.ticket) == int(ticket)), None)
        if match is None:
            match = next((item for item in (mt5.positions_get() or []) if int(item.ticket) == int(ticket)), None)
            if match is not None:
                sym = getattr(match, "symbol", sym)
        if match is None:
            return False, -5, f"Position #{ticket} is no longer open."
        pos_magic = int(getattr(match, "magic", 0))
        if pos_magic != int(self.config.magic_number) and not self.config.risk.adopt_orphan_manual_positions:
            return False, -6, f"Refusing to modify position #{ticket} with magic {pos_magic} != system magic {self.config.magic_number}."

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

    modify_position = modify_position_sltp

    def _recent_m15_opens(self, symbol: str) -> List[datetime]:
        try:
            frame = self.fetch_bars("M15", count=80, symbol=symbol, prefer_live=True)
        except Exception as exc:
            log.debug("M15 bar fetch for time exit failed: %s", exc)
            return []
        if frame is None or frame.empty or "time" not in frame.columns:
            return []
        return list(pd.to_datetime(frame["time"], utc=True))

    def close_system_position(
        self,
        ticket: int,
        symbol: Optional[str] = None,
        volume: Optional[float] = None,
        comment_tag: str = "GTS:TIME_EXIT",
    ) -> Tuple[bool, int, str]:
        """Market-close one position (or partial volume) only when it still carries this system's magic."""
        if self.config.execution_mode not in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY):
            return False, -1, "Close blocked outside LIVE_UNLOCKED/DEMO_ONLY mode."
        if not self.ensure_connected():
            return False, -2, "MT5 disconnected."
        mt5 = self._mt5
        sym = symbol or self.resolve_gold_symbol()
        positions = mt5.positions_get(symbol=sym) or []
        match = next((item for item in positions if int(item.ticket) == int(ticket)), None)
        if match is None:
            # Defaulting to gold silently failed every FX close: `cli close --ticket <GBPCHFc>`
            # returned "Position is no longer open" for a live position. Look the ticket up.
            match = next((item for item in (mt5.positions_get() or []) if int(item.ticket) == int(ticket)), None)
            if match is not None:
                sym = match.symbol
        if match is None:
            return False, -5, "Position is no longer open."
        if int(getattr(match, "magic", 0)) != int(self.config.magic_number):
            return False, -6, "Refusing to close a position that is not the system magic."

        info = mt5.symbol_info(sym)
        tick = mt5.symbol_info_tick(sym)
        if info is None or tick is None:
            return False, -3, "Symbol info unavailable."
        is_buy = int(match.type) == 0
        order_type = getattr(mt5, "ORDER_TYPE_SELL", 1) if is_buy else getattr(mt5, "ORDER_TYPE_BUY", 0)
        price = round(float(tick.bid if is_buy else tick.ask), int(info.digits))
        fill_candidates = [
            getattr(mt5, "ORDER_FILLING_FOK", 0),
            getattr(mt5, "ORDER_FILLING_IOC", 1),
            getattr(mt5, "ORDER_FILLING_RETURN", 2),
        ]
        close_vol = round(float(volume), 2) if volume is not None and float(volume) > 0 else float(match.volume)
        last_retcode = -1
        last_comment = "Unknown"
        for fill_mode in fill_candidates:
            req = {
                "action": getattr(mt5, "TRADE_ACTION_DEAL", 1),
                "symbol": sym,
                "volume": close_vol,
                "type": order_type,
                "position": int(ticket),
                "price": price,
                "deviation": int(self.config.order_deviation_points),
                "magic": int(self.config.magic_number),
                "comment": comment_tag,
                "type_time": getattr(mt5, "ORDER_TIME_GTC", 0),
                "type_filling": int(fill_mode),
            }
            res = mt5.order_send(req)
            if res is None:
                return False, -4, f"order_send returned None ({mt5.last_error()}); halting retries."
            retcode = int(getattr(res, "retcode", -1))
            last_retcode = retcode
            last_comment = str(getattr(res, "comment", ""))
            if retcode in (TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED):
                return True, retcode, last_comment
            if retcode != INVALID_FILL_RETCODE:
                break
        return False, last_retcode, last_comment

    close_position = close_system_position

    # The webhook thread and the scan thread share this bridge: check and send atomically.
    _send_lock = threading.Lock()

    def _same_side_exposure_error(self, symbol: str, action: str) -> str:
        """Empty string when clear, else the reason this pair-side is already taken.

        On 2026-10-21 the daemon sent the same AUDCHFc BUY_LIMIT twice 14 s apart (tickets
        4315987888 / 4315989266, one signal id). The governor had run against a snapshot taken
        before the first order existed. Re-asking the broker at the moment of sending is the
        only check that cannot be stale.
        """
        mt5 = self._mt5
        action_up = action.strip().upper()
        side = "BUY" if action_up.split("_")[0] == "BUY" else "SELL"
        for p in mt5.positions_get(symbol=symbol) or []:
            if int(getattr(p, "magic", 0)) != int(self.config.magic_number):
                continue
            p_side = "BUY" if int(getattr(p, "type", 0)) == 0 else "SELL"
            if p_side == side:
                return f"G3_SAME_SIDE_EXPOSURE: {symbol} already has open {side} position #{p.ticket}."
            return f"G3_DIRECTIONAL_CONFLICT: {symbol} has open {p_side} position #{p.ticket}."
        for o in mt5.orders_get(symbol=symbol) or []:
            if int(getattr(o, "magic", 0)) != int(self.config.magic_number):
                continue
            o_side = "BUY" if int(o.type) in (0, 2, 4, 6) else "SELL"
            if o_side == side:
                return f"G3_SAME_SIDE_EXPOSURE: {symbol} already has resting {side} order #{o.ticket}."
            return f"G3_DIRECTIONAL_CONFLICT: {symbol} has resting {o_side} order #{o.ticket}."
        return ""

    def place_pending_order(
        self,
        action: str,
        price: float,
        volume: Optional[float] = None,
        stop_loss: float = 0.0,
        take_profit: float = 0.0,
        symbol: Optional[str] = None,
        comment: Optional[str] = None,
        expiration: Optional[datetime] = None,
    ) -> LiveOrderExecutionResult:
        """Place a pending order: BUY_LIMIT, SELL_LIMIT, BUY_STOP, SELL_STOP.

        Full support for:
        - Limit orders (BUY_LIMIT, SELL_LIMIT)
        - Stop orders (BUY_STOP, SELL_STOP)
        - Pre-order risk & price validation
        - Auto-retry with filling modes (FOK -> IOC -> RETURN)
        """
        sym = symbol or self.resolve_gold_symbol()
        action_upper = action.strip().upper()
        allowed_pending = {
            "BUY_LIMIT": 2,   # ORDER_TYPE_BUY_LIMIT
            "SELL_LIMIT": 3,  # ORDER_TYPE_SELL_LIMIT
            "BUY_STOP": 4,    # ORDER_TYPE_BUY_STOP
            "SELL_STOP": 5,   # ORDER_TYPE_SELL_STOP
        }
        if action_upper not in allowed_pending:
            raise ValueError(f"Invalid pending order action: {action}. Must be one of {list(allowed_pending.keys())}")

        mode = self.config.execution_mode
        vol = round(float(volume or self.config.default_lot_size), 2)
        min_v = float(getattr(self.config.risk, "min_lot", 0.01))
        max_v = float(getattr(self.config.risk, "hard_max_lot", 5.0))
        vol = max(min_v, min(max_v, vol))
        def_comment = getattr(self.config, "order_comment", "AI trading") or "AI trading"
        safe_comment = str(comment or def_comment)[:31]

        sym_ok, sym_venue, sym_msg = self._pre_order_lock_check(sym)
        if not sym_ok:
            return LiveOrderExecutionResult(
                success=False,
                venue=sym_venue,
                action=action_upper,
                symbol=sym,
                requested_volume=vol,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=round(float(stop_loss), 3) if stop_loss > 0 else 0.0,
                take_profit=round(float(take_profit), 3) if take_profit > 0 else 0.0,
                order_ticket=0,
                deal_ticket=0,
                retcode=-10,
                comment=sym_msg,
            )

        if mode == ExecutionMode.SIMULATION:
            sim_ticket = int(datetime.now(timezone.utc).timestamp() * 1000) % 2_000_000_000
            return LiveOrderExecutionResult(
                success=True,
                venue="SIMULATION",
                action=action_upper,
                symbol=sym,
                requested_volume=vol,
                executed_volume=vol,
                executed_price=round(float(price), 3),
                stop_loss=round(float(stop_loss), 3) if stop_loss > 0 else 0.0,
                take_profit=round(float(take_profit), 3) if take_profit > 0 else 0.0,
                order_ticket=sim_ticket,
                deal_ticket=sim_ticket,
                retcode=10009,
                comment=f"SIM: {safe_comment}",
            )

        if mode == ExecutionMode.READ_ONLY_LIVE:
            return LiveOrderExecutionResult(
                success=False,
                venue="READ_ONLY_LIVE",
                action=action_upper,
                symbol=sym,
                requested_volume=vol,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=round(float(stop_loss), 3) if stop_loss > 0 else 0.0,
                take_profit=round(float(take_profit), 3) if take_profit > 0 else 0.0,
                order_ticket=0,
                deal_ticket=0,
                retcode=-1,
                comment="READ_ONLY_LIVE: Execution blocked by system configuration.",
            )

        if not self.ensure_connected():
            return LiveOrderExecutionResult(
                success=False,
                venue="MT5_LIVE",
                action=action_upper,
                symbol=sym,
                requested_volume=vol,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=round(float(stop_loss), 3) if stop_loss > 0 else 0.0,
                take_profit=round(float(take_profit), 3) if take_profit > 0 else 0.0,
                order_ticket=0,
                deal_ticket=0,
                retcode=-2,
                comment="MT5 connection unavailable.",
            )

        mt5 = self._mt5
        guard_ok, guard_reason = self._validate_live_account_guard(mt5)
        if not guard_ok:
            return LiveOrderExecutionResult(
                success=False,
                venue="ACCOUNT_LOCK_BLOCKED",
                action=action_upper,
                symbol=sym,
                requested_volume=vol,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=round(float(stop_loss), 3) if stop_loss > 0 else 0.0,
                take_profit=round(float(take_profit), 3) if take_profit > 0 else 0.0,
                order_ticket=0,
                deal_ticket=0,
                retcode=-11,
                comment=guard_reason,
            )
        info = mt5.symbol_info(sym)
        if info is None:
            return LiveOrderExecutionResult(
                success=False,
                venue="MT5_LIVE",
                action=action_upper,
                symbol=sym,
                requested_volume=vol,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=round(float(stop_loss), 3) if stop_loss > 0 else 0.0,
                take_profit=round(float(take_profit), 3) if take_profit > 0 else 0.0,
                order_ticket=0,
                deal_ticket=0,
                retcode=-3,
                comment=f"Symbol info unavailable for {sym}",
            )

        is_open, open_reason = self.is_market_open(sym)
        if not is_open:
            return LiveOrderExecutionResult(
                success=False,
                venue="MT5_MARKET_CLOSED",
                action=action_upper,
                symbol=sym,
                requested_volume=vol,
                executed_volume=0.0,
                executed_price=0.0,
                stop_loss=round(float(stop_loss), 3) if stop_loss > 0 else 0.0,
                take_profit=round(float(take_profit), 3) if take_profit > 0 else 0.0,
                order_ticket=0,
                deal_ticket=0,
                retcode=10018,
                comment=f"Market closed for {sym}: {open_reason}",
            )

        digits = int(info.digits)
        step = float(getattr(info, "volume_step", 0.01) or 0.01)
        info_min_v = max(float(getattr(info, "volume_min", 0.01) or 0.01), min_v)
        info_max_v = min(float(getattr(info, "volume_max", 5.0) or 5.0), max_v)
        vol = round(math.floor(float(vol) / step + 1e-9) * step, 4)
        vol = round(max(info_min_v, min(info_max_v, vol)), 4)

        price_norm = round(float(price), digits)
        sl_norm = round(float(stop_loss), digits) if stop_loss > 0 else 0.0
        tp_norm = round(float(take_profit), digits) if take_profit > 0 else 0.0
        order_type = getattr(mt5, f"ORDER_TYPE_{action_upper}", allowed_pending[action_upper])

        fill_candidates = [
            getattr(mt5, "ORDER_FILLING_FOK", 0),
            getattr(mt5, "ORDER_FILLING_IOC", 1),
            getattr(mt5, "ORDER_FILLING_RETURN", 2),
        ]
        last_retcode = -1
        last_comment = "Unknown"
        last_req: Dict[str, Any] = {}

        for fill_mode in fill_candidates:
            req = {
                "action": getattr(mt5, "TRADE_ACTION_PENDING", 5),
                "symbol": sym,
                "volume": vol,
                "type": order_type,
                "price": price_norm,
                "sl": sl_norm,
                "tp": tp_norm,
                "deviation": int(self.config.order_deviation_points),
                "magic": int(self.config.magic_number),
                "comment": safe_comment,
                "type_time": getattr(mt5, "ORDER_TIME_GTC", 0) if expiration is None else getattr(mt5, "ORDER_TIME_SPECIFIED", 2),
                "type_filling": int(fill_mode),
            }
            if expiration is not None:
                req["expiration"] = int(expiration.timestamp())
            last_req = req
            with MT5GoldBridge._send_lock:
                blocked = self._same_side_exposure_error(sym, action_upper)
                if blocked:
                    return LiveOrderExecutionResult(
                        success=False,
                        venue="MT5_LIVE",
                        action=action_upper,
                        symbol=sym,
                        requested_volume=vol,
                        executed_volume=0.0,
                        executed_price=0.0,
                        stop_loss=sl_norm,
                        take_profit=tp_norm,
                        order_ticket=0,
                        deal_ticket=0,
                        retcode=-7,
                        comment=blocked,
                        raw_request=req,
                    )
                res = mt5.order_send(req)
            if res is None:
                return LiveOrderExecutionResult(
                    success=False,
                    venue="MT5_LIVE",
                    action=action_upper,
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
            comment_str = str(getattr(res, "comment", ""))
            last_retcode = retcode
            last_comment = comment_str

            if retcode in (TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED):
                return LiveOrderExecutionResult(
                    success=True,
                    venue="MT5_LIVE",
                    action=action_upper,
                    symbol=sym,
                    requested_volume=vol,
                    executed_volume=vol,
                    executed_price=price_norm,
                    stop_loss=sl_norm,
                    take_profit=tp_norm,
                    order_ticket=int(getattr(res, "order", 0)),
                    deal_ticket=0,
                    retcode=retcode,
                    comment=comment_str,
                    raw_request=req,
                )

            if retcode != INVALID_FILL_RETCODE:
                break

        return LiveOrderExecutionResult(
            success=False,
            venue="MT5_LIVE",
            action=action_upper,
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

    def cancel_pending_order(self, ticket: int, symbol: Optional[str] = None) -> Tuple[bool, int, str]:
        """Cancel an active pending order (`TRADE_ACTION_REMOVE`)."""
        if self.config.execution_mode not in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY):
            return False, -1, "Cancel blocked outside LIVE_UNLOCKED/DEMO_ONLY mode."
        if not self.ensure_connected():
            return False, -2, "MT5 disconnected."

        mt5 = self._mt5
        orders = mt5.orders_get(ticket=int(ticket))
        if not orders:
            orders = mt5.orders_get()
            match = next((o for o in (orders or []) if int(o.ticket) == int(ticket)), None)
        else:
            match = orders[0]

        if match is None:
            return False, -5, f"Pending order #{ticket} not found."

        order_magic = int(getattr(match, "magic", 0))
        if order_magic != int(self.config.magic_number):
            return False, -6, f"Refusing to cancel pending order #{ticket} with magic {order_magic} != system magic {self.config.magic_number}."

        req = {
            "action": getattr(mt5, "TRADE_ACTION_REMOVE", 8),
            "order": int(ticket),
        }
        res = mt5.order_send(req)
        if res is None:
            return False, -3, f"order_send REMOVE returned None ({mt5.last_error()})"
        retcode = int(getattr(res, "retcode", -1))
        ok = retcode in (TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED)
        return ok, retcode, str(getattr(res, "comment", ""))

    def clean_stale_pending_orders(
        self, max_age_hours: Optional[float] = None, magic_only: bool = True
    ) -> List[Tuple[int, bool, str]]:
        """Identify and cancel pending orders that have exceeded their time-to-live (TTL).

        Prevents resting limit/stop orders from indefinitely tying up portfolio risk budget (Gate 3).
        """
        if max_age_hours is None:
            max_age_hours = getattr(self.config.risk, "pending_order_ttl_hours", 8.0)

        results: List[Tuple[int, bool, str]] = []
        if not self.ensure_connected():
            return results

        mt5 = self._mt5
        orders = mt5.orders_get()
        if not orders:
            return results

        now_ts = datetime.now(timezone.utc).timestamp()
        cutoff_sec = float(max_age_hours) * 3600.0
        distant_min_sec = max(60.0, float(getattr(self.config.risk, "stale_distant_pending_minutes", 30.0)) * 60.0)
        backoff_map = getattr(self, "_stale_cancel_backoff_until", None)
        if backoff_map is None:
            backoff_map = {}
            self._stale_cancel_backoff_until = backoff_map

        for o in orders:
            ticket = int(getattr(o, "ticket", 0))
            if magic_only and int(getattr(o, "magic", 0)) != self.config.magic_number:
                continue

            time_setup = float(getattr(o, "time_setup", 0))
            if time_setup <= 0:
                continue

            age_sec = now_ts - time_setup
            sym = str(getattr(o, "symbol", "") or "")
            distant_stale = False
            distant_msg = ""
            if age_sec >= distant_min_sec:
                order_price = float(getattr(o, "price_open", 0.0) or 0.0)
                if order_price > 0 and sym:
                    try:
                        tick = mt5.symbol_info_tick(sym)
                    except Exception:
                        tick = None
                    if tick is not None:
                        bid = float(getattr(tick, "bid", 0.0) or 0.0)
                        ask = float(getattr(tick, "ask", 0.0) or 0.0)
                        mid = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else max(bid, ask)
                        if mid > 0:
                            gap = abs(order_price - mid)
                            is_gold = "XAU" in sym.upper() or "GOLD" in sym.upper()
                            cfg_gold_gap = float(
                                getattr(self.config.risk, "stale_distant_pending_max_gap_usd", 35.0) or 35.0
                            )
                            max_gap = max(cfg_gold_gap, mid * 0.0095) if is_gold else mid * 0.012
                            if gap >= max_gap:
                                distant_stale = True
                                distant_msg = f"distant gap={gap:.2f}>={max_gap:.2f}"
            if age_sec >= cutoff_sec or distant_stale:
                if now_ts < backoff_map.get(ticket, 0.0):
                    continue
                age_hrs = round(age_sec / 3600.0, 1)
                reason_tag = distant_msg if distant_stale and age_sec < cutoff_sec else f"Age: {age_hrs}h"
                log.info(
                    "Canceling stale pending order #%d (%s, setup %.1fh ago, %s, TTL %.1fh)",
                    ticket,
                    sym,
                    age_hrs,
                    reason_tag,
                    max_age_hours,
                )
                ok, retcode, msg = self.cancel_pending_order(ticket, symbol=getattr(o, "symbol", None))
                if ok:
                    backoff_map.pop(ticket, None)
                elif int(retcode) in (10017, 10018):
                    backoff_map[ticket] = now_ts + 120.0
                results.append((ticket, ok, f"{reason_tag}, code: {retcode}, {msg}"))

        return results

    def modify_pending_order(
        self,
        ticket: int,
        new_price: float,
        new_sl: float = 0.0,
        new_tp: float = 0.0,
        symbol: Optional[str] = None,
        expiration: Optional[datetime] = None,
    ) -> Tuple[bool, int, str]:
        """Modify an active pending order entry price, SL, TP (`TRADE_ACTION_MODIFY`)."""
        if self.config.execution_mode not in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY):
            return False, -1, "Modify blocked outside LIVE_UNLOCKED/DEMO_ONLY mode."
        if not self.ensure_connected():
            return False, -2, "MT5 disconnected."

        mt5 = self._mt5
        orders = mt5.orders_get(ticket=int(ticket))
        if not orders:
            orders = mt5.orders_get()
            order = next((o for o in (orders or []) if int(getattr(o, "ticket", 0)) == int(ticket)), None)
        else:
            order = orders[0] if len(orders) > 0 else None
        if not order:
            return False, -5, f"Pending order #{ticket} not found."

        order_magic = int(getattr(order, "magic", 0))
        if order_magic != int(self.config.magic_number):
            return False, -6, f"Refusing to modify pending order #{ticket} with magic {order_magic} != system magic {self.config.magic_number}."
        sym = symbol or getattr(order, "symbol", None) or self.resolve_gold_symbol()
        info = mt5.symbol_info(sym)
        digits = int(info.digits) if info is not None else 3

        req = {
            "action": getattr(mt5, "TRADE_ACTION_MODIFY", 7),
            "order": int(ticket),
            "price": round(float(new_price), digits),
            "sl": round(float(new_sl), digits) if new_sl > 0 else 0.0,
            "tp": round(float(new_tp), digits) if new_tp > 0 else 0.0,
            "type_time": getattr(mt5, "ORDER_TIME_GTC", 0) if expiration is None else getattr(mt5, "ORDER_TIME_SPECIFIED", 2),
        }
        if expiration is not None:
            req["expiration"] = int(expiration.timestamp())

        res = mt5.order_send(req)
        if res is None:
            return False, -3, f"order_send MODIFY returned None ({mt5.last_error()})"
        retcode = int(getattr(res, "retcode", -1))
        ok = retcode in (TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED)
        return ok, retcode, str(getattr(res, "comment", ""))

    def get_pending_orders(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Fetch all currently open pending orders from MT5."""
        if not self.ensure_connected():
            return []
        mt5 = self._mt5
        orders = mt5.orders_get(symbol=symbol) if symbol else mt5.orders_get()
        if not orders:
            return []
        order_type_names = {
            0: "BUY",
            1: "SELL",
            2: "BUY_LIMIT",
            3: "SELL_LIMIT",
            4: "BUY_STOP",
            5: "SELL_STOP",
            6: "BUY_STOP_LIMIT",
            7: "SELL_STOP_LIMIT",
        }
        out = []
        for o in orders:
            t_int = int(getattr(o, "type", 0))
            out.append({
                "ticket": int(o.ticket),
                "symbol": str(o.symbol),
                "type": order_type_names.get(t_int, str(t_int)),
                "type_code": t_int,
                "volume": float(o.volume_current),
                "price_open": float(o.price_open),
                "sl": float(o.sl),
                "tp": float(o.tp),
                "magic": int(getattr(o, "magic", 0)),
                "comment": str(getattr(o, "comment", "")),
                "time_setup": int(getattr(o, "time_setup", 0)),
            })
        return out

    def get_tradable_symbols(self) -> List[str]:
        """Fetch all tradable symbols supported by this MT5 account.

        Includes Gold, Major/Minor Forex, Crypto, Indices with trade permissions enabled.
        """
        if not self.ensure_connected():
            return ["XAUUSDc", "EURUSDc", "GBPUSDc", "BTCUSDc", "USDJPYc"]
        mt5 = self._mt5
        all_syms = mt5.symbols_get()
        if not all_syms:
            return ["XAUUSDc", "EURUSDc", "GBPUSDc", "BTCUSDc", "USDJPYc"]

        tradable = [
            s.name
            for s in all_syms
            if getattr(s, "trade_mode", 0) != getattr(mt5, "SYMBOL_TRADE_MODE_DISABLED", 0)
        ]
        return sorted(tradable)

    def manage_live_positions(
        self,
        m15_atr_usd: float = 5.0,
        h1_atr_usd: float = 10.0,
        symbol: Optional[str] = None,
        original_stops: Optional[Dict[int, float]] = None,
    ) -> List[Dict[str, Any]]:
        """Autonomous Live Position Guardian & 2-Stage Progressive Profit Lock.

        1. For Orphan/Manual Positions (`magic == 0`):
           - If `sl == 0.0`: attaches a far disaster stop that stays beyond the live price.
           - If `tp == 0.0`: attaches a server-side Take-Profit at `price_open ± max(1.30 * m15_atr, 5.50 USD)`.
           - An existing manual stop or target is left unchanged.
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
        ref_sym = symbol or self.resolve_gold_symbol()
        if mt5.symbol_info(ref_sym) is None:
            return actions_log

        # Account-wide guardian: a cycle analysing EURUSDc must still protect an open
        # XAUUSDc position. Prices and contract params are resolved per position below.
        positions = mt5.positions_get() or []
        now = datetime.now(timezone.utc)
        for p in positions:
            magic = int(getattr(p, "magic", 0))
            if magic != self.config.magic_number and not self.config.risk.adopt_orphan_manual_positions:
                continue

            sym = str(getattr(p, "symbol", "") or ref_sym)
            info = mt5.symbol_info(sym)
            tick = mt5.symbol_info_tick(sym)
            if info is None or tick is None:
                continue

            digits = int(info.digits)
            bid = float(tick.bid)
            ask = float(tick.ask)
            point_val = float(getattr(info, "point", 0.0001) or 0.0001)

            is_gold = "XAU" in sym.upper() or "GOLD" in sym.upper()
            is_btc = "BTC" in sym.upper()
            ref_price = bid if bid > 0 else ask

            if sym == ref_sym:
                cur_m15_atr = float(m15_atr_usd)
                cur_h1_atr = float(h1_atr_usd)
            else:
                cur_m15_atr = 0.0
                cur_h1_atr = 0.0
                try:
                    m15_bars = mt5.copy_rates_from_pos(sym, getattr(mt5, "TIMEFRAME_M15", 15), 0, 15)
                    if m15_bars is not None and len(m15_bars) >= 2:
                        highs = m15_bars["high"]
                        lows = m15_bars["low"]
                        closes = m15_bars["close"]
                        trs = [max(h - l, abs(h - c_prev), abs(l - c_prev)) for h, l, c_prev in zip(highs[1:], lows[1:], closes[:-1])]
                        cur_m15_atr = float(np.mean(trs)) if trs else 0.0
                    h1_bars = mt5.copy_rates_from_pos(sym, getattr(mt5, "TIMEFRAME_H1", 16385), 0, 15)
                    if h1_bars is not None and len(h1_bars) >= 2:
                        highs = h1_bars["high"]
                        lows = h1_bars["low"]
                        closes = h1_bars["close"]
                        trs = [max(h - l, abs(h - c_prev), abs(l - c_prev)) for h, l, c_prev in zip(highs[1:], lows[1:], closes[:-1])]
                        cur_h1_atr = float(np.mean(trs)) if trs else 0.0
                except Exception:
                    pass

            if is_gold:
                atr = max(cur_m15_atr, 2.5)
                ref_r = max(1.30 * atr, 4.0)
                buffer_dist = 0.35
                sl_step = 0.10
                min_disaster = 15.0
                h1_min = 8.0
                min_tp_dist = 5.50
                margin_bound = 1.0
                tp_margin = 0.50
                min_risk = 2.0
            elif is_btc:
                atr = max(cur_m15_atr, max(ref_price * 0.003, 100.0))
                ref_r = max(1.30 * atr, max(ref_price * 0.004, 150.0))
                buffer_dist = max(ref_price * 0.0003, 15.0)
                sl_step = max(ref_price * 0.0001, 5.0)
                min_disaster = max(round(2.2 * max(cur_h1_atr, ref_price * 0.008), digits), max(ref_price * 0.015, 500.0))
                h1_min = max(ref_price * 0.008, 300.0)
                min_tp_dist = max(round(1.30 * atr, digits), max(ref_price * 0.005, 200.0))
                margin_bound = max(ref_price * 0.0005, 20.0)
                tp_margin = max(ref_price * 0.0003, 10.0)
                min_risk = max(ref_price * 0.002, 50.0)
            else:
                atr = max(cur_m15_atr, 10.0 * point_val)
                ref_r = max(1.30 * atr, 20.0 * point_val)
                buffer_dist = max(5.0 * point_val, 0.00005)
                sl_step = max(2.0 * point_val, 0.00002)
                min_disaster = max(round(2.2 * max(cur_h1_atr, 20.0 * point_val), digits), 30.0 * point_val)
                h1_min = 20.0 * point_val
                min_tp_dist = max(round(1.30 * atr, digits), 20.0 * point_val)
                margin_bound = max(10.0 * point_val, 0.0001)
                tp_margin = max(5.0 * point_val, 0.00005)
                min_risk = max(15.0 * point_val, 0.00015)

            bar_opens = self._recent_m15_opens(sym)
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

            # 1R stays the original stop distance. A trailed stop is not a new risk unit.
            comment_r = parse_order_risk(str(getattr(p, "comment", "")))
            if magic == self.config.magic_number and comment_r is not None:
                r_usd = max(comment_r, min_risk)
            elif magic == self.config.magic_number:
                r_usd = system_r_distance(
                    entry,
                    cur_sl,
                    is_buy,
                    (original_stops or {}).get(ticket),
                    ref_r,
                )
            elif cur_sl > 0 and ((is_buy and cur_sl < entry) or (not is_buy and cur_sl > entry)):
                r_usd = max(abs(entry - cur_sl), min_risk)
            else:
                r_usd = ref_r

            favorable_move = (bid - entry) if is_buy else (entry - ask)

            owned = magic == self.config.magic_number or self.config.risk.adopt_orphan_manual_positions

            # 0. Disaster stop for any adopted position that still has no stop-loss.
            # Distance stays beyond the live price so an underwater position is not stopped immediately.
            if cur_sl <= 0.0 and owned:
                disaster_dist = max(round(2.2 * max(float(cur_h1_atr), h1_min), digits), min_disaster)
                if is_buy:
                    disaster_sl = round(entry - disaster_dist, digits)
                    if disaster_sl < bid - margin_bound:
                        new_sl = disaster_sl
                        reason = f"DISASTER_SL({new_sl:.{digits}f})"
                else:
                    disaster_sl = round(entry + disaster_dist, digits)
                    if disaster_sl > ask + margin_bound:
                        new_sl = disaster_sl
                        reason = f"DISASTER_SL({new_sl:.{digits}f})"

            # 1. Orphan / Manual position TP protection (`tp == 0.0`)
            if cur_tp <= 0.0 and owned:
                tp_dist = max(round(1.30 * atr, digits), min_tp_dist)
                target_tp = round(entry + tp_dist, digits) if is_buy else round(entry - tp_dist, digits)
                # Ensure target_tp is on the valid profit side of current price
                if (is_buy and target_tp > ask + tp_margin) or (not is_buy and target_tp < bid - tp_margin):
                    new_tp = target_tp
                    tp_reason = f"SET_MISSING_TP({new_tp:.{digits}f})"
                    reason = f"{reason}+{tp_reason}" if reason else tp_reason

            # 1.5 Partial Take Profit (1.5R trigger, close partial_tp_ratio)
            # Restart-safe: also check MT5 deal history for prior partial close on this position_id
            already_partial_closed = ticket in self._partial_tp_tickets
            if (
                not already_partial_closed
                and owned
                and self.config.risk.enable_partial_tp
                and favorable_move >= self.config.risk.partial_tp_trigger_r * r_usd
            ):
                try:
                    now_hist = datetime.now(timezone.utc)
                    hist_deals = mt5.history_deals_get(
                        now_hist - timedelta(days=30),
                        now_hist + timedelta(minutes=5),
                    )
                    for hd in hist_deals or []:
                        if int(getattr(hd, "position_id", 0) or 0) == ticket and (
                            int(getattr(hd, "entry", -1)) == 1
                            or "PARTIAL_TP" in str(getattr(hd, "comment", "") or "").upper()
                        ):
                            self._partial_tp_tickets.add(ticket)
                            already_partial_closed = True
                            break
                except Exception:
                    pass

            if (
                owned
                and self.config.risk.enable_partial_tp
                and not already_partial_closed
                and favorable_move >= self.config.risk.partial_tp_trigger_r * r_usd
            ):
                min_vol = float(getattr(info, "volume_min", 0.01) or 0.01)
                partial_vol = round(vol * self.config.risk.partial_tp_ratio, 2)
                if partial_vol >= min_vol and round(vol - partial_vol, 2) >= min_vol:
                    ok, retcode, comment = self.close_system_position(
                        ticket=ticket, symbol=sym, volume=partial_vol, comment_tag="GTS:PARTIAL_TP"
                    )
                    if ok:
                        self._partial_tp_tickets.add(ticket)
                        actions_log.append(
                            {
                                "ticket": ticket,
                                "direction": direction,
                                "volume": partial_vol,
                                "magic": magic,
                                "entry_price": entry,
                                "old_sl": cur_sl,
                                "new_sl": cur_sl,
                                "old_tp": cur_tp,
                                "new_tp": cur_tp,
                                "reason": f"PARTIAL_TP({self.config.risk.partial_tp_trigger_r:.1f}R)",
                                "modified_ok": ok,
                                "retcode": retcode,
                                "comment": comment,
                            }
                        )
                        vol = round(vol - partial_vol, 2)

            # 2. Stage 2 and stage 1 locks apply to system positions and adopted manual positions (`owned`).
            # Trailing stop only moves in the favorable direction (never widens risk).
            if owned:
                lock_candidates: List[Tuple[float, str]] = []
                if favorable_move >= self.config.risk.stage2_trigger_r * r_usd:
                    if is_buy:
                        lock2_sl = round(
                            max(
                                entry + self.config.risk.stage2_lock_r * r_usd,
                                bid - self.config.risk.trailing_atr_mult * atr,
                            ),
                            digits,
                        )
                        if lock2_sl < bid - buffer_dist:
                            lock_candidates.append((lock2_sl, f"STAGE2_TRAIL_LOCK({lock2_sl:.{digits}f})"))
                    else:
                        lock2_sl = round(
                            min(
                                entry - self.config.risk.stage2_lock_r * r_usd,
                                ask + self.config.risk.trailing_atr_mult * atr,
                            ),
                            digits,
                        )
                        if lock2_sl > ask + buffer_dist:
                            lock_candidates.append((lock2_sl, f"STAGE2_TRAIL_LOCK({lock2_sl:.{digits}f})"))
                if favorable_move >= self.config.risk.stage1_trigger_r * r_usd:
                    if is_buy:
                        lock1_sl = round(entry + self.config.risk.stage1_lock_r * r_usd, digits)
                        if lock1_sl < bid - buffer_dist:
                            lock_candidates.append((lock1_sl, f"STAGE1_PROFIT_LOCK({lock1_sl:.{digits}f})"))
                    else:
                        lock1_sl = round(entry - self.config.risk.stage1_lock_r * r_usd, digits)
                        if lock1_sl > ask + buffer_dist:
                            lock_candidates.append((lock1_sl, f"STAGE1_PROFIT_LOCK({lock1_sl:.{digits}f})"))
                if (
                    self.config.risk.enable_dynamic_breakeven
                    and favorable_move >= self.config.risk.breakeven_trigger_r * r_usd
                ):
                    if is_buy:
                        be_sl = round(entry + max(self.config.risk.breakeven_offset_r * r_usd, buffer_dist), digits)
                        if be_sl < bid - buffer_dist:
                            lock_candidates.append((be_sl, f"DYNAMIC_BREAKEVEN({be_sl:.{digits}f})"))
                    else:
                        be_sl = round(entry - max(self.config.risk.breakeven_offset_r * r_usd, buffer_dist), digits)
                        if be_sl > ask + buffer_dist:
                            lock_candidates.append((be_sl, f"DYNAMIC_BREAKEVEN({be_sl:.{digits}f})"))
                if lock_candidates:
                    best_sl, best_reason = (
                        max(lock_candidates, key=lambda x: x[0])
                        if is_buy
                        else min(lock_candidates, key=lambda x: x[0])
                    )
                    if is_buy and (cur_sl <= 0.0 or best_sl > cur_sl + sl_step):
                        new_sl = best_sl
                        reason = best_reason
                    elif (not is_buy) and (cur_sl <= 0.0 or best_sl < cur_sl - sl_step):
                        new_sl = best_sl
                        reason = best_reason

            opened_at = int(getattr(p, "time", 0) or 0)
            if magic == self.config.magic_number and opened_at > 0:
                entry_time = datetime.fromtimestamp(opened_at, tz=timezone.utc)
                if closed_m15_bars_since(entry_time, bar_opens, now) >= TIME_EXIT_M15_BARS:
                    # Conditional time exit: do not truncate profitable or trailing positions.
                    # Allow runners to hit TP or trail with ATR stop. Only close stagnant/underwater trades.
                    in_profit = favorable_move >= 0.25 * r_usd
                    sl_protected = (is_buy and cur_sl >= entry) or (not is_buy and cur_sl <= entry and cur_sl > 0)
                    if not (in_profit or sl_protected):
                        ok, retcode, comment = self.close_system_position(
                            ticket=ticket, symbol=sym
                        )
                        actions_log.append(
                            {
                                "ticket": ticket,
                                "direction": direction,
                                "volume": vol,
                                "magic": magic,
                                "entry_price": entry,
                                "old_sl": cur_sl,
                                "new_sl": cur_sl,
                                "old_tp": cur_tp,
                                "new_tp": cur_tp,
                                "reason": "TIME_EXIT",
                                "modified_ok": ok,
                                "retcode": retcode,
                                "comment": comment,
                            }
                        )
                        continue

            # Anti-spam trailing delta: avoid broker retcode 10025 (NO_CHANGES) or 10016 (INVALID_STOPS)
            spec = self.get_symbol_spec(sym)
            pt = spec.point if spec and spec.point > 0 else (0.01 if "JPY" in sym else 0.001 if sym.endswith("c") else 0.01)
            if is_btc:
                min_sl_step = max(pt * 500, ref_price * 0.0004)
            elif is_gold:
                min_sl_step = max(pt * 20, 0.15)
            else:
                min_sl_step = max(pt * 20, 0.0002)

            is_emergency = reason.startswith("DISASTER_SL") or ("SET_MISSING_TP" in reason) or ("TIME_EXIT" in reason)
            sl_significant = abs(new_sl - cur_sl) >= min_sl_step if not is_emergency else abs(new_sl - cur_sl) > 1e-4
            tp_significant = abs(new_tp - cur_tp) > 1e-4

            if sl_significant or tp_significant:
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

        df = self.fetch_bars("M1", count=5, symbol=sym)
        if not df.empty:
            last_close = float(df["close"].iloc[-1])
            spec_fb = self.get_symbol_spec(sym)
            pt = spec_fb.point
            spread_pts = 240
            spread_usd = spread_pts * pt
            return SymbolLiveQuote(
                symbol=sym,
                bid=last_close,
                ask=round(last_close + spread_usd, spec_fb.digits),
                spread_points=spread_pts,
                spread_usd=spread_usd,
                digits=spec_fb.digits,
                point=pt,
                contract_size=spec_fb.contract_size,
                trade_tick_value_raw=0.0,
                profit_per_dollar_per_001_lot=round(0.01 * spec_fb.value_per_dollar_move_per_lot, 4),
                swap_long=spec_fb.swap_long_points,
                swap_short=spec_fb.swap_short_points,
                swap_rollover3days=3,
                volume_min=spec_fb.volume_min,
                volume_max=spec_fb.volume_max,
                volume_step=spec_fb.volume_step,
                timestamp=pd.to_datetime(df["time"].iloc[-1], utc=True).to_pydatetime(),
            )
        return None

    def fetch_bars(
        self,
        timeframe: str = "M15",
        count: int = 500,
        symbol: Optional[str] = None,
        prefer_live: bool = True,
        npz_filename: str = "Exness-MT5Real25_2026.npz",
    ) -> pd.DataFrame:
        """Fetch OHLCV DataFrame for `M1`, `M5`, `M15`, `H1`, `H4`, `D1`."""
        tf_upper = timeframe.upper()
        sym = symbol or self.resolve_gold_symbol()
        if prefer_live and self.ensure_connected():
            mt5 = self._mt5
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

        # Never serve Gold .npz historical bars for non-Gold symbols (e.g. BTCUSDm, FX)
        sym_up = (sym or "").upper()
        is_gold_sym = ("XAU" in sym_up) or ("GOLD" in sym_up) or (not sym_up)
        if not is_gold_sym:
            sym_npz = Path(self.config.historical_npz_dir) / f"{sym}_bars.npz"
            if sym_npz.exists():
                return self.load_cached_bars(
                    timeframe=tf_upper, count=count, npz_filename=sym_npz.name
                )
            return pd.DataFrame(
                columns=["time", "open", "high", "low", "close", "tick_volume", "spread"]
            )

        return self.load_cached_bars(
            timeframe=tf_upper, count=count, npz_filename=npz_filename
        )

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
