"""Phase 5 Trade State Machine & SHA-256 Hash-Chained Append-Only Trade Ledger.

Implements Master Prompt Section 7 & Section 10 invariants:
- Exact Trade State Machine with strict transition validation.
- Broker Source-of-Truth invariant: ``chart_visible_status`` and confirmed
  ``sl``/``tp``/``filled_volume``/``exit_price`` never advance ahead of a
  confirmed broker execution event or broker reconciliation event.
- Mandatory Section 7 fields on every trade record, with simulated/paper records
  explicitly tagged ``source_mode="SIMULATED"`` or ``"PAPER"`` (never ``"LIVE"``).
- Append-only SHA-256 hash-chained JSONL persistence (``trade_ledger.jsonl``)
  with tamper detection (``verify_chain()``).
- Restart-persistent realized equity curve, daily realized PnL, and historical
  peak-to-trough max drawdown calculation (addressing Audit Lead #3).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

DEFAULT_MAGIC = 20261224
GENESIS_PREV_HASH = "0" * 64

ORDER_TYPES: Tuple[str, ...] = (
    "MARKET_BUY",
    "MARKET_SELL",
    "BUY_LIMIT",
    "SELL_LIMIT",
    "BUY_STOP",
    "SELL_STOP",
)

MARKET_ORDER_TYPES: Tuple[str, ...] = ("MARKET_BUY", "MARKET_SELL")
PENDING_ORDER_TYPES: Tuple[str, ...] = ("BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP")
SOURCE_MODES: Tuple[str, ...] = ("SIMULATED", "PAPER", "LIVE")
SIMULATED_VENUES: Tuple[str, ...] = ("SIMULATED", "PAPER", "MOCK_PAPER", "SHADOW_PAPER")


def iso_utc(ts: Optional[float] = None) -> str:
    val = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(val, tz=timezone.utc).isoformat(timespec="milliseconds")


def day_utc_str(ts: Optional[float] = None) -> str:
    val = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(val, tz=timezone.utc).strftime("%Y-%m-%d")


def _f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
        return out if out == out else default
    except (TypeError, ValueError):
        return default


def side_from_order_type(order_type: str) -> str:
    ot = str(order_type or "").strip().upper()
    if ot in ("MARKET_BUY", "BUY_LIMIT", "BUY_STOP", "BUY"):
        return "BUY"
    if ot in ("MARKET_SELL", "SELL_LIMIT", "SELL_STOP", "SELL"):
        return "SELL"
    raise ValueError(f"Unsupported order_type: {order_type!r}")


def normalize_order_type(order_type: str) -> str:
    ot = str(order_type or "").strip().upper()
    if ot == "BUY":
        return "MARKET_BUY"
    if ot == "SELL":
        return "MARKET_SELL"
    if ot not in ORDER_TYPES:
        raise ValueError(f"Invalid order_type {order_type!r}; expected one of {ORDER_TYPES}")
    return ot


class TradeLedgerError(Exception):
    """Base exception for trade state machine and ledger errors."""


class InvalidTradeTransitionError(TradeLedgerError):
    """Raised when an illegal trade state transition is attempted."""


class BrokerConfirmationRequiredError(InvalidTradeTransitionError):
    """Raised when transitioning into a broker-authoritative state without broker confirmation."""


class LedgerIntegrityError(TradeLedgerError):
    """Raised when the hash-chained trade ledger fails integrity verification."""


class TradeStatus:
    """Canonical Section 7 trade execution states."""

    SIGNAL_DETECTED = "SIGNAL_DETECTED"
    SIGNAL_VALIDATED = "SIGNAL_VALIDATED"
    RISK_APPROVED = "RISK_APPROVED"
    RISK_REJECTED = "RISK_REJECTED"
    ORDER_SUBMITTED = "ORDER_SUBMITTED"
    ORDER_ACCEPTED = "ORDER_ACCEPTED"
    ORDER_REJECTED = "ORDER_REJECTED"
    ORDER_CANCELLED = "ORDER_CANCELLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    POSITION_OPEN = "POSITION_OPEN"
    POSITION_MODIFIED = "POSITION_MODIFIED"
    POSITION_CLOSED = "POSITION_CLOSED"

    ALL: Tuple[str, ...] = (
        SIGNAL_DETECTED,
        SIGNAL_VALIDATED,
        RISK_APPROVED,
        RISK_REJECTED,
        ORDER_SUBMITTED,
        ORDER_ACCEPTED,
        ORDER_REJECTED,
        ORDER_CANCELLED,
        PARTIALLY_FILLED,
        FILLED,
        POSITION_OPEN,
        POSITION_MODIFIED,
        POSITION_CLOSED,
    )

    TERMINAL: Tuple[str, ...] = (
        RISK_REJECTED,
        ORDER_REJECTED,
        ORDER_CANCELLED,
        POSITION_CLOSED,
    )

    BROKER_AUTHORITATIVE: Tuple[str, ...] = (
        ORDER_ACCEPTED,
        ORDER_REJECTED,
        ORDER_CANCELLED,
        PARTIALLY_FILLED,
        FILLED,
        POSITION_OPEN,
        POSITION_MODIFIED,
        POSITION_CLOSED,
    )

    ACTIVE_EXPOSURE: Tuple[str, ...] = (
        ORDER_SUBMITTED,
        ORDER_ACCEPTED,
        PARTIALLY_FILLED,
        FILLED,
        POSITION_OPEN,
        POSITION_MODIFIED,
    )


class TradeStateMachine:
    """Strict Section 7 Trade State Machine."""

    ALLOWED_TRANSITIONS: Dict[str, Tuple[str, ...]] = {
        TradeStatus.SIGNAL_DETECTED: (TradeStatus.SIGNAL_VALIDATED,),
        TradeStatus.SIGNAL_VALIDATED: (TradeStatus.RISK_APPROVED, TradeStatus.RISK_REJECTED),
        TradeStatus.RISK_REJECTED: (),
        TradeStatus.RISK_APPROVED: (TradeStatus.ORDER_SUBMITTED,),
        TradeStatus.ORDER_SUBMITTED: (TradeStatus.ORDER_ACCEPTED, TradeStatus.ORDER_REJECTED),
        TradeStatus.ORDER_REJECTED: (),
        TradeStatus.ORDER_ACCEPTED: (
            TradeStatus.PARTIALLY_FILLED,
            TradeStatus.FILLED,
            TradeStatus.ORDER_CANCELLED,
            TradeStatus.ORDER_REJECTED,
        ),
        TradeStatus.ORDER_CANCELLED: (),
        TradeStatus.PARTIALLY_FILLED: (
            TradeStatus.PARTIALLY_FILLED,
            TradeStatus.FILLED,
            TradeStatus.POSITION_OPEN,
            TradeStatus.ORDER_CANCELLED,
        ),
        TradeStatus.FILLED: (TradeStatus.POSITION_OPEN,),
        TradeStatus.POSITION_OPEN: (TradeStatus.POSITION_MODIFIED, TradeStatus.POSITION_CLOSED),
        TradeStatus.POSITION_MODIFIED: (TradeStatus.POSITION_MODIFIED, TradeStatus.POSITION_CLOSED),
        TradeStatus.POSITION_CLOSED: (),
    }

    @classmethod
    def can_transition(cls, current_status: str, target_status: str) -> bool:
        allowed = cls.ALLOWED_TRANSITIONS.get(current_status, ())
        return target_status in allowed

    @classmethod
    def validate_transition(
        cls,
        current_status: str,
        target_status: str,
        *,
        broker_confirmed: bool = False,
    ) -> None:
        if current_status not in cls.ALLOWED_TRANSITIONS:
            raise InvalidTradeTransitionError(f"Unknown current trade status: {current_status!r}")
        if target_status not in cls.ALLOWED_TRANSITIONS:
            raise InvalidTradeTransitionError(f"Unknown target trade status: {target_status!r}")
        allowed = cls.ALLOWED_TRANSITIONS[current_status]
        if target_status not in allowed:
            raise InvalidTradeTransitionError(
                f"Illegal trade transition {current_status} -> {target_status}; "
                f"allowed targets from {current_status}: {list(allowed)}"
            )
        if target_status in TradeStatus.BROKER_AUTHORITATIVE and not broker_confirmed:
            raise BrokerConfirmationRequiredError(
                f"Transition {current_status} -> {target_status} requires confirmed broker event "
                "(broker_confirmed=True) under Broker Source-of-Truth invariant."
            )

    @classmethod
    def compute_chart_visible_status(
        cls,
        execution_status: str,
        last_broker_confirmed_status: Optional[str] = None,
    ) -> str:
        """Compute chart-safe status that never runs ahead of broker confirmation.

        - Pre-submission states expose signal/risk planning states only.
        - ``ORDER_SUBMITTED`` exposes ``PENDING_BROKER_CONFIRMATION`` (never
          accepted, open, modified, or closed).
        - Broker-authoritative states are only entered upon ``broker_confirmed=True``
          and reflect the last confirmed broker status.
        """
        if execution_status in (
            TradeStatus.SIGNAL_DETECTED,
            TradeStatus.SIGNAL_VALIDATED,
            TradeStatus.RISK_APPROVED,
            TradeStatus.RISK_REJECTED,
        ):
            return execution_status
        if execution_status == TradeStatus.ORDER_SUBMITTED:
            return "PENDING_BROKER_CONFIRMATION"
        if last_broker_confirmed_status in TradeStatus.BROKER_AUTHORITATIVE:
            return last_broker_confirmed_status
        return "PENDING_BROKER_CONFIRMATION"


@dataclass(frozen=True)
class ChainVerificationResult:
    """Result of SHA-256 hash-chain verification (truthy iff ``valid`` is True)."""

    valid: bool
    checked_count: int
    head_hash: str
    error: Optional[str] = None
    failed_seq: Optional[int] = None

    def __bool__(self) -> bool:
        return bool(self.valid)

    def __getitem__(self, key: str) -> Any:
        return asdict(self)[key]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TradeRecord:
    """Canonical Section 7 trade record tracked by ``TradeLedger``."""

    order_id: str
    idempotency_key: str
    broker_ticket: Optional[Any]
    strategy_id: str
    agent_id: str
    decision_id: Optional[str]
    symbol: str
    timestamps: Dict[str, str]
    execution_status: str
    order_type: str
    entry: float
    sl: float
    tp: float
    volume: float
    filled_volume: float
    actual_fill_price: Optional[float]
    exit_price: Optional[float]
    realized_pnl: float
    magic: int = DEFAULT_MAGIC
    source_mode: str = "SIMULATED"
    chart_visible_status: str = TradeStatus.SIGNAL_DETECTED
    last_broker_confirmed_status: Optional[str] = None
    confirmed_sl: Optional[float] = None
    confirmed_tp: Optional[float] = None
    open_volume: float = 0.0
    unrealized_pnl: float = 0.0
    mark_price: Optional[float] = None
    initial_risk_amount: float = 0.0
    realized_pnl_r: float = 0.0
    bar_timestamp: Optional[int] = None
    block_reasons: List[str] = field(default_factory=list)
    reject_reason: Optional[str] = None
    exit_reason: Optional[str] = None
    pending_request: Optional[Dict[str, Any]] = None
    features: Dict[str, Any] = field(default_factory=dict)
    adopted_from_broker: bool = False
    transition_log: List[Dict[str, Any]] = field(default_factory=list)
    created_at: str = ""
    created_ts: float = 0.0
    updated_at: str = ""
    updated_ts: float = 0.0

    @property
    def side(self) -> str:
        return side_from_order_type(self.order_type)

    @property
    def is_simulated(self) -> bool:
        return self.source_mode in ("SIMULATED", "PAPER")

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["side"] = self.side
        d["is_simulated"] = self.is_simulated
        return d

    def chart_view(self) -> Dict[str, Any]:
        """Chart-safe projection obeying Section 7 Source-of-Truth invariant.

        - While unconfirmed, never claims accepted/open/modified/closed.
        - Once confirmed on broker, ``sl`` and ``tp`` reflect ``confirmed_sl`` /
          ``confirmed_tp`` (never an in-flight unconfirmed modification).
        """
        broker_active = self.last_broker_confirmed_status in (
            TradeStatus.ORDER_ACCEPTED,
            TradeStatus.PARTIALLY_FILLED,
            TradeStatus.FILLED,
            TradeStatus.POSITION_OPEN,
            TradeStatus.POSITION_MODIFIED,
            TradeStatus.POSITION_CLOSED,
        )
        visible_sl = self.confirmed_sl if (broker_active and self.confirmed_sl is not None) else self.sl
        visible_tp = self.confirmed_tp if (broker_active and self.confirmed_tp is not None) else self.tp
        return {
            "order_id": self.order_id,
            "broker_ticket": self.broker_ticket if broker_active else None,
            "symbol": self.symbol,
            "side": self.side,
            "order_type": self.order_type,
            "chart_visible_status": self.chart_visible_status,
            "execution_status": self.execution_status,
            "is_broker_confirmed": bool(self.last_broker_confirmed_status is not None),
            "source_mode": self.source_mode,
            "is_simulated": self.is_simulated,
            "entry": self.actual_fill_price if self.actual_fill_price is not None else self.entry,
            "planned_entry": self.entry,
            "actual_fill_price": self.actual_fill_price,
            "sl": visible_sl,
            "tp": visible_tp,
            "volume": self.volume,
            "filled_volume": self.filled_volume if broker_active else 0.0,
            "open_volume": self.open_volume if broker_active else 0.0,
            "exit_price": self.exit_price if self.chart_visible_status == TradeStatus.POSITION_CLOSED else None,
            "realized_pnl": self.realized_pnl,
            "unrealized_pnl": self.unrealized_pnl if self.open_volume > 0 else 0.0,
            "pending_action": (self.pending_request or {}).get("action") if self.pending_request else None,
            "magic": self.magic,
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "TradeRecord":
        clean = dict(raw)
        clean.pop("side", None)
        clean.pop("is_simulated", None)
        valid_keys = set(cls.__dataclass_fields__.keys())
        filtered = {k: v for k, v in clean.items() if k in valid_keys}
        return cls(**filtered)


def _canonical_hash_payload(entry_without_hash: Dict[str, Any]) -> str:
    body = json.dumps(
        entry_without_hash,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class TradeLedger:
    """Append-only SHA-256 hash-chained trade ledger with restart-persistent metrics."""

    def __init__(
        self,
        path: str,
        *,
        initial_balance: float = 10000.0,
        clock: Callable[[], float] = time.time,
        verify_on_load: bool = True,
    ) -> None:
        self.path = os.path.abspath(path)
        self._head_path = self.path + ".head"
        self.clock = clock
        self._lock = threading.RLock()
        self._initial_balance = round(_f(initial_balance, 10000.0), 4)
        self._trades: Dict[str, TradeRecord] = {}
        self._trade_order: List[str] = []
        self._by_idempotency: Dict[str, str] = {}
        self._by_ticket: Dict[str, str] = {}
        self._last_seq: int = 0
        self._head_hash: str = GENESIS_PREV_HASH
        self._realized_pnl_total: float = 0.0
        self._daily_realized: Dict[str, float] = {}
        self._daily_trade_counts: Dict[str, int] = {}
        self._equity_curve: List[Dict[str, Any]] = []
        self._reload_from_disk(verify=verify_on_load)

    @property
    def initial_balance(self) -> float:
        return self._initial_balance

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._last_seq

    @property
    def head_hash(self) -> str:
        with self._lock:
            return self._head_hash

    # --------------------------------------------------------- hash chain I/O
    def verify_chain(self, check_head_seal: bool = True) -> ChainVerificationResult:
        """Verify SHA-256 hash chain continuity and tamper-freedom across the entire JSONL file."""
        with self._lock:
            if not os.path.exists(self.path):
                if check_head_seal and os.path.exists(self._head_path):
                    try:
                        with open(self._head_path, "r", encoding="utf-8") as fh:
                            seal = json.load(fh)
                        if int(seal.get("last_seq") or 0) > 0:
                            return ChainVerificationResult(
                                valid=False,
                                checked_count=0,
                                head_hash=GENESIS_PREV_HASH,
                                error="ledger file missing while non-empty head seal exists",
                                failed_seq=1,
                            )
                    except (OSError, ValueError):
                        pass
                return ChainVerificationResult(valid=True, checked_count=0, head_hash=GENESIS_PREV_HASH)

            expected_seq = 1
            expected_prev = GENESIS_PREV_HASH
            checked = 0
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    for line_no, raw_line in enumerate(fh, start=1):
                        stripped = raw_line.strip()
                        if not stripped:
                            return ChainVerificationResult(
                                valid=False,
                                checked_count=checked,
                                head_hash=expected_prev,
                                error=f"unexpected blank line at line {line_no}",
                                failed_seq=expected_seq,
                            )
                        try:
                            row = json.loads(stripped)
                        except ValueError as exc:
                            return ChainVerificationResult(
                                valid=False,
                                checked_count=checked,
                                head_hash=expected_prev,
                                error=f"corrupt JSON at line {line_no}: {exc}",
                                failed_seq=expected_seq,
                            )
                        if not isinstance(row, dict):
                            return ChainVerificationResult(
                                valid=False,
                                checked_count=checked,
                                head_hash=expected_prev,
                                error=f"non-object ledger row at line {line_no}",
                                failed_seq=expected_seq,
                            )
                        seq = row.get("seq")
                        if seq != expected_seq:
                            return ChainVerificationResult(
                                valid=False,
                                checked_count=checked,
                                head_hash=expected_prev,
                                error=f"sequence mismatch at line {line_no}: expected seq={expected_seq}, got seq={seq}",
                                failed_seq=expected_seq,
                            )
                        prev_hash = row.get("prev_hash")
                        if prev_hash != expected_prev:
                            return ChainVerificationResult(
                                valid=False,
                                checked_count=checked,
                                head_hash=expected_prev,
                                error=f"prev_hash mismatch at seq={seq} (line {line_no})",
                                failed_seq=expected_seq,
                            )
                        recorded_hash = row.get("entry_hash")
                        without_hash = {k: v for k, v in row.items() if k != "entry_hash"}
                        computed_hash = _canonical_hash_payload(without_hash)
                        if not isinstance(recorded_hash, str) or recorded_hash != computed_hash:
                            return ChainVerificationResult(
                                valid=False,
                                checked_count=checked,
                                head_hash=expected_prev,
                                error=f"entry_hash mismatch at seq={seq} (line {line_no})",
                                failed_seq=expected_seq,
                            )
                        expected_prev = recorded_hash
                        expected_seq += 1
                        checked += 1
            except OSError as exc:
                return ChainVerificationResult(
                    valid=False,
                    checked_count=checked,
                    head_hash=expected_prev,
                    error=f"failed reading ledger: {exc}",
                    failed_seq=expected_seq,
                )

            if check_head_seal and os.path.exists(self._head_path):
                try:
                    with open(self._head_path, "r", encoding="utf-8") as fh:
                        seal = json.load(fh)
                    seal_seq = int(seal.get("last_seq") or 0)
                    seal_hash = str(seal.get("head_hash") or "")
                    if seal_seq != checked or seal_hash != expected_prev:
                        return ChainVerificationResult(
                            valid=False,
                            checked_count=checked,
                            head_hash=expected_prev,
                            error=(
                                f"head seal mismatch (tail truncation/reorder detected): "
                                f"file_seq={checked} seal_seq={seal_seq}"
                            ),
                            failed_seq=min(checked + 1, max(1, seal_seq)),
                        )
                except (OSError, ValueError) as exc:
                    return ChainVerificationResult(
                        valid=False,
                        checked_count=checked,
                        head_hash=expected_prev,
                        error=f"corrupt head seal: {exc}",
                        failed_seq=checked,
                    )

            return ChainVerificationResult(valid=True, checked_count=checked, head_hash=expected_prev)

    def _reload_from_disk(self, verify: bool = True) -> None:
        with self._lock:
            if verify and os.path.exists(self.path):
                ver = self.verify_chain(check_head_seal=True)
                if not ver.valid:
                    raise LedgerIntegrityError(f"TradeLedger integrity check failed: {ver.error}")

            self._trades.clear()
            self._trade_order.clear()
            self._by_idempotency.clear()
            self._by_ticket.clear()
            self._last_seq = 0
            self._head_hash = GENESIS_PREV_HASH
            self._realized_pnl_total = 0.0
            self._daily_realized.clear()
            self._daily_trade_counts.clear()
            now = self.clock()
            self._equity_curve = [
                {
                    "seq": 0,
                    "t": int(now),
                    "ts_epoch": float(now),
                    "ts": iso_utc(now),
                    "equity": round(self._initial_balance, 4),
                    "realized_pnl_delta": 0.0,
                    "cumulative_pnl": 0.0,
                    "order_id": None,
                    "event_type": "GENESIS",
                }
            ]

            if not os.path.exists(self.path):
                return

            first_ts: Optional[float] = None
            with open(self.path, "r", encoding="utf-8") as fh:
                for raw_line in fh:
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    row = json.loads(stripped)
                    self._last_seq = int(row["seq"])
                    self._head_hash = str(row["entry_hash"])
                    payload = row.get("payload") or {}
                    if first_ts is None:
                        first_ts = _f(row.get("ts_epoch"), now)
                        if payload.get("initial_balance") is not None:
                            self._initial_balance = round(_f(payload.get("initial_balance"), self._initial_balance), 4)
                        self._equity_curve[0].update(
                            {
                                "t": int(first_ts),
                                "ts_epoch": float(first_ts),
                                "ts": iso_utc(first_ts),
                                "equity": round(self._initial_balance, 4),
                            }
                        )
                    self._apply_event_in_memory(row)

    def _apply_event_in_memory(self, row: Dict[str, Any]) -> None:
        payload = row.get("payload") or {}
        trade_snapshot = payload.get("trade")
        if isinstance(trade_snapshot, dict) and trade_snapshot.get("order_id"):
            rec = TradeRecord.from_dict(trade_snapshot)
            oid = rec.order_id
            if oid not in self._trades:
                self._trade_order.append(oid)
            self._trades[oid] = rec
            if rec.idempotency_key:
                self._by_idempotency[rec.idempotency_key] = oid
            if rec.broker_ticket is not None:
                self._by_ticket[str(rec.broker_ticket)] = oid

        event_type = str(row.get("event_type") or "")
        ts_epoch = _f(row.get("ts_epoch"), self.clock())
        day_key = day_utc_str(ts_epoch)

        if event_type in ("STATE_TRANSITION", "BROKER_ADOPT"):
            to_state = payload.get("to_state")
            from_state = payload.get("from_state")
            if to_state == TradeStatus.POSITION_OPEN and from_state != TradeStatus.POSITION_OPEN:
                self._daily_trade_counts[day_key] = self._daily_trade_counts.get(day_key, 0) + 1

        pnl_delta = _f(payload.get("realized_pnl_delta"), 0.0)
        has_realized_event = bool(payload.get("record_equity_point")) or abs(pnl_delta) > 0.0
        if has_realized_event:
            self._realized_pnl_total = round(self._realized_pnl_total + pnl_delta, 4)
            self._daily_realized[day_key] = round(self._daily_realized.get(day_key, 0.0) + pnl_delta, 4)
            new_equity = round(self._initial_balance + self._realized_pnl_total, 4)
            self._equity_curve.append(
                {
                    "seq": int(row["seq"]),
                    "t": int(ts_epoch),
                    "ts_epoch": float(ts_epoch),
                    "ts": str(row.get("ts") or iso_utc(ts_epoch)),
                    "equity": new_equity,
                    "realized_pnl_delta": round(pnl_delta, 4),
                    "cumulative_pnl": self._realized_pnl_total,
                    "order_id": row.get("order_id"),
                    "event_type": event_type,
                }
            )

    def _append_event_locked(
        self,
        *,
        event_type: str,
        order_id: str,
        payload: Dict[str, Any],
        ts_epoch: Optional[float] = None,
    ) -> Dict[str, Any]:
        now = self.clock() if ts_epoch is None else float(ts_epoch)
        seq = self._last_seq + 1
        if seq == 1 and "initial_balance" not in payload:
            payload = {"initial_balance": self._initial_balance, **payload}
        entry_without_hash: Dict[str, Any] = {
            "seq": seq,
            "event_id": "led_" + uuid.uuid4().hex[:12],
            "ts": iso_utc(now),
            "ts_epoch": round(now, 6),
            "event_type": event_type,
            "order_id": order_id,
            "prev_hash": self._head_hash,
            "payload": payload,
        }
        entry_hash = _canonical_hash_payload(entry_without_hash)
        full_row = {**entry_without_hash, "entry_hash": entry_hash}

        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        serialized = json.dumps(full_row, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(serialized)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass

        self._last_seq = seq
        self._head_hash = entry_hash
        self._write_head_seal_locked()
        self._apply_event_in_memory(full_row)
        return full_row

    def _write_head_seal_locked(self) -> None:
        tmp = self._head_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "last_seq": self._last_seq,
                    "head_hash": self._head_hash,
                    "initial_balance": self._initial_balance,
                },
                fh,
                sort_keys=True,
                separators=(",", ":"),
            )
            fh.flush()
        os.replace(tmp, self._head_path)

    # ------------------------------------------------------- validation utils
    @staticmethod
    def _validate_source_mode(source_mode: str, broker_venue: Optional[str] = None) -> str:
        sm = str(source_mode or "").strip().upper()
        if sm not in SOURCE_MODES:
            raise ValueError(f"Invalid source_mode {source_mode!r}; expected one of {SOURCE_MODES}")
        if broker_venue:
            bv = str(broker_venue).strip().upper()
            if sm == "LIVE" and bv in SIMULATED_VENUES:
                raise ValueError(
                    f"Simulated/paper broker venue {broker_venue!r} must never be tagged source_mode='LIVE'."
                )
        return sm

    # --------------------------------------------------------- trade creation
    def create_trade(
        self,
        *,
        symbol: str,
        order_type: str,
        entry: float,
        sl: float,
        tp: float,
        volume: float,
        strategy_id: str = "default_strategy",
        agent_id: str = "superchart_agi",
        decision_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        order_id: Optional[str] = None,
        magic: int = DEFAULT_MAGIC,
        source_mode: str = "SIMULATED",
        broker_venue: Optional[str] = None,
        bar_timestamp: Optional[int] = None,
        features: Optional[Dict[str, Any]] = None,
        ts_epoch: Optional[float] = None,
    ) -> TradeRecord:
        """Create a new trade at initial ``SIGNAL_DETECTED`` state and append to ledger."""
        sym = str(symbol or "").strip()
        if not sym:
            raise ValueError("symbol is required")
        norm_type = normalize_order_type(order_type)
        norm_mode = self._validate_source_mode(source_mode, broker_venue=broker_venue)
        now = self.clock() if ts_epoch is None else float(ts_epoch)
        now_iso = iso_utc(now)

        with self._lock:
            oid = str(order_id or ("ord_" + uuid.uuid4().hex[:12])).strip()
            if oid in self._trades:
                raise TradeLedgerError(f"Duplicate order_id: {oid}")
            idem = str(idempotency_key or f"idem_{oid}").strip()
            if idem in self._by_idempotency:
                raise TradeLedgerError(f"Duplicate idempotency_key: {idem}")

            rec = TradeRecord(
                order_id=oid,
                idempotency_key=idem,
                broker_ticket=None,
                strategy_id=str(strategy_id or "default_strategy"),
                agent_id=str(agent_id or "superchart_agi"),
                decision_id=str(decision_id) if decision_id else None,
                symbol=sym,
                timestamps={TradeStatus.SIGNAL_DETECTED: now_iso},
                execution_status=TradeStatus.SIGNAL_DETECTED,
                order_type=norm_type,
                entry=round(_f(entry), 8),
                sl=round(_f(sl), 8),
                tp=round(_f(tp), 8),
                volume=round(_f(volume), 8),
                filled_volume=0.0,
                actual_fill_price=None,
                exit_price=None,
                realized_pnl=0.0,
                magic=int(magic or DEFAULT_MAGIC),
                source_mode=norm_mode,
                chart_visible_status=TradeStatus.SIGNAL_DETECTED,
                last_broker_confirmed_status=None,
                confirmed_sl=None,
                confirmed_tp=None,
                open_volume=0.0,
                unrealized_pnl=0.0,
                mark_price=None,
                initial_risk_amount=0.0,
                realized_pnl_r=0.0,
                bar_timestamp=int(bar_timestamp) if bar_timestamp is not None else None,
                features=dict(features or {}),
                transition_log=[
                    {
                        "from_state": None,
                        "to_state": TradeStatus.SIGNAL_DETECTED,
                        "ts": now_iso,
                        "ts_epoch": round(now, 6),
                        "broker_confirmed": False,
                        "note": "signal_detected",
                    }
                ],
                created_at=now_iso,
                created_ts=round(now, 6),
                updated_at=now_iso,
                updated_ts=round(now, 6),
            )
            self._append_event_locked(
                event_type="TRADE_CREATED",
                order_id=oid,
                payload={"trade": rec.to_dict(), "to_state": TradeStatus.SIGNAL_DETECTED},
                ts_epoch=now,
            )
            return copy.deepcopy(self._trades[oid])

    # ------------------------------------------------------ state transitions
    def transition(
        self,
        order_id: str,
        target_status: str,
        *,
        broker_confirmed: bool = False,
        broker_venue: Optional[str] = None,
        broker_ticket: Optional[Any] = None,
        entry: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        volume: Optional[float] = None,
        filled_volume: Optional[float] = None,
        open_volume: Optional[float] = None,
        actual_fill_price: Optional[float] = None,
        exit_price: Optional[float] = None,
        realized_pnl_delta: float = 0.0,
        initial_risk_amount: Optional[float] = None,
        block_reasons: Optional[Sequence[str]] = None,
        reject_reason: Optional[str] = None,
        exit_reason: Optional[str] = None,
        pending_request: Optional[Dict[str, Any]] = None,
        clear_pending_request: bool = False,
        note: str = "",
        ts_epoch: Optional[float] = None,
    ) -> TradeRecord:
        """Validate and persist a strict state transition on ``order_id``."""
        now = self.clock() if ts_epoch is None else float(ts_epoch)
        now_iso = iso_utc(now)

        with self._lock:
            existing = self._trades.get(order_id)
            if existing is None:
                raise TradeLedgerError(f"Unknown order_id: {order_id}")

            rec = copy.deepcopy(existing)
            self._validate_source_mode(rec.source_mode, broker_venue=broker_venue)
            from_state = rec.execution_status
            TradeStateMachine.validate_transition(
                from_state,
                target_status,
                broker_confirmed=broker_confirmed,
            )

            if broker_ticket is not None:
                rec.broker_ticket = broker_ticket

            # Pre-submission updates (risk sizing / price snapping) are allowed before broker submission.
            if entry is not None and not broker_confirmed:
                rec.entry = round(_f(entry), 8)
            if volume is not None and from_state in (
                TradeStatus.SIGNAL_DETECTED,
                TradeStatus.SIGNAL_VALIDATED,
                TradeStatus.RISK_APPROVED,
            ):
                rec.volume = round(_f(volume), 8)
            if initial_risk_amount is not None and initial_risk_amount >= 0:
                rec.initial_risk_amount = round(_f(initial_risk_amount), 4)

            if not broker_confirmed:
                # Never overwrite already-confirmed SL/TP with unconfirmed requests.
                if rec.last_broker_confirmed_status is None:
                    if sl is not None:
                        rec.sl = round(_f(sl), 8)
                    if tp is not None:
                        rec.tp = round(_f(tp), 8)
            else:
                rec.last_broker_confirmed_status = target_status
                if sl is not None:
                    rec.sl = round(_f(sl), 8)
                    rec.confirmed_sl = rec.sl
                elif rec.confirmed_sl is None:
                    rec.confirmed_sl = rec.sl
                if tp is not None:
                    rec.tp = round(_f(tp), 8)
                    rec.confirmed_tp = rec.tp
                elif rec.confirmed_tp is None:
                    rec.confirmed_tp = rec.tp

                if filled_volume is not None:
                    rec.filled_volume = round(_f(filled_volume), 8)
                elif target_status == TradeStatus.FILLED and rec.filled_volume <= 0:
                    rec.filled_volume = rec.volume

                if actual_fill_price is not None and _f(actual_fill_price) > 0:
                    rec.actual_fill_price = round(_f(actual_fill_price), 8)

                if open_volume is not None:
                    rec.open_volume = round(max(0.0, _f(open_volume)), 8)
                elif target_status == TradeStatus.POSITION_OPEN and rec.open_volume <= 0:
                    rec.open_volume = rec.filled_volume if rec.filled_volume > 0 else rec.volume
                elif target_status == TradeStatus.PARTIALLY_FILLED and open_volume is None:
                    rec.open_volume = rec.filled_volume
                elif target_status in (
                    TradeStatus.POSITION_CLOSED,
                    TradeStatus.ORDER_CANCELLED,
                    TradeStatus.ORDER_REJECTED,
                ):
                    rec.open_volume = 0.0
                    rec.unrealized_pnl = 0.0

                if exit_price is not None and _f(exit_price) > 0:
                    rec.exit_price = round(_f(exit_price), 8)

            pnl_delta = round(_f(realized_pnl_delta, 0.0), 4)
            record_eq_pt = False
            if broker_confirmed and (abs(pnl_delta) > 0.0 or target_status == TradeStatus.POSITION_CLOSED):
                rec.realized_pnl = round(rec.realized_pnl + pnl_delta, 4)
                if rec.initial_risk_amount > 0:
                    rec.realized_pnl_r = round(rec.realized_pnl / rec.initial_risk_amount, 4)
                record_eq_pt = True

            if block_reasons is not None:
                rec.block_reasons = [str(r) for r in block_reasons]
            if reject_reason is not None:
                rec.reject_reason = str(reject_reason)
            if exit_reason is not None:
                rec.exit_reason = str(exit_reason)

            if clear_pending_request or (
                broker_confirmed
                and target_status
                in (
                    TradeStatus.ORDER_ACCEPTED,
                    TradeStatus.ORDER_REJECTED,
                    TradeStatus.ORDER_CANCELLED,
                    TradeStatus.POSITION_OPEN,
                    TradeStatus.POSITION_MODIFIED,
                    TradeStatus.POSITION_CLOSED,
                )
            ):
                rec.pending_request = None
            if pending_request is not None:
                rec.pending_request = copy.deepcopy(pending_request)

            rec.execution_status = target_status
            rec.timestamps[target_status] = now_iso
            rec.chart_visible_status = TradeStateMachine.compute_chart_visible_status(
                rec.execution_status,
                rec.last_broker_confirmed_status,
            )
            rec.updated_at = now_iso
            rec.updated_ts = round(now, 6)
            rec.transition_log.append(
                {
                    "from_state": from_state,
                    "to_state": target_status,
                    "ts": now_iso,
                    "ts_epoch": round(now, 6),
                    "broker_confirmed": bool(broker_confirmed),
                    "realized_pnl_delta": pnl_delta,
                    "note": str(note or "")[:200],
                }
            )

            self._append_event_locked(
                event_type="STATE_TRANSITION",
                order_id=order_id,
                payload={
                    "from_state": from_state,
                    "to_state": target_status,
                    "broker_confirmed": bool(broker_confirmed),
                    "realized_pnl_delta": pnl_delta,
                    "record_equity_point": record_eq_pt,
                    "note": str(note or "")[:200],
                    "trade": rec.to_dict(),
                },
                ts_epoch=now,
            )
            return copy.deepcopy(self._trades[order_id])

    def record_pending_intent(
        self,
        order_id: str,
        intent: Dict[str, Any],
        *,
        ts_epoch: Optional[float] = None,
    ) -> TradeRecord:
        """Record an in-flight modify/close/cancel request WITHOUT changing confirmed chart status."""
        now = self.clock() if ts_epoch is None else float(ts_epoch)
        now_iso = iso_utc(now)
        with self._lock:
            existing = self._trades.get(order_id)
            if existing is None:
                raise TradeLedgerError(f"Unknown order_id: {order_id}")
            rec = copy.deepcopy(existing)
            rec.pending_request = copy.deepcopy(intent)
            rec.updated_at = now_iso
            rec.updated_ts = round(now, 6)
            self._append_event_locked(
                event_type="PENDING_INTENT",
                order_id=order_id,
                payload={"intent": copy.deepcopy(intent), "trade": rec.to_dict()},
                ts_epoch=now,
            )
            return copy.deepcopy(self._trades[order_id])

    def clear_pending_intent(
        self,
        order_id: str,
        reason: str = "",
        *,
        ts_epoch: Optional[float] = None,
    ) -> TradeRecord:
        now = self.clock() if ts_epoch is None else float(ts_epoch)
        now_iso = iso_utc(now)
        with self._lock:
            existing = self._trades.get(order_id)
            if existing is None:
                raise TradeLedgerError(f"Unknown order_id: {order_id}")
            rec = copy.deepcopy(existing)
            rec.pending_request = None
            rec.updated_at = now_iso
            rec.updated_ts = round(now, 6)
            self._append_event_locked(
                event_type="PENDING_INTENT_CLEARED",
                order_id=order_id,
                payload={"reason": str(reason or "")[:200], "trade": rec.to_dict()},
                ts_epoch=now,
            )
            return copy.deepcopy(self._trades[order_id])

    def sync_unrealized_pnl(
        self,
        order_id: str,
        *,
        unrealized_pnl: float,
        mark_price: Optional[float] = None,
        persist_event: bool = False,
        ts_epoch: Optional[float] = None,
    ) -> TradeRecord:
        """Update floating PnL / mark price on an open position."""
        now = self.clock() if ts_epoch is None else float(ts_epoch)
        with self._lock:
            rec = self._trades.get(order_id)
            if rec is None:
                raise TradeLedgerError(f"Unknown order_id: {order_id}")
            rec.unrealized_pnl = round(_f(unrealized_pnl), 4)
            if mark_price is not None and _f(mark_price) > 0:
                rec.mark_price = round(_f(mark_price), 8)
            rec.updated_ts = round(now, 6)
            rec.updated_at = iso_utc(now)
            if persist_event:
                snap = copy.deepcopy(rec)
                self._append_event_locked(
                    event_type="PNL_SYNC",
                    order_id=order_id,
                    payload={
                        "unrealized_pnl": snap.unrealized_pnl,
                        "mark_price": snap.mark_price,
                        "trade": snap.to_dict(),
                    },
                    ts_epoch=now,
                )
            return copy.deepcopy(self._trades[order_id])

    def adopt_broker_position(
        self,
        *,
        broker_ticket: Any,
        symbol: str,
        side: str,
        volume: float,
        fill_price: float,
        sl: float = 0.0,
        tp: float = 0.0,
        unrealized_pnl: float = 0.0,
        magic: int = DEFAULT_MAGIC,
        source_mode: str = "SIMULATED",
        broker_venue: Optional[str] = None,
        order_id: Optional[str] = None,
        strategy_id: str = "reconciled_broker",
        agent_id: str = "broker_reconciler",
        comment: str = "",
        is_pending_order: bool = False,
        order_type: Optional[str] = None,
        ts_epoch: Optional[float] = None,
        decision_id: Optional[str] = None,
        features: Optional[Dict[str, Any]] = None,
        initial_risk_amount: float = 0.0,
    ) -> TradeRecord:
        """Adopt an unknown ``magic == 20261224`` broker position or pending order during reconciliation.

        ``decision_id`` / ``features`` / ``initial_risk_amount`` are only filled by the legacy paper
        importer, which knows them; a plain reconciliation adopt leaves them empty.
        """
        if broker_ticket is None or str(broker_ticket).strip() == "":
            raise BrokerConfirmationRequiredError("adopt_broker_position requires a valid broker_ticket")
        norm_mode = self._validate_source_mode(source_mode, broker_venue=broker_venue)
        now = self.clock() if ts_epoch is None else float(ts_epoch)
        now_iso = iso_utc(now)

        if order_type:
            norm_type = normalize_order_type(order_type)
        else:
            s = str(side or "BUY").strip().upper()
            if is_pending_order:
                norm_type = "BUY_LIMIT" if s == "BUY" else "SELL_LIMIT"
            else:
                norm_type = "MARKET_BUY" if s == "BUY" else "MARKET_SELL"

        adopted_state = TradeStatus.ORDER_ACCEPTED if is_pending_order else TradeStatus.POSITION_OPEN

        with self._lock:
            existing_oid = self._by_ticket.get(str(broker_ticket))
            if existing_oid and existing_oid in self._trades:
                return copy.deepcopy(self._trades[existing_oid])

            oid = str(order_id or f"ord_adopt_{broker_ticket}").strip()
            if oid in self._trades:
                oid = f"{oid}_{uuid.uuid4().hex[:6]}"
            idem = f"adopt_ticket_{magic}_{broker_ticket}"
            vol = round(_f(volume), 8)
            px = round(_f(fill_price), 8)
            sl_v = round(_f(sl), 8)
            tp_v = round(_f(tp), 8)

            rec = TradeRecord(
                order_id=oid,
                idempotency_key=idem,
                broker_ticket=broker_ticket,
                strategy_id=strategy_id,
                agent_id=agent_id,
                decision_id=(str(decision_id).strip() or None) if decision_id is not None else None,
                symbol=str(symbol).strip(),
                timestamps={adopted_state: now_iso},
                execution_status=adopted_state,
                order_type=norm_type,
                entry=px,
                sl=sl_v,
                tp=tp_v,
                volume=vol,
                filled_volume=0.0 if is_pending_order else vol,
                actual_fill_price=None if is_pending_order else px,
                exit_price=None,
                realized_pnl=0.0,
                magic=int(magic),
                source_mode=norm_mode,
                chart_visible_status=adopted_state,
                last_broker_confirmed_status=adopted_state,
                confirmed_sl=sl_v,
                confirmed_tp=tp_v,
                open_volume=0.0 if is_pending_order else vol,
                unrealized_pnl=0.0 if is_pending_order else round(_f(unrealized_pnl), 4),
                mark_price=None if is_pending_order else px,
                initial_risk_amount=round(_f(initial_risk_amount), 4),
                adopted_from_broker=True,
                features={
                    **(copy.deepcopy(features) if isinstance(features, dict) else {}),
                    "broker_comment": str(comment or "")[:64],
                },
                transition_log=[
                    {
                        "from_state": None,
                        "to_state": adopted_state,
                        "ts": now_iso,
                        "ts_epoch": round(now, 6),
                        "broker_confirmed": True,
                        "note": f"adopted_from_broker ticket={broker_ticket}",
                    }
                ],
                created_at=now_iso,
                created_ts=round(now, 6),
                updated_at=now_iso,
                updated_ts=round(now, 6),
            )
            self._append_event_locked(
                event_type="BROKER_ADOPT",
                order_id=oid,
                payload={
                    "from_state": None,
                    "to_state": adopted_state,
                    "broker_confirmed": True,
                    "broker_ticket": broker_ticket,
                    "trade": rec.to_dict(),
                },
                ts_epoch=now,
            )
            return copy.deepcopy(self._trades[oid])

    # ----------------------------------------------------------- query methods
    def get_trade(self, order_id: str) -> Optional[TradeRecord]:
        with self._lock:
            rec = self._trades.get(order_id)
            return copy.deepcopy(rec) if rec is not None else None

    def get_by_idempotency_key(self, idempotency_key: str) -> Optional[TradeRecord]:
        with self._lock:
            oid = self._by_idempotency.get(str(idempotency_key or "").strip())
            if not oid:
                return None
            rec = self._trades.get(oid)
            return copy.deepcopy(rec) if rec is not None else None

    def get_by_broker_ticket(self, broker_ticket: Any) -> Optional[TradeRecord]:
        if broker_ticket is None:
            return None
        with self._lock:
            oid = self._by_ticket.get(str(broker_ticket))
            if not oid:
                return None
            rec = self._trades.get(oid)
            return copy.deepcopy(rec) if rec is not None else None

    def find_by_short_order_id(self, short_id: str) -> Optional[TradeRecord]:
        token = str(short_id or "").strip()
        if not token:
            return None
        with self._lock:
            for oid in reversed(self._trade_order):
                rec = self._trades[oid]
                clean_oid = oid[4:] if oid.startswith("ord_") else oid
                if oid == token or clean_oid == token or clean_oid.startswith(token) or oid.endswith(token):
                    return copy.deepcopy(rec)
        return None

    def all_trades(self) -> List[TradeRecord]:
        with self._lock:
            return [copy.deepcopy(self._trades[oid]) for oid in self._trade_order]

    def open_positions(self, symbol: Optional[str] = None, magic: Optional[int] = None) -> List[TradeRecord]:
        with self._lock:
            out: List[TradeRecord] = []
            for oid in self._trade_order:
                rec = self._trades[oid]
                if rec.execution_status not in (
                    TradeStatus.POSITION_OPEN,
                    TradeStatus.POSITION_MODIFIED,
                ) and not (rec.execution_status == TradeStatus.PARTIALLY_FILLED and rec.open_volume > 0):
                    continue
                if symbol and rec.symbol != symbol:
                    continue
                if magic is not None and rec.magic != int(magic):
                    continue
                out.append(copy.deepcopy(rec))
            return out

    def pending_orders(self, symbol: Optional[str] = None, magic: Optional[int] = None) -> List[TradeRecord]:
        with self._lock:
            out: List[TradeRecord] = []
            for oid in self._trade_order:
                rec = self._trades[oid]
                is_resting = rec.execution_status == TradeStatus.ORDER_ACCEPTED or (
                    rec.execution_status == TradeStatus.PARTIALLY_FILLED
                    and rec.order_type in PENDING_ORDER_TYPES
                    and rec.filled_volume < rec.volume - 1e-9
                )
                if not is_resting:
                    continue
                if symbol and rec.symbol != symbol:
                    continue
                if magic is not None and rec.magic != int(magic):
                    continue
                out.append(copy.deepcopy(rec))
            return out

    def submitted_unconfirmed_trades(self, magic: Optional[int] = None) -> List[TradeRecord]:
        with self._lock:
            out: List[TradeRecord] = []
            for oid in self._trade_order:
                rec = self._trades[oid]
                if rec.execution_status != TradeStatus.ORDER_SUBMITTED:
                    continue
                if magic is not None and rec.magic != int(magic):
                    continue
                out.append(copy.deepcopy(rec))
            return out

    def closed_trades(self, symbol: Optional[str] = None) -> List[TradeRecord]:
        with self._lock:
            out: List[TradeRecord] = []
            for oid in self._trade_order:
                rec = self._trades[oid]
                if rec.execution_status != TradeStatus.POSITION_CLOSED:
                    continue
                if symbol and rec.symbol != symbol:
                    continue
                out.append(copy.deepcopy(rec))
            return out

    # --------------------------------------- persistent equity & drawdown math
    def realized_balance(self) -> float:
        with self._lock:
            return round(self._initial_balance + self._realized_pnl_total, 4)

    def daily_realized_pnl(self, day_utc: Optional[str] = None) -> float:
        key = day_utc or day_utc_str(self.clock())
        with self._lock:
            return round(self._daily_realized.get(key, 0.0), 4)

    def daily_opened_trades_count(self, day_utc: Optional[str] = None) -> int:
        key = day_utc or day_utc_str(self.clock())
        with self._lock:
            return int(self._daily_trade_counts.get(key, 0))

    def consecutive_loss_streak(self) -> int:
        with self._lock:
            streak = 0
            for oid in reversed(self._trade_order):
                rec = self._trades[oid]
                if rec.execution_status != TradeStatus.POSITION_CLOSED:
                    continue
                if rec.realized_pnl < -1e-6:
                    streak += 1
                elif rec.realized_pnl > 1e-6:
                    break
            return streak

    def equity_curve(self) -> List[Dict[str, Any]]:
        """Return full restart-persistent realized equity curve (oldest -> newest)."""
        with self._lock:
            return copy.deepcopy(self._equity_curve)

    def compute_drawdown_metrics(self, current_equity: Optional[float] = None) -> Dict[str, Any]:
        """Compute restart-persistent peak-to-trough max drawdown and current drawdown."""
        with self._lock:
            curve = list(self._equity_curve)
            realized_bal = round(self._initial_balance + self._realized_pnl_total, 4)
            floating_sum = sum(
                rec.unrealized_pnl
                for rec in self._trades.values()
                if rec.execution_status in (TradeStatus.POSITION_OPEN, TradeStatus.POSITION_MODIFIED)
                or (rec.execution_status == TradeStatus.PARTIALLY_FILLED and rec.open_volume > 0)
            )
            live_eq = (
                round(_f(current_equity), 4)
                if current_equity is not None
                else round(realized_bal + floating_sum, 4)
            )

            series: List[float] = [float(pt["equity"]) for pt in curve] if curve else [self._initial_balance]
            if current_equity is not None or abs(live_eq - series[-1]) > 1e-9:
                series.append(live_eq)

            running_peak = series[0]
            max_dd_abs = 0.0
            max_dd_pct = 0.0
            peak_at_max_dd = running_peak
            trough_at_max_dd = running_peak

            for eq in series:
                if eq > running_peak:
                    running_peak = eq
                dd_abs = running_peak - eq
                if dd_abs > max_dd_abs:
                    max_dd_abs = dd_abs
                    peak_at_max_dd = running_peak
                    trough_at_max_dd = eq
                if running_peak > 0:
                    dd_pct = (dd_abs / running_peak) * 100.0
                    if dd_pct > max_dd_pct:
                        max_dd_pct = dd_pct

            current_dd_abs = max(0.0, running_peak - live_eq)
            current_dd_pct = ((current_dd_abs / running_peak) * 100.0) if running_peak > 0 else 0.0

            return {
                "initial_balance": self._initial_balance,
                "realized_balance": realized_bal,
                "current_equity": live_eq,
                "cumulative_realized_pnl": self._realized_pnl_total,
                "high_water_mark_equity": round(running_peak, 4),
                "peak_equity": round(peak_at_max_dd if max_dd_abs > 0 else running_peak, 4),
                "trough_equity": round(trough_at_max_dd if max_dd_abs > 0 else live_eq, 4),
                "max_drawdown_abs": round(max_dd_abs, 4),
                "max_drawdown_pct": round(max_dd_pct, 4),
                "current_drawdown_abs": round(current_dd_abs, 4),
                "current_drawdown_pct": round(current_dd_pct, 4),
                "equity_points": len(curve),
            }
