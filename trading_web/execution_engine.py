"""Phase 5 Broker Execution Engine, Simulated Paper Broker, Scoped MT5 Adapter & Reconciler.

Implements Master Prompt Section 4.2, Section 6.F, Section 7 & Section 10:
- Full 8-operation trading lifecycle:
    * ``submit_market_order``
    * ``submit_pending_order``
    * ``modify_sl_tp``
    * ``partial_close_position``
    * ``close_position``
    * ``cancel_pending_order``
    * ``list_open_positions``
    * ``list_pending_orders``
- ``PaperSimulatedBrokerAdapter``: realistic quote/bar fill engine supporting market &
  pending orders, partial fills, SL/TP triggers, partial close, SL/TP modification,
  pending cancellation, and fault-injection hooks (``simulate_reject``,
  ``simulate_disconnect``, ``simulate_timeout_after_accept``, ``simulate_partial_fill``).
  Always explicitly tagged ``source_mode="SIMULATED"`` or ``"PAPER"``.
- ``MT5ReadAndScopedAdapter``: strictly scoped to ``magic == 20261224`` (never touches
  ``magic == 0`` or any other EA's orders/positions), tags comments with
  ``agi:<short_order_id>`` for deterministic matching, and keeps
  ``live_trading_armed=False`` by default behind a separate protected operations gate.
- Idempotency, Controlled Retry & ``reconcile_with_broker()``:
  queries broker truth (``magic == 20261224``) FIRST before any retry after timeout,
  adopts unknown ``magic == 20261224`` positions, syncs broker-side SL/TP fills and
  modifications into ``TradeLedger``, and locks into ``BROKER_DISCONNECTED`` when
  broker/data connectivity fails.
"""
from __future__ import annotations

import copy
import functools
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from .risk_policy import (
    SPEC_SOURCE_BROKER_LIVE,
    SPEC_SOURCE_SIMULATED_CONFIG,
    IndependentRiskPolicy,
    RiskEvaluationResult,
    RiskOrderRequest,
    SymbolSpec,
    SymbolSpecResolver,
)
from .trade_ledger import (
    DEFAULT_MAGIC,
    MARKET_ORDER_TYPES,
    PENDING_ORDER_TYPES,
    TradeLedger,
    TradeRecord,
    TradeStatus,
    iso_utc,
    normalize_order_type,
    side_from_order_type,
)

SENTINEL = "__TW_JSON__"
BROKER_STATE_CONNECTED = "CONNECTED"
BROKER_STATE_DISCONNECTED = "BROKER_DISCONNECTED"


def _f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError):
        return default


def _i(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def make_agi_comment(order_id: str) -> str:
    """Deterministic client order tag ``agi:<short_order_id>`` fitting MT5's 31-char limit."""
    raw = str(order_id or "").strip()
    short = raw[4:] if raw.startswith("ord_") else raw
    short = short[:27]
    return f"agi:{short}"


def parse_agi_comment(comment: Any) -> Optional[str]:
    """Extract ``<short_order_id>`` from ``agi:<short_order_id>`` (tolerating MT5 ``[sl]``/``[tp]`` suffixes)."""
    text = str(comment or "").strip()
    idx = text.find("agi:")
    if idx < 0:
        return None
    tail = text[idx + 4 :]
    token_chars: List[str] = []
    for ch in tail:
        if ch.isalnum() or ch in ("_", "-"):
            token_chars.append(ch)
        else:
            break
    token = "".join(token_chars)
    return token if token else None


class ExecutionSafetyError(Exception):
    """Raised when an execution safety invariant (magic scope or live arm gate) is violated."""


class LiveTradingNotArmedError(ExecutionSafetyError):
    """Raised when a live write action is attempted while ``live_trading_armed`` is False."""


class MagicScopeViolationError(ExecutionSafetyError):
    """Raised when attempting to touch a position/order outside ``magic == 20261224``."""


@dataclass(frozen=True)
class ProtectedOperationsLiveGate:
    """Separate protected operations configuration required before arming MT5 live writes."""

    allow_live_arming: bool = False
    confirm_live: bool = False
    confirm_risk: bool = False
    confirm_phrase: str = ""
    operator_id: str = ""
    required_phrase: str = "XAC NHAN LIVE"

    def is_authorized(self) -> bool:
        return (
            bool(self.allow_live_arming)
            and bool(self.confirm_live)
            and bool(self.confirm_risk)
            and bool(str(self.operator_id or "").strip())
            and str(self.confirm_phrase or "").strip().upper() == str(self.required_phrase).strip().upper()
        )


@dataclass
class ExecutionOutcome:
    """Structured result returned by ``ExecutionEngine`` operations."""

    ok: bool
    status: str
    trade: Optional[TradeRecord]
    block_reasons: List[str] = field(default_factory=list)
    error: Optional[str] = None
    timed_out: bool = False
    disconnected: bool = False
    reconciliation_required: bool = False
    idempotent_replay: bool = False
    reconciled: bool = False
    risk_evaluation: Optional[RiskEvaluationResult] = None
    broker_response: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "trade": self.trade.to_dict() if self.trade is not None else None,
            "chart_view": self.trade.chart_view() if self.trade is not None else None,
            "block_reasons": list(self.block_reasons),
            "error": self.error,
            "timed_out": self.timed_out,
            "disconnected": self.disconnected,
            "reconciliation_required": self.reconciliation_required,
            "idempotent_replay": self.idempotent_replay,
            "reconciled": self.reconciled,
            "risk_evaluation": self.risk_evaluation.to_dict() if self.risk_evaluation is not None else None,
            "broker_response": copy.deepcopy(self.broker_response),
        }


@dataclass
class ReconciliationReport:
    """Summary returned by ``ExecutionEngine.reconcile_with_broker()``."""

    ok: bool
    connection_state: str
    submitted_adopted: List[str] = field(default_factory=list)
    submitted_rejected: List[str] = field(default_factory=list)
    pending_triggered: List[str] = field(default_factory=list)
    pending_cancelled: List[str] = field(default_factory=list)
    positions_modified: List[str] = field(default_factory=list)
    positions_closed: List[str] = field(default_factory=list)
    orphan_positions_adopted: List[str] = field(default_factory=list)
    orphan_orders_adopted: List[str] = field(default_factory=list)
    pnl_synced_count: int = 0
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class BrokerExecutionAdapter(ABC):
    """Abstract broker execution adapter interface."""

    source_mode: str = "SIMULATED"
    broker_venue: str = "SIMULATED"
    magic: int = DEFAULT_MAGIC

    @abstractmethod
    def snapshot(self, symbols: Optional[Sequence[str]] = None, force: bool = False) -> Dict[str, Any]:
        """Return broker account, scoped open positions, scoped pending orders, and quotes."""

    @abstractmethod
    def deal_history(self, since_ts: float = 0.0, magic: int = DEFAULT_MAGIC) -> Dict[str, Any]:
        """Return closed/partial deal rows scoped to ``magic``."""

    @abstractmethod
    def resolve_symbol_spec(self, symbol: str) -> Optional[SymbolSpec]:
        """Resolve dynamic ``SymbolSpec`` for ``symbol``."""

    @abstractmethod
    def submit_market_order(
        self,
        *,
        symbol: str,
        side: str,
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "",
        magic: int = DEFAULT_MAGIC,
        deviation: int = 20,
    ) -> Dict[str, Any]:
        """Submit a market BUY or SELL order."""

    @abstractmethod
    def submit_pending_order(
        self,
        *,
        symbol: str,
        order_type: str,
        entry: float,
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "",
        magic: int = DEFAULT_MAGIC,
    ) -> Dict[str, Any]:
        """Submit a pending BUY_LIMIT, SELL_LIMIT, BUY_STOP, or SELL_STOP order."""

    @abstractmethod
    def modify_sl_tp(
        self,
        *,
        ticket: Any,
        sl: float,
        tp: float,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
    ) -> Dict[str, Any]:
        """Modify Stop Loss and/or Take Profit on an open position or pending order."""

    @abstractmethod
    def partial_close_position(
        self,
        *,
        ticket: Any,
        volume: float,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
        deviation: int = 20,
    ) -> Dict[str, Any]:
        """Partially close ``volume`` of an open position."""

    @abstractmethod
    def close_position(
        self,
        *,
        ticket: Any,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
        deviation: int = 20,
        reason: str = "AGENT_CLOSE",
    ) -> Dict[str, Any]:
        """Fully close an open position."""

    @abstractmethod
    def cancel_pending_order(
        self,
        *,
        ticket: Any,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
    ) -> Dict[str, Any]:
        """Cancel a resting pending order."""

    @abstractmethod
    def list_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        magic: int = DEFAULT_MAGIC,
    ) -> List[Dict[str, Any]]:
        """List active open positions scoped to ``magic``."""

    @abstractmethod
    def list_pending_orders(
        self,
        *,
        symbol: Optional[str] = None,
        magic: int = DEFAULT_MAGIC,
    ) -> List[Dict[str, Any]]:
        """List resting pending orders scoped to ``magic``."""


def _persisted(func: Callable[..., Any]) -> Callable[..., Any]:
    """Save the adapter state after the outermost public mutation (no-op without ``state_path``)."""

    @functools.wraps(func)
    def wrapper(self: "PaperSimulatedBrokerAdapter", *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            self._persist_depth += 1
            try:
                return func(self, *args, **kwargs)
            finally:
                self._persist_depth -= 1
                if self._persist_depth == 0 and self.state_path is not None:
                    self._save_state_locked()

    return wrapper


class PaperSimulatedBrokerAdapter(BrokerExecutionAdapter):
    """Realistic simulated/paper broker fill engine with deterministic fault injection.

    Never disguised as ``LIVE``: ``source_mode`` is strictly ``"SIMULATED"`` or ``"PAPER"``.
    With ``state_path`` the open positions, pending orders, deals and balance survive a restart.
    """

    def __init__(
        self,
        cfg: Optional[Dict[str, Any]] = None,
        *,
        source_mode: str = "SIMULATED",
        initial_balance: float = 10000.0,
        currency: str = "USD",
        leverage: float = 100.0,
        magic: int = DEFAULT_MAGIC,
        clock: Callable[[], float] = time.time,
        state_path: Optional[str] = None,
    ) -> None:
        sm = str(source_mode or "SIMULATED").strip().upper()
        if sm not in ("SIMULATED", "PAPER"):
            raise ValueError(
                f"PaperSimulatedBrokerAdapter requires source_mode in ('SIMULATED', 'PAPER'), got {source_mode!r}"
            )
        self.cfg = cfg or {}
        self.source_mode = sm
        self.broker_venue = sm
        self.magic = int(magic or DEFAULT_MAGIC)
        self.clock = clock
        self.state_path = os.path.abspath(state_path) if state_path else None
        self._persist_depth = 0
        self._lock = threading.RLock()

        pcfg = (self.cfg.get("paper") or {}) if isinstance(self.cfg, dict) else {}
        self.initial_balance = float(
            initial_balance if initial_balance is not None else pcfg.get("initial_balance", 10000.0)
        )
        self.balance = round(self.initial_balance, 4)
        self.currency = str(currency or pcfg.get("currency", "USD")).upper()
        self.leverage = max(1.0, float(leverage))

        self._spec_resolver = SymbolSpecResolver(self.cfg)
        self._custom_specs: Dict[str, SymbolSpec] = {}
        self._markets: Dict[str, Dict[str, Any]] = {}
        self._positions: Dict[int, Dict[str, Any]] = {}
        self._orders: Dict[int, Dict[str, Any]] = {}
        self._deals: List[Dict[str, Any]] = []
        self._next_ticket = 10001
        self._next_deal = 500001

        # Fault-injection hooks for automated testing (Test 4 & Test 8)
        self.simulate_reject: Union[bool, str] = False
        self.simulate_disconnect: bool = False
        self.simulate_timeout_after_accept: bool = False
        self.simulate_timeout_before_accept: bool = False
        self.simulate_partial_fill: Union[bool, float] = False
        self.simulated_slippage_points: float = 0.0

        self._load_state()

        # Seed default quotes from config symbols if present (no save: state was just loaded)
        now = self.clock()
        self._persist_depth += 1
        try:
            for s in (self.cfg.get("symbols") or []):
                if isinstance(s, dict) and s.get("symbol"):
                    sym = str(s["symbol"])
                    base = _f(s.get("base_price"), 100.0)
                    pt = _f(s.get("point"), 0.01)
                    digits = _i(s.get("digits"), 2)
                    ask = round(base + pt * 10.0, digits)
                    bid = round(base, digits)
                    self.update_quote(
                        sym,
                        bid=bid,
                        ask=ask,
                        ts=now,
                        bars=[{"t": int(now), "o": bid, "h": ask, "l": bid, "c": bid, "v": 100.0}],
                        evaluate_triggers=False,
                    )
        finally:
            self._persist_depth -= 1

    # --------------------------------------------------- restart persistence
    def _load_state(self) -> None:
        if self.state_path is None:
            return
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict) or raw.get("source_mode") != self.source_mode:
            return
        with self._lock:
            self.balance = round(_f(raw.get("balance"), self.initial_balance), 4)
            self._next_ticket = max(self._next_ticket, _i(raw.get("next_ticket"), self._next_ticket))
            self._next_deal = max(self._next_deal, _i(raw.get("next_deal"), self._next_deal))
            self._positions = {
                _i(p.get("ticket"), -1): p
                for p in (raw.get("positions") or [])
                if isinstance(p, dict) and _i(p.get("ticket"), -1) > 0
            }
            self._orders = {
                _i(o.get("ticket"), -1): o
                for o in (raw.get("orders") or [])
                if isinstance(o, dict) and _i(o.get("ticket"), -1) > 0
            }
            self._deals = [d for d in (raw.get("deals") or []) if isinstance(d, dict)]

    def _save_state_locked(self) -> None:
        assert self.state_path is not None
        payload = {
            "version": 1,
            "source_mode": self.source_mode,
            "balance": self.balance,
            "next_ticket": self._next_ticket,
            "next_deal": self._next_deal,
            "positions": list(self._positions.values()),
            "orders": list(self._orders.values()),
            "deals": self._deals[-5000:],
        }
        os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, self.state_path)

    # ---------------------------------------------- symbol & quote simulation
    def register_symbol_spec(self, spec: SymbolSpec) -> None:
        with self._lock:
            self._custom_specs[spec.symbol] = spec

    @_persisted
    def adopt_position(
        self,
        *,
        symbol: str,
        side: str,
        volume: float,
        price_open: float,
        sl: float = 0.0,
        tp: float = 0.0,
        time: Optional[float] = None,
        comment: str = "LEGACY_IMPORT",
        magic: int = DEFAULT_MAGIC,
    ) -> int:
        """Register a position that already exists on the account (legacy paper import).

        The balance is not touched: the entry was booked before this adapter existed.
        """
        with self._lock:
            now = self.clock() if time is None else float(time)
            sym = str(symbol or "").strip()
            s = str(side or "").strip().upper()
            if s not in ("BUY", "SELL") or _f(volume) <= 0 or _f(price_open) <= 0:
                raise ValueError(f"adopt_position requires BUY/SELL, volume > 0 and price_open > 0: {symbol} {side}")
            spec = self.resolve_symbol_spec(sym)
            digits = spec.digits if spec is not None else 8
            ticket = self._alloc_ticket_locked()
            self._positions[ticket] = {
                "ticket": ticket,
                "symbol": sym,
                "side": s,
                "lot": round(_f(volume), 8),
                "volume": round(_f(volume), 8),
                "entry": _f(price_open),
                "price_open": _f(price_open),
                "price": _f(price_open),
                "price_current": _f(price_open),
                "sl": round(_f(sl), digits) if _f(sl) > 0 else 0.0,
                "tp": round(_f(tp), digits) if _f(tp) > 0 else 0.0,
                "profit": 0.0,
                "swap": 0.0,
                "time": int(now),
                "magic": int(magic or self.magic),
                "comment": str(comment or "")[:31],
            }
            self._deals.append(
                {
                    "ticket": self._alloc_deal_locked(),
                    "order": ticket,
                    "position_id": ticket,
                    "symbol": sym,
                    "type": 0 if s == "BUY" else 1,
                    "entry": 0,  # DEAL_ENTRY_IN
                    "volume": round(_f(volume), 8),
                    "price": _f(price_open),
                    "profit": 0.0,
                    "swap": 0.0,
                    "commission": 0.0,
                    "fee": 0.0,
                    "time": int(now),
                    "magic": int(magic or self.magic),
                    "comment": str(comment or "")[:31],
                    "reason": "LEGACY_IMPORT",
                }
            )
            self._revalue_positions_locked(sym)
            return ticket

    def resolve_symbol_spec(self, symbol: str) -> Optional[SymbolSpec]:
        sym = str(symbol or "").strip()
        with self._lock:
            if sym in self._custom_specs:
                return self._custom_specs[sym]
            q = self._markets.get(sym)
            return self._spec_resolver.resolve(
                sym,
                broker_quote=q,
                allow_config_fallback=True,
                now_epoch=self.clock(),
            )

    @_persisted
    def update_quote(
        self,
        symbol: str,
        *,
        bid: float,
        ask: float,
        ts: Optional[float] = None,
        bars: Optional[List[Dict[str, Any]]] = None,
        trading_session_open: bool = True,
        stale: bool = False,
        evaluate_triggers: bool = True,
    ) -> List[Dict[str, Any]]:
        """Update simulated quote/bar state and evaluate pending triggers & SL/TP hits."""
        now = self.clock() if ts is None else float(ts)
        sym = str(symbol).strip()
        with self._lock:
            spec = self._custom_specs.get(sym) or self._spec_resolver.resolve(
                sym, allow_config_fallback=True, now_epoch=now
            )
            digits = spec.digits if spec is not None else 5
            point = spec.point if spec is not None else 0.00001
            bid_r = round(float(bid), digits)
            ask_r = round(float(ask), digits)
            spread_pts = round(max(0.0, ask_r - bid_r) / point, 2) if point > 0 else 0.0
            bar_list = (
                copy.deepcopy(bars)
                if bars is not None
                else [{"t": int(now), "o": bid_r, "h": ask_r, "l": bid_r, "c": bid_r, "v": 100.0}]
            )
            meta = (
                {
                    "tick_size": spec.tick_size,
                    "tick_value": spec.tick_value,
                    "contract_size": spec.contract_size,
                    "lot_min": spec.volume_min,
                    "lot_step": spec.volume_step,
                    "lot_max": spec.volume_max,
                }
                if spec is not None
                else {}
            )
            self._markets[sym] = {
                "symbol": sym,
                "bid": bid_r,
                "ask": ask_r,
                "point": point,
                "digits": digits,
                "spread_points": spread_pts,
                "time": int(now),
                "as_of_epoch": now,
                "bars": bar_list,
                "forming_last": False,
                "stale": bool(stale),
                "trading_session_open": bool(trading_session_open),
                "is_live": False,
                "is_demo": True,
                "source": self.source_mode,
                "spec_source": SPEC_SOURCE_SIMULATED_CONFIG,
                "meta": meta,
            }
            self._revalue_positions_locked(sym)
            if evaluate_triggers:
                return self._evaluate_triggers_locked(sym, bid_r, ask_r, now)
            return []

    @_persisted
    def process_bar(self, symbol: str, bar: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Step through an OHLC bar (open -> extremum -> extremum -> close) for realistic fills."""
        sym = str(symbol).strip()
        with self._lock:
            spec = self.resolve_symbol_spec(sym)
            pt = spec.point if spec is not None else 0.01
            q = self._markets.get(sym) or {}
            half_spread = max(pt, (_f(q.get("ask")) - _f(q.get("bid"))))
            t = _f(bar.get("t"), self.clock())
            o = _f(bar.get("o"))
            h = _f(bar.get("h"), o)
            l = _f(bar.get("l"), o)
            c = _f(bar.get("c"), o)
            existing_bars = list(q.get("bars") or [])
            existing_bars.append({"t": int(t), "o": o, "h": h, "l": l, "c": c, "v": _f(bar.get("v"), 100.0)})

        seq = [o, l, h, c] if c >= o else [o, h, l, c]
        events: List[Dict[str, Any]] = []
        for idx, px in enumerate(seq):
            is_last = idx == len(seq) - 1
            evs = self.update_quote(
                sym,
                bid=px,
                ask=px + half_spread,
                ts=t,
                bars=existing_bars if is_last else None,
                evaluate_triggers=True,
            )
            events.extend(evs)
        return events

    def get_market_snapshots(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._markets)

    # ------------------------------------------------- internal book mechanics
    def _alloc_ticket_locked(self) -> int:
        t = self._next_ticket
        self._next_ticket += 1
        return t

    def _alloc_deal_locked(self) -> int:
        d = self._next_deal
        self._next_deal += 1
        return d

    def _vpu_locked(self, symbol: str) -> float:
        spec = self.resolve_symbol_spec(symbol)
        return spec.value_per_unit_move if spec is not None and spec.value_per_unit_move > 0 else 1.0

    def _revalue_positions_locked(self, symbol: Optional[str] = None) -> None:
        for pos in self._positions.values():
            if symbol and pos["symbol"] != symbol:
                continue
            q = self._markets.get(pos["symbol"]) or {}
            bid = _f(q.get("bid"), 0.0)
            ask = _f(q.get("ask"), 0.0)
            mark = bid if pos["side"] == "BUY" else ask
            if mark <= 0:
                mark = _f(pos["price_open"])
            direction = 1.0 if pos["side"] == "BUY" else -1.0
            vpu = self._vpu_locked(pos["symbol"])
            pnl = direction * (mark - _f(pos["price_open"])) * _f(pos["volume"]) * vpu
            pos["price_current"] = mark
            pos["price"] = mark
            pos["profit"] = round(pnl, 4)

    def _account_dict_locked(self) -> Dict[str, Any]:
        self._revalue_positions_locked()
        floating = sum(_f(p.get("profit"), 0.0) for p in self._positions.values())
        equity = round(self.balance + floating, 4)
        used_margin = 0.0
        for p in self._positions.values():
            spec = self.resolve_symbol_spec(p["symbol"])
            csize = spec.contract_size if spec is not None else 1.0
            used_margin += (_f(p["volume"]) * csize * _f(p["price_open"])) / self.leverage
        used_margin = round(used_margin, 4)
        free_margin = round(equity - used_margin, 4)
        return {
            "currency": self.currency,
            "balance": round(self.balance, 4),
            "equity": equity,
            "margin": used_margin,
            "margin_free": free_margin,
            "leverage": self.leverage,
            "is_demo": True,
            "source_mode": self.source_mode,
        }

    def _evaluate_triggers_locked(
        self, symbol: str, bid: float, ask: float, now: float
    ) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        # 1) Resting pending orders
        for ticket, order in list(self._orders.items()):
            if order["symbol"] != symbol:
                continue
            ot = order["order_type"]
            trig = _f(order["price_open"])
            triggered = False
            if ot == "BUY_LIMIT" and ask <= trig + 1e-9:
                triggered = True
            elif ot == "SELL_LIMIT" and bid >= trig - 1e-9:
                triggered = True
            elif ot == "BUY_STOP" and ask >= trig - 1e-9:
                triggered = True
            elif ot == "SELL_STOP" and bid <= trig + 1e-9:
                triggered = True
            if not triggered:
                continue

            rem_vol = _f(order["volume_current"])
            fill_vol = rem_vol
            spec = self.resolve_symbol_spec(symbol)
            if self.simulate_partial_fill:
                ratio = (
                    float(self.simulate_partial_fill)
                    if isinstance(self.simulate_partial_fill, float) and 0.0 < self.simulate_partial_fill < 1.0
                    else 0.5
                )
                cand_fill = spec.quantize_volume_down(rem_vol * ratio) if spec else round(rem_vol * ratio, 2)
                if 0 < cand_fill < rem_vol:
                    fill_vol = cand_fill

            fill_px = trig
            side = order["side"]
            pos = self._positions.get(ticket)
            if pos is None:
                self._positions[ticket] = {
                    "ticket": ticket,
                    "symbol": symbol,
                    "side": side,
                    "lot": round(fill_vol, 8),
                    "volume": round(fill_vol, 8),
                    "entry": fill_px,
                    "price_open": fill_px,
                    "price": fill_px,
                    "price_current": fill_px,
                    "sl": _f(order.get("sl")),
                    "tp": _f(order.get("tp")),
                    "profit": 0.0,
                    "swap": 0.0,
                    "time": int(now),
                    "magic": order["magic"],
                    "comment": order["comment"],
                }
            else:
                old_vol = _f(pos["volume"])
                new_vol = round(old_vol + fill_vol, 8)
                vwap = ((old_vol * _f(pos["price_open"])) + (fill_vol * fill_px)) / new_vol
                pos["volume"] = new_vol
                pos["lot"] = new_vol
                pos["price_open"] = round(vwap, spec.digits if spec else 6)
                pos["entry"] = pos["price_open"]

            deal_id = self._alloc_deal_locked()
            self._deals.append(
                {
                    "ticket": deal_id,
                    "order": ticket,
                    "position_id": ticket,
                    "symbol": symbol,
                    "type": 0 if side == "BUY" else 1,
                    "entry": 0,  # DEAL_ENTRY_IN
                    "volume": round(fill_vol, 8),
                    "price": fill_px,
                    "profit": 0.0,
                    "swap": 0.0,
                    "commission": 0.0,
                    "fee": 0.0,
                    "time": int(now),
                    "magic": order["magic"],
                    "comment": order["comment"],
                    "reason": "PENDING_TRIGGER",
                }
            )
            new_rem = round(rem_vol - fill_vol, 8)
            if new_rem <= 1e-9:
                self._orders.pop(ticket, None)
                events.append({"event": "PENDING_FILLED", "ticket": ticket, "volume": fill_vol, "price": fill_px})
            else:
                order["volume_current"] = new_rem
                events.append(
                    {
                        "event": "PENDING_PARTIALLY_FILLED",
                        "ticket": ticket,
                        "filled_volume": fill_vol,
                        "remaining_volume": new_rem,
                        "price": fill_px,
                    }
                )

        # 2) Open positions SL / TP evaluation
        for ticket, pos in list(self._positions.items()):
            if pos["symbol"] != symbol:
                continue
            side = pos["side"]
            sl = _f(pos.get("sl"), 0.0)
            tp = _f(pos.get("tp"), 0.0)
            hit_px = 0.0
            reason = ""
            if side == "BUY":
                if sl > 0 and bid <= sl + 1e-9:
                    hit_px, reason = sl, "SL_HIT"
                elif tp > 0 and bid >= tp - 1e-9:
                    hit_px, reason = tp, "TP_HIT"
            else:
                if sl > 0 and ask >= sl - 1e-9:
                    hit_px, reason = sl, "SL_HIT"
                elif tp > 0 and ask <= tp + 1e-9:
                    hit_px, reason = tp, "TP_HIT"
            if reason:
                res = self._execute_close_locked(pos, close_volume=_f(pos["volume"]), exit_price=hit_px, reason=reason, now=now)
                events.append({"event": reason, "ticket": ticket, **res})
        self._revalue_positions_locked(symbol)
        return events

    def _execute_close_locked(
        self,
        pos: Dict[str, Any],
        *,
        close_volume: float,
        exit_price: float,
        reason: str,
        now: float,
    ) -> Dict[str, Any]:
        ticket = int(pos["ticket"])
        side = pos["side"]
        direction = 1.0 if side == "BUY" else -1.0
        vpu = self._vpu_locked(pos["symbol"])
        pnl = round(direction * (exit_price - _f(pos["price_open"])) * close_volume * vpu, 4)
        self.balance = round(self.balance + pnl, 4)
        rem_vol = round(_f(pos["volume"]) - close_volume, 8)
        deal_id = self._alloc_deal_locked()
        self._deals.append(
            {
                "ticket": deal_id,
                "order": ticket,
                "position_id": ticket,
                "symbol": pos["symbol"],
                "type": 1 if side == "BUY" else 0,
                "entry": 1,  # DEAL_ENTRY_OUT
                "volume": round(close_volume, 8),
                "price": exit_price,
                "profit": pnl,
                "swap": 0.0,
                "commission": 0.0,
                "fee": 0.0,
                "time": int(now),
                "magic": pos["magic"],
                "comment": pos["comment"],
                "exit_reason": reason,
            }
        )
        if rem_vol <= 1e-9:
            self._positions.pop(ticket, None)
            rem_vol = 0.0
        else:
            pos["volume"] = rem_vol
            pos["lot"] = rem_vol
        return {
            "ok": True,
            "ticket": ticket,
            "deal": deal_id,
            "closed_volume": round(close_volume, 8),
            "remaining_volume": rem_vol,
            "price": exit_price,
            "realized_pnl_delta": pnl,
            "exit_reason": reason,
        }

    def _check_fault_pre_accept_locked(self) -> Optional[Dict[str, Any]]:
        if self.simulate_disconnect:
            return {
                "ok": False,
                "connected": False,
                "disconnected": True,
                "error": "simulated_broker_disconnected",
            }
        if self.simulate_timeout_before_accept:
            return {
                "ok": False,
                "timed_out": True,
                "error": "simulated_timeout_before_broker_accept",
            }
        if self.simulate_reject:
            msg = self.simulate_reject if isinstance(self.simulate_reject, str) else "simulated_broker_rejected"
            return {
                "ok": False,
                "rejected": True,
                "retcode": 10004,
                "error": msg,
            }
        return None

    @staticmethod
    def _maybe_timeout_after_accept(enabled: bool, normal_response: Dict[str, Any]) -> Dict[str, Any]:
        if not enabled:
            return normal_response
        return {
            "ok": False,
            "timed_out": True,
            "error": "simulated_timeout_after_broker_accept",
        }

    # ------------------------------------------------- BrokerExecutionAdapter
    def snapshot(self, symbols: Optional[Sequence[str]] = None, force: bool = False) -> Dict[str, Any]:
        with self._lock:
            if self.simulate_disconnect:
                return {
                    "ok": False,
                    "connected": False,
                    "disconnected": True,
                    "account": None,
                    "positions": [],
                    "orders": [],
                    "quotes": {},
                    "error": "simulated_broker_disconnected",
                }
            acct = self._account_dict_locked()
            quotes = copy.deepcopy(self._markets)
            if symbols:
                quotes = {k: v for k, v in quotes.items() if k in symbols}
            return {
                "ok": True,
                "connected": True,
                "source_mode": self.source_mode,
                "account": acct,
                "positions": copy.deepcopy(list(self._positions.values())),
                "orders": copy.deepcopy(list(self._orders.values())),
                "quotes": quotes,
                "error": None,
                "ts": iso_utc(self.clock()),
            }

    def deal_history(self, since_ts: float = 0.0, magic: int = DEFAULT_MAGIC) -> Dict[str, Any]:
        with self._lock:
            if self.simulate_disconnect:
                return {"ok": False, "disconnected": True, "deals": [], "error": "simulated_broker_disconnected"}
            rows = [
                copy.deepcopy(d)
                for d in self._deals
                if _f(d.get("time"), 0.0) >= float(since_ts)
                and (not magic or _i(d.get("magic")) == int(magic))
            ]
            return {"ok": True, "deals": rows, "error": None}

    @_persisted
    def submit_market_order(
        self,
        *,
        symbol: str,
        side: str,
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "",
        magic: int = DEFAULT_MAGIC,
        deviation: int = 20,
    ) -> Dict[str, Any]:
        with self._lock:
            fault = self._check_fault_pre_accept_locked()
            if fault is not None:
                return fault

            sym = str(symbol or "").strip()
            s = str(side or "").strip().upper()
            q = self._markets.get(sym)
            if not q or _f(q.get("bid")) <= 0 or _f(q.get("ask")) <= 0:
                return {"ok": False, "rejected": True, "error": f"no_quote_for_symbol:{sym}"}
            if s not in ("BUY", "SELL") or _f(volume) <= 0:
                return {"ok": False, "rejected": True, "error": "invalid_market_order_params"}

            spec = self.resolve_symbol_spec(sym)
            pt = spec.point if spec is not None else _f(q.get("point"), 0.01)
            digits = spec.digits if spec is not None else _i(q.get("digits"), 2)
            slip = self.simulated_slippage_points * pt * (1.0 if s == "BUY" else -1.0)
            fill_px = round((_f(q["ask"]) if s == "BUY" else _f(q["bid"])) + slip, digits)

            req_vol = round(_f(volume), 8)
            fill_vol = req_vol
            is_partial = False
            if self.simulate_partial_fill:
                ratio = (
                    float(self.simulate_partial_fill)
                    if isinstance(self.simulate_partial_fill, float) and 0.0 < self.simulate_partial_fill < 1.0
                    else 0.5
                )
                cand = spec.quantize_volume_down(req_vol * ratio) if spec else round(req_vol * ratio, 2)
                if 0 < cand < req_vol:
                    fill_vol = cand
                    is_partial = True

            now = self.clock()
            ticket = self._alloc_ticket_locked()
            deal_id = self._alloc_deal_locked()
            self._positions[ticket] = {
                "ticket": ticket,
                "symbol": sym,
                "side": s,
                "lot": fill_vol,
                "volume": fill_vol,
                "entry": fill_px,
                "price_open": fill_px,
                "price": fill_px,
                "price_current": fill_px,
                "sl": round(_f(sl), digits) if _f(sl) > 0 else 0.0,
                "tp": round(_f(tp), digits) if _f(tp) > 0 else 0.0,
                "profit": 0.0,
                "swap": 0.0,
                "time": int(now),
                "magic": int(magic),
                "comment": str(comment or "")[:31],
            }
            self._deals.append(
                {
                    "ticket": deal_id,
                    "order": ticket,
                    "position_id": ticket,
                    "symbol": sym,
                    "type": 0 if s == "BUY" else 1,
                    "entry": 0,
                    "volume": fill_vol,
                    "price": fill_px,
                    "profit": 0.0,
                    "swap": 0.0,
                    "commission": 0.0,
                    "fee": 0.0,
                    "time": int(now),
                    "magic": int(magic),
                    "comment": str(comment or "")[:31],
                }
            )
            if is_partial:
                rem = round(req_vol - fill_vol, 8)
                self._orders[ticket] = {
                    "ticket": ticket,
                    "symbol": sym,
                    "side": s,
                    "order_type": "BUY_LIMIT" if s == "BUY" else "SELL_LIMIT",
                    "type": 2 if s == "BUY" else 3,
                    "volume_initial": req_vol,
                    "volume_current": rem,
                    "price_open": fill_px,
                    "sl": round(_f(sl), digits) if _f(sl) > 0 else 0.0,
                    "tp": round(_f(tp), digits) if _f(tp) > 0 else 0.0,
                    "time_setup": int(now),
                    "magic": int(magic),
                    "comment": str(comment or "")[:31],
                }

            self._revalue_positions_locked(sym)
            res = {
                "ok": True,
                "status": "PARTIALLY_FILLED" if is_partial else "FILLED",
                "retcode": 10010 if is_partial else 10009,
                "ticket": ticket,
                "order": ticket,
                "deal": deal_id,
                "requested_volume": req_vol,
                "filled_volume": fill_vol,
                "price": fill_px,
                "sl": self._positions[ticket]["sl"],
                "tp": self._positions[ticket]["tp"],
                "comment": str(comment or "")[:31],
                "magic": int(magic),
                "source_mode": self.source_mode,
            }
            return self._maybe_timeout_after_accept(bool(self.simulate_timeout_after_accept), res)

    @_persisted
    def submit_pending_order(
        self,
        *,
        symbol: str,
        order_type: str,
        entry: float,
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "",
        magic: int = DEFAULT_MAGIC,
    ) -> Dict[str, Any]:
        with self._lock:
            fault = self._check_fault_pre_accept_locked()
            if fault is not None:
                return fault

            sym = str(symbol or "").strip()
            ot = normalize_order_type(order_type)
            if ot not in PENDING_ORDER_TYPES:
                return {"ok": False, "rejected": True, "error": f"not_a_pending_order_type:{ot}"}
            side = side_from_order_type(ot)
            q = self._markets.get(sym)
            if not q or _f(q.get("bid")) <= 0 or _f(q.get("ask")) <= 0:
                return {"ok": False, "rejected": True, "error": f"no_quote_for_symbol:{sym}"}

            spec = self.resolve_symbol_spec(sym)
            digits = spec.digits if spec is not None else _i(q.get("digits"), 2)
            px = round(_f(entry), digits)
            vol = round(_f(volume), 8)
            if px <= 0 or vol <= 0:
                return {"ok": False, "rejected": True, "error": "invalid_pending_price_or_volume"}

            bid = _f(q["bid"])
            ask = _f(q["ask"])
            if ot == "BUY_LIMIT" and px > ask + 1e-9:
                return {"ok": False, "rejected": True, "error": "buy_limit_above_ask"}
            if ot == "SELL_LIMIT" and px < bid - 1e-9:
                return {"ok": False, "rejected": True, "error": "sell_limit_below_bid"}
            if ot == "BUY_STOP" and px < ask - 1e-9:
                return {"ok": False, "rejected": True, "error": "buy_stop_below_ask"}
            if ot == "SELL_STOP" and px > bid + 1e-9:
                return {"ok": False, "rejected": True, "error": "sell_stop_above_bid"}

            now = self.clock()
            ticket = self._alloc_ticket_locked()
            type_code = {"BUY_LIMIT": 2, "SELL_LIMIT": 3, "BUY_STOP": 4, "SELL_STOP": 5}[ot]
            self._orders[ticket] = {
                "ticket": ticket,
                "symbol": sym,
                "side": side,
                "order_type": ot,
                "type": type_code,
                "volume_initial": vol,
                "volume_current": vol,
                "price_open": px,
                "sl": round(_f(sl), digits) if _f(sl) > 0 else 0.0,
                "tp": round(_f(tp), digits) if _f(tp) > 0 else 0.0,
                "time_setup": int(now),
                "magic": int(magic),
                "comment": str(comment or "")[:31],
            }
            res = {
                "ok": True,
                "status": "ORDER_ACCEPTED",
                "retcode": 10008,
                "ticket": ticket,
                "order": ticket,
                "volume": vol,
                "price": px,
                "sl": self._orders[ticket]["sl"],
                "tp": self._orders[ticket]["tp"],
                "comment": str(comment or "")[:31],
                "magic": int(magic),
                "source_mode": self.source_mode,
            }
            return self._maybe_timeout_after_accept(bool(self.simulate_timeout_after_accept), res)

    @_persisted
    def modify_sl_tp(
        self,
        *,
        ticket: Any,
        sl: float,
        tp: float,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
    ) -> Dict[str, Any]:
        with self._lock:
            fault = self._check_fault_pre_accept_locked()
            if fault is not None:
                return fault
            tid = _i(ticket, -1)
            target = self._positions.get(tid) or self._orders.get(tid)
            if target is None:
                return {"ok": False, "rejected": True, "error": f"ticket_not_found:{ticket}"}
            if magic and _i(target.get("magic")) != int(magic):
                return {"ok": False, "rejected": True, "error": "magic_mismatch"}

            spec = self.resolve_symbol_spec(target["symbol"])
            digits = spec.digits if spec is not None else 5
            new_sl = round(_f(sl), digits) if _f(sl) > 0 else 0.0
            new_tp = round(_f(tp), digits) if _f(tp) > 0 else 0.0
            q = self._markets.get(target["symbol"]) or {}
            ref_px = (
                (_f(q.get("bid")) if target["side"] == "BUY" else _f(q.get("ask")))
                if tid in self._positions
                else _f(target.get("price_open"))
            )
            if ref_px > 0:
                if target["side"] == "BUY":
                    if new_sl > 0 and new_sl >= ref_px:
                        return {"ok": False, "rejected": True, "error": "invalid_buy_sl_above_market"}
                    if new_tp > 0 and new_tp <= ref_px:
                        return {"ok": False, "rejected": True, "error": "invalid_buy_tp_below_market"}
                else:
                    if new_sl > 0 and new_sl <= ref_px:
                        return {"ok": False, "rejected": True, "error": "invalid_sell_sl_below_market"}
                    if new_tp > 0 and new_tp >= ref_px:
                        return {"ok": False, "rejected": True, "error": "invalid_sell_tp_above_market"}

            target["sl"] = new_sl
            target["tp"] = new_tp
            res = {
                "ok": True,
                "ticket": tid,
                "sl": new_sl,
                "tp": new_tp,
                "retcode": 10009,
                "source_mode": self.source_mode,
            }
            return self._maybe_timeout_after_accept(bool(self.simulate_timeout_after_accept), res)

    @_persisted
    def partial_close_position(
        self,
        *,
        ticket: Any,
        volume: float,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
        deviation: int = 20,
    ) -> Dict[str, Any]:
        with self._lock:
            fault = self._check_fault_pre_accept_locked()
            if fault is not None:
                return fault
            tid = _i(ticket, -1)
            pos = self._positions.get(tid)
            if pos is None:
                return {"ok": False, "rejected": True, "error": f"position_not_found:{ticket}"}
            if magic and _i(pos.get("magic")) != int(magic):
                return {"ok": False, "rejected": True, "error": "magic_mismatch"}

            spec = self.resolve_symbol_spec(pos["symbol"])
            cur_vol = _f(pos["volume"])
            close_vol = round(_f(volume), 8)
            min_vol = spec.volume_min if spec is not None else 0.01
            if close_vol <= 0 or close_vol >= cur_vol - 1e-9:
                return {"ok": False, "rejected": True, "error": "invalid_partial_close_volume"}
            if spec is not None and not spec.is_valid_volume(close_vol):
                return {"ok": False, "rejected": True, "error": "partial_close_volume_step_invalid"}
            if round(cur_vol - close_vol, 8) < min_vol - 1e-9:
                return {"ok": False, "rejected": True, "error": "remaining_volume_below_min"}

            q = self._markets.get(pos["symbol"]) or {}
            exit_px = _f(q.get("bid")) if pos["side"] == "BUY" else _f(q.get("ask"))
            if exit_px <= 0:
                return {"ok": False, "rejected": True, "error": "no_market_price_for_partial_close"}
            res = self._execute_close_locked(
                pos,
                close_volume=close_vol,
                exit_price=exit_px,
                reason="PARTIAL_CLOSE",
                now=self.clock(),
            )
            res["retcode"] = 10009
            res["source_mode"] = self.source_mode
            return self._maybe_timeout_after_accept(bool(self.simulate_timeout_after_accept), res)

    @_persisted
    def close_position(
        self,
        *,
        ticket: Any,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
        deviation: int = 20,
        reason: str = "AGENT_CLOSE",
    ) -> Dict[str, Any]:
        with self._lock:
            fault = self._check_fault_pre_accept_locked()
            if fault is not None:
                return fault
            tid = _i(ticket, -1)
            pos = self._positions.get(tid)
            if pos is None:
                return {"ok": False, "rejected": True, "error": f"position_not_found:{ticket}"}
            if magic and _i(pos.get("magic")) != int(magic):
                return {"ok": False, "rejected": True, "error": "magic_mismatch"}

            q = self._markets.get(pos["symbol"]) or {}
            exit_px = _f(q.get("bid")) if pos["side"] == "BUY" else _f(q.get("ask"))
            if exit_px <= 0:
                return {"ok": False, "rejected": True, "error": "no_market_price_for_close"}
            res = self._execute_close_locked(
                pos,
                close_volume=_f(pos["volume"]),
                exit_price=exit_px,
                reason=str(reason or "AGENT_CLOSE"),
                now=self.clock(),
            )
            res["retcode"] = 10009
            res["source_mode"] = self.source_mode
            return self._maybe_timeout_after_accept(bool(self.simulate_timeout_after_accept), res)

    @_persisted
    def cancel_pending_order(
        self,
        *,
        ticket: Any,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
    ) -> Dict[str, Any]:
        with self._lock:
            fault = self._check_fault_pre_accept_locked()
            if fault is not None:
                return fault
            tid = _i(ticket, -1)
            order = self._orders.get(tid)
            if order is None:
                return {"ok": False, "rejected": True, "error": f"pending_order_not_found:{ticket}"}
            if magic and _i(order.get("magic")) != int(magic):
                return {"ok": False, "rejected": True, "error": "magic_mismatch"}
            self._orders.pop(tid, None)
            res = {
                "ok": True,
                "ticket": tid,
                "status": "ORDER_CANCELLED",
                "retcode": 10009,
                "source_mode": self.source_mode,
            }
            return self._maybe_timeout_after_accept(bool(self.simulate_timeout_after_accept), res)

    def list_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        magic: int = DEFAULT_MAGIC,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            if self.simulate_disconnect:
                return []
            self._revalue_positions_locked(symbol)
            out = []
            for p in self._positions.values():
                if symbol and p["symbol"] != symbol:
                    continue
                if magic and _i(p.get("magic")) != int(magic):
                    continue
                out.append(copy.deepcopy(p))
            return out

    def list_pending_orders(
        self,
        *,
        symbol: Optional[str] = None,
        magic: int = DEFAULT_MAGIC,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            if self.simulate_disconnect:
                return []
            out = []
            for o in self._orders.values():
                if symbol and o["symbol"] != symbol:
                    continue
                if magic and _i(o.get("magic")) != int(magic):
                    continue
                out.append(copy.deepcopy(o))
            return out


class MT5ReadAndScopedAdapter(BrokerExecutionAdapter):
    """MT5 read-probe and strictly ``magic == 20261224``-scoped execution adapter.

    Safety guarantees:
    1. ``magic`` must be a positive dedicated integer (default ``20261224``); ``magic == 0``
       is forbidden so manual trades and other EAs on a shared account are NEVER touched.
    2. ``live_trading_armed`` defaults to ``False``. Read-only queries execute via
       ``mt5_probe.py`` (which never imports or calls ``order_send``).
    3. Write operations require ``arm_live_trading(ProtectedOperationsLiveGate)`` AND
       pre-verify that any target ``ticket`` has ``magic == self.magic`` before execution.
    4. All orders carry deterministic ``agi:<short_order_id>`` client comments.
    """

    def __init__(
        self,
        cfg: Optional[Dict[str, Any]] = None,
        *,
        magic: int = DEFAULT_MAGIC,
        probe_runner: Optional[Callable[[Dict[str, Any], float], Dict[str, Any]]] = None,
        trade_runner: Optional[Callable[[Dict[str, Any], float], Dict[str, Any]]] = None,
        python_finder: Optional[Callable[[], Optional[str]]] = None,
        operations_gate: Optional[ProtectedOperationsLiveGate] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if int(magic or 0) <= 0:
            raise ValueError(
                f"MT5ReadAndScopedAdapter forbids magic={magic}; a dedicated positive magic (20261224) is mandatory."
            )
        self.cfg = cfg or {}
        self.source_mode = "LIVE"
        self.broker_venue = "MT5_LIVE"
        self.magic = int(magic)
        self.clock = clock
        self._probe_runner = probe_runner
        self._trade_runner = trade_runner
        self._python_finder = python_finder
        self._lock = threading.RLock()
        self._spec_resolver = SymbolSpecResolver(self.cfg)
        self._module_dir = os.path.dirname(os.path.abspath(__file__))
        self._probe_script = os.path.join(self._module_dir, "mt5_probe.py")
        self._trade_script = os.path.join(self._module_dir, "mt5_trade.py")
        self._timeout = float((self.cfg.get("mt5") or {}).get("probe_timeout_sec", 10.0))
        self._mt5_python: Optional[str] = None
        self._mt5_python_checked = False
        self._operations_gate = operations_gate or ProtectedOperationsLiveGate()
        self._live_trading_armed = False

    @property
    def live_trading_armed(self) -> bool:
        with self._lock:
            return bool(self._live_trading_armed and self._operations_gate.is_authorized())

    def arm_live_trading(self, gate: ProtectedOperationsLiveGate) -> bool:
        if not isinstance(gate, ProtectedOperationsLiveGate) or not gate.is_authorized():
            raise LiveTradingNotArmedError(
                "Refused to arm MT5ReadAndScopedAdapter: ProtectedOperationsLiveGate is not authorized."
            )
        with self._lock:
            self._operations_gate = gate
            self._live_trading_armed = True
            return True

    def disarm_live_trading(self) -> None:
        with self._lock:
            self._live_trading_armed = False

    # ------------------------------------------------- subprocess read-only IO
    def find_mt5_python(self) -> Optional[str]:
        if self._python_finder is not None:
            return self._python_finder()
        with self._lock:
            if self._mt5_python_checked:
                return self._mt5_python
            self._mt5_python_checked = True
            candidates: List[str] = []
            env_py = os.environ.get("TRADING_WEB_MT5_PYTHON", "").strip()
            if env_py:
                candidates.append(env_py)
            for p in ((self.cfg.get("mt5") or {}).get("python_candidates") or []):
                if p:
                    candidates.append(str(p))
            candidates.append(sys.executable)
            which_py = shutil.which("python")
            if which_py:
                candidates.append(which_py)
            seen = set()
            for py in candidates:
                key = py.lower()
                if key in seen or not os.path.exists(py):
                    continue
                seen.add(key)
                try:
                    r = subprocess.run(
                        [py, "-c", "import MetaTrader5"],
                        capture_output=True,
                        timeout=12,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if r.returncode == 0:
                        self._mt5_python = py
                        break
                except Exception:  # noqa: BLE001
                    continue
            return self._mt5_python

    def _run_subprocess_script(self, script_path: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        py = self.find_mt5_python()
        if not py:
            return {"ok": False, "connected": False, "disconnected": True, "error": "mt5_python_not_found"}
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            proc = subprocess.run(
                [py, script_path],
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                timeout=timeout,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "timed_out": True, "error": f"mt5_subprocess_timeout({timeout}s)"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "disconnected": True, "error": f"mt5_subprocess_error:{type(exc).__name__}:{exc}"[:200]}
        stdout = (proc.stdout or b"").decode("utf-8", errors="replace")
        for line in reversed(stdout.splitlines()):
            if line.startswith(SENTINEL):
                try:
                    return json.loads(line[len(SENTINEL) :])
                except ValueError as exc:
                    return {"ok": False, "error": f"bad_sentinel_json:{exc}"}
        stderr = (proc.stderr or b"").decode("utf-8", errors="replace")[:160]
        return {"ok": False, "disconnected": True, "error": f"no_sentinel_output(rc={proc.returncode}):{stderr}"}

    def _call_probe(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        runner = self._probe_runner or (lambda p, t: self._run_subprocess_script(self._probe_script, p, t))
        return runner(payload, self._timeout)

    def _call_trade_armed(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self.live_trading_armed:
            return {"ok": False, "rejected": True, "error": "live_trading_not_armed"}
        runner = self._trade_runner or (lambda p, t: self._run_subprocess_script(self._trade_script, p, t))
        return runner(payload, self._timeout)

    @staticmethod
    def _sanitize_account(acct: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not isinstance(acct, dict):
            return None
        clean = dict(acct)
        # Never expose raw account login numbers or broker server names in snapshots/logs.
        if "login" in clean:
            clean["login"] = "***REDACTED***"
        if "server" in clean:
            clean["server"] = "***REDACTED***"
        return clean

    # ------------------------------------------------------- read-only methods
    def snapshot(self, symbols: Optional[Sequence[str]] = None, force: bool = False) -> Dict[str, Any]:
        cfg_syms = [
            str(s["symbol"])
            for s in (self.cfg.get("symbols") or [])
            if isinstance(s, dict) and s.get("symbol")
        ]
        req_syms = list(symbols) if symbols else cfg_syms
        bars_req = [{"symbol": s, "timeframe": "M5", "limit": 20} for s in req_syms]
        res = self._call_probe(
            {
                "action": "snapshot",
                "symbols": req_syms,
                "bars": bars_req,
                "include_positions": True,
            }
        )
        if not isinstance(res, dict) or not res.get("ok"):
            return {
                "ok": False,
                "connected": False,
                "disconnected": True,
                "account": None,
                "positions": [],
                "orders": [],
                "quotes": {},
                "error": (res or {}).get("error") if isinstance(res, dict) else "probe_failed",
            }
        term = res.get("terminal") or {}
        if term and term.get("connected") is False:
            return {
                "ok": False,
                "connected": False,
                "disconnected": True,
                "account": None,
                "positions": [],
                "orders": [],
                "quotes": {},
                "error": "mt5_terminal_disconnected",
            }

        all_positions = [p for p in (res.get("positions") or []) if isinstance(p, dict)]
        all_orders = [o for o in (res.get("orders") or []) if isinstance(o, dict)]
        scoped_positions = [p for p in all_positions if _i(p.get("magic"), -1) == self.magic]
        scoped_orders = [o for o in all_orders if _i(o.get("magic"), -1) == self.magic]

        quotes_out: Dict[str, Dict[str, Any]] = {}
        bars_map = res.get("bars") or {}
        for sym, q in (res.get("quotes") or {}).items():
            if not isinstance(q, dict):
                continue
            q_copy = copy.deepcopy(q)
            q_copy["symbol"] = sym
            q_copy["is_live"] = True
            q_copy["is_demo"] = False
            q_copy["spec_source"] = SPEC_SOURCE_BROKER_LIVE
            b_entry = bars_map.get(f"{sym}|M5|20") or {}
            if isinstance(b_entry, dict) and isinstance(b_entry.get("bars"), list) and b_entry["bars"]:
                q_copy["bars"] = b_entry["bars"]
                q_copy["forming_last"] = True
            quotes_out[sym] = q_copy

        return {
            "ok": True,
            "connected": True,
            "read_only": not self.live_trading_armed,
            "source_mode": self.source_mode,
            "magic": self.magic,
            "account": self._sanitize_account(res.get("account")),
            "positions": scoped_positions,
            "orders": scoped_orders,
            "foreign_positions_ignored_count": len(all_positions) - len(scoped_positions),
            "foreign_orders_ignored_count": len(all_orders) - len(scoped_orders),
            "quotes": quotes_out,
            "error": None,
            "ts": iso_utc(self.clock()),
        }

    def deal_history(self, since_ts: float = 0.0, magic: int = DEFAULT_MAGIC) -> Dict[str, Any]:
        eff_magic = self.magic
        if magic and int(magic) != self.magic:
            return {"ok": False, "deals": [], "error": f"magic_scope_violation:{magic}!={self.magic}"}
        # Only query history runner when injected or armed; otherwise empty read-only result via probe.
        if self._trade_runner is not None:
            res = self._trade_runner({"action": "history", "since": float(since_ts), "magic": eff_magic}, self._timeout)
            if isinstance(res, dict) and res.get("ok"):
                deals = [
                    d
                    for d in (res.get("deals") or [])
                    if isinstance(d, dict) and _i(d.get("magic"), -1) == eff_magic
                ]
                return {"ok": True, "deals": deals, "error": None}
            return {"ok": False, "deals": [], "error": (res or {}).get("error") if isinstance(res, dict) else "history_error"}
        return {"ok": True, "deals": [], "read_only": True, "error": None}

    def resolve_symbol_spec(self, symbol: str) -> Optional[SymbolSpec]:
        sym = str(symbol or "").strip()
        snap = self.snapshot(symbols=[sym])
        if not snap.get("ok"):
            return None
        q = (snap.get("quotes") or {}).get(sym)
        if not isinstance(q, dict) or q.get("error"):
            return None
        return self._spec_resolver.resolve(
            sym,
            broker_quote=q,
            allow_config_fallback=False,
            now_epoch=self.clock(),
        )

    def list_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        magic: int = DEFAULT_MAGIC,
    ) -> List[Dict[str, Any]]:
        if int(magic or 0) != self.magic:
            raise MagicScopeViolationError(f"Cannot list/manage foreign magic={magic}; scoped to {self.magic}")
        snap = self.snapshot(symbols=[symbol] if symbol else None)
        if not snap.get("ok"):
            return []
        rows = snap.get("positions") or []
        return [p for p in rows if (not symbol or p.get("symbol") == symbol) and _i(p.get("magic"), -1) == self.magic]

    def list_pending_orders(
        self,
        *,
        symbol: Optional[str] = None,
        magic: int = DEFAULT_MAGIC,
    ) -> List[Dict[str, Any]]:
        if int(magic or 0) != self.magic:
            raise MagicScopeViolationError(f"Cannot list/manage foreign magic={magic}; scoped to {self.magic}")
        snap = self.snapshot(symbols=[symbol] if symbol else None)
        if not snap.get("ok"):
            return []
        rows = snap.get("orders") or []
        return [o for o in rows if (not symbol or o.get("symbol") == symbol) and _i(o.get("magic"), -1) == self.magic]

    # ---------------------------------------------- strict magic-scoped writes
    def _verify_magic_arg(self, magic: int) -> None:
        if int(magic or 0) != self.magic:
            raise MagicScopeViolationError(
                f"MT5ReadAndScopedAdapter strictly enforces magic=={self.magic}; rejected magic={magic}."
            )

    def _verify_owned_ticket(self, ticket: Any, *, allow_order: bool = False) -> Tuple[bool, Optional[str]]:
        """Verify target ticket exists on broker AND has ``magic == self.magic``."""
        res = self._call_probe({"action": "snapshot", "symbols": [], "include_positions": True})
        if not isinstance(res, dict) or not res.get("ok"):
            return False, "broker_snapshot_unavailable_for_magic_verification"
        tid = _i(ticket, -1)
        for p in (res.get("positions") or []):
            if isinstance(p, dict) and _i(p.get("ticket"), -2) == tid:
                p_magic = _i(p.get("magic"), 0)
                if p_magic != self.magic:
                    return False, f"magic_scope_violation:ticket={tid} has magic={p_magic} (!={self.magic})"
                return True, None
        if allow_order:
            for o in (res.get("orders") or []):
                if isinstance(o, dict) and _i(o.get("ticket"), -2) == tid:
                    o_magic = _i(o.get("magic"), 0)
                    if o_magic != self.magic:
                        return False, f"magic_scope_violation:order={tid} has magic={o_magic} (!={self.magic})"
                    return True, None
        return False, f"owned_ticket_not_found:{tid}"

    def submit_market_order(
        self,
        *,
        symbol: str,
        side: str,
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "",
        magic: int = DEFAULT_MAGIC,
        deviation: int = 20,
    ) -> Dict[str, Any]:
        self._verify_magic_arg(magic)
        if not self.live_trading_armed:
            return {"ok": False, "rejected": True, "error": "live_trading_not_armed"}
        return self._call_trade_armed(
            {
                "action": "place_order",
                "symbol": str(symbol),
                "side": str(side).upper(),
                "volume": float(volume),
                "sl": float(sl),
                "tp": float(tp),
                "comment": str(comment or "agi:unknown")[:31],
                "magic": self.magic,
                "deviation": int(deviation),
            }
        )

    def submit_pending_order(
        self,
        *,
        symbol: str,
        order_type: str,
        entry: float,
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "",
        magic: int = DEFAULT_MAGIC,
    ) -> Dict[str, Any]:
        self._verify_magic_arg(magic)
        if not self.live_trading_armed:
            return {"ok": False, "rejected": True, "error": "live_trading_not_armed"}
        return self._call_trade_armed(
            {
                "action": "place_pending_order",
                "symbol": str(symbol),
                "order_type": normalize_order_type(order_type),
                "price": float(entry),
                "volume": float(volume),
                "sl": float(sl),
                "tp": float(tp),
                "comment": str(comment or "agi:unknown")[:31],
                "magic": self.magic,
            }
        )

    def modify_sl_tp(
        self,
        *,
        ticket: Any,
        sl: float,
        tp: float,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
    ) -> Dict[str, Any]:
        self._verify_magic_arg(magic)
        if not self.live_trading_armed:
            return {"ok": False, "rejected": True, "error": "live_trading_not_armed"}
        owned, err = self._verify_owned_ticket(ticket, allow_order=True)
        if not owned:
            return {"ok": False, "rejected": True, "error": err}
        return self._call_trade_armed(
            {
                "action": "modify_sl_tp",
                "ticket": int(ticket),
                "sl": float(sl),
                "tp": float(tp),
                "magic": self.magic,
                "comment": str(comment or "")[:31],
            }
        )

    def partial_close_position(
        self,
        *,
        ticket: Any,
        volume: float,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
        deviation: int = 20,
    ) -> Dict[str, Any]:
        self._verify_magic_arg(magic)
        if not self.live_trading_armed:
            return {"ok": False, "rejected": True, "error": "live_trading_not_armed"}
        owned, err = self._verify_owned_ticket(ticket, allow_order=False)
        if not owned:
            return {"ok": False, "rejected": True, "error": err}
        return self._call_trade_armed(
            {
                "action": "partial_close_position",
                "ticket": int(ticket),
                "volume": float(volume),
                "magic": self.magic,
                "deviation": int(deviation),
                "comment": str(comment or "")[:31],
            }
        )

    def close_position(
        self,
        *,
        ticket: Any,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
        deviation: int = 20,
        reason: str = "AGENT_CLOSE",
    ) -> Dict[str, Any]:
        self._verify_magic_arg(magic)
        if not self.live_trading_armed:
            return {"ok": False, "rejected": True, "error": "live_trading_not_armed"}
        owned, err = self._verify_owned_ticket(ticket, allow_order=False)
        if not owned:
            return {"ok": False, "rejected": True, "error": err}
        return self._call_trade_armed(
            {
                "action": "close_position",
                "ticket": int(ticket),
                "magic": self.magic,
                "deviation": int(deviation),
                "comment": str(comment or "")[:31],
            }
        )

    def cancel_pending_order(
        self,
        *,
        ticket: Any,
        magic: int = DEFAULT_MAGIC,
        comment: str = "",
    ) -> Dict[str, Any]:
        self._verify_magic_arg(magic)
        if not self.live_trading_armed:
            return {"ok": False, "rejected": True, "error": "live_trading_not_armed"}
        owned, err = self._verify_owned_ticket(ticket, allow_order=True)
        if not owned:
            return {"ok": False, "rejected": True, "error": err}
        return self._call_trade_armed(
            {
                "action": "cancel_pending_order",
                "ticket": int(ticket),
                "magic": self.magic,
                "comment": str(comment or "")[:31],
            }
        )


class ExecutionEngine:
    """Section 6.F & Section 7 Broker Execution Engine with Idempotency & Reconciliation."""

    def __init__(
        self,
        *,
        ledger: TradeLedger,
        risk_policy: IndependentRiskPolicy,
        adapter: BrokerExecutionAdapter,
        magic: int = DEFAULT_MAGIC,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if int(magic or 0) <= 0:
            raise ValueError("ExecutionEngine requires a dedicated positive magic number (20261224)")
        if int(adapter.magic) != int(magic):
            raise ValueError(f"Adapter magic ({adapter.magic}) must match ExecutionEngine magic ({magic})")
        self.ledger = ledger
        self.risk_policy = risk_policy
        self.adapter = adapter
        self.magic = int(magic)
        self.clock = clock
        self._lock = threading.RLock()
        self.connection_state: str = BROKER_STATE_CONNECTED
        self.last_error: Optional[str] = None
        self.last_reconcile_ts: Optional[float] = None
        self._mutation_idempotency: Dict[str, ExecutionOutcome] = {}

    @property
    def is_safe_locked(self) -> bool:
        with self._lock:
            return self.connection_state == BROKER_STATE_DISCONNECTED

    def _enter_disconnected_safe_state_locked(self, reason: str) -> None:
        self.connection_state = BROKER_STATE_DISCONNECTED
        self.last_error = str(reason or "broker_disconnected")[:240]

    # ---------------------------------------------- order submission (4.2)
    def submit_market_order(
        self,
        *,
        symbol: str,
        side: str,
        sl: float,
        tp: float = 0.0,
        volume: Optional[float] = None,
        risk_pct: Optional[float] = None,
        entry: float = 0.0,
        expected_price: Optional[float] = None,
        max_deviation_points: Optional[float] = None,
        idempotency_key: str = "",
        strategy_id: str = "default_strategy",
        agent_id: str = "superchart_agi",
        decision_id: Optional[str] = None,
        timeframe: str = "M5",
        bar_timestamp: Optional[int] = None,
        features: Optional[Dict[str, Any]] = None,
        market_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> ExecutionOutcome:
        s = str(side or "").strip().upper()
        if s not in ("BUY", "SELL"):
            raise ValueError(f"submit_market_order requires side in ('BUY', 'SELL'), got {side!r}")
        order_type = "MARKET_BUY" if s == "BUY" else "MARKET_SELL"
        return self._submit_order_common(
            symbol=symbol,
            order_type=order_type,
            entry=entry,
            sl=sl,
            tp=tp,
            volume=volume,
            risk_pct=risk_pct,
            expected_price=expected_price,
            max_deviation_points=max_deviation_points,
            idempotency_key=idempotency_key,
            strategy_id=strategy_id,
            agent_id=agent_id,
            decision_id=decision_id,
            timeframe=timeframe,
            bar_timestamp=bar_timestamp,
            features=features,
            market_by_symbol=market_by_symbol,
        )

    def submit_pending_order(
        self,
        *,
        symbol: str,
        order_type: str,
        entry: float,
        sl: float,
        tp: float = 0.0,
        volume: Optional[float] = None,
        risk_pct: Optional[float] = None,
        idempotency_key: str = "",
        strategy_id: str = "default_strategy",
        agent_id: str = "superchart_agi",
        decision_id: Optional[str] = None,
        timeframe: str = "M5",
        bar_timestamp: Optional[int] = None,
        features: Optional[Dict[str, Any]] = None,
        market_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> ExecutionOutcome:
        ot = normalize_order_type(order_type)
        if ot not in PENDING_ORDER_TYPES:
            raise ValueError(f"submit_pending_order requires pending order_type, got {order_type!r}")
        return self._submit_order_common(
            symbol=symbol,
            order_type=ot,
            entry=entry,
            sl=sl,
            tp=tp,
            volume=volume,
            risk_pct=risk_pct,
            expected_price=None,
            max_deviation_points=None,
            idempotency_key=idempotency_key,
            strategy_id=strategy_id,
            agent_id=agent_id,
            decision_id=decision_id,
            timeframe=timeframe,
            bar_timestamp=bar_timestamp,
            features=features,
            market_by_symbol=market_by_symbol,
        )

    def _risk_context_locked(
        self,
        snap: Dict[str, Any],
        snap_ok: bool,
        sym: str,
        market_by_symbol: Optional[Dict[str, Dict[str, Any]]],
    ) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Broker quotes merged with explicit market snapshots + magic-scoped open positions / pending orders."""
        quotes_map: Dict[str, Dict[str, Any]] = {}
        if isinstance(snap.get("quotes"), dict):
            quotes_map.update(copy.deepcopy(snap["quotes"]))
        if isinstance(market_by_symbol, dict):
            # Merge explicit market data snapshots (e.g. multi-symbol M5 bars)
            for k, v in market_by_symbol.items():
                if isinstance(v, dict):
                    merged = dict(quotes_map.get(k) or {})
                    merged.update(v)
                    quotes_map[k] = merged
        scoped_open = [
            p for p in (snap.get("positions") or []) if isinstance(p, dict) and _i(p.get("magic")) == self.magic
        ]
        scoped_pending = [
            o for o in (snap.get("orders") or []) if isinstance(o, dict) and _i(o.get("magic")) == self.magic
        ]
        # Also include any ledger-tracked active trades not yet echoed in mock snapshot
        seen_open_tickets = {str(p.get("ticket")) for p in scoped_open if p.get("ticket") is not None}
        for tr in self.ledger.open_positions(magic=self.magic):
            if tr.broker_ticket is None or str(tr.broker_ticket) not in seen_open_tickets:
                scoped_open.append(tr.to_dict())
        seen_ord_tickets = {str(o.get("ticket")) for o in scoped_pending if o.get("ticket") is not None}
        for tr in self.ledger.pending_orders(magic=self.magic):
            if tr.broker_ticket is None or str(tr.broker_ticket) not in seen_ord_tickets:
                scoped_pending.append(tr.to_dict())
        return quotes_map, scoped_open, scoped_pending

    @staticmethod
    def _resolve_bar_ts_locked(
        quotes_map: Dict[str, Dict[str, Any]], sym: str, bar_timestamp: Optional[int]
    ) -> Tuple[Optional[int], bool]:
        explicit_bar_ts = bar_timestamp is not None
        resolved_bar_ts = bar_timestamp
        sym_md = quotes_map.get(sym)
        if resolved_bar_ts is None and isinstance(sym_md, dict):
            bars = sym_md.get("bars")
            if isinstance(bars, list) and len(bars) >= 2 and isinstance(bars[-1], dict):
                resolved_bar_ts = _i(bars[-1].get("t"), 0) or None
                explicit_bar_ts = True
        return resolved_bar_ts, explicit_bar_ts

    def preview_risk(
        self,
        *,
        symbol: str,
        side: str,
        sl: float,
        tp: float = 0.0,
        volume: Optional[float] = None,
        risk_pct: Optional[float] = None,
        entry: float = 0.0,
        expected_price: Optional[float] = None,
        max_deviation_points: Optional[float] = None,
        idempotency_key: str = "",
        strategy_id: str = "default_strategy",
        agent_id: str = "superchart_agi",
        decision_id: Optional[str] = None,
        timeframe: str = "M5",
        bar_timestamp: Optional[int] = None,
        market_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> RiskEvaluationResult:
        """Side-effect-free preview of the 11 gates on a candidate order (no ledger row is created).

        Uses exactly the inputs ``_submit_order_common`` gives the policy, so a preview that
        passes is what the engine will evaluate at submission time.
        """
        s = str(side or "").strip().upper()
        if s not in ("BUY", "SELL"):
            raise ValueError(f"preview_risk requires side in ('BUY', 'SELL'), got {side!r}")
        order_type = "MARKET_BUY" if s == "BUY" else "MARKET_SELL"
        with self._lock:
            now = self.clock()
            sym = str(symbol or "").strip()
            idem = str(idempotency_key or f"preview_{uuid.uuid4().hex[:12]}").strip()
            snap = self.adapter.snapshot(symbols=[sym] if sym else None, force=True)
            snap_ok = bool(snap.get("ok")) and not bool(snap.get("disconnected"))
            if not snap_ok:
                self._enter_disconnected_safe_state_locked(str(snap.get("error") or "broker_snapshot_failed"))
            quotes_map, scoped_open, scoped_pending = self._risk_context_locked(snap, snap_ok, sym, market_by_symbol)
            resolved_bar_ts, _ = self._resolve_bar_ts_locked(quotes_map, sym, bar_timestamp)
            risk_req = RiskOrderRequest(
                symbol=sym,
                order_type=order_type,
                sl=_f(sl, 0.0),
                tp=_f(tp, 0.0),
                entry=_f(entry, 0.0),
                volume=volume,
                risk_pct=risk_pct,
                expected_price=expected_price,
                max_deviation_points=max_deviation_points,
                idempotency_key=idem,
                decision_id=decision_id,
                strategy_id=strategy_id,
                agent_id=agent_id,
                bar_timestamp=resolved_bar_ts,
                timeframe=timeframe,
                source_mode=self.adapter.source_mode,
                magic=self.magic,
            )
            return self.risk_policy.evaluate(
                risk_req,
                account=snap.get("account") if snap_ok else None,
                open_positions=scoped_open,
                pending_orders=scoped_pending,
                market_by_symbol=quotes_map,
                symbol_spec=self.adapter.resolve_symbol_spec(sym) if snap_ok else None,
                ledger=self.ledger,
                broker_connected=snap_ok and (self.connection_state == BROKER_STATE_CONNECTED),
                broker_state=self.connection_state if snap_ok else BROKER_STATE_DISCONNECTED,
                now_epoch=now,
            )

    def _submit_order_common(
        self,
        *,
        symbol: str,
        order_type: str,
        entry: float,
        sl: float,
        tp: float,
        volume: Optional[float],
        risk_pct: Optional[float],
        expected_price: Optional[float],
        max_deviation_points: Optional[float],
        idempotency_key: str,
        strategy_id: str,
        agent_id: str,
        decision_id: Optional[str],
        timeframe: str,
        bar_timestamp: Optional[int],
        features: Optional[Dict[str, Any]],
        market_by_symbol: Optional[Dict[str, Dict[str, Any]]],
    ) -> ExecutionOutcome:
        with self._lock:
            now = self.clock()
            idem = str(idempotency_key or f"idem_{uuid.uuid4().hex[:12]}").strip()

            # 0) Idempotency guard: NEVER re-send an existing idempotency_key.
            existing = self.ledger.get_by_idempotency_key(idem)
            if existing is not None:
                reconciled_flag = False
                if existing.execution_status == TradeStatus.ORDER_SUBMITTED:
                    # Query broker truth FIRST before returning!
                    rep = self.reconcile_with_broker()
                    reconciled_flag = rep.ok
                    existing = self.ledger.get_trade(existing.order_id) or existing
                ok_state = existing.execution_status in (
                    TradeStatus.ORDER_ACCEPTED,
                    TradeStatus.PARTIALLY_FILLED,
                    TradeStatus.FILLED,
                    TradeStatus.POSITION_OPEN,
                    TradeStatus.POSITION_MODIFIED,
                    TradeStatus.POSITION_CLOSED,
                )
                return ExecutionOutcome(
                    ok=ok_state,
                    status=existing.execution_status,
                    trade=existing,
                    block_reasons=list(existing.block_reasons),
                    error=existing.reject_reason,
                    reconciliation_required=(existing.execution_status == TradeStatus.ORDER_SUBMITTED),
                    idempotent_replay=True,
                    reconciled=reconciled_flag,
                )

            sym = str(symbol or "").strip()
            # 1) Query broker snapshot for independent risk gating
            snap = self.adapter.snapshot(symbols=[sym] if sym else None, force=True)
            snap_ok = bool(snap.get("ok")) and not bool(snap.get("disconnected"))
            if not snap_ok:
                self._enter_disconnected_safe_state_locked(str(snap.get("error") or "broker_snapshot_failed"))

            broker_connected = snap_ok and (self.connection_state == BROKER_STATE_CONNECTED)
            quotes_map, scoped_open, scoped_pending = self._risk_context_locked(snap, snap_ok, sym, market_by_symbol)
            resolved_bar_ts, explicit_bar_ts = self._resolve_bar_ts_locked(quotes_map, sym, bar_timestamp)

            # 2) Create trade at SIGNAL_DETECTED -> SIGNAL_VALIDATED
            trade = self.ledger.create_trade(
                symbol=sym,
                order_type=order_type,
                entry=_f(entry, 0.0),
                sl=_f(sl, 0.0),
                tp=_f(tp, 0.0),
                volume=_f(volume, 0.0),
                strategy_id=strategy_id,
                agent_id=agent_id,
                decision_id=decision_id,
                idempotency_key=idem,
                magic=self.magic,
                source_mode=self.adapter.source_mode,
                broker_venue=self.adapter.broker_venue,
                bar_timestamp=resolved_bar_ts,
                features=features,
                ts_epoch=now,
            )
            trade = self.ledger.transition(
                trade.order_id,
                TradeStatus.SIGNAL_VALIDATED,
                note="signal_parameters_validated",
                ts_epoch=now,
            )

            # 3) Independent 11-Gate Risk Policy evaluation (ignoring trade itself in ledger duplicate scan)
            spec = self.adapter.resolve_symbol_spec(sym) if snap_ok else None
            risk_req = RiskOrderRequest(
                symbol=sym,
                order_type=order_type,
                sl=_f(sl, 0.0),
                tp=_f(tp, 0.0),
                entry=_f(entry, 0.0),
                volume=volume,
                risk_pct=risk_pct,
                expected_price=expected_price,
                max_deviation_points=max_deviation_points,
                idempotency_key=idem,
                decision_id=decision_id,
                strategy_id=strategy_id,
                agent_id=agent_id,
                bar_timestamp=resolved_bar_ts,
                timeframe=timeframe,
                source_mode=self.adapter.source_mode,
                magic=self.magic,
            )

            risk_res = self.risk_policy.evaluate(
                risk_req,
                account=snap.get("account") if snap_ok else None,
                open_positions=scoped_open,
                pending_orders=scoped_pending,
                market_by_symbol=quotes_map,
                symbol_spec=spec,
                ledger=self.ledger,
                broker_connected=broker_connected,
                broker_state=self.connection_state if snap_ok else BROKER_STATE_DISCONNECTED,
                now_epoch=now,
                exclude_order_id=trade.order_id,
            )

            if not risk_res.approved:
                trade = self.ledger.transition(
                    trade.order_id,
                    TradeStatus.RISK_REJECTED,
                    block_reasons=risk_res.block_reasons,
                    reject_reason=";".join(risk_res.block_reasons),
                    note="rejected_by_independent_risk_policy",
                    ts_epoch=now,
                )
                return ExecutionOutcome(
                    ok=False,
                    status=TradeStatus.RISK_REJECTED,
                    trade=trade,
                    block_reasons=list(risk_res.block_reasons),
                    error=";".join(risk_res.block_reasons),
                    disconnected=("broker_disconnected" in risk_res.block_reasons),
                    risk_evaluation=risk_res,
                )

            # 4) Transition SIGNAL_VALIDATED -> RISK_APPROVED -> ORDER_SUBMITTED
            trade = self.ledger.transition(
                trade.order_id,
                TradeStatus.RISK_APPROVED,
                entry=risk_res.resolved_entry,
                sl=risk_res.sl,
                tp=risk_res.tp,
                volume=risk_res.approved_volume,
                initial_risk_amount=risk_res.risk_amount,
                note=f"approved_volume={risk_res.approved_volume}",
                ts_epoch=now,
            )
            comment = make_agi_comment(trade.order_id)
            trade = self.ledger.transition(
                trade.order_id,
                TradeStatus.ORDER_SUBMITTED,
                pending_request={
                    "action": "SUBMIT",
                    "order_type": order_type,
                    "comment": comment,
                    "submitted_ts": now,
                },
                note=f"submitted comment={comment}",
                ts_epoch=now,
            )

            # 5) Dispatch to broker adapter (chart_visible_status stays PENDING_BROKER_CONFIRMATION until confirmed!)
            deviation = int(
                min(
                    _f(max_deviation_points, self.risk_policy.config.max_slippage_points),
                    self.risk_policy.config.max_slippage_points,
                )
            )
            if order_type in MARKET_ORDER_TYPES:
                res = self.adapter.submit_market_order(
                    symbol=sym,
                    side=trade.side,
                    volume=risk_res.approved_volume,
                    sl=risk_res.sl,
                    tp=risk_res.tp,
                    comment=comment,
                    magic=self.magic,
                    deviation=deviation,
                )
            else:
                res = self.adapter.submit_pending_order(
                    symbol=sym,
                    order_type=order_type,
                    entry=risk_res.resolved_entry,
                    volume=risk_res.approved_volume,
                    sl=risk_res.sl,
                    tp=risk_res.tp,
                    comment=comment,
                    magic=self.magic,
                )

            now_after = self.clock()

            # 6) Handle transport disconnect / timeout WITHOUT advancing chart status or re-sending blindly
            if not isinstance(res, dict) or res.get("timed_out") or res.get("disconnected"):
                err_msg = (res or {}).get("error") if isinstance(res, dict) else "adapter_invalid_response"
                is_disc = bool((res or {}).get("disconnected")) if isinstance(res, dict) else True
                is_to = bool((res or {}).get("timed_out")) if isinstance(res, dict) else False
                self._enter_disconnected_safe_state_locked(str(err_msg or "submit_timeout_or_disconnect"))
                latest_trade = self.ledger.get_trade(trade.order_id) or trade
                return ExecutionOutcome(
                    ok=False,
                    status=TradeStatus.ORDER_SUBMITTED,
                    trade=latest_trade,
                    error=str(err_msg or "broker_timeout_or_disconnect"),
                    timed_out=is_to,
                    disconnected=is_disc,
                    reconciliation_required=True,
                    risk_evaluation=risk_res,
                    broker_response=res if isinstance(res, dict) else None,
                )

            # 7) Explicit broker rejection
            if not res.get("ok"):
                err_msg = str(res.get("error") or f"retcode={res.get('retcode')}")
                trade = self.ledger.transition(
                    trade.order_id,
                    TradeStatus.ORDER_REJECTED,
                    broker_confirmed=True,
                    broker_venue=self.adapter.broker_venue,
                    reject_reason=err_msg,
                    clear_pending_request=True,
                    note=f"broker_rejected:{err_msg}",
                    ts_epoch=now_after,
                )
                return ExecutionOutcome(
                    ok=False,
                    status=TradeStatus.ORDER_REJECTED,
                    trade=trade,
                    error=err_msg,
                    risk_evaluation=risk_res,
                    broker_response=res,
                )

            # 8) Confirmed broker acceptance / fill!
            ticket = res.get("ticket") or res.get("order") or res.get("deal")
            fill_px = _f(res.get("price"), risk_res.resolved_entry)
            conf_sl = _f(res.get("sl"), risk_res.sl)
            conf_tp = _f(res.get("tp"), risk_res.tp)

            trade = self.ledger.transition(
                trade.order_id,
                TradeStatus.ORDER_ACCEPTED,
                broker_confirmed=True,
                broker_venue=self.adapter.broker_venue,
                broker_ticket=ticket,
                sl=conf_sl,
                tp=conf_tp,
                clear_pending_request=True,
                note=f"broker_accepted ticket={ticket}",
                ts_epoch=now_after,
            )

            if order_type in MARKET_ORDER_TYPES:
                filled_vol = _f(res.get("filled_volume", res.get("volume")), risk_res.approved_volume)
                is_partial = (
                    str(res.get("status") or "").upper() == "PARTIALLY_FILLED"
                    or int(_f(res.get("retcode"), 10009)) == 10010
                    or (0 < filled_vol < risk_res.approved_volume - 1e-9)
                )
                if is_partial:
                    trade = self.ledger.transition(
                        trade.order_id,
                        TradeStatus.PARTIALLY_FILLED,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        broker_ticket=ticket,
                        filled_volume=filled_vol,
                        open_volume=filled_vol,
                        actual_fill_price=fill_px,
                        note=f"partially_filled {filled_vol}/{risk_res.approved_volume} @ {fill_px}",
                        ts_epoch=now_after,
                    )
                else:
                    trade = self.ledger.transition(
                        trade.order_id,
                        TradeStatus.FILLED,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        broker_ticket=ticket,
                        filled_volume=filled_vol,
                        open_volume=filled_vol,
                        actual_fill_price=fill_px,
                        note=f"filled {filled_vol} @ {fill_px}",
                        ts_epoch=now_after,
                    )
                    trade = self.ledger.transition(
                        trade.order_id,
                        TradeStatus.POSITION_OPEN,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        broker_ticket=ticket,
                        open_volume=filled_vol,
                        note=f"position_open ticket={ticket}",
                        ts_epoch=now_after,
                    )

            return ExecutionOutcome(
                ok=True,
                status=trade.execution_status,
                trade=trade,
                risk_evaluation=risk_res,
                broker_response=res,
            )

    # ---------------------------------------------- position & order management
    def modify_sl_tp(
        self,
        order_id: str,
        *,
        sl: float,
        tp: float,
        idempotency_key: str = "",
    ) -> ExecutionOutcome:
        with self._lock:
            idem = str(idempotency_key or "").strip()
            if idem and idem in self._mutation_idempotency:
                prev = self._mutation_idempotency[idem]
                if prev.reconciliation_required:
                    self.reconcile_with_broker()
                latest = self.ledger.get_trade(order_id)
                return ExecutionOutcome(
                    ok=True if (latest and latest.pending_request is None) else prev.ok,
                    status=latest.execution_status if latest else prev.status,
                    trade=latest,
                    idempotent_replay=True,
                    reconciled=prev.reconciliation_required,
                )

            trade = self.ledger.get_trade(order_id)
            if trade is None:
                return ExecutionOutcome(ok=False, status="NOT_FOUND", trade=None, error=f"unknown_order_id:{order_id}")
            if trade.execution_status not in (TradeStatus.POSITION_OPEN, TradeStatus.POSITION_MODIFIED):
                return ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=trade,
                    error=f"cannot_modify_sl_tp_in_state:{trade.execution_status}",
                )
            if trade.broker_ticket is None:
                return ExecutionOutcome(ok=False, status=trade.execution_status, trade=trade, error="missing_broker_ticket")

            # Record pending intent ONLY; confirmed SL/TP & chart_visible_status do NOT change yet!
            now = self.clock()
            trade = self.ledger.record_pending_intent(
                order_id,
                {"action": "MODIFY_SL_TP", "requested_sl": float(sl), "requested_tp": float(tp), "ts": now},
                ts_epoch=now,
            )
            res = self.adapter.modify_sl_tp(
                ticket=trade.broker_ticket,
                sl=float(sl),
                tp=float(tp),
                magic=self.magic,
                comment=make_agi_comment(order_id),
            )
            now_after = self.clock()
            if not isinstance(res, dict) or res.get("timed_out") or res.get("disconnected"):
                err = (res or {}).get("error") if isinstance(res, dict) else "modify_timeout"
                self._enter_disconnected_safe_state_locked(str(err or "modify_timeout_or_disconnect"))
                out = ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=self.ledger.get_trade(order_id),
                    error=str(err),
                    timed_out=bool((res or {}).get("timed_out")) if isinstance(res, dict) else False,
                    disconnected=bool((res or {}).get("disconnected")) if isinstance(res, dict) else True,
                    reconciliation_required=True,
                    broker_response=res if isinstance(res, dict) else None,
                )
                if idem:
                    self._mutation_idempotency[idem] = out
                return out

            if not res.get("ok"):
                err = str(res.get("error") or "modify_rejected")
                trade = self.ledger.clear_pending_intent(order_id, reason=err, ts_epoch=now_after)
                return ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=trade,
                    error=err,
                    broker_response=res,
                )

            conf_sl = _f(res.get("sl"), float(sl))
            conf_tp = _f(res.get("tp"), float(tp))
            trade = self.ledger.transition(
                order_id,
                TradeStatus.POSITION_MODIFIED,
                broker_confirmed=True,
                broker_venue=self.adapter.broker_venue,
                sl=conf_sl,
                tp=conf_tp,
                clear_pending_request=True,
                note=f"modified sl={conf_sl} tp={conf_tp}",
                ts_epoch=now_after,
            )
            out = ExecutionOutcome(ok=True, status=trade.execution_status, trade=trade, broker_response=res)
            if idem:
                self._mutation_idempotency[idem] = out
            return out

    def partial_close_position(
        self,
        order_id: str,
        *,
        volume: float,
        idempotency_key: str = "",
        reason: str = "PARTIAL_CLOSE",
    ) -> ExecutionOutcome:
        with self._lock:
            idem = str(idempotency_key or "").strip()
            if idem and idem in self._mutation_idempotency:
                prev = self._mutation_idempotency[idem]
                if prev.reconciliation_required:
                    self.reconcile_with_broker()
                latest = self.ledger.get_trade(order_id)
                return ExecutionOutcome(
                    ok=prev.ok,
                    status=latest.execution_status if latest else prev.status,
                    trade=latest,
                    idempotent_replay=True,
                    reconciled=prev.reconciliation_required,
                )

            trade = self.ledger.get_trade(order_id)
            if trade is None:
                return ExecutionOutcome(ok=False, status="NOT_FOUND", trade=None, error=f"unknown_order_id:{order_id}")
            if trade.execution_status not in (TradeStatus.POSITION_OPEN, TradeStatus.POSITION_MODIFIED):
                return ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=trade,
                    error=f"cannot_partial_close_in_state:{trade.execution_status}",
                )
            req_vol = round(_f(volume), 8)
            if req_vol <= 0 or req_vol >= trade.open_volume - 1e-9:
                return ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=trade,
                    error=f"invalid_partial_close_volume:{req_vol} (open_volume={trade.open_volume})",
                )

            now = self.clock()
            trade = self.ledger.record_pending_intent(
                order_id,
                {"action": "PARTIAL_CLOSE", "close_volume": req_vol, "reason": reason, "ts": now},
                ts_epoch=now,
            )
            res = self.adapter.partial_close_position(
                ticket=trade.broker_ticket,
                volume=req_vol,
                magic=self.magic,
                comment=make_agi_comment(order_id),
            )
            now_after = self.clock()
            if not isinstance(res, dict) or res.get("timed_out") or res.get("disconnected"):
                err = (res or {}).get("error") if isinstance(res, dict) else "partial_close_timeout"
                self._enter_disconnected_safe_state_locked(str(err or "partial_close_timeout_or_disconnect"))
                out = ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=self.ledger.get_trade(order_id),
                    error=str(err),
                    timed_out=bool((res or {}).get("timed_out")) if isinstance(res, dict) else False,
                    disconnected=bool((res or {}).get("disconnected")) if isinstance(res, dict) else True,
                    reconciliation_required=True,
                    broker_response=res if isinstance(res, dict) else None,
                )
                if idem:
                    self._mutation_idempotency[idem] = out
                return out

            if not res.get("ok"):
                err = str(res.get("error") or "partial_close_rejected")
                trade = self.ledger.clear_pending_intent(order_id, reason=err, ts_epoch=now_after)
                return ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=trade,
                    error=err,
                    broker_response=res,
                )

            rem_vol = _f(res.get("remaining_volume"), round(trade.open_volume - req_vol, 8))
            pnl_delta = _f(res.get("realized_pnl_delta"), 0.0)
            new_ticket = res.get("new_ticket", res.get("ticket", trade.broker_ticket))
            trade = self.ledger.transition(
                order_id,
                TradeStatus.POSITION_MODIFIED,
                broker_confirmed=True,
                broker_venue=self.adapter.broker_venue,
                broker_ticket=new_ticket,
                open_volume=rem_vol,
                realized_pnl_delta=pnl_delta,
                clear_pending_request=True,
                note=f"partial_close closed={req_vol} remaining={rem_vol} pnl_delta={pnl_delta}",
                ts_epoch=now_after,
            )
            out = ExecutionOutcome(ok=True, status=trade.execution_status, trade=trade, broker_response=res)
            if idem:
                self._mutation_idempotency[idem] = out
            return out

    def close_position(
        self,
        order_id: str,
        *,
        idempotency_key: str = "",
        reason: str = "AGENT_CLOSE",
    ) -> ExecutionOutcome:
        with self._lock:
            idem = str(idempotency_key or "").strip()
            if idem and idem in self._mutation_idempotency:
                prev = self._mutation_idempotency[idem]
                if prev.reconciliation_required:
                    self.reconcile_with_broker()
                latest = self.ledger.get_trade(order_id)
                return ExecutionOutcome(
                    ok=(latest is not None and latest.execution_status == TradeStatus.POSITION_CLOSED),
                    status=latest.execution_status if latest else prev.status,
                    trade=latest,
                    idempotent_replay=True,
                    reconciled=prev.reconciliation_required,
                )

            trade = self.ledger.get_trade(order_id)
            if trade is None:
                return ExecutionOutcome(ok=False, status="NOT_FOUND", trade=None, error=f"unknown_order_id:{order_id}")
            if trade.execution_status == TradeStatus.POSITION_CLOSED:
                return ExecutionOutcome(
                    ok=True,
                    status=TradeStatus.POSITION_CLOSED,
                    trade=trade,
                    idempotent_replay=True,
                )
            if trade.execution_status not in (
                TradeStatus.POSITION_OPEN,
                TradeStatus.POSITION_MODIFIED,
                TradeStatus.PARTIALLY_FILLED,
            ):
                return ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=trade,
                    error=f"cannot_close_in_state:{trade.execution_status}",
                )

            now = self.clock()
            trade = self.ledger.record_pending_intent(
                order_id,
                {"action": "CLOSE", "reason": reason, "ts": now},
                ts_epoch=now,
            )
            res = self.adapter.close_position(
                ticket=trade.broker_ticket,
                magic=self.magic,
                comment=make_agi_comment(order_id),
                reason=reason,
            )
            now_after = self.clock()
            if not isinstance(res, dict) or res.get("timed_out") or res.get("disconnected"):
                err = (res or {}).get("error") if isinstance(res, dict) else "close_timeout"
                self._enter_disconnected_safe_state_locked(str(err or "close_timeout_or_disconnect"))
                out = ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=self.ledger.get_trade(order_id),
                    error=str(err),
                    timed_out=bool((res or {}).get("timed_out")) if isinstance(res, dict) else False,
                    disconnected=bool((res or {}).get("disconnected")) if isinstance(res, dict) else True,
                    reconciliation_required=True,
                    broker_response=res if isinstance(res, dict) else None,
                )
                if idem:
                    self._mutation_idempotency[idem] = out
                return out

            if not res.get("ok"):
                err = str(res.get("error") or "close_rejected")
                trade = self.ledger.clear_pending_intent(order_id, reason=err, ts_epoch=now_after)
                return ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=trade,
                    error=err,
                    broker_response=res,
                )

            if trade.execution_status == TradeStatus.PARTIALLY_FILLED:
                trade = self.ledger.transition(
                    order_id,
                    TradeStatus.POSITION_OPEN,
                    broker_confirmed=True,
                    broker_venue=self.adapter.broker_venue,
                    note="promoting_partial_fill_before_close",
                    ts_epoch=now_after,
                )

            exit_px = _f(res.get("price"), 0.0)
            if "realized_pnl_delta" in res and res["realized_pnl_delta"] is not None:
                pnl_delta = _f(res["realized_pnl_delta"], 0.0)
            else:
                spec = self.adapter.resolve_symbol_spec(trade.symbol)
                vpu = spec.value_per_unit_move if spec is not None and spec.value_per_unit_move > 0 else 1.0
                direction = 1.0 if trade.side == "BUY" else -1.0
                ref_entry = _f(trade.actual_fill_price, trade.entry)
                pnl_delta = round(direction * (exit_px - ref_entry) * trade.open_volume * vpu, 4)

            trade = self.ledger.transition(
                order_id,
                TradeStatus.POSITION_CLOSED,
                broker_confirmed=True,
                broker_venue=self.adapter.broker_venue,
                open_volume=0.0,
                exit_price=exit_px,
                realized_pnl_delta=pnl_delta,
                exit_reason=reason,
                clear_pending_request=True,
                note=f"closed @ {exit_px} pnl_delta={pnl_delta}",
                ts_epoch=now_after,
            )
            out = ExecutionOutcome(ok=True, status=TradeStatus.POSITION_CLOSED, trade=trade, broker_response=res)
            if idem:
                self._mutation_idempotency[idem] = out
            return out

    def cancel_pending_order(
        self,
        order_id: str,
        *,
        idempotency_key: str = "",
        reason: str = "AGENT_CANCEL",
    ) -> ExecutionOutcome:
        with self._lock:
            idem = str(idempotency_key or "").strip()
            if idem and idem in self._mutation_idempotency:
                prev = self._mutation_idempotency[idem]
                if prev.reconciliation_required:
                    self.reconcile_with_broker()
                latest = self.ledger.get_trade(order_id)
                return ExecutionOutcome(
                    ok=(latest is not None and latest.execution_status == TradeStatus.ORDER_CANCELLED),
                    status=latest.execution_status if latest else prev.status,
                    trade=latest,
                    idempotent_replay=True,
                    reconciled=prev.reconciliation_required,
                )

            trade = self.ledger.get_trade(order_id)
            if trade is None:
                return ExecutionOutcome(ok=False, status="NOT_FOUND", trade=None, error=f"unknown_order_id:{order_id}")
            if trade.execution_status == TradeStatus.ORDER_CANCELLED:
                return ExecutionOutcome(
                    ok=True,
                    status=TradeStatus.ORDER_CANCELLED,
                    trade=trade,
                    idempotent_replay=True,
                )
            if trade.execution_status not in (TradeStatus.ORDER_ACCEPTED, TradeStatus.PARTIALLY_FILLED):
                return ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=trade,
                    error=f"cannot_cancel_pending_in_state:{trade.execution_status}",
                )

            now = self.clock()
            trade = self.ledger.record_pending_intent(
                order_id,
                {"action": "CANCEL", "reason": reason, "ts": now},
                ts_epoch=now,
            )
            res = self.adapter.cancel_pending_order(
                ticket=trade.broker_ticket,
                magic=self.magic,
                comment=make_agi_comment(order_id),
            )
            now_after = self.clock()
            if not isinstance(res, dict) or res.get("timed_out") or res.get("disconnected"):
                err = (res or {}).get("error") if isinstance(res, dict) else "cancel_timeout"
                self._enter_disconnected_safe_state_locked(str(err or "cancel_timeout_or_disconnect"))
                out = ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=self.ledger.get_trade(order_id),
                    error=str(err),
                    timed_out=bool((res or {}).get("timed_out")) if isinstance(res, dict) else False,
                    disconnected=bool((res or {}).get("disconnected")) if isinstance(res, dict) else True,
                    reconciliation_required=True,
                    broker_response=res if isinstance(res, dict) else None,
                )
                if idem:
                    self._mutation_idempotency[idem] = out
                return out

            if not res.get("ok"):
                err = str(res.get("error") or "cancel_rejected")
                trade = self.ledger.clear_pending_intent(order_id, reason=err, ts_epoch=now_after)
                return ExecutionOutcome(
                    ok=False,
                    status=trade.execution_status,
                    trade=trade,
                    error=err,
                    broker_response=res,
                )

            if trade.execution_status == TradeStatus.PARTIALLY_FILLED and trade.open_volume > 0:
                trade = self.ledger.transition(
                    order_id,
                    TradeStatus.POSITION_OPEN,
                    broker_confirmed=True,
                    broker_venue=self.adapter.broker_venue,
                    open_volume=trade.open_volume,
                    clear_pending_request=True,
                    note="cancelled_unfilled_remainder_keeping_open_position",
                    ts_epoch=now_after,
                )
            else:
                trade = self.ledger.transition(
                    order_id,
                    TradeStatus.ORDER_CANCELLED,
                    broker_confirmed=True,
                    broker_venue=self.adapter.broker_venue,
                    clear_pending_request=True,
                    note=f"pending_order_cancelled:{reason}",
                    ts_epoch=now_after,
                )
            out = ExecutionOutcome(ok=True, status=trade.execution_status, trade=trade, broker_response=res)
            if idem:
                self._mutation_idempotency[idem] = out
            return out

    def list_open_positions(self, symbol: Optional[str] = None) -> List[TradeRecord]:
        return self.ledger.open_positions(symbol=symbol, magic=self.magic)

    def list_pending_orders(self, symbol: Optional[str] = None) -> List[TradeRecord]:
        return self.ledger.pending_orders(symbol=symbol, magic=self.magic)

    # ---------------------------------------- broker truth reconciliation (7)
    def reconcile_with_broker(self) -> ReconciliationReport:
        """Reconcile ``TradeLedger`` against authoritative broker truth (``magic == 20261224``).

        - If broker is unreachable, enters ``BROKER_DISCONNECTED`` safe state without
          fabricating rejections or closes (Three-State truth: UNKNOWN != ABSENT).
        - Queries broker positions, pending orders, and deal history scoped strictly
          to ``magic == 20261224``.
        - Adopts timed-out ``ORDER_SUBMITTED`` orders found on broker or marks missing
          ones ``ORDER_REJECTED`` so duplicate orders are impossible.
        - Syncs pending fills, broker-side SL/TP modifications, live floating PnL, and
          broker-side SL/TP closes into ``TradeLedger``.
        - Adopts unknown ``magic == 20261224`` broker positions/orders while ignoring
          ``magic == 0`` and other EAs.
        """
        with self._lock:
            now = self.clock()
            snap = self.adapter.snapshot(force=True)
            if not isinstance(snap, dict) or not snap.get("ok") or snap.get("disconnected"):
                err = (snap or {}).get("error") if isinstance(snap, dict) else "reconcile_snapshot_failed"
                self._enter_disconnected_safe_state_locked(str(err or "broker_disconnected"))
                return ReconciliationReport(
                    ok=False,
                    connection_state=BROKER_STATE_DISCONNECTED,
                    error=str(err or "broker_disconnected"),
                )

            hist = self.adapter.deal_history(since_ts=0.0, magic=self.magic)
            deals: List[Dict[str, Any]] = (
                [
                    d
                    for d in (hist.get("deals") or [])
                    if isinstance(d, dict) and _i(d.get("magic"), -1) == self.magic
                ]
                if isinstance(hist, dict) and hist.get("ok")
                else []
            )

            broker_positions = [
                p
                for p in (snap.get("positions") or [])
                if isinstance(p, dict) and _i(p.get("magic"), -1) == self.magic
            ]
            broker_orders = [
                o
                for o in (snap.get("orders") or [])
                if isinstance(o, dict) and _i(o.get("magic"), -1) == self.magic
            ]
            quotes = snap.get("quotes") if isinstance(snap.get("quotes"), dict) else {}

            pos_by_ticket: Dict[str, Dict[str, Any]] = {
                str(p["ticket"]): p for p in broker_positions if p.get("ticket") is not None
            }
            pos_by_short_id: Dict[str, Dict[str, Any]] = {}
            for p in broker_positions:
                sid = parse_agi_comment(p.get("comment"))
                if sid:
                    pos_by_short_id[sid] = p

            ord_by_ticket: Dict[str, Dict[str, Any]] = {
                str(o["ticket"]): o for o in broker_orders if o.get("ticket") is not None
            }
            ord_by_short_id: Dict[str, Dict[str, Any]] = {}
            for o in broker_orders:
                sid = parse_agi_comment(o.get("comment"))
                if sid:
                    ord_by_short_id[sid] = o

            deals_by_pos: Dict[str, List[Dict[str, Any]]] = {}
            deals_by_short_id: Dict[str, List[Dict[str, Any]]] = {}
            for d in deals:
                pid = d.get("position_id", d.get("order"))
                if pid is not None:
                    deals_by_pos.setdefault(str(pid), []).append(d)
                sid = parse_agi_comment(d.get("comment"))
                if sid:
                    deals_by_short_id.setdefault(sid, []).append(d)

            report = ReconciliationReport(ok=True, connection_state=BROKER_STATE_CONNECTED)
            matched_pos_tickets: set[str] = set()
            matched_ord_tickets: set[str] = set()

            # ---- Step A: In-flight ORDER_SUBMITTED trades (timeout recovery) ----
            for tr in self.ledger.submitted_unconfirmed_trades(magic=self.magic):
                short_id = tr.order_id[4:] if tr.order_id.startswith("ord_") else tr.order_id
                short_id = short_id[:27]
                t_key = str(tr.broker_ticket) if tr.broker_ticket is not None else ""

                matched_pos = (pos_by_ticket.get(t_key) if t_key else None) or pos_by_short_id.get(short_id)
                matched_ord = (ord_by_ticket.get(t_key) if t_key else None) or ord_by_short_id.get(short_id)
                matched_deals = deals_by_short_id.get(short_id) or (deals_by_pos.get(t_key) if t_key else None)

                if matched_pos is not None:
                    ticket = matched_pos["ticket"]
                    matched_pos_tickets.add(str(ticket))
                    if matched_ord is not None and matched_ord.get("ticket") is not None:
                        matched_ord_tickets.add(str(matched_ord["ticket"]))
                    fill_vol = _f(matched_pos.get("volume", matched_pos.get("lot")), tr.volume)
                    fill_px = _f(matched_pos.get("price_open", matched_pos.get("entry")), tr.entry)
                    sl_v = _f(matched_pos.get("sl"), tr.sl)
                    tp_v = _f(matched_pos.get("tp"), tr.tp)

                    self.ledger.transition(
                        tr.order_id,
                        TradeStatus.ORDER_ACCEPTED,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        broker_ticket=ticket,
                        sl=sl_v,
                        tp=tp_v,
                        clear_pending_request=True,
                        note=f"reconciled_accepted ticket={ticket}",
                        ts_epoch=now,
                    )
                    if fill_vol < tr.volume - 1e-9 and matched_ord is not None:
                        self.ledger.transition(
                            tr.order_id,
                            TradeStatus.PARTIALLY_FILLED,
                            broker_confirmed=True,
                            broker_venue=self.adapter.broker_venue,
                            broker_ticket=ticket,
                            filled_volume=fill_vol,
                            open_volume=fill_vol,
                            actual_fill_price=fill_px,
                            note="reconciled_partial_fill",
                            ts_epoch=now,
                        )
                    else:
                        self.ledger.transition(
                            tr.order_id,
                            TradeStatus.FILLED,
                            broker_confirmed=True,
                            broker_venue=self.adapter.broker_venue,
                            broker_ticket=ticket,
                            filled_volume=fill_vol,
                            open_volume=fill_vol,
                            actual_fill_price=fill_px,
                            note="reconciled_filled",
                            ts_epoch=now,
                        )
                        self.ledger.transition(
                            tr.order_id,
                            TradeStatus.POSITION_OPEN,
                            broker_confirmed=True,
                            broker_venue=self.adapter.broker_venue,
                            broker_ticket=ticket,
                            open_volume=fill_vol,
                            note="reconciled_position_open",
                            ts_epoch=now,
                        )
                    self.ledger.sync_unrealized_pnl(
                        tr.order_id,
                        unrealized_pnl=_f(matched_pos.get("profit"), 0.0),
                        mark_price=_f(matched_pos.get("price_current", matched_pos.get("price")), fill_px),
                        ts_epoch=now,
                    )
                    report.submitted_adopted.append(tr.order_id)

                elif matched_ord is not None:
                    ticket = matched_ord["ticket"]
                    matched_ord_tickets.add(str(ticket))
                    self.ledger.transition(
                        tr.order_id,
                        TradeStatus.ORDER_ACCEPTED,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        broker_ticket=ticket,
                        sl=_f(matched_ord.get("sl"), tr.sl),
                        tp=_f(matched_ord.get("tp"), tr.tp),
                        clear_pending_request=True,
                        note=f"reconciled_pending_accepted ticket={ticket}",
                        ts_epoch=now,
                    )
                    report.submitted_adopted.append(tr.order_id)

                elif matched_deals:
                    # Order filled AND already closed on broker while disconnected!
                    in_deals = [d for d in matched_deals if _i(d.get("entry"), 0) == 0]
                    out_deals = [d for d in matched_deals if _i(d.get("entry"), 0) in (1, 3)]
                    ticket = (in_deals[0] if in_deals else matched_deals[0]).get("position_id") or matched_deals[0].get("order")
                    fill_vol = sum(_f(d.get("volume")) for d in in_deals) or tr.volume
                    fill_px = _f(in_deals[0].get("price"), tr.entry) if in_deals else tr.entry
                    exit_px = _f(out_deals[-1].get("price"), fill_px) if out_deals else fill_px
                    total_pnl = round(
                        sum(
                            _f(d.get("profit")) + _f(d.get("swap")) + _f(d.get("commission")) + _f(d.get("fee"))
                            for d in matched_deals
                        ),
                        4,
                    )
                    self.ledger.transition(
                        tr.order_id,
                        TradeStatus.ORDER_ACCEPTED,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        broker_ticket=ticket,
                        clear_pending_request=True,
                        ts_epoch=now,
                    )
                    self.ledger.transition(
                        tr.order_id,
                        TradeStatus.FILLED,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        broker_ticket=ticket,
                        filled_volume=fill_vol,
                        open_volume=fill_vol,
                        actual_fill_price=fill_px,
                        ts_epoch=now,
                    )
                    self.ledger.transition(
                        tr.order_id,
                        TradeStatus.POSITION_OPEN,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        broker_ticket=ticket,
                        open_volume=fill_vol,
                        ts_epoch=now,
                    )
                    self.ledger.transition(
                        tr.order_id,
                        TradeStatus.POSITION_CLOSED,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        open_volume=0.0,
                        exit_price=exit_px,
                        realized_pnl_delta=total_pnl,
                        exit_reason="BROKER_RECONCILED_CLOSE",
                        ts_epoch=now,
                    )
                    report.submitted_adopted.append(tr.order_id)
                    report.positions_closed.append(tr.order_id)

                else:
                    # Confirmed absent on live broker -> safe to mark ORDER_REJECTED
                    self.ledger.transition(
                        tr.order_id,
                        TradeStatus.ORDER_REJECTED,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        reject_reason="reconciled_absent_on_broker",
                        clear_pending_request=True,
                        note="verified_absent_on_broker",
                        ts_epoch=now,
                    )
                    report.submitted_rejected.append(tr.order_id)

            # ---- Step B: Tracked resting pending orders ----
            for tr in self.ledger.pending_orders(magic=self.magic):
                t_key = str(tr.broker_ticket) if tr.broker_ticket is not None else ""
                short_id = (tr.order_id[4:] if tr.order_id.startswith("ord_") else tr.order_id)[:27]
                b_ord = (ord_by_ticket.get(t_key) if t_key else None) or ord_by_short_id.get(short_id)
                b_pos = (pos_by_ticket.get(t_key) if t_key else None) or pos_by_short_id.get(short_id)
                if b_ord is not None:
                    matched_ord_tickets.add(str(b_ord["ticket"]))
                if b_pos is not None:
                    matched_pos_tickets.add(str(b_pos["ticket"]))

                if b_pos is not None and b_ord is None:
                    # Pending order fully triggered into an open position!
                    fill_vol = _f(b_pos.get("volume", b_pos.get("lot")), tr.volume)
                    fill_px = _f(b_pos.get("price_open", b_pos.get("entry")), tr.entry)
                    self.ledger.transition(
                        tr.order_id,
                        TradeStatus.FILLED,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        broker_ticket=b_pos["ticket"],
                        filled_volume=fill_vol,
                        open_volume=fill_vol,
                        actual_fill_price=fill_px,
                        sl=_f(b_pos.get("sl"), tr.sl),
                        tp=_f(b_pos.get("tp"), tr.tp),
                        clear_pending_request=True,
                        note="pending_order_triggered_to_position",
                        ts_epoch=now,
                    )
                    self.ledger.transition(
                        tr.order_id,
                        TradeStatus.POSITION_OPEN,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        broker_ticket=b_pos["ticket"],
                        open_volume=fill_vol,
                        ts_epoch=now,
                    )
                    self.ledger.sync_unrealized_pnl(
                        tr.order_id,
                        unrealized_pnl=_f(b_pos.get("profit"), 0.0),
                        mark_price=_f(b_pos.get("price_current", b_pos.get("price")), fill_px),
                        ts_epoch=now,
                    )
                    report.pending_triggered.append(tr.order_id)

                elif b_pos is not None and b_ord is not None:
                    # Pending order partially triggered
                    fill_vol = _f(b_pos.get("volume", b_pos.get("lot")), 0.0)
                    if fill_vol > tr.filled_volume + 1e-9:
                        fill_px = _f(b_pos.get("price_open", b_pos.get("entry")), tr.entry)
                        self.ledger.transition(
                            tr.order_id,
                            TradeStatus.PARTIALLY_FILLED,
                            broker_confirmed=True,
                            broker_venue=self.adapter.broker_venue,
                            broker_ticket=b_pos["ticket"],
                            filled_volume=fill_vol,
                            open_volume=fill_vol,
                            actual_fill_price=fill_px,
                            note="pending_order_partially_triggered",
                            ts_epoch=now,
                        )
                        report.pending_triggered.append(tr.order_id)

                elif b_ord is None and b_pos is None:
                    p_deals = (deals_by_pos.get(t_key) if t_key else None) or deals_by_short_id.get(short_id)
                    if p_deals:
                        in_deals = [d for d in p_deals if _i(d.get("entry"), 0) == 0]
                        out_deals = [d for d in p_deals if _i(d.get("entry"), 0) in (1, 3)]
                        fill_vol = sum(_f(d.get("volume")) for d in in_deals) or tr.volume
                        fill_px = _f(in_deals[0].get("price"), tr.entry) if in_deals else tr.entry
                        exit_px = _f(out_deals[-1].get("price"), fill_px) if out_deals else fill_px
                        total_pnl = round(
                            sum(
                                _f(d.get("profit")) + _f(d.get("swap")) + _f(d.get("commission")) + _f(d.get("fee"))
                                for d in p_deals
                            ),
                            4,
                        )
                        exit_reason = str((out_deals[-1].get("exit_reason") if out_deals else "") or "BROKER_SL_TP_CLOSE")
                        self.ledger.transition(
                            tr.order_id,
                            TradeStatus.FILLED,
                            broker_confirmed=True,
                            broker_venue=self.adapter.broker_venue,
                            filled_volume=fill_vol,
                            open_volume=fill_vol,
                            actual_fill_price=fill_px,
                            ts_epoch=now,
                        )
                        self.ledger.transition(
                            tr.order_id,
                            TradeStatus.POSITION_OPEN,
                            broker_confirmed=True,
                            broker_venue=self.adapter.broker_venue,
                            open_volume=fill_vol,
                            ts_epoch=now,
                        )
                        self.ledger.transition(
                            tr.order_id,
                            TradeStatus.POSITION_CLOSED,
                            broker_confirmed=True,
                            broker_venue=self.adapter.broker_venue,
                            open_volume=0.0,
                            exit_price=exit_px,
                            realized_pnl_delta=round(total_pnl - tr.realized_pnl, 4),
                            exit_reason=exit_reason,
                            clear_pending_request=True,
                            ts_epoch=now,
                        )
                        report.pending_triggered.append(tr.order_id)
                        report.positions_closed.append(tr.order_id)
                    else:
                        self.ledger.transition(
                            tr.order_id,
                            TradeStatus.ORDER_CANCELLED,
                            broker_confirmed=True,
                            broker_venue=self.adapter.broker_venue,
                            clear_pending_request=True,
                            note="reconciled_pending_cancelled_on_broker",
                            ts_epoch=now,
                        )
                        report.pending_cancelled.append(tr.order_id)

            # ---- Step C: Tracked open positions (modify/partial/SL-TP close sync) ----
            for tr in self.ledger.open_positions(magic=self.magic):
                t_key = str(tr.broker_ticket) if tr.broker_ticket is not None else ""
                short_id = (tr.order_id[4:] if tr.order_id.startswith("ord_") else tr.order_id)[:27]
                b_pos = (pos_by_ticket.get(t_key) if t_key else None) or pos_by_short_id.get(short_id)

                if b_pos is not None:
                    matched_pos_tickets.add(str(b_pos["ticket"]))
                    b_sl = _f(b_pos.get("sl"), 0.0)
                    b_tp = _f(b_pos.get("tp"), 0.0)
                    b_vol = _f(b_pos.get("volume", b_pos.get("lot")), tr.open_volume)
                    cur_sl = _f(tr.confirmed_sl if tr.confirmed_sl is not None else tr.sl, 0.0)
                    cur_tp = _f(tr.confirmed_tp if tr.confirmed_tp is not None else tr.tp, 0.0)

                    sl_changed = abs(b_sl - cur_sl) > 1e-7
                    tp_changed = abs(b_tp - cur_tp) > 1e-7
                    vol_changed = abs(b_vol - tr.open_volume) > 1e-7

                    if sl_changed or tp_changed or vol_changed:
                        p_deals = (deals_by_pos.get(str(b_pos["ticket"]))) or deals_by_short_id.get(short_id) or []
                        out_deals = [d for d in p_deals if _i(d.get("entry"), 0) in (1, 3)]
                        cum_deal_pnl = round(
                            sum(
                                _f(d.get("profit")) + _f(d.get("swap")) + _f(d.get("commission")) + _f(d.get("fee"))
                                for d in out_deals
                            ),
                            4,
                        )
                        pnl_delta = round(cum_deal_pnl - tr.realized_pnl, 4) if vol_changed and out_deals else 0.0
                        if tr.execution_status == TradeStatus.PARTIALLY_FILLED:
                            if b_vol >= tr.volume - 1e-9:
                                self.ledger.transition(
                                    tr.order_id,
                                    TradeStatus.FILLED,
                                    broker_confirmed=True,
                                    broker_venue=self.adapter.broker_venue,
                                    filled_volume=b_vol,
                                    open_volume=b_vol,
                                    actual_fill_price=_f(b_pos.get("price_open"), tr.actual_fill_price or tr.entry),
                                    sl=b_sl,
                                    tp=b_tp,
                                    clear_pending_request=True,
                                    ts_epoch=now,
                                )
                                self.ledger.transition(
                                    tr.order_id,
                                    TradeStatus.POSITION_OPEN,
                                    broker_confirmed=True,
                                    broker_venue=self.adapter.broker_venue,
                                    open_volume=b_vol,
                                    ts_epoch=now,
                                )
                            else:
                                self.ledger.transition(
                                    tr.order_id,
                                    TradeStatus.POSITION_OPEN,
                                    broker_confirmed=True,
                                    broker_venue=self.adapter.broker_venue,
                                    open_volume=b_vol,
                                    sl=b_sl,
                                    tp=b_tp,
                                    realized_pnl_delta=pnl_delta,
                                    clear_pending_request=True,
                                    ts_epoch=now,
                                )
                        else:
                            self.ledger.transition(
                                tr.order_id,
                                TradeStatus.POSITION_MODIFIED,
                                broker_confirmed=True,
                                broker_venue=self.adapter.broker_venue,
                                sl=b_sl,
                                tp=b_tp,
                                open_volume=b_vol,
                                realized_pnl_delta=pnl_delta,
                                clear_pending_request=True,
                                note="reconciled_broker_position_modification",
                                ts_epoch=now,
                            )
                        report.positions_modified.append(tr.order_id)
                    elif tr.pending_request is not None:
                        # Any stale pending request that did not apply on broker is cleared
                        self.ledger.clear_pending_intent(tr.order_id, reason="reconciled_unchanged_on_broker", ts_epoch=now)

                    self.ledger.sync_unrealized_pnl(
                        tr.order_id,
                        unrealized_pnl=_f(b_pos.get("profit"), 0.0),
                        mark_price=_f(b_pos.get("price_current", b_pos.get("price")), 0.0) or None,
                        ts_epoch=now,
                    )
                    report.pnl_synced_count += 1
                    continue

                # Position is no longer open on broker -> closed by broker SL/TP or timed-out close!
                p_deals = (deals_by_pos.get(t_key) if t_key else None) or deals_by_short_id.get(short_id) or []
                out_deals = [d for d in p_deals if _i(d.get("entry"), 0) in (1, 3)]
                if out_deals:
                    exit_px = _f(out_deals[-1].get("price"), _f(tr.mark_price, tr.entry))
                    cum_pnl = round(
                        sum(
                            _f(d.get("profit")) + _f(d.get("swap")) + _f(d.get("commission")) + _f(d.get("fee"))
                            for d in p_deals
                        ),
                        4,
                    )
                    pnl_delta = round(cum_pnl - tr.realized_pnl, 4)
                    exit_reason = str(out_deals[-1].get("exit_reason") or "")
                    if not exit_reason:
                        if tr.side == "BUY":
                            if tr.sl > 0 and exit_px <= tr.sl + 1e-7:
                                exit_reason = "SL_HIT"
                            elif tr.tp > 0 and exit_px >= tr.tp - 1e-7:
                                exit_reason = "TP_HIT"
                            else:
                                exit_reason = "BROKER_CLOSED"
                        else:
                            if tr.sl > 0 and exit_px >= tr.sl - 1e-7:
                                exit_reason = "SL_HIT"
                            elif tr.tp > 0 and exit_px <= tr.tp + 1e-7:
                                exit_reason = "TP_HIT"
                            else:
                                exit_reason = "BROKER_CLOSED"
                else:
                    q = quotes.get(tr.symbol) or {}
                    exit_px = _f(q.get("bid") if tr.side == "BUY" else q.get("ask"), _f(tr.mark_price, tr.entry))
                    spec = self.adapter.resolve_symbol_spec(tr.symbol)
                    vpu = spec.value_per_unit_move if spec is not None and spec.value_per_unit_move > 0 else 1.0
                    direction = 1.0 if tr.side == "BUY" else -1.0
                    ref_entry = _f(tr.actual_fill_price, tr.entry)
                    pnl_delta = round(direction * (exit_px - ref_entry) * tr.open_volume * vpu, 4)
                    exit_reason = "BROKER_CLOSED"

                if tr.execution_status == TradeStatus.PARTIALLY_FILLED:
                    self.ledger.transition(
                        tr.order_id,
                        TradeStatus.POSITION_OPEN,
                        broker_confirmed=True,
                        broker_venue=self.adapter.broker_venue,
                        ts_epoch=now,
                    )

                self.ledger.transition(
                    tr.order_id,
                    TradeStatus.POSITION_CLOSED,
                    broker_confirmed=True,
                    broker_venue=self.adapter.broker_venue,
                    open_volume=0.0,
                    exit_price=exit_px,
                    realized_pnl_delta=pnl_delta,
                    exit_reason=exit_reason,
                    clear_pending_request=True,
                    note=f"reconciled_broker_close:{exit_reason}",
                    ts_epoch=now,
                )
                report.positions_closed.append(tr.order_id)

            # ---- Step D: Adopt unknown magic == 20261224 broker positions & orders ----
            for p in broker_positions:
                t_str = str(p.get("ticket"))
                if t_str in matched_pos_tickets or self.ledger.get_by_broker_ticket(t_str) is not None:
                    continue
                if _i(p.get("magic"), -1) != self.magic:
                    continue
                adopted = self.ledger.adopt_broker_position(
                    broker_ticket=p["ticket"],
                    symbol=str(p.get("symbol") or ""),
                    side=str(p.get("side") or "BUY"),
                    volume=_f(p.get("volume", p.get("lot")), 0.0),
                    fill_price=_f(p.get("price_open", p.get("entry")), 0.0),
                    sl=_f(p.get("sl"), 0.0),
                    tp=_f(p.get("tp"), 0.0),
                    unrealized_pnl=_f(p.get("profit"), 0.0),
                    magic=self.magic,
                    source_mode=self.adapter.source_mode,
                    broker_venue=self.adapter.broker_venue,
                    comment=str(p.get("comment") or ""),
                    is_pending_order=False,
                    ts_epoch=now,
                )
                report.orphan_positions_adopted.append(adopted.order_id)

            for o in broker_orders:
                t_str = str(o.get("ticket"))
                if t_str in matched_ord_tickets or self.ledger.get_by_broker_ticket(t_str) is not None:
                    continue
                if _i(o.get("magic"), -1) != self.magic:
                    continue
                ot = str(o.get("order_type") or "")
                if not ot:
                    t_code = _i(o.get("type"), 2)
                    ot = {2: "BUY_LIMIT", 3: "SELL_LIMIT", 4: "BUY_STOP", 5: "SELL_STOP"}.get(t_code, "BUY_LIMIT")
                adopted_ord = self.ledger.adopt_broker_position(
                    broker_ticket=o["ticket"],
                    symbol=str(o.get("symbol") or ""),
                    side=str(o.get("side") or side_from_order_type(ot)),
                    volume=_f(o.get("volume_current", o.get("volume_initial")), 0.0),
                    fill_price=_f(o.get("price_open"), 0.0),
                    sl=_f(o.get("sl"), 0.0),
                    tp=_f(o.get("tp"), 0.0),
                    magic=self.magic,
                    source_mode=self.adapter.source_mode,
                    broker_venue=self.adapter.broker_venue,
                    comment=str(o.get("comment") or ""),
                    is_pending_order=True,
                    order_type=ot,
                    ts_epoch=now,
                )
                report.orphan_orders_adopted.append(adopted_ord.order_id)

            self.connection_state = BROKER_STATE_CONNECTED
            self.last_error = None
            self.last_reconcile_ts = now
            return report
