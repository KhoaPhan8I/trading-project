"""Phase 5 Independent 11-Gate Deterministic Risk Policy & Dynamic SymbolSpec Resolver.

100% deterministic and completely independent of any AI/LLM module:
- ``SymbolSpec`` & ``SymbolSpecResolver`` dynamically resolve ``digits``, ``point``,
  ``tick_size``, ``tick_value``, ``contract_size``, ``volume_min``, ``volume_step``,
  ``volume_max``, ``spread_points``, and ``trading_session_open`` from broker/MT5
  symbol metadata without hardcoding XAUUSD parameters. Any config fallback is
  explicitly tagged ``spec_source="SIMULATED_CONFIG"``.
- ``IndependentRiskPolicy`` enforces all 11 Master Prompt Section 6.E risk gates
  with machine-readable ``block_reasons``:
    1. Risk per Trade (``risk_per_trade``)
    2. Maximum Daily Loss (``max_daily_loss``)
    3. Maximum Drawdown from persistent ledger peak-to-trough (``max_drawdown``)
    4. Maximum Open Positions (``max_open_positions``)
    5. Maximum Exposure — aggregate volume & total open+pending risk % (``max_exposure``)
    6. Maximum Spread vs symbol spread cap (``max_spread``)
    7. Slippage Protection — price drift & deviation cap (``slippage_exceeded``)
    8. Margin Protection — free margin & post-order margin level (``insufficient_margin``)
    9. Duplicate Order Protection — idempotency key + decision_id + symbol/side/bar (``duplicate_order``)
   10. Emergency Stop / Circuit Breaker (``emergency_stop``, ``circuit_breaker``)
   11. Broker Connection Failure Protection & Per-Symbol Market Data Freshness
       (``broker_disconnected``, ``stale_data``, ``market_closed``), strictly evaluated
       on the target trading symbol (fixing Audit Lead #1).
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from .trade_ledger import (
    DEFAULT_MAGIC,
    MARKET_ORDER_TYPES,
    PENDING_ORDER_TYPES,
    TradeLedger,
    TradeStatus,
    normalize_order_type,
    side_from_order_type,
)

TF_SECONDS: Dict[str, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
}

SPEC_SOURCE_BROKER_LIVE = "BROKER_LIVE"
SPEC_SOURCE_SIMULATED_CONFIG = "SIMULATED_CONFIG"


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


@dataclass(frozen=True)
class SymbolSpec:
    """Dynamic broker symbol specification (never hardcoded to XAUUSD)."""

    symbol: str
    digits: int
    point: float
    tick_size: float
    tick_value: float
    contract_size: float
    volume_min: float
    volume_step: float
    volume_max: float
    spread_points: float
    trading_session_open: bool = True
    spec_source: str = SPEC_SOURCE_BROKER_LIVE
    currency_profit: str = ""
    trade_mode: Optional[int] = None
    filling_mode: int = 0

    @property
    def value_per_unit_move(self) -> float:
        """Account-currency PnL for a 1.0 price move on 1.00 lot."""
        if self.tick_size > 0 and self.tick_value > 0:
            return self.tick_value / self.tick_size
        if self.contract_size > 0:
            return self.contract_size
        return 0.0

    def round_price(self, price: float) -> float:
        p = _f(price, 0.0)
        if p <= 0:
            return 0.0
        if self.tick_size > 0:
            ticks = round(p / self.tick_size)
            p = ticks * self.tick_size
        return round(p, max(0, int(self.digits)))

    def quantize_volume_down(self, volume: float) -> float:
        v = _f(volume, 0.0)
        if v <= 0 or self.volume_step <= 0:
            return 0.0
        steps = math.floor((v + 1e-12) / self.volume_step)
        quantized = round(steps * self.volume_step, 8)
        return quantized if quantized >= self.volume_min - 1e-9 else 0.0

    def is_valid_volume(self, volume: float) -> bool:
        v = _f(volume, 0.0)
        if v < self.volume_min - 1e-9 or v > self.volume_max + 1e-9:
            return False
        if self.volume_step <= 0:
            return False
        ratio = v / self.volume_step
        return abs(ratio - round(ratio)) <= 1e-6

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["value_per_unit_move"] = round(self.value_per_unit_move, 8)
        return d


class SymbolSpecResolver:
    """Dynamic ``SymbolSpec`` resolver from broker/MT5 quote/spec with explicit config fallback."""

    def __init__(self, cfg: Optional[Dict[str, Any]] = None) -> None:
        self.cfg = cfg or {}
        self._config_symbols: Dict[str, Dict[str, Any]] = {
            str(s["symbol"]): dict(s)
            for s in (self.cfg.get("symbols") or [])
            if isinstance(s, dict) and s.get("symbol")
        }

    @staticmethod
    def _is_crypto_symbol(symbol: str) -> bool:
        up = str(symbol or "").upper()
        return any(tok in up for tok in ("BTC", "ETH", "SOL", "XRP", "BNB", "DOGE"))

    @classmethod
    def _infer_session_open(
        cls,
        symbol: str,
        raw: Dict[str, Any],
        meta: Dict[str, Any],
        now_epoch: Optional[float] = None,
    ) -> bool:
        if "trading_session_open" in raw and raw["trading_session_open"] is not None:
            return bool(raw["trading_session_open"])
        if "trading_session_open" in meta and meta["trading_session_open"] is not None:
            return bool(meta["trading_session_open"])
        if "session_open" in raw and raw["session_open"] is not None:
            return bool(raw["session_open"])
        # MT5 trade_mode: 0 = DISABLED, 3 = CLOSEONLY (new entries disallowed)
        tm = raw.get("trade_mode", meta.get("trade_mode"))
        if tm is not None:
            tm_int = _i(tm, 4)
            if tm_int in (0, 3):
                return False
        if bool(raw.get("check_weekend_session")) and now_epoch is not None and not cls._is_crypto_symbol(symbol):
            dt = datetime.fromtimestamp(float(now_epoch), tz=timezone.utc)
            wd = dt.weekday()  # 4=Fri, 5=Sat, 6=Sun
            if wd == 5 or (wd == 6 and dt.hour < 22) or (wd == 4 and dt.hour >= 22):
                return False
        return True

    def resolve(
        self,
        symbol: str,
        *,
        broker_quote: Optional[Dict[str, Any]] = None,
        broker_spec: Optional[Any] = None,
        allow_config_fallback: bool = True,
        now_epoch: Optional[float] = None,
    ) -> Optional[SymbolSpec]:
        """Resolve ``SymbolSpec`` dynamically from broker payload, else config fallback."""
        sym = str(symbol or "").strip()
        if not sym:
            return None

        if isinstance(broker_spec, SymbolSpec):
            if broker_spec.symbol == sym:
                return broker_spec

        candidate_dicts: List[Tuple[Dict[str, Any], bool]] = []
        if isinstance(broker_spec, dict) and not broker_spec.get("error"):
            sp_sym = str(broker_spec.get("symbol") or sym).strip()
            if sp_sym == sym:
                candidate_dicts.append((broker_spec, True))

        if isinstance(broker_quote, dict) and not broker_quote.get("error"):
            q_sym = str(broker_quote.get("symbol") or sym).strip()
            if q_sym == sym:
                candidate_dicts.append((broker_quote, False))

        cfg_entry = self._config_symbols.get(sym)

        for raw, is_explicit_spec in candidate_dicts:
            meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
            digits_raw = raw.get("digits", meta.get("digits"))
            point = _f(raw.get("point"), _f(meta.get("point"), 0.0))
            if digits_raw is None and point > 0:
                digits = max(0, int(round(-math.log10(point)))) if point < 1.0 else 0
            elif digits_raw is not None:
                digits = max(0, _i(digits_raw, 2))
            else:
                digits = -1

            if point <= 0 and digits >= 0:
                point = round(10.0 ** (-digits), max(1, digits))

            tick_size = _f(raw.get("tick_size"), _f(meta.get("tick_size"), point))
            tick_value = _f(raw.get("tick_value"), _f(meta.get("tick_value"), 0.0))
            contract_size = _f(raw.get("contract_size"), _f(meta.get("contract_size"), 0.0))
            vol_min = _f(
                raw.get("volume_min", raw.get("lot_min")),
                _f(meta.get("volume_min", meta.get("lot_min")), 0.0),
            )
            vol_step = _f(
                raw.get("volume_step", raw.get("lot_step")),
                _f(meta.get("volume_step", meta.get("lot_step")), 0.0),
            )
            vol_max = _f(
                raw.get("volume_max", raw.get("lot_max")),
                _f(meta.get("volume_max", meta.get("lot_max")), 0.0),
            )

            bid = _f(raw.get("bid"), 0.0)
            ask = _f(raw.get("ask"), 0.0)
            if bid > 0 and ask >= bid and point > 0:
                spread_points = round((ask - bid) / point, 2)
            else:
                spread_points = _f(raw.get("spread_points"), _f(meta.get("spread_points"), 0.0))

            has_complete_broker_spec = (
                digits >= 0
                and point > 0
                and tick_size > 0
                and (tick_value > 0 or contract_size > 0)
                and vol_min > 0
                and vol_step > 0
                and vol_max >= vol_min
            )
            if not has_complete_broker_spec:
                continue

            raw_source = str(raw.get("spec_source") or raw.get("source") or "").strip().upper()
            is_demo_flag = bool(raw.get("is_demo")) or raw_source in (
                "DEMO",
                "SIMULATED",
                "PAPER",
                "FEED_SNAPSHOT+DEMO_BARS",
                SPEC_SOURCE_SIMULATED_CONFIG,
            )
            if raw_source == SPEC_SOURCE_SIMULATED_CONFIG or is_demo_flag:
                resolved_source = SPEC_SOURCE_SIMULATED_CONFIG
            elif raw_source in (SPEC_SOURCE_BROKER_LIVE, "MT5_LIVE", "MT5") or bool(raw.get("is_live")) or is_explicit_spec:
                resolved_source = SPEC_SOURCE_BROKER_LIVE
            else:
                resolved_source = SPEC_SOURCE_BROKER_LIVE

            session_open = self._infer_session_open(sym, raw, meta, now_epoch=now_epoch)
            tm_val = raw.get("trade_mode", meta.get("trade_mode"))
            return SymbolSpec(
                symbol=sym,
                digits=digits,
                point=point,
                tick_size=tick_size,
                tick_value=tick_value,
                contract_size=contract_size if contract_size > 0 else (tick_value / tick_size if tick_size > 0 else 1.0),
                volume_min=vol_min,
                volume_step=vol_step,
                volume_max=vol_max,
                spread_points=max(0.0, spread_points),
                trading_session_open=session_open,
                spec_source=resolved_source,
                currency_profit=str(raw.get("currency_profit") or meta.get("currency_profit") or ""),
                trade_mode=_i(tm_val) if tm_val is not None else None,
                filling_mode=_i(raw.get("filling_mode", meta.get("filling_mode")), 0),
            )

        if allow_config_fallback and isinstance(cfg_entry, dict):
            digits = max(0, _i(cfg_entry.get("digits"), 2))
            point = _f(cfg_entry.get("point"), round(10.0 ** (-digits), max(1, digits)))
            tick_size = _f(cfg_entry.get("tick_size"), point)
            tick_value = _f(cfg_entry.get("tick_value"), 0.0)
            contract_size = _f(cfg_entry.get("contract_size"), 1.0)
            vol_min = _f(cfg_entry.get("volume_min", cfg_entry.get("lot_min")), 0.01)
            vol_step = _f(cfg_entry.get("volume_step", cfg_entry.get("lot_step")), 0.01)
            vol_max = _f(cfg_entry.get("volume_max", cfg_entry.get("lot_max")), 50.0)
            q = broker_quote if (isinstance(broker_quote, dict) and str(broker_quote.get("symbol") or sym) == sym) else {}
            bid = _f(q.get("bid"), 0.0)
            ask = _f(q.get("ask"), 0.0)
            if bid > 0 and ask >= bid and point > 0:
                sp = round((ask - bid) / point, 2)
            else:
                sp = _f(q.get("spread_points"), _f(cfg_entry.get("spread_points"), 0.0))
            session_open = self._infer_session_open(sym, q, cfg_entry, now_epoch=now_epoch)
            return SymbolSpec(
                symbol=sym,
                digits=digits,
                point=point,
                tick_size=tick_size,
                tick_value=tick_value,
                contract_size=contract_size,
                volume_min=vol_min,
                volume_step=vol_step,
                volume_max=vol_max,
                spread_points=max(0.0, sp),
                trading_session_open=session_open,
                spec_source=SPEC_SOURCE_SIMULATED_CONFIG,
                currency_profit=str(cfg_entry.get("currency_profit") or ""),
            )

        return None


@dataclass
class RiskPolicyConfig:
    """Configuration for the 11 deterministic risk gates."""

    max_risk_per_trade_pct: float = 0.5
    hard_max_risk_pct: float = 1.0
    min_rr: float = 1.5
    require_tp: bool = False
    max_lot: float = 5.0
    max_daily_loss_pct: float = 3.0
    max_drawdown_pct: float = 8.0
    max_open_positions: int = 2
    max_positions_per_symbol: int = 1
    count_pending_in_max_positions: bool = True
    max_total_volume: float = 2.0
    max_total_exposure_risk_pct: float = 2.0
    max_spread_points: float = 350.0
    max_spread_points_by_symbol: Dict[str, float] = field(default_factory=dict)
    max_slippage_points: float = 25.0
    min_margin_level_pct: float = 150.0
    max_free_margin_utilization_pct: float = 80.0
    default_leverage: float = 100.0
    max_consecutive_losses: int = 3
    max_stale_bars: float = 10.0
    max_stale_seconds: float = 0.0
    default_timeframe: str = "M5"
    symbol_whitelist: List[str] = field(default_factory=list)
    require_live_broker_spec_in_live_mode: bool = True

    @classmethod
    def from_app_config(cls, cfg: Optional[Dict[str, Any]] = None) -> "RiskPolicyConfig":
        cfg = cfg or {}
        rcfg = cfg.get("risk") or {}
        lcfg = cfg.get("live") or {}
        dcfg = cfg.get("data") or {}
        spread_by_sym: Dict[str, float] = {}
        for sym, ov in (cfg.get("risk_by_symbol") or {}).items():
            if isinstance(ov, dict) and ov.get("max_spread_points") is not None:
                spread_by_sym[str(sym)] = _f(ov["max_spread_points"], 350.0)
        for sym, sp in (lcfg.get("max_spread_points_by_symbol") or {}).items():
            spread_by_sym[str(sym)] = _f(sp, 350.0)
        max_pos = _i(lcfg.get("max_positions", rcfg.get("max_positions", 2)), 2)
        max_lot = _f(lcfg.get("max_volume", rcfg.get("max_lot", 1.0)), 1.0)
        return cls(
            max_risk_per_trade_pct=_f(rcfg.get("max_risk_pct", 0.5), 0.5),
            hard_max_risk_pct=max(0.01, min(100.0, _f(rcfg.get("hard_max_risk_pct", 1.0), 1.0) or 1.0)),
            min_rr=_f(rcfg.get("min_rr", 1.5), 1.5),
            max_lot=max_lot,
            max_daily_loss_pct=_f(rcfg.get("daily_loss_stop_pct", 3.0), 3.0),
            max_drawdown_pct=_f(rcfg.get("max_drawdown_pct", 8.0), 8.0),
            max_open_positions=max_pos,
            max_positions_per_symbol=_i(lcfg.get("max_positions_per_symbol", 1), 1),
            max_total_volume=_f(rcfg.get("max_total_volume", max(max_lot * max_pos, max_lot)), max_lot * max_pos),
            max_total_exposure_risk_pct=_f(rcfg.get("max_total_exposure_risk_pct", 2.0), 2.0),
            max_spread_points=_f(rcfg.get("max_spread_points", 350.0), 350.0),
            max_spread_points_by_symbol=spread_by_sym,
            max_slippage_points=_f(lcfg.get("deviation", 20.0), 20.0),
            max_consecutive_losses=_i(lcfg.get("max_consecutive_losses", 3), 3),
            max_stale_bars=_f(dcfg.get("max_stale_bars", 10.0), 10.0),
            default_timeframe=str(cfg.get("default_timeframe") or "M5").upper(),
            symbol_whitelist=[str(s) for s in (lcfg.get("symbol_whitelist") or []) if s],
        )

    _BOOL_FIELDS = ("require_tp", "count_pending_in_max_positions", "require_live_broker_spec_in_live_mode")
    _INT_FIELDS = ("max_open_positions", "max_positions_per_symbol", "max_consecutive_losses")
    _OTHER_FIELDS = ("max_spread_points_by_symbol", "default_timeframe", "symbol_whitelist")

    @classmethod
    def with_updates(cls, current: "RiskPolicyConfig", updates: Dict[str, Any]) -> "RiskPolicyConfig":
        """``current`` with ``updates`` applied; ``ValueError`` names the first invalid limit.

        Used by the control plane: an unknown name, a value of the wrong type, a negative
        limit, and a per-trade risk above the hard cap (itself at most 1 %) are refused.
        """
        names = [f.name for f in fields(cls)]
        unknown = sorted(str(k) for k in updates if k not in names)
        if unknown:
            raise ValueError(f"unknown risk limits: {', '.join(unknown)}")
        merged: Dict[str, Any] = {n: getattr(current, n) for n in names}
        merged.update({str(k): v for k, v in updates.items()})
        for name in cls._BOOL_FIELDS:
            if not isinstance(merged[name], bool):
                raise ValueError(f"{name} phải là true/false")
        for name in cls._INT_FIELDS:
            v = merged[name]
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise ValueError(f"{name} phải là số nguyên >= 1")
        for name in names:
            if name in cls._BOOL_FIELDS or name in cls._INT_FIELDS or name in cls._OTHER_FIELDS:
                continue
            v = merged[name]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 \
                    or (name == "default_leverage" and v <= 0):
                raise ValueError(f"{name} phải là số >= 0")
        if not isinstance(merged["max_spread_points_by_symbol"], dict):
            raise ValueError("max_spread_points_by_symbol phải là object {symbol: points}")
        if not isinstance(merged["symbol_whitelist"], list):
            raise ValueError("symbol_whitelist phải là mảng")
        merged["default_timeframe"] = str(merged["default_timeframe"] or "").strip().upper()
        if not merged["default_timeframe"]:
            raise ValueError("default_timeframe không được rỗng")
        new = cls(**merged)
        if new.hard_max_risk_pct > max(1.0, current.hard_max_risk_pct):
            raise ValueError("hard_max_risk_pct không được vượt 1.0")
        if new.max_risk_per_trade_pct > new.hard_max_risk_pct:
            raise ValueError("max_risk_per_trade_pct không được vượt hard_max_risk_pct")
        return new


@dataclass
class RiskOrderRequest:
    """Candidate order request submitted to ``IndependentRiskPolicy``."""

    symbol: str
    order_type: str
    sl: float
    tp: float = 0.0
    entry: float = 0.0
    volume: Optional[float] = None
    risk_pct: Optional[float] = None
    expected_price: Optional[float] = None
    max_deviation_points: Optional[float] = None
    estimated_margin: Optional[float] = None
    idempotency_key: str = ""
    decision_id: Optional[str] = None
    strategy_id: str = "default_strategy"
    agent_id: str = "superchart_agi"
    bar_timestamp: Optional[int] = None
    timeframe: str = "M5"
    source_mode: str = "SIMULATED"
    magic: int = DEFAULT_MAGIC


@dataclass
class RiskGateCheck:
    """Single risk gate outcome."""

    gate_number: int
    gate_name: str
    passed: bool
    block_codes: List[str] = field(default_factory=list)
    detail: str = ""
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RiskEvaluationResult:
    """Complete 11-gate deterministic risk verdict."""

    approved: bool
    block_reasons: List[str]
    approved_volume: float
    resolved_entry: float
    sl: float
    tp: float
    risk_amount: float
    risk_pct: float
    rr: float
    required_margin: float
    symbol_spec: Optional[SymbolSpec]
    gates: List[RiskGateCheck] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        if self.symbol_spec is not None:
            d["symbol_spec"] = self.symbol_spec.to_dict()
        return d


class IndependentRiskPolicy:
    """Deterministic 11-Gate Risk Policy completely independent of AI/LLM."""

    def __init__(
        self,
        config: Optional[RiskPolicyConfig] = None,
        *,
        spec_resolver: Optional[SymbolSpecResolver] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config or RiskPolicyConfig()
        self.spec_resolver = spec_resolver or SymbolSpecResolver()
        self.clock = clock
        self._lock = threading.RLock()
        self._emergency_stop_active: bool = False
        self._emergency_stop_reason: Optional[str] = None
        self._circuit_breaker_open: bool = False
        self._circuit_breaker_reason: Optional[str] = None
        self._seen_idempotency_keys: Set[str] = set()

    # ---------------------------------------------- out-of-band operator locks
    @property
    def emergency_stop_active(self) -> bool:
        with self._lock:
            return self._emergency_stop_active

    @property
    def circuit_breaker_open(self) -> bool:
        with self._lock:
            return self._circuit_breaker_open

    def activate_emergency_stop(self, reason: str = "operator_kill_switch") -> None:
        with self._lock:
            self._emergency_stop_active = True
            self._emergency_stop_reason = str(reason or "operator_kill_switch")

    def clear_emergency_stop(self) -> None:
        with self._lock:
            self._emergency_stop_active = False
            self._emergency_stop_reason = None

    def trip_circuit_breaker(self, reason: str = "circuit_breaker_tripped") -> None:
        with self._lock:
            self._circuit_breaker_open = True
            self._circuit_breaker_reason = str(reason or "circuit_breaker_tripped")

    def reset_circuit_breaker(self) -> None:
        with self._lock:
            self._circuit_breaker_open = False
            self._circuit_breaker_reason = None

    def register_idempotency_key(self, idempotency_key: str) -> None:
        key = str(idempotency_key or "").strip()
        if key:
            with self._lock:
                self._seen_idempotency_keys.add(key)

    # --------------------------------------------- per-symbol freshness helper
    def evaluate_symbol_freshness(
        self,
        target_symbol: str,
        *,
        market_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
        target_market: Optional[Dict[str, Any]] = None,
        timeframe: Optional[str] = None,
        now_epoch: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Evaluate market data staleness STRICTLY on ``target_symbol`` (Audit Lead #1 fix).

        Never accepts a watched symbol's market payload (e.g. ``BTCUSDc``) as proof
        that ``target_symbol`` (e.g. ``XAUUSDc``) is fresh.
        """
        now = self.clock() if now_epoch is None else float(now_epoch)
        sym = str(target_symbol or "").strip()
        tf = str(timeframe or self.config.default_timeframe or "M5").strip().upper()
        bar_sec = TF_SECONDS.get(tf, 300)
        limit_sec = (
            float(self.config.max_stale_seconds)
            if self.config.max_stale_seconds > 0
            else float(self.config.max_stale_bars) * float(bar_sec)
        )

        md: Optional[Dict[str, Any]] = None
        wrong_symbol_received: Optional[str] = None
        if isinstance(market_by_symbol, dict) and sym in market_by_symbol:
            cand = market_by_symbol.get(sym)
            if isinstance(cand, dict):
                cand_sym = str(cand.get("symbol") or sym).strip()
                if cand_sym == sym:
                    md = cand
                else:
                    wrong_symbol_received = cand_sym
        elif isinstance(target_market, dict):
            cand_sym = str(target_market.get("symbol") or "").strip()
            if not cand_sym or cand_sym == sym:
                md = target_market
            else:
                wrong_symbol_received = cand_sym

        if md is None or md.get("error"):
            reason = (
                f"foreign_symbol_snapshot({wrong_symbol_received}!={sym})"
                if wrong_symbol_received
                else ("market_error" if isinstance(md, dict) and md.get("error") else "missing_symbol_market_data")
            )
            return {
                "symbol": sym,
                "timeframe": tf,
                "stale": True,
                "age_sec": None,
                "limit_sec": limit_sec,
                "last_ts": None,
                "reason": reason,
                "market": None,
            }

        explicit_stale = bool(md.get("stale")) or bool(md.get("market_stale"))
        last_ts = 0.0
        bars = md.get("bars")
        if isinstance(bars, list) and bars:
            forming_last = bool(md.get("forming_last"))
            ref_bar = bars[-2] if (forming_last and len(bars) >= 2) else bars[-1]
            if isinstance(ref_bar, dict):
                last_ts = _f(ref_bar.get("t"), 0.0)
        if last_ts <= 0:
            for k in ("last_bar_time", "bar_time", "tick_time", "time", "as_of_epoch"):
                v = _f(md.get(k), 0.0)
                if v > 0:
                    last_ts = v
                    break

        if last_ts <= 0:
            return {
                "symbol": sym,
                "timeframe": tf,
                "stale": True,
                "age_sec": None,
                "limit_sec": limit_sec,
                "last_ts": None,
                "reason": "no_bar_or_tick_timestamp",
                "market": md,
            }

        age_sec = max(0.0, now - last_ts)
        is_stale = explicit_stale or (age_sec > limit_sec)
        return {
            "symbol": sym,
            "timeframe": tf,
            "stale": is_stale,
            "age_sec": round(age_sec, 2),
            "limit_sec": limit_sec,
            "last_ts": last_ts,
            "reason": "stale_age_exceeded" if is_stale else "fresh",
            "market": md,
        }

    # ---------------------------------------------- deterministic lot sizing
    def calculate_deterministic_lot(
        self,
        *,
        equity: float,
        entry: float,
        sl: float,
        spec: SymbolSpec,
        requested_risk_pct: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Deterministically size volume from ``SymbolSpec``, ``abs(entry - sl)``, and ``equity``."""
        eq = _f(equity, 0.0)
        sl_dist = abs(_f(entry) - _f(sl))
        vpu = spec.value_per_unit_move
        if eq <= 0 or sl_dist <= 0 or vpu <= 0 or spec.volume_step <= 0:
            return {
                "viable": False,
                "volume": 0.0,
                "risk_amount": 0.0,
                "risk_pct": 0.0,
                "loss_per_lot": 0.0,
                "reason": "invalid_sizing_inputs",
            }

        eff_max_pct = min(self.config.max_risk_per_trade_pct, self.config.hard_max_risk_pct)
        if requested_risk_pct is not None and _f(requested_risk_pct) > self.config.hard_max_risk_pct + 1e-9:
            return {
                "viable": False,
                "volume": 0.0,
                "risk_amount": 0.0,
                "risk_pct": round(_f(requested_risk_pct), 4),
                "loss_per_lot": round(sl_dist * vpu, 6),
                "reason": "requested_risk_above_hard_cap",
            }

        target_pct = (
            min(_f(requested_risk_pct), eff_max_pct)
            if (requested_risk_pct is not None and _f(requested_risk_pct) > 0)
            else eff_max_pct
        )
        loss_per_lot = sl_dist * vpu
        risk_budget = eq * (target_pct / 100.0)
        raw_lot = risk_budget / loss_per_lot
        lot_ceiling = min(spec.volume_max, self.config.max_lot)
        capped = min(raw_lot, lot_ceiling)
        volume = spec.quantize_volume_down(capped)
        if volume < spec.volume_min - 1e-9:
            return {
                "viable": False,
                "volume": 0.0,
                "risk_amount": 0.0,
                "risk_pct": 0.0,
                "loss_per_lot": round(loss_per_lot, 6),
                "reason": "min_volume_exceeds_risk_per_trade_budget",
            }

        risk_amount = volume * loss_per_lot
        actual_pct = (risk_amount / eq) * 100.0
        if actual_pct > eff_max_pct + 1e-9:
            return {
                "viable": False,
                "volume": 0.0,
                "risk_amount": round(risk_amount, 4),
                "risk_pct": round(actual_pct, 4),
                "loss_per_lot": round(loss_per_lot, 6),
                "reason": "effective_risk_exceeds_cap",
            }

        return {
            "viable": True,
            "volume": round(volume, 8),
            "risk_amount": round(risk_amount, 4),
            "risk_pct": round(actual_pct, 4),
            "loss_per_lot": round(loss_per_lot, 6),
            "reason": "ok",
        }

    # --------------------------------------------------- 11-gate evaluation
    def evaluate(
        self,
        request: RiskOrderRequest,
        *,
        account: Optional[Dict[str, Any]],
        open_positions: Optional[Sequence[Dict[str, Any]]] = None,
        pending_orders: Optional[Sequence[Dict[str, Any]]] = None,
        market_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
        target_market: Optional[Dict[str, Any]] = None,
        symbol_spec: Optional[SymbolSpec] = None,
        ledger: Optional[TradeLedger] = None,
        broker_connected: bool = True,
        broker_state: str = "CONNECTED",
        day_start_equity: Optional[float] = None,
        emergency_stop: bool = False,
        circuit_breaker: bool = False,
        now_epoch: Optional[float] = None,
        exclude_order_id: Optional[str] = None,
    ) -> RiskEvaluationResult:
        """Evaluate all 11 deterministic risk gates. AI/LLM cannot bypass any gate.

        ``exclude_order_id`` is the order currently being evaluated; its own
        ledger row is not a duplicate of itself.
        """
        now = self.clock() if now_epoch is None else float(now_epoch)
        sym = str(request.symbol or "").strip()
        order_type = normalize_order_type(request.order_type)
        side = side_from_order_type(order_type)
        is_live_mode = str(request.source_mode or "").strip().upper() == "LIVE"

        freshness = self.evaluate_symbol_freshness(
            sym,
            market_by_symbol=market_by_symbol,
            target_market=target_market,
            timeframe=request.timeframe,
            now_epoch=now,
        )
        md = freshness["market"]

        allow_cfg_fallback = not (is_live_mode and self.config.require_live_broker_spec_in_live_mode)
        spec = symbol_spec or self.spec_resolver.resolve(
            sym,
            broker_quote=md,
            allow_config_fallback=allow_cfg_fallback,
            now_epoch=now,
        )

        acct = account if isinstance(account, dict) else {}
        equity = _f(acct.get("equity"), _f(acct.get("balance"), 0.0))
        balance = _f(acct.get("balance"), equity)
        bid = _f((md or {}).get("bid"), 0.0)
        ask = _f((md or {}).get("ask"), 0.0)

        if order_type in MARKET_ORDER_TYPES:
            live_px = ask if side == "BUY" else bid
            resolved_entry = live_px if live_px > 0 else _f(request.entry, 0.0)
        else:
            resolved_entry = _f(request.entry, 0.0)
        if spec is not None and resolved_entry > 0:
            resolved_entry = spec.round_price(resolved_entry)

        sl = spec.round_price(request.sl) if (spec is not None and _f(request.sl) > 0) else _f(request.sl, 0.0)
        tp = spec.round_price(request.tp) if (spec is not None and _f(request.tp) > 0) else _f(request.tp, 0.0)

        pos_list = [p for p in (open_positions or []) if isinstance(p, dict)]
        ord_list = [o for o in (pending_orders or []) if isinstance(o, dict)]

        block_reasons: List[str] = []
        gates_by_num: Dict[int, RiskGateCheck] = {}

        def record_gate(
            num: int,
            name: str,
            passed: bool,
            codes: Sequence[str],
            detail: str,
            metrics: Optional[Dict[str, Any]] = None,
        ) -> None:
            active_codes = [] if passed else [c for c in codes if c]
            for c in active_codes:
                if c not in block_reasons:
                    block_reasons.append(c)
            gates_by_num[num] = RiskGateCheck(
                gate_number=num,
                gate_name=name,
                passed=bool(passed),
                block_codes=active_codes,
                detail=detail,
                metrics=dict(metrics or {}),
            )

        # ---- Gate 11: Broker Connection Failure & Per-Symbol Market Data Freshness ----
        g11_codes: List[str] = []
        g11_details: List[str] = []
        acct_ok = isinstance(account, dict) and len(account) > 0
        bstate_up = str(broker_state or "CONNECTED").strip().upper()
        if not broker_connected or not acct_ok or bstate_up in ("DISCONNECTED", "UNKNOWN", "ERROR"):
            g11_codes.append("broker_disconnected")
            g11_details.append(f"broker_connected={broker_connected} state={bstate_up}")
        if is_live_mode and self.config.require_live_broker_spec_in_live_mode:
            if spec is None or spec.spec_source != SPEC_SOURCE_BROKER_LIVE:
                if "broker_disconnected" not in g11_codes:
                    g11_codes.append("broker_disconnected")
                g11_details.append("live_broker_symbol_spec_unavailable")
        if self.config.symbol_whitelist and sym not in self.config.symbol_whitelist:
            g11_codes.append("symbol_not_whitelisted")
            g11_details.append(f"symbol={sym} not in whitelist={self.config.symbol_whitelist}")
        if freshness["stale"]:
            g11_codes.append("stale_data")
            g11_details.append(
                f"symbol={sym} stale reason={freshness['reason']} age_sec={freshness['age_sec']} limit_sec={freshness['limit_sec']}"
            )
        session_open = bool(spec.trading_session_open) if spec is not None else True
        if isinstance(md, dict) and md.get("trading_session_open") is False:
            session_open = False
        if not session_open:
            g11_codes.append("market_closed")
            g11_details.append(f"symbol={sym} trading_session_open=False")

        record_gate(
            11,
            "broker_connection_and_symbol_freshness",
            len(g11_codes) == 0,
            g11_codes,
            "; ".join(g11_details) if g11_details else f"symbol={sym} connected & fresh (age={freshness['age_sec']}s)",
            {
                "symbol": sym,
                "broker_connected": broker_connected,
                "broker_state": bstate_up,
                "stale": freshness["stale"],
                "age_sec": freshness["age_sec"],
                "limit_sec": freshness["limit_sec"],
                "trading_session_open": session_open,
                "spec_source": spec.spec_source if spec else None,
            },
        )

        # ---- Gate 10: Emergency Stop / Circuit Breaker ----
        with self._lock:
            em_active = self._emergency_stop_active or bool(emergency_stop)
            em_reason = self._emergency_stop_reason or ("external_emergency_stop" if emergency_stop else None)
            cb_active = self._circuit_breaker_open or bool(circuit_breaker)
            cb_reason = self._circuit_breaker_reason or ("external_circuit_breaker" if circuit_breaker else None)
        loss_streak = ledger.consecutive_loss_streak() if ledger is not None else 0
        if self.config.max_consecutive_losses > 0 and loss_streak >= self.config.max_consecutive_losses:
            cb_active = True
            cb_reason = cb_reason or f"consecutive_losses={loss_streak}>={self.config.max_consecutive_losses}"
        g10_codes: List[str] = []
        if em_active:
            g10_codes.append("emergency_stop")
        if cb_active:
            g10_codes.append("circuit_breaker")
        record_gate(
            10,
            "emergency_stop_and_circuit_breaker",
            len(g10_codes) == 0,
            g10_codes,
            f"emergency_stop={em_active} ({em_reason}), circuit_breaker={cb_active} ({cb_reason})",
            {
                "emergency_stop": em_active,
                "circuit_breaker": cb_active,
                "consecutive_losses": loss_streak,
            },
        )

        # ---- Gate 1: Risk per Trade & Deterministic Sizing ----
        g1_ok = True
        g1_reason = "ok"
        candidate_volume = 0.0
        candidate_risk_amount = 0.0
        candidate_risk_pct = 0.0
        rr = 0.0
        eff_max_risk_pct = min(self.config.max_risk_per_trade_pct, self.config.hard_max_risk_pct)

        if spec is None or spec.value_per_unit_move <= 0:
            g1_ok = False
            g1_reason = "symbol_spec_unavailable"
        elif equity <= 0:
            g1_ok = False
            g1_reason = f"non_positive_equity({equity})"
        elif resolved_entry <= 0:
            g1_ok = False
            g1_reason = "missing_entry_price"
        elif sl <= 0:
            g1_ok = False
            g1_reason = "mandatory_sl_missing"
        else:
            geom_ok = (sl < resolved_entry) if side == "BUY" else (sl > resolved_entry)
            if tp > 0:
                geom_ok = geom_ok and ((tp > resolved_entry) if side == "BUY" else (tp < resolved_entry))
            if order_type in PENDING_ORDER_TYPES and bid > 0 and ask > 0:
                if order_type == "BUY_LIMIT" and resolved_entry > ask + 1e-9:
                    geom_ok = False
                    g1_reason = f"buy_limit_above_ask({resolved_entry}>{ask})"
                elif order_type == "SELL_LIMIT" and resolved_entry < bid - 1e-9:
                    geom_ok = False
                    g1_reason = f"sell_limit_below_bid({resolved_entry}<{bid})"
                elif order_type == "BUY_STOP" and resolved_entry < ask - 1e-9:
                    geom_ok = False
                    g1_reason = f"buy_stop_below_ask({resolved_entry}<{ask})"
                elif order_type == "SELL_STOP" and resolved_entry > bid + 1e-9:
                    geom_ok = False
                    g1_reason = f"sell_stop_above_bid({resolved_entry}>{bid})"

            if not geom_ok:
                g1_ok = False
                if g1_reason == "ok":
                    g1_reason = f"invalid_sl_tp_geometry(side={side},entry={resolved_entry},sl={sl},tp={tp})"
            elif self.config.require_tp and tp <= 0:
                g1_ok = False
                g1_reason = "tp_required"
            else:
                sl_dist = abs(resolved_entry - sl)
                if tp > 0 and sl_dist > 0:
                    rr = abs(tp - resolved_entry) / sl_dist
                    if self.config.min_rr > 0 and rr < self.config.min_rr - 1e-9:
                        g1_ok = False
                        g1_reason = f"rr_below_min({rr:.2f}<{self.config.min_rr:.2f})"

                if g1_ok:
                    loss_per_lot = sl_dist * spec.value_per_unit_move
                    if request.volume is not None and _f(request.volume) > 0:
                        req_vol = round(_f(request.volume), 8)
                        if not spec.is_valid_volume(req_vol) or req_vol > self.config.max_lot + 1e-9:
                            g1_ok = False
                            g1_reason = (
                                f"invalid_volume({req_vol}; min={spec.volume_min}, "
                                f"step={spec.volume_step}, max={min(spec.volume_max, self.config.max_lot)})"
                            )
                        else:
                            candidate_volume = req_vol
                            candidate_risk_amount = round(req_vol * loss_per_lot, 4)
                            candidate_risk_pct = round((candidate_risk_amount / equity) * 100.0, 4)
                            if candidate_risk_pct > eff_max_risk_pct + 1e-9:
                                g1_ok = False
                                g1_reason = (
                                    f"risk_per_trade_exceeded({candidate_risk_pct:.3f}%>{eff_max_risk_pct:.3f}%)"
                                )
                    else:
                        sized = self.calculate_deterministic_lot(
                            equity=equity,
                            entry=resolved_entry,
                            sl=sl,
                            spec=spec,
                            requested_risk_pct=request.risk_pct,
                        )
                        if not sized["viable"]:
                            g1_ok = False
                            g1_reason = str(sized["reason"])
                        else:
                            candidate_volume = sized["volume"]
                            candidate_risk_amount = sized["risk_amount"]
                            candidate_risk_pct = sized["risk_pct"]

        record_gate(
            1,
            "risk_per_trade",
            g1_ok,
            ["risk_per_trade"],
            g1_reason if not g1_ok else f"volume={candidate_volume} risk_pct={candidate_risk_pct:.3f}% rr={rr:.2f}",
            {
                "volume": candidate_volume,
                "risk_amount": candidate_risk_amount,
                "risk_pct": candidate_risk_pct,
                "max_risk_pct": eff_max_risk_pct,
                "rr": round(rr, 4),
            },
        )

        # ---- Gate 2: Maximum Daily Loss ----
        ledger_daily_pnl = ledger.daily_realized_pnl() if ledger is not None else 0.0
        floating_pnl = sum(_f(p.get("profit", p.get("unrealized_pnl")), 0.0) for p in pos_list)
        start_eq = _f(day_start_equity, _f(acct.get("day_start_equity"), 0.0))
        if start_eq <= 0:
            start_eq = max(equity, balance - ledger_daily_pnl) if equity > 0 else 0.0
        acct_daily_loss_pct = (
            max(0.0, (start_eq - equity) / start_eq * 100.0) if start_eq > 0 and equity > 0 else 0.0
        )
        ledger_net_today = ledger_daily_pnl + min(0.0, floating_pnl)
        ledger_daily_loss_pct = (
            max(0.0, (-ledger_net_today / start_eq) * 100.0) if start_eq > 0 and ledger_net_today < 0 else 0.0
        )
        daily_loss_pct = round(max(acct_daily_loss_pct, ledger_daily_loss_pct), 4)
        g2_ok = daily_loss_pct < self.config.max_daily_loss_pct - 1e-9
        record_gate(
            2,
            "max_daily_loss",
            g2_ok,
            ["max_daily_loss"],
            f"daily_loss_pct={daily_loss_pct:.3f}% limit={self.config.max_daily_loss_pct:.3f}%",
            {
                "daily_loss_pct": daily_loss_pct,
                "max_daily_loss_pct": self.config.max_daily_loss_pct,
                "day_start_equity": round(start_eq, 4),
                "ledger_daily_realized_pnl": ledger_daily_pnl,
            },
        )

        # ---- Gate 3: Maximum Drawdown (persistent ledger peak-to-trough) ----
        dd_metrics = (
            ledger.compute_drawdown_metrics(current_equity=equity if equity > 0 else None)
            if ledger is not None
            else {
                "high_water_mark_equity": max(equity, _f(acct.get("peak_equity"), equity)),
                "max_drawdown_pct": 0.0,
                "current_drawdown_pct": 0.0,
            }
        )
        peak_eq = max(
            _f(dd_metrics.get("high_water_mark_equity"), 0.0),
            _f(acct.get("peak_equity"), 0.0),
            equity,
        )
        curr_dd_pct = ((peak_eq - equity) / peak_eq * 100.0) if (peak_eq > 0 and equity > 0) else 0.0
        persistent_dd_pct = round(max(_f(dd_metrics.get("max_drawdown_pct"), 0.0), curr_dd_pct), 4)
        g3_ok = persistent_dd_pct < self.config.max_drawdown_pct - 1e-9
        record_gate(
            3,
            "max_drawdown",
            g3_ok,
            ["max_drawdown"],
            f"drawdown_pct={persistent_dd_pct:.3f}% limit={self.config.max_drawdown_pct:.3f}% peak={peak_eq:.2f}",
            {
                "drawdown_pct": persistent_dd_pct,
                "current_drawdown_pct": round(curr_dd_pct, 4),
                "peak_equity": round(peak_eq, 4),
                "max_drawdown_pct_limit": self.config.max_drawdown_pct,
            },
        )

        # ---- Gate 4: Maximum Open Positions ----
        active_pos_count = len(pos_list)
        active_ord_count = len(ord_list) if self.config.count_pending_in_max_positions else 0
        total_slots = active_pos_count + active_ord_count
        sym_slots = sum(1 for p in pos_list if str(p.get("symbol") or "") == sym)
        if self.config.count_pending_in_max_positions:
            sym_slots += sum(1 for o in ord_list if str(o.get("symbol") or "") == sym)
        g4_ok = total_slots < self.config.max_open_positions
        if self.config.max_positions_per_symbol > 0 and sym_slots >= self.config.max_positions_per_symbol:
            g4_ok = False
        record_gate(
            4,
            "max_open_positions",
            g4_ok,
            ["max_open_positions"],
            f"total_active={total_slots}/{self.config.max_open_positions} symbol_active={sym_slots}/{self.config.max_positions_per_symbol}",
            {
                "open_positions": active_pos_count,
                "pending_orders": len(ord_list),
                "total_active_slots": total_slots,
                "symbol_active_slots": sym_slots,
                "max_open_positions": self.config.max_open_positions,
            },
        )

        # ---- Gate 5: Maximum Exposure (aggregate volume & open+pending risk %) ----
        existing_vol = 0.0
        existing_risk_amt = 0.0
        for item in list(pos_list) + list(ord_list):
            ivol = _f(item.get("open_volume", item.get("volume", item.get("lot", item.get("volume_current")))), 0.0)
            if ivol <= 0:
                continue
            existing_vol += ivol
            isym = str(item.get("symbol") or sym)
            ientry = _f(item.get("actual_fill_price", item.get("entry", item.get("price_open"))), 0.0)
            isl = _f(item.get("sl"), 0.0)
            ispec = (
                spec
                if (spec is not None and isym == sym)
                else self.spec_resolver.resolve(
                    isym,
                    broker_quote=(market_by_symbol or {}).get(isym),
                    allow_config_fallback=True,
                    now_epoch=now,
                )
            )
            ivpu = ispec.value_per_unit_move if ispec is not None else (spec.value_per_unit_move if spec else 1.0)
            if ientry > 0 and isl > 0:
                idist = abs(ientry - isl)
            elif ientry > 0:
                idist = ientry * 0.02  # conservative synthetic stop for unstopped exposure
            else:
                idist = 0.0
            existing_risk_amt += ivol * idist * ivpu

        eval_vol_for_exp = candidate_volume if candidate_volume > 0 else (_f(request.volume, spec.volume_min if spec else 0.01))
        proj_total_vol = round(existing_vol + eval_vol_for_exp, 8)
        proj_total_risk_amt = round(existing_risk_amt + candidate_risk_amount, 4)
        proj_total_risk_pct = round((proj_total_risk_amt / equity) * 100.0, 4) if equity > 0 else 999.0
        g5_ok = (
            proj_total_vol <= self.config.max_total_volume + 1e-9
            and proj_total_risk_pct <= self.config.max_total_exposure_risk_pct + 1e-9
        )
        record_gate(
            5,
            "max_exposure",
            g5_ok,
            ["max_exposure"],
            (
                f"projected_volume={proj_total_vol:.4f}/{self.config.max_total_volume:.4f} "
                f"projected_risk_pct={proj_total_risk_pct:.3f}%/{self.config.max_total_exposure_risk_pct:.3f}%"
            ),
            {
                "existing_volume": round(existing_vol, 8),
                "projected_total_volume": proj_total_vol,
                "max_total_volume": self.config.max_total_volume,
                "existing_risk_amount": round(existing_risk_amt, 4),
                "projected_total_risk_pct": proj_total_risk_pct,
                "max_total_exposure_risk_pct": self.config.max_total_exposure_risk_pct,
            },
        )

        # ---- Gate 6: Maximum Spread ----
        sym_max_spread = _f(
            self.config.max_spread_points_by_symbol.get(sym),
            self.config.max_spread_points,
        )
        if bid > 0 and ask >= bid and spec is not None and spec.point > 0:
            current_spread_pts = round((ask - bid) / spec.point, 2)
            quotes_valid = True
        elif spec is not None and isinstance(md, dict) and md.get("spread_points") is not None and bid > 0 and ask > 0:
            current_spread_pts = round(_f(md.get("spread_points")), 2)
            quotes_valid = ask >= bid
        else:
            current_spread_pts = spec.spread_points if spec is not None else 999999.0
            quotes_valid = bid > 0 and ask >= bid
        g6_ok = quotes_valid and current_spread_pts <= sym_max_spread + 1e-9
        record_gate(
            6,
            "max_spread",
            g6_ok,
            ["max_spread"],
            f"spread_points={current_spread_pts:.1f} limit={sym_max_spread:.1f} quotes_valid={quotes_valid}",
            {
                "spread_points": current_spread_pts,
                "max_spread_points": sym_max_spread,
                "bid": bid,
                "ask": ask,
            },
        )

        # ---- Gate 7: Slippage Protection ----
        drift_pts = 0.0
        g7_ok = True
        g7_detail = "pending_order_price_locked"
        if order_type in MARKET_ORDER_TYPES:
            live_px = ask if side == "BUY" else bid
            ref_px = (
                _f(request.expected_price)
                if (request.expected_price is not None and _f(request.expected_price) > 0)
                else _f(request.entry, 0.0)
            )
            if ref_px > 0 and live_px > 0 and spec is not None and spec.point > 0:
                drift_pts = round(abs(live_px - ref_px) / spec.point, 2)
                if drift_pts > self.config.max_slippage_points + 1e-9:
                    g7_ok = False
            g7_detail = f"drift_points={drift_pts:.1f} limit={self.config.max_slippage_points:.1f}"
        if request.max_deviation_points is not None and _f(request.max_deviation_points) > self.config.max_slippage_points + 1e-9:
            g7_ok = False
            g7_detail += f"; requested_deviation={request.max_deviation_points}>{self.config.max_slippage_points}"
        record_gate(
            7,
            "slippage_protection",
            g7_ok,
            ["slippage_exceeded"],
            g7_detail,
            {
                "drift_points": drift_pts,
                "max_slippage_points": self.config.max_slippage_points,
                "requested_deviation_points": request.max_deviation_points,
            },
        )

        # ---- Gate 8: Margin Protection ----
        leverage = max(1.0, _f(acct.get("leverage"), self.config.default_leverage))
        margin_vol = candidate_volume if candidate_volume > 0 else (_f(request.volume, spec.volume_min if spec else 0.01))
        if request.estimated_margin is not None and _f(request.estimated_margin, -1.0) >= 0:
            required_margin = round(_f(request.estimated_margin), 4)
        elif spec is not None and resolved_entry > 0 and margin_vol > 0:
            required_margin = round((margin_vol * spec.contract_size * resolved_entry) / leverage, 4)
        else:
            required_margin = 0.0

        used_margin = max(0.0, _f(acct.get("margin", acct.get("used_margin")), 0.0))
        free_margin = _f(acct.get("margin_free", acct.get("free_margin")), equity - used_margin)
        max_usable_free_margin = free_margin * (self.config.max_free_margin_utilization_pct / 100.0)
        post_used_margin = used_margin + required_margin
        post_margin_level_pct = (
            round((equity / post_used_margin) * 100.0, 2) if post_used_margin > 0 else 999999.0
        )
        g8_ok = (
            equity > 0
            and free_margin > 0
            and required_margin <= max_usable_free_margin + 1e-9
            and post_margin_level_pct >= self.config.min_margin_level_pct - 1e-9
        )
        record_gate(
            8,
            "margin_protection",
            g8_ok,
            ["insufficient_margin"],
            (
                f"required_margin={required_margin:.2f} usable_free={max_usable_free_margin:.2f} "
                f"post_margin_level={post_margin_level_pct:.1f}% min={self.config.min_margin_level_pct:.1f}%"
            ),
            {
                "required_margin": required_margin,
                "free_margin": round(free_margin, 4),
                "used_margin": round(used_margin, 4),
                "post_margin_level_pct": post_margin_level_pct,
                "min_margin_level_pct": self.config.min_margin_level_pct,
            },
        )

        # ---- Gate 9: Duplicate Order Protection ----
        idem_key = str(request.idempotency_key or "").strip()
        explicit_bar_ts = request.bar_timestamp is not None
        bar_ts = request.bar_timestamp
        if bar_ts is None and isinstance(md, dict):
            bars = md.get("bars")
            if isinstance(bars, list) and len(bars) >= 2 and isinstance(bars[-1], dict):
                bar_ts = _i(bars[-1].get("t"), 0) or None
                explicit_bar_ts = True

        dup_reasons: List[str] = []
        with self._lock:
            if idem_key and idem_key in self._seen_idempotency_keys:
                dup_reasons.append(f"seen_idempotency_key({idem_key})")
        if ledger is not None:
            if idem_key:
                existing_idem = ledger.get_by_idempotency_key(idem_key)
                if existing_idem is not None and (
                    not exclude_order_id or existing_idem.order_id != exclude_order_id
                ):
                    dup_reasons.append(f"ledger_idempotency_key({idem_key})")
            for tr in ledger.all_trades():
                if exclude_order_id and tr.order_id == exclude_order_id:
                    continue
                if tr.execution_status in (
                    TradeStatus.RISK_REJECTED,
                    TradeStatus.ORDER_REJECTED,
                    TradeStatus.ORDER_CANCELLED,
                ):
                    continue
                if request.decision_id and tr.decision_id == request.decision_id:
                    dup_reasons.append(f"duplicate_decision_id({request.decision_id})")
                    break
                if (
                    bar_ts is not None
                    and tr.symbol == sym
                    and tr.side == side
                    and tr.bar_timestamp == bar_ts
                    and (explicit_bar_ts or tr.execution_status != TradeStatus.POSITION_CLOSED)
                ):
                    dup_reasons.append(f"same_symbol_side_bar({sym},{side},{bar_ts})")
                    break
                if (
                    tr.symbol == sym
                    and tr.side == side
                    and tr.execution_status == TradeStatus.ORDER_SUBMITTED
                ):
                    dup_reasons.append(f"in_flight_order_submitted({tr.order_id})")
                    break

        g9_ok = len(dup_reasons) == 0
        record_gate(
            9,
            "duplicate_order_protection",
            g9_ok,
            ["duplicate_order"],
            "; ".join(dup_reasons) if dup_reasons else "unique_order_verified",
            {
                "idempotency_key": idem_key,
                "decision_id": request.decision_id,
                "bar_timestamp": bar_ts,
                "duplicates_found": dup_reasons,
            },
        )

        ordered_gates = [gates_by_num[i] for i in range(1, 12)]
        approved = len(block_reasons) == 0
        return RiskEvaluationResult(
            approved=approved,
            block_reasons=block_reasons,
            approved_volume=candidate_volume if approved else 0.0,
            resolved_entry=resolved_entry,
            sl=sl,
            tp=tp,
            risk_amount=candidate_risk_amount if approved else 0.0,
            risk_pct=candidate_risk_pct if approved else 0.0,
            rr=round(rr, 4),
            required_margin=required_margin if approved else 0.0,
            symbol_spec=spec,
            gates=ordered_gates,
        )
