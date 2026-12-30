"""AgentChartController, AgentViewportState, and AgentActivityFeed for SuperChart AGI.

Stdlib only. Gives the AGI Agent Core a native programmatic API to operate
directly on the SuperChart (switching symbols/timeframes, zooming/panning,
drawing lines/trendlines/zones, marking SMC patterns and Entry/SL/TP plans,
reconciling market structure, and moving the AI Cursor) while emitting a
concise, bounded visual activity stream for human Only View observers.
"""
from __future__ import annotations

import copy
import json
import os
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import smc_detectors, structure
from .chart_registry import (
    TERMINAL_STATES,
    ChartObjectRegistry,
    _atomic_write_json,
    _iso,
    _opt_float,
    normalize_bias,
)
from .market import TF_SECONDS

ACTIVITY_TYPES: Tuple[str, ...] = (
    "OBSERVING_ZONE",
    "SWITCHING_TIMEFRAME",
    "ZOOMING_REGION",
    "LIQUIDITY_SWEEP_DETECTED",
    "MARKING_FVG",
    "MARKING_ORDER_BLOCK",
    "CALCULATING_ENTRY",
    "SUBMITTING_ORDER",
    "ORDER_FILLED",
    "ORDER_REJECTED",
    "MODIFYING_SL_TP",
    "CLOSING_POSITION",
    "BIAS_CHANGED",
    "LOOP_STAGE",
    # Event vocabulary (pen.dev-style): object drawn / updated / removed; any order event maps to a type above.
    "OBJECT_DRAWN",
    "OBJECT_UPDATED",
    "OBJECT_REMOVED",
    # Broker-side LIVE AUTO order lifecycle (real MT5 orders of the Agent's own magic).
    "LIVE_REJECTED",
    "ORDER_CLOSED",
    "ANALYSIS_FOCUS",
)

# Object kinds the SMC/MTF detectors re-derive on every analysis pass; anything active of these
# kinds that the latest pass no longer shows is expired by the registry.
ANALYSIS_KINDS: Tuple[str, ...] = (
    "bos_choch", "fvg", "order_block", "liquidity_zone", "liquidity_sweep", "support_resistance",
)
WATCHED_KINDS: Tuple[str, ...] = ("order_block", "fvg", "support_resistance", "liquidity_zone")
WATCHED_ZONE_LIMIT = 3
WATCH_KEY_PREFIX = "watch:"
BIAS_KEY = "bias:current"
_AGENT_SOURCE = {"agent_id": "agi_core", "strategy_id": "smc_mtf", "origin": "agent_controller"}


def _compact_label(text: str, max_len: int = 110) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1] + "…"


class AgentViewportState:
    """Thread-safe, persistent viewport and AI cursor state for the SuperChart."""

    def __init__(self, state_dir: str, default_symbol: str = "XAUUSDc",
                 default_timeframe: str = "M5", filename: str = "chart_viewport.json",
                 clock: Callable[[], float] = time.time):
        self.state_dir = state_dir
        self.path = os.path.join(state_dir, filename)
        self.clock = clock
        self._lock = threading.RLock()
        now_iso = _iso(self.clock())
        self._state: Dict[str, Any] = {
            "symbol": str(default_symbol or "XAUUSDc").strip(),
            "timeframe": str(default_timeframe or "M5").strip().upper(),
            "visible_from_t": None,
            "visible_to_t": None,
            "focus_price_low": None,
            "focus_price_high": None,
            "bias": "NEUTRAL",
            "ai_cursor": {
                "t": None,
                "price": None,
                "action": "OBSERVING_ZONE",
                "label": "Ready",
                "symbol": str(default_symbol or "XAUUSDc").strip(),
                "timeframe": str(default_timeframe or "M5").strip().upper(),
                "stage": None,
                "confidence": None,
                "updated_at": now_iso,
            },
            "updated_at": now_iso,
        }
        os.makedirs(self.state_dir, exist_ok=True)
        self.reload()

    def reload(self) -> None:
        with self._lock:
            if not os.path.isfile(self.path):
                return
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, ValueError):
                return
            if not isinstance(raw, dict):
                return
            if raw.get("symbol"):
                self._state["symbol"] = str(raw["symbol"]).strip()
            if raw.get("timeframe"):
                self._state["timeframe"] = str(raw["timeframe"]).strip().upper()
            for k in ("visible_from_t", "visible_to_t", "focus_price_low", "focus_price_high"):
                try:
                    self._state[k] = _opt_float(raw.get(k))
                except ValueError:
                    self._state[k] = None
            try:
                self._state["bias"] = normalize_bias(raw.get("bias"))
            except ValueError:
                self._state["bias"] = "NEUTRAL"
            cur = raw.get("ai_cursor")
            if isinstance(cur, dict):
                try:
                    ct = _opt_float(cur.get("t"))
                except ValueError:
                    ct = None
                try:
                    cp = _opt_float(cur.get("price"))
                except ValueError:
                    cp = None
                try:
                    conf = _opt_float(cur.get("confidence"))
                except ValueError:
                    conf = None
                self._state["ai_cursor"] = {
                    "t": ct,
                    "price": cp,
                    "action": str(cur.get("action") or "OBSERVING_ZONE"),
                    "label": _compact_label(str(cur.get("label") or "")),
                    "symbol": str(cur.get("symbol") or self._state["symbol"]).strip(),
                    "timeframe": str(cur.get("timeframe") or self._state["timeframe"]).strip().upper(),
                    "stage": str(cur.get("stage") or "").strip().upper() or None,
                    "confidence": conf,
                    "updated_at": str(cur.get("updated_at") or self._state["updated_at"]),
                }
            if raw.get("updated_at"):
                self._state["updated_at"] = str(raw["updated_at"])

    def _save_locked(self) -> None:
        try:
            _atomic_write_json(self.path, self._state)
        except OSError:
            pass

    @property
    def symbol(self) -> str:
        with self._lock:
            return str(self._state["symbol"])

    @property
    def timeframe(self) -> str:
        with self._lock:
            return str(self._state["timeframe"])

    @property
    def bias(self) -> str:
        with self._lock:
            return str(self._state["bias"])

    def update(self, *, symbol: Optional[str] = None, timeframe: Optional[str] = None,
               visible_from_t: Any = ..., visible_to_t: Any = ...,
               focus_price_low: Any = ..., focus_price_high: Any = ...,
               bias: Optional[str] = None,
               cursor_t: Any = ..., cursor_price: Any = ...,
               cursor_action: Optional[str] = None,
               cursor_label: Optional[str] = None,
               cursor_stage: Any = ...,
               cursor_confidence: Any = ...) -> Dict[str, Any]:
        now_iso = _iso(self.clock())
        with self._lock:
            if symbol is not None:
                self._state["symbol"] = str(symbol).strip()
            if timeframe is not None:
                self._state["timeframe"] = str(timeframe).strip().upper()
            if visible_from_t is not ...:
                self._state["visible_from_t"] = _opt_float(visible_from_t)
            if visible_to_t is not ...:
                self._state["visible_to_t"] = _opt_float(visible_to_t)
            if focus_price_low is not ...:
                self._state["focus_price_low"] = _opt_float(focus_price_low)
            if focus_price_high is not ...:
                self._state["focus_price_high"] = _opt_float(focus_price_high)
            if bias is not None:
                self._state["bias"] = normalize_bias(bias)

            cur = dict(self._state["ai_cursor"])
            cursor_touched = False
            if cursor_t is not ...:
                cur["t"] = _opt_float(cursor_t)
                cursor_touched = True
            if cursor_price is not ...:
                cur["price"] = _opt_float(cursor_price)
                cursor_touched = True
            if cursor_action is not None:
                cur["action"] = str(cursor_action)
                cursor_touched = True
            if cursor_label is not None:
                cur["label"] = _compact_label(cursor_label)
                cursor_touched = True
            if cursor_stage is not ...:
                cur["stage"] = str(cursor_stage or "").strip().upper() or None
                cursor_touched = True
            if cursor_confidence is not ...:
                cur["confidence"] = _opt_float(cursor_confidence)
                cursor_touched = True
            if cursor_touched:
                cur["symbol"] = str(self._state["symbol"])
                cur["timeframe"] = str(self._state["timeframe"])
                cur["updated_at"] = now_iso
            self._state["ai_cursor"] = cur
            self._state["updated_at"] = now_iso
            self._save_locked()
            return copy.deepcopy(self._state)

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._state)


class AgentActivityFeed:
    """Bounded, persistent feed of concise visual events emitted by the Agent."""

    def __init__(self, state_dir: str, filename: str = "chart_activity.json",
                 max_events: int = 200, clock: Callable[[], float] = time.time):
        self.state_dir = state_dir
        self.path = os.path.join(state_dir, filename)
        self.max_events = max(20, int(max_events))
        self.clock = clock
        self._lock = threading.RLock()
        self._seq: int = 0
        self._events: List[Dict[str, Any]] = []
        self._cursor_provider: Optional[Callable[[], Dict[str, Any]]] = None
        self._on_emit: Optional[Callable[[Dict[str, Any]], None]] = None
        os.makedirs(self.state_dir, exist_ok=True)
        self.reload()

    def set_cursor_provider(self, provider: Optional[Callable[[], Dict[str, Any]]]) -> None:
        """The AI cursor snapshot to attach to every event emitted from now on (feed replay)."""
        with self._lock:
            self._cursor_provider = provider

    def reload(self) -> None:
        with self._lock:
            self._events.clear()
            self._seq = 0
            if not os.path.isfile(self.path):
                return
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, ValueError):
                return
            if not isinstance(raw, dict):
                return
            events = raw.get("events")
            if isinstance(events, list):
                for item in events:
                    if not isinstance(item, dict) or item.get("type") not in ACTIVITY_TYPES:
                        continue
                    try:
                        seq = int(item.get("seq") or 0)
                    except (TypeError, ValueError):
                        continue
                    if seq <= 0:
                        continue
                    self._events.append(item)
                    if seq > self._seq:
                        self._seq = seq
                self._events = self._events[-self.max_events:]
            try:
                saved_seq = int(raw.get("last_seq") or 0)
                if saved_seq > self._seq:
                    self._seq = saved_seq
            except (TypeError, ValueError):
                pass

    def _save_locked(self) -> None:
        payload = {
            "schema_version": 1,
            "last_seq": self._seq,
            "updated_at": _iso(self.clock()),
            "events": self._events,
        }
        try:
            _atomic_write_json(self.path, payload)
        except OSError:
            pass

    def emit(self, event_type: str, symbol: str, timeframe: str, label: str, *,
             price: Optional[float] = None, t: Optional[float] = None,
             object_id: Optional[str] = None, bias: Optional[str] = None,
             meta: Optional[Dict[str, Any]] = None,
             stage: Optional[str] = None, outcome: Optional[str] = None,
             cycle_id: Optional[str] = None) -> Dict[str, Any]:
        etype = str(event_type or "").strip().upper()
        if etype not in ACTIVITY_TYPES:
            raise ValueError(f"invalid activity event type: {event_type!r} (expected one of {ACTIVITY_TYPES})")
        now_ts = float(self.clock())
        with self._lock:
            self._seq += 1
            ev: Dict[str, Any] = {
                "seq": self._seq,
                "id": f"act_{self._seq}_{uuid.uuid4().hex[:6]}",
                "type": etype,
                "symbol": str(symbol or "").strip(),
                "timeframe": str(timeframe or "").strip().upper(),
                "label": _compact_label(label),
                "price": _opt_float(price) if price is not None else None,
                "t": _opt_float(t) if t is not None else None,
                "object_id": str(object_id) if object_id else None,
                "bias": normalize_bias(bias) if bias is not None else None,
                "meta": copy.deepcopy(meta) if isinstance(meta, dict) else {},
                "created_at": _iso(now_ts),
            }
            if stage is not None:
                ev["stage"] = str(stage).strip().upper()
                ev["outcome"] = str(outcome or "").strip().lower()
                ev["cycle_id"] = str(cycle_id) if cycle_id else None
            if self._cursor_provider is not None:
                try:
                    cur = self._cursor_provider()
                    if isinstance(cur, dict):
                        ev["cursor"] = cur
                except Exception:  # noqa: BLE001
                    pass
            self._events.append(ev)
            if len(self._events) > self.max_events:
                self._events = self._events[-self.max_events:]
            self._save_locked()
            hook = self._on_emit
            out = copy.deepcopy(ev)
        if callable(hook):
            try:
                hook(out)
            except Exception:  # noqa: BLE001
                pass
        return out

    def list_events(self, limit: int = 50, since_seq: Optional[int] = None,
                    symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        lim = max(1, min(int(limit or 50), self.max_events))
        min_seq = int(since_seq) if since_seq is not None else 0
        sym_f = str(symbol).strip() if symbol else None
        with self._lock:
            rows = [
                copy.deepcopy(e)
                for e in self._events
                if e["seq"] > min_seq and (not sym_f or e["symbol"] == sym_f)
            ]
            return rows[-lim:]

    def latest(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._events[-1]) if self._events else None

    def latest_seq(self) -> int:
        with self._lock:
            return int(self._seq)


class AgentChartController:
    """Programmatic SuperChart controller exclusively operated by the AGI Agent Core."""

    def __init__(self, registry: ChartObjectRegistry, state_dir: str,
                 default_symbol: str = "XAUUSDc", default_timeframe: str = "M5",
                 valid_symbols: Optional[Sequence[str]] = None,
                 valid_timeframes: Optional[Sequence[str]] = None,
                 viewport: Optional[AgentViewportState] = None,
                 activity: Optional[AgentActivityFeed] = None,
                 clock: Callable[[], float] = time.time,
                 on_viewport_change: Optional[Callable[[str, str], None]] = None):
        self.registry = registry
        self.state_dir = state_dir
        self.clock = clock
        self._valid_symbols = set(valid_symbols) if valid_symbols else None
        self._valid_timeframes = {str(tf).upper() for tf in valid_timeframes} if valid_timeframes else set(TF_SECONDS.keys())
        self.viewport = viewport if viewport is not None else AgentViewportState(
            state_dir, default_symbol=default_symbol, default_timeframe=default_timeframe, clock=clock,
        )
        self.activity = activity if activity is not None else AgentActivityFeed(state_dir, clock=clock)
        if activity is None:
            self.activity.set_cursor_provider(lambda: self.viewport.to_dict()["ai_cursor"])
        self._on_viewport_change = on_viewport_change
        self._lock = threading.RLock()

    def reload(self) -> None:
        with self._lock:
            self.registry.reload()
            self.viewport.reload()
            self.activity.reload()

    def _resolve_sym_tf(self, symbol: Optional[str] = None,
                        timeframe: Optional[str] = None) -> Tuple[str, str]:
        sym = str(symbol or self.viewport.symbol).strip()
        tf = str(timeframe or self.viewport.timeframe).strip().upper()
        if not sym:
            raise ValueError("symbol is required")
        if self._valid_symbols is not None and sym not in self._valid_symbols:
            raise ValueError(f"unknown symbol: {sym}")
        if self._valid_timeframes and tf not in self._valid_timeframes:
            raise ValueError(f"unknown timeframe: {tf}")
        return sym, tf

    # ------------------------------------------------------ loop stage events
    def emit_stage(self, cycle_id: str, stage: str, outcome: str, symbol: Optional[str] = None,
                   timeframe: Optional[str] = None, label: str = "",
                   meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Publish one machine-readable Agent-loop stage outcome."""
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        with self._lock:
            return self.activity.emit(
                "LOOP_STAGE", sym, tf, label or f"{stage}: {outcome}",
                meta=meta, stage=stage, outcome=outcome, cycle_id=cycle_id,
            )

    # ------------------------------------------------- viewport & navigation
    def _stamp_object_event(self, ev: Optional[Dict[str, Any]], meta: Optional[Dict[str, Any]] = None) -> None:
        """Promote an already-emitted event to its pen.dev-style object event (same frame, no extra seq).

        ``emit`` returns a copy, so the feed's stored frame is located by seq and stamped in place
        (and re-persisted). The original action type is kept in ``meta.action_type`` so replay can
        still tell a drawn object apart from a focus move; the stored + served event carries
        OBJECT_DRAWN / OBJECT_UPDATED / OBJECT_REMOVED as its ``type``.
        """
        if not isinstance(ev, dict):
            return
        with self.activity._lock:
            seq = ev.get("seq")
            target = next((e for e in reversed(self.activity._events) if e.get("seq") == seq), None) or ev
            m = target.get("meta")
            if not isinstance(m, dict):
                m = {}
                target["meta"] = m
            wanted = ""
            if isinstance(meta, dict):
                wanted = str(meta.get("object_event") or "").strip().upper()
                for k, v in meta.items():
                    m.setdefault(k, v)
            original = str(target.get("type") or "")
            promoted = (wanted in ("OBJECT_DRAWN", "OBJECT_UPDATED", "OBJECT_REMOVED")
                        and original not in ("MODIFYING_SL_TP", "CLOSING_POSITION", "ORDER_FILLED",
                                             "ORDER_REJECTED", "SUBMITTING_ORDER", "CALCULATING_ENTRY"))
            if promoted:
                m.setdefault("action_type", original)
                m["object_event"] = wanted
                target["type"] = wanted
            else:
                m["object_event"] = original
            try:
                self.activity._save_locked()
            except Exception:  # noqa: BLE001
                pass
            ev.clear()
            ev.update(copy.deepcopy(target))

    def _emit_object_event(self, event_type: str, obj: Dict[str, Any], *,
                           meta: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """Pen.dev-style object event (OBJECT_DRAWN / OBJECT_UPDATED / OBJECT_REMOVED) for one registry object."""
        coords = obj.get("coords") or {}
        px = coords.get("price")
        ct = coords.get("t0") if coords.get("t0") is not None else coords.get("t1")
        m = {"kind": obj["kind"], "object_state": obj.get("state")}
        if isinstance(meta, dict):
            m.update(meta)
        ev = self.activity.emit(
            event_type, obj["symbol"], obj["timeframe"], obj.get("label") or obj["kind"],
            price=px, t=ct, object_id=obj.get("id"), bias=obj.get("bias"), meta=m,
        )
        return ev

    def set_symbol(self, symbol: str, timeframe: Optional[str] = None, *,
                   price: Optional[float] = None, t: Optional[float] = None,
                   label: str = "") -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        prev_sym = self.viewport.symbol
        prev_tf = self.viewport.timeframe
        msg = label or f"Observing {sym} ({tf})"
        with self._lock:
            reset_bounds = sym != prev_sym
            state = self.viewport.update(
                symbol=sym,
                timeframe=tf,
                visible_from_t=None if reset_bounds else ...,
                visible_to_t=None if reset_bounds else ...,
                focus_price_low=None if reset_bounds else ...,
                focus_price_high=None if reset_bounds else ...,
                cursor_t=t if t is not None else (None if reset_bounds else ...),
                cursor_price=price if price is not None else (None if reset_bounds else ...),
                cursor_action="OBSERVING_ZONE",
                cursor_label=msg,
                cursor_stage="OBSERVE",
            )
            if tf != prev_tf:
                self.activity.emit("SWITCHING_TIMEFRAME", sym, tf, f"Timeframe {prev_tf} → {tf} ({sym})",
                                   price=price, t=t, meta={"previous_timeframe": prev_tf})
            self.activity.emit("OBSERVING_ZONE", sym, tf, msg, price=price, t=t,
                               meta={"previous_symbol": prev_sym})
        if self._on_viewport_change is not None:
            try:
                self._on_viewport_change(sym, tf)
            except Exception:  # noqa: BLE001
                pass
        return state

    def set_timeframe(self, timeframe: str, symbol: Optional[str] = None, *,
                      price: Optional[float] = None, t: Optional[float] = None,
                      label: str = "") -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        prev_tf = self.viewport.timeframe
        msg = label or f"Timeframe {prev_tf} → {tf}"
        with self._lock:
            state = self.viewport.update(
                symbol=sym,
                timeframe=tf,
                cursor_t=t if t is not None else ...,
                cursor_price=price if price is not None else ...,
                cursor_action="SWITCHING_TIMEFRAME",
                cursor_label=msg,
                cursor_stage="OBSERVE",
            )
            self.activity.emit("SWITCHING_TIMEFRAME", sym, tf, msg, price=price, t=t,
                               meta={"previous_timeframe": prev_tf, "timeframe": tf})
        if self._on_viewport_change is not None:
            try:
                self._on_viewport_change(sym, tf)
            except Exception:  # noqa: BLE001
                pass
        return state

    def zoom_to_range(self, visible_from_t: float, visible_to_t: float,
                      focus_price_low: Optional[float] = None,
                      focus_price_high: Optional[float] = None, *,
                      label: str = "") -> Dict[str, Any]:
        t0, t1 = float(visible_from_t), float(visible_to_t)
        if t0 > t1:
            t0, t1 = t1, t0
        p_low = _opt_float(focus_price_low)
        p_high = _opt_float(focus_price_high)
        if p_low is not None and p_high is not None and p_low > p_high:
            p_low, p_high = p_high, p_low
        mid_px = round((p_low + p_high) / 2.0, 8) if (p_low is not None and p_high is not None) else (p_high if p_high is not None else p_low)
        sym, tf = self._resolve_sym_tf()
        msg = label or f"Zoom {sym} {tf} window"
        with self._lock:
            state = self.viewport.update(
                visible_from_t=t0,
                visible_to_t=t1,
                focus_price_low=p_low if p_low is not None else ...,
                focus_price_high=p_high if p_high is not None else ...,
                cursor_t=t1,
                cursor_price=mid_px if mid_px is not None else ...,
                cursor_action="ZOOMING_REGION",
                cursor_label=msg,
                cursor_stage="OBSERVE",
            )
            self.activity.emit("ZOOMING_REGION", sym, tf, msg, price=mid_px, t=t1,
                               meta={"visible_from_t": t0, "visible_to_t": t1,
                                     "focus_price_low": p_low, "focus_price_high": p_high})
        return state

    def pan_to_price_zone(self, price_low: float, price_high: float, *,
                          t: Optional[float] = None, t0: Optional[float] = None,
                          t1: Optional[float] = None, label: str = "",
                          bias: str = "NEUTRAL", mark_focus: bool = False,
                          dedup_key: str = "focus:active") -> Dict[str, Any]:
        low, high = float(price_low), float(price_high)
        if low > high:
            low, high = high, low
        mid = round((low + high) / 2.0, 8)
        sym, tf = self._resolve_sym_tf()
        msg = label or f"Focus zone {low:g}–{high:g}"
        focus_obj: Optional[Dict[str, Any]] = None
        with self._lock:
            if mark_focus:
                focus_obj = self.registry.upsert({
                    "kind": "focus_region",
                    "symbol": sym,
                    "timeframe": tf,
                    "dedup_key": dedup_key,
                    "coords": {"t0": t0 if t0 is not None else t, "t1": t1, "p0": low, "p1": high, "price": mid},
                    "label": msg,
                    "bias": bias,
                    "probability": 0.5,
                    "state": "active",
                    "source": {"agent_id": "agi_core", "strategy_id": "smc_mtf", "origin": "agent_controller"},
                })
            state = self.viewport.update(
                focus_price_low=low,
                focus_price_high=high,
                cursor_t=t if t is not None else (t1 if t1 is not None else ...),
                cursor_price=mid,
                cursor_action="OBSERVING_ZONE",
                cursor_label=msg,
                cursor_stage="OBSERVE",
            )
            self.activity.emit("OBSERVING_ZONE", sym, tf, msg, price=mid, t=t,
                               object_id=focus_obj["id"] if focus_obj else None, bias=bias,
                               meta={"focus_price_low": low, "focus_price_high": high})
        return state

    # ---------------------------------------------- drawing & SMC annotations
    def draw_horizontal_line(self, price: float, label: str = "", *,
                             symbol: Optional[str] = None, timeframe: Optional[str] = None,
                             bias: str = "NEUTRAL", probability: float = 0.5,
                             dedup_key: Optional[str] = None,
                             t0: Optional[float] = None, t1: Optional[float] = None,
                             state: str = "active", source: Optional[Dict[str, Any]] = None,
                             expires_at: Any = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        px = float(price)
        lbl = label or f"Level {px:g}"
        dkey = dedup_key or f"hline:{px:.6f}"
        with self._lock:
            obj = self.registry.upsert({
                "kind": "horizontal_line",
                "symbol": sym,
                "timeframe": tf,
                "dedup_key": dkey,
                "coords": {"t0": t0, "t1": t1, "p0": px, "p1": px, "price": px},
                "label": lbl,
                "bias": bias,
                "probability": probability,
                "state": state,
                "source": source or {"origin": "agent_controller"},
                "expires_at": expires_at,
                "meta": meta or {},
            })
            self.viewport.update(cursor_t=t0 if t0 is not None else ..., cursor_price=px,
                                 cursor_action="OBSERVING_ZONE", cursor_label=lbl,
                                 cursor_stage="PLAN", cursor_confidence=probability)
            self._stamp_object_event(self.activity.emit("OBSERVING_ZONE", sym, tf, f"Line: {lbl}",
                               price=px, t=t0, object_id=obj["id"], bias=obj["bias"]),
                               {"object_event": "OBJECT_DRAWN", "kind": obj["kind"], "via": "draw_horizontal_line"})
            return obj

    def draw_trendline(self, t0: float, p0: float, t1: float, p1: float,
                       label: str = "", *,
                       symbol: Optional[str] = None, timeframe: Optional[str] = None,
                       bias: Optional[str] = None, probability: float = 0.55,
                       dedup_key: Optional[str] = None, state: str = "active",
                       source: Optional[Dict[str, Any]] = None,
                       expires_at: Any = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        ft0, fp0, ft1, fp1 = float(t0), float(p0), float(t1), float(p1)
        resolved_bias = bias if bias is not None else ("BULLISH" if fp1 > fp0 else ("BEARISH" if fp1 < fp0 else "NEUTRAL"))
        lbl = label or f"Trendline {fp0:g} → {fp1:g}"
        dkey = dedup_key or f"tline:{int(ft0)}:{int(ft1)}"
        with self._lock:
            obj = self.registry.upsert({
                "kind": "trendline",
                "symbol": sym,
                "timeframe": tf,
                "dedup_key": dkey,
                "coords": {"t0": ft0, "t1": ft1, "p0": fp0, "p1": fp1, "price": fp1},
                "label": lbl,
                "bias": resolved_bias,
                "probability": probability,
                "state": state,
                "source": source or {"origin": "agent_controller"},
                "expires_at": expires_at,
                "meta": meta or {},
            })
            self.viewport.update(cursor_t=ft1, cursor_price=fp1,
                                 cursor_action="OBSERVING_ZONE", cursor_label=lbl,
                                 cursor_stage="PLAN", cursor_confidence=probability)
            self._stamp_object_event(self.activity.emit("OBSERVING_ZONE", sym, tf, lbl,
                               price=fp1, t=ft1, object_id=obj["id"], bias=obj["bias"]),
                               {"object_event": "OBJECT_DRAWN", "kind": obj["kind"], "via": "draw_trendline"})
            return obj

    def draw_price_zone(self, price_low: float, price_high: float, label: str = "", *,
                        symbol: Optional[str] = None, timeframe: Optional[str] = None,
                        t0: Optional[float] = None, t1: Optional[float] = None,
                        bias: str = "NEUTRAL", probability: float = 0.6,
                        dedup_key: Optional[str] = None, kind: str = "price_zone",
                        state: str = "active", source: Optional[Dict[str, Any]] = None,
                        expires_at: Any = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        low, high = float(price_low), float(price_high)
        if low > high:
            low, high = high, low
        mid = round((low + high) / 2.0, 8)
        if kind not in ("price_zone", "support_resistance", "focus_region"):
            raise ValueError(f"draw_price_zone kind must be a zone kind, got {kind!r}")
        lbl = label or f"Zone {low:g}–{high:g}"
        dkey = dedup_key or f"{kind}:{low:.4f}:{high:.4f}"
        m = dict(meta or {})
        if t0 is not None and "formed_at_t" not in m:
            m["formed_at_t"] = float(t0)
        with self._lock:
            obj = self.registry.upsert({
                "kind": kind,
                "symbol": sym,
                "timeframe": tf,
                "dedup_key": dkey,
                "coords": {"t0": t0, "t1": t1, "p0": low, "p1": high, "price": mid},
                "label": lbl,
                "bias": bias,
                "probability": probability,
                "state": state,
                "source": source or {"origin": "agent_controller"},
                "expires_at": expires_at,
                "meta": m,
            })
            self.viewport.update(focus_price_low=low, focus_price_high=high,
                                 cursor_t=t0 if t0 is not None else ..., cursor_price=mid,
                                 cursor_action="OBSERVING_ZONE", cursor_label=lbl,
                                 cursor_stage="PLAN", cursor_confidence=probability)
            self._stamp_object_event(self.activity.emit("OBSERVING_ZONE", sym, tf, lbl,
                               price=mid, t=t0, object_id=obj["id"], bias=obj["bias"]),
                               {"object_event": "OBJECT_DRAWN", "kind": obj["kind"], "via": "draw_price_zone"})
            return obj

    def mark_fvg(self, gap_low: float, gap_high: float, bias: str = "BULLISH", *,
                 symbol: Optional[str] = None, timeframe: Optional[str] = None,
                 t0: Optional[float] = None, t1: Optional[float] = None,
                 formed_at_t: Optional[float] = None, label: str = "",
                 probability: float = 0.68, dedup_key: Optional[str] = None,
                 state: str = "active", source: Optional[Dict[str, Any]] = None,
                 expires_at: Any = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        low, high = float(gap_low), float(gap_high)
        if low > high:
            low, high = high, low
        mid = round((low + high) / 2.0, 8)
        nbias = normalize_bias(bias)
        lbl = label or f"{'Bull' if nbias == 'BULLISH' else 'Bear'} FVG {low:g}–{high:g}"
        anchor_t = formed_at_t if formed_at_t is not None else (t0 if t0 is not None else t1)
        dkey = dedup_key or f"fvg:{nbias}:{int(anchor_t) if anchor_t is not None else f'{low:.4f}:{high:.4f}'}"
        m = {"gap_low": low, "gap_high": high, "unfilled_low": low, "unfilled_high": high, "fill_pct": 0.0, **(meta or {})}
        if anchor_t is not None and "formed_at_t" not in m:
            m["formed_at_t"] = float(anchor_t)
        with self._lock:
            obj = self.registry.upsert({
                "kind": "fvg",
                "symbol": sym,
                "timeframe": tf,
                "dedup_key": dkey,
                "coords": {"t0": t0, "t1": t1, "p0": low, "p1": high, "price": mid},
                "label": lbl,
                "bias": nbias,
                "probability": probability,
                "state": state,
                "source": source or {"origin": "agent_controller"},
                "expires_at": expires_at,
                "meta": m,
            })
            self.viewport.update(focus_price_low=low, focus_price_high=high,
                                 cursor_t=anchor_t if anchor_t is not None else ..., cursor_price=mid,
                                 cursor_action="MARKING_FVG", cursor_label=lbl,
                                 cursor_stage="ANALYZE", cursor_confidence=probability)
            self._stamp_object_event(self.activity.emit("MARKING_FVG", sym, tf, lbl,
                               price=mid, t=anchor_t, object_id=obj["id"], bias=nbias),
                               {"object_event": "OBJECT_DRAWN", "kind": obj["kind"], "via": "mark_fvg"})
            return obj

    def mark_order_block(self, low: float, high: float, bias: str = "BULLISH", *,
                         symbol: Optional[str] = None, timeframe: Optional[str] = None,
                         t0: Optional[float] = None, t1: Optional[float] = None,
                         formed_at_t: Optional[float] = None, label: str = "",
                         probability: float = 0.72, dedup_key: Optional[str] = None,
                         state: str = "active", source: Optional[Dict[str, Any]] = None,
                         expires_at: Any = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        lo, hi = float(low), float(high)
        if lo > hi:
            lo, hi = hi, lo
        mid = round((lo + hi) / 2.0, 8)
        nbias = normalize_bias(bias)
        lbl = label or f"{'Bull' if nbias == 'BULLISH' else 'Bear'} OB {lo:g}–{hi:g}"
        anchor_t = formed_at_t if formed_at_t is not None else (t0 if t0 is not None else t1)
        dkey = dedup_key or f"ob:{nbias}:{int(anchor_t) if anchor_t is not None else f'{lo:.4f}:{hi:.4f}'}"
        m = dict(meta or {})
        if anchor_t is not None and "formed_at_t" not in m:
            m["formed_at_t"] = float(anchor_t)
        with self._lock:
            obj = self.registry.upsert({
                "kind": "order_block",
                "symbol": sym,
                "timeframe": tf,
                "dedup_key": dkey,
                "coords": {"t0": t0, "t1": t1, "p0": lo, "p1": hi, "price": mid},
                "label": lbl,
                "bias": nbias,
                "probability": probability,
                "state": state,
                "source": source or {"origin": "agent_controller"},
                "expires_at": expires_at,
                "meta": m,
            })
            self.viewport.update(focus_price_low=lo, focus_price_high=hi,
                                 cursor_t=anchor_t if anchor_t is not None else ..., cursor_price=mid,
                                 cursor_action="MARKING_ORDER_BLOCK", cursor_label=lbl,
                                 cursor_stage="ANALYZE", cursor_confidence=probability)
            self._stamp_object_event(self.activity.emit("MARKING_ORDER_BLOCK", sym, tf, lbl,
                               price=mid, t=anchor_t, object_id=obj["id"], bias=nbias),
                               {"object_event": "OBJECT_DRAWN", "kind": obj["kind"], "via": "mark_order_block"})
            return obj

    def mark_liquidity_zone(self, low: float, high: Optional[float] = None, *,
                            pool_kind: str = "EQH", pool_side: Optional[str] = None,
                            bias: str = "NEUTRAL", symbol: Optional[str] = None,
                            timeframe: Optional[str] = None,
                            t0: Optional[float] = None, t1: Optional[float] = None,
                            formed_at_t: Optional[float] = None, label: str = "",
                            probability: float = 0.65, dedup_key: Optional[str] = None,
                            state: str = "active", source: Optional[Dict[str, Any]] = None,
                            expires_at: Any = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        lo = float(low)
        hi = float(high) if high is not None else lo
        if lo > hi:
            lo, hi = hi, lo
        mid = round((lo + hi) / 2.0, 8)
        pk = str(pool_kind or "LIQUIDITY").strip().upper()
        ps = str(pool_side or ("BSL" if pk in ("EQH", "SESSION_HIGH", "BSL") else ("SSL" if pk in ("EQL", "SESSION_LOW", "SSL") else ""))).upper()
        lbl = label or f"{pk} ({ps or 'LIQ'}) {mid:g}"
        anchor_t = formed_at_t if formed_at_t is not None else (t0 if t0 is not None else t1)
        dkey = dedup_key or f"liq:{pk}:{int(anchor_t) if anchor_t is not None else f'{mid:.4f}'}"
        m = {"pool_kind": pk, "pool_side": ps, **(meta or {})}
        if anchor_t is not None and "formed_at_t" not in m:
            m["formed_at_t"] = float(anchor_t)
        with self._lock:
            obj = self.registry.upsert({
                "kind": "liquidity_zone",
                "symbol": sym,
                "timeframe": tf,
                "dedup_key": dkey,
                "coords": {"t0": t0, "t1": t1, "p0": lo, "p1": hi, "price": mid},
                "label": lbl,
                "bias": bias,
                "probability": probability,
                "state": state,
                "source": source or {"origin": "agent_controller"},
                "expires_at": expires_at,
                "meta": m,
            })
            self.viewport.update(focus_price_low=lo, focus_price_high=hi,
                                 cursor_t=anchor_t if anchor_t is not None else ..., cursor_price=mid,
                                 cursor_action="OBSERVING_ZONE", cursor_label=lbl)
            self.activity.emit("OBSERVING_ZONE", sym, tf, f"Liquidity: {lbl}",
                               price=mid, t=anchor_t, object_id=obj["id"], bias=obj["bias"],
                               meta={"pool_kind": pk, "pool_side": ps})
            self._stamp_object_event(self.activity.latest(), {"object_event": "OBJECT_DRAWN", "kind": obj["kind"],
                                                              "via": "mark_liquidity_zone"})
            return obj

    def mark_entry_sl_tp(self, side: str, entry: float, sl: float, tp: float,
                         position_size: float, *, rr: Optional[float] = None,
                         symbol: Optional[str] = None, timeframe: Optional[str] = None,
                         t0: Optional[float] = None, t1: Optional[float] = None,
                         label: str = "", probability: float = 0.75,
                         dedup_key: Optional[str] = None, state: str = "active",
                         source: Optional[Dict[str, Any]] = None,
                         expires_at: Any = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        side_u = str(side or "").strip().upper()
        if side_u == "LONG":
            side_u = "BUY"
        elif side_u == "SHORT":
            side_u = "SELL"
        if side_u not in ("BUY", "SELL"):
            raise ValueError(f"side must be BUY or SELL, got {side!r}")

        entry_f, sl_f, tp_f, size_f = float(entry), float(sl), float(tp), float(position_size)
        if entry_f <= 0 or sl_f <= 0 or tp_f <= 0 or size_f <= 0:
            raise ValueError("entry, sl, tp, and position_size must all be > 0")
        if side_u == "BUY" and not (sl_f < entry_f < tp_f):
            raise ValueError(f"BUY requires sl < entry < tp (got sl={sl_f}, entry={entry_f}, tp={tp_f})")
        if side_u == "SELL" and not (tp_f < entry_f < sl_f):
            raise ValueError(f"SELL requires tp < entry < sl (got tp={tp_f}, entry={entry_f}, sl={sl_f})")

        risk_dist = abs(entry_f - sl_f)
        reward_dist = abs(tp_f - entry_f)
        calc_rr = round(float(rr) if (rr is not None and float(rr) > 0) else (reward_dist / risk_dist), 4)
        bias = "BULLISH" if side_u == "BUY" else "BEARISH"
        lbl = label or f"{side_u} {size_f:g} lot @ {entry_f:g} · SL {sl_f:g} · TP {tp_f:g} ({calc_rr:.2f}R)"
        dkey = dedup_key or f"entry_plan:{side_u}:{sym}:{tf}"

        plan_meta = {
            "side": side_u,
            "entry": entry_f,
            "sl": sl_f,
            "tp": tp_f,
            "position_size": size_f,
            "lot": size_f,
            "rr": calc_rr,
            "risk_distance": round(risk_dist, 8),
            "reward_distance": round(reward_dist, 8),
            "profit_zone": [min(entry_f, tp_f), max(entry_f, tp_f)],
            "loss_zone": [min(entry_f, sl_f), max(entry_f, sl_f)],
            **(meta or {}),
        }
        if t0 is not None and "formed_at_t" not in plan_meta:
            plan_meta["formed_at_t"] = float(t0)

        with self._lock:
            obj = self.registry.upsert({
                "kind": "entry_plan",
                "symbol": sym,
                "timeframe": tf,
                "dedup_key": dkey,
                "coords": {"t0": t0, "t1": t1, "p0": sl_f, "p1": tp_f, "price": entry_f},
                "label": lbl,
                "bias": bias,
                "probability": probability,
                "state": state,
                "source": source or {"origin": "agent_controller"},
                "expires_at": expires_at,
                "meta": plan_meta,
            })
            self.viewport.update(
                focus_price_low=min(sl_f, tp_f),
                focus_price_high=max(sl_f, tp_f),
                cursor_t=t0 if t0 is not None else ...,
                cursor_price=entry_f,
                cursor_action="CALCULATING_ENTRY",
                cursor_label=lbl,
                cursor_stage="PLAN",
                cursor_confidence=probability,
            )
            self._stamp_object_event(self.activity.emit("CALCULATING_ENTRY", sym, tf, lbl,
                               price=entry_f, t=t0, object_id=obj["id"], bias=bias,
                               meta={"side": side_u, "entry": entry_f, "sl": sl_f, "tp": tp_f,
                                     "position_size": size_f, "rr": calc_rr, "stage": "PLAN",
                                     "confidence": probability}),
                               {"object_event": "OBJECT_DRAWN", "kind": obj["kind"], "via": "mark_entry_sl_tp"})
            return obj

    # ------------------------------------------ object lifecycle & trade events
    def update_object(self, object_id: str, patch: Optional[Dict[str, Any]] = None,
                      *, silent: bool = False, **kwargs: Any) -> Dict[str, Any]:
        updates: Dict[str, Any] = {}
        if isinstance(patch, dict):
            updates.update(patch)
        if kwargs:
            updates.update(kwargs)
        with self._lock:
            existing = self.registry.get(object_id)
            if existing is None:
                raise KeyError(f"chart object not found: {object_id}")

            # Keep entry_plan meta and coords synchronized when sl/tp/entry/position_size change
            if existing["kind"] == "entry_plan":
                emeta = dict(existing.get("meta") or {})
                ecoords = dict(existing.get("coords") or {})
                sl_modified = False
                for top_k, coord_k in (("entry", "price"), ("sl", "p0"), ("tp", "p1")):
                    if top_k in updates:
                        val = float(updates.pop(top_k))
                        emeta[top_k] = val
                        ecoords[coord_k] = val
                        if top_k in ("sl", "tp"):
                            sl_modified = True
                if "position_size" in updates:
                    sz = float(updates.pop("position_size"))
                    emeta["position_size"] = sz
                    emeta["lot"] = sz
                if isinstance(updates.get("meta"), dict):
                    if "sl" in updates["meta"] or "tp" in updates["meta"]:
                        sl_modified = True
                    emeta.update(updates["meta"])
                    if "sl" in updates["meta"]:
                        ecoords["p0"] = float(updates["meta"]["sl"])
                    if "tp" in updates["meta"]:
                        ecoords["p1"] = float(updates["meta"]["tp"])
                if emeta.get("entry") and emeta.get("sl") and emeta.get("tp"):
                    rd = abs(float(emeta["entry"]) - float(emeta["sl"]))
                    if rd > 0:
                        emeta["rr"] = round(abs(float(emeta["tp"]) - float(emeta["entry"])) / rd, 4)
                updates["meta"] = emeta
                updates.setdefault("coords", ecoords)
            else:
                sl_modified = False

            obj = self.registry.update(object_id, updates)
            if not silent:
                ev_type = "MODIFYING_SL_TP" if sl_modified else "OBSERVING_ZONE"
                px = (obj.get("coords") or {}).get("price")
                ct = (obj.get("coords") or {}).get("t1") or (obj.get("coords") or {}).get("t0")
                lbl = obj.get("label") or f"Updated {obj['kind']}"
                self.viewport.update(cursor_t=ct if ct is not None else ...,
                                     cursor_price=px if px is not None else ...,
                                     cursor_action=ev_type, cursor_label=lbl)
                ev = self.activity.emit(ev_type, obj["symbol"], obj["timeframe"], lbl,
                                   price=px, t=ct, object_id=obj["id"], bias=obj["bias"],
                                   meta={"event": "object_updated", "kind": obj["kind"],
                                         "changes": sorted(k for k in updates if k in ("label", "coords", "state", "probability"))})
                self._stamp_object_event(ev, {"object_event": "OBJECT_UPDATED", "kind": obj["kind"],
                                              "via": "update_object"})
            return obj

    def delete_object(self, object_id: str, *, soft: bool = False, silent: bool = False) -> bool:
        with self._lock:
            existing = self.registry.get(object_id)
            if existing is None:
                return False
            if soft:
                removed = self.registry.cancel(object_id, reason="agent_deleted") is not None
            else:
                removed = self.registry.delete(object_id)
            if removed and not silent:
                coords = existing.get("coords") or {}
                px = coords.get("price")
                ct = coords.get("t1") or coords.get("t0")
                lbl = f"Removed {existing['kind']}: {existing.get('label') or object_id}"
                self.viewport.update(cursor_t=ct if ct is not None else ...,
                                     cursor_price=px if px is not None else ...,
                                     cursor_action="OBJECT_REMOVED", cursor_label=lbl,
                                     cursor_stage="MANAGE")
                self.activity.emit("OBJECT_REMOVED", existing["symbol"], existing["timeframe"], lbl,
                                   price=px, t=ct, object_id=object_id, bias=existing.get("bias"),
                                   meta={"event": "object_removed", "object_event": "OBJECT_REMOVED",
                                         "kind": existing["kind"], "soft": bool(soft)})
            return removed

    def notify_order_submitted(self, side: str, price: float, position_size: float, *,
                               symbol: Optional[str] = None, timeframe: Optional[str] = None,
                               sl: Optional[float] = None, tp: Optional[float] = None,
                               ticket: Any = None, t: Optional[float] = None) -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        side_u = str(side or "").strip().upper()
        bias = "BULLISH" if side_u == "BUY" else ("BEARISH" if side_u == "SELL" else "NEUTRAL")
        lbl = f"Submitting {side_u} {float(position_size):g} lot @ {float(price):g}"
        with self._lock:
            self.viewport.update(cursor_t=t if t is not None else ..., cursor_price=float(price),
                                 cursor_action="SUBMITTING_ORDER", cursor_label=lbl,
                                 cursor_stage="EXECUTE", cursor_confidence=None)
            return self.activity.emit("SUBMITTING_ORDER", sym, tf, lbl,
                                      price=float(price), t=t, bias=bias,
                                      meta={"side": side_u, "position_size": float(position_size),
                                            "sl": sl, "tp": tp, "ticket": ticket})

    def notify_sl_tp_modified(self, *, sl: Optional[float] = None, tp: Optional[float] = None,
                              symbol: Optional[str] = None, timeframe: Optional[str] = None,
                              object_id: Optional[str] = None, ticket: Any = None,
                              t: Optional[float] = None) -> Dict[str, Any]:
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        px = sl if sl is not None else tp
        lbl = f"Modify SL={sl if sl is not None else '—'} TP={tp if tp is not None else '—'}"
        with self._lock:
            if object_id and self.registry.get(object_id) is not None:
                patch: Dict[str, Any] = {}
                if sl is not None:
                    patch["sl"] = float(sl)
                if tp is not None:
                    patch["tp"] = float(tp)
                if patch:
                    return self._modify_and_return_event(object_id, patch)
            self.viewport.update(cursor_t=t if t is not None else ...,
                                 cursor_price=float(px) if px is not None else ...,
                                 cursor_action="MODIFYING_SL_TP", cursor_label=lbl,
                                 cursor_stage="MANAGE")
            return self.activity.emit("MODIFYING_SL_TP", sym, tf, lbl,
                                      price=float(px) if px is not None else None,
                                      t=t, object_id=object_id,
                                      meta={"sl": sl, "tp": tp, "ticket": ticket})

    def _modify_and_return_event(self, object_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        self.update_object(object_id, patch, silent=False)
        return self.activity.latest() or {}

    def notify_position_closed(self, price: float, *, side: str = "", pnl: Optional[float] = None,
                               reason: str = "", symbol: Optional[str] = None,
                               timeframe: Optional[str] = None, object_id: Optional[str] = None,
                               decision_id: Optional[str] = None,
                               t: Optional[float] = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """``reason`` is the machine-readable exit_reason; ``meta`` carries the rule that caused it."""
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        pnl_txt = f" ({pnl:+.2f})" if pnl is not None else ""
        lbl = f"Closed {side or sym} @ {float(price):g}{pnl_txt}" + (f" · {reason}" if reason else "")
        with self._lock:
            close_meta = {"closed_price": float(price), "pnl": pnl, "exit_reason": reason}
            if object_id and self.registry.get(object_id) is not None:
                self.registry.update(object_id, state="consumed", meta=close_meta)
            for obj in self._decision_objects(sym, tf, decision_id, state=None):
                if obj["meta"].get("filled"):
                    self.registry.update(obj["id"], meta=close_meta)
            self.viewport.update(cursor_t=t if t is not None else ..., cursor_price=float(price),
                                 cursor_action="CLOSING_POSITION", cursor_label=lbl,
                                 cursor_stage="MANAGE", cursor_confidence=None)
            return self.activity.emit("CLOSING_POSITION", sym, tf, lbl,
                                      price=float(price), t=t, object_id=object_id,
                                      meta={"side": side, "pnl": pnl, "reason": reason,
                                            "decision_id": decision_id, **(meta or {})})

    def _decision_objects(self, sym: str, tf: str, decision_id: Optional[str],
                          state: Optional[str] = "active") -> List[Dict[str, Any]]:
        if not decision_id:
            return []
        return [o for o in self.registry.list_objects(symbol=sym, timeframe=tf, state=state)
                if o["kind"] in ("signal_marker", "entry_plan")
                and (o.get("source") or {}).get("decision_id") == decision_id]

    def notify_order_filled(self, side: str, price: float, position_size: float, *,
                            symbol: Optional[str] = None, timeframe: Optional[str] = None,
                            sl: Optional[float] = None, tp: Optional[float] = None,
                            ticket: Any = None, decision_id: Optional[str] = None,
                            t: Optional[float] = None) -> Dict[str, Any]:
        """Broker confirmed the fill: only from here on does the chart show the decision as a trade.

        The plan is consumed (it is no longer an actionable plan) and keeps ``meta.filled`` plus the
        broker ticket, so the renderer can draw the executed trade behind the broker's confirmation.
        """
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        side_u = str(side or "").strip().upper()
        bias = "BULLISH" if side_u == "BUY" else ("BEARISH" if side_u == "SELL" else "NEUTRAL")
        lbl = f"Filled {side_u} {float(position_size):g} lot @ {float(price):g}"
        with self._lock:
            for obj in self._decision_objects(sym, tf, decision_id):
                self.registry.update(obj["id"], state="consumed",
                                     meta={"filled": True, "ticket": ticket, "fill_price": float(price),
                                           "filled_at_t": t, "consumed_reason": "order_filled"})
            self.viewport.update(cursor_t=t if t is not None else ..., cursor_price=float(price),
                                 cursor_action="ORDER_FILLED", cursor_label=lbl,
                                 cursor_stage="EXECUTE", cursor_confidence=None)
            return self.activity.emit("ORDER_FILLED", sym, tf, lbl, price=float(price), t=t, bias=bias,
                                      meta={"side": side_u, "position_size": float(position_size),
                                            "sl": sl, "tp": tp, "ticket": ticket, "decision_id": decision_id})

    def notify_order_rejected(self, side: str, price: float, position_size: float, *, status: str,
                              block_reasons: Any = (), symbol: Optional[str] = None,
                              timeframe: Optional[str] = None, decision_id: Optional[str] = None,
                              t: Optional[float] = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """A rejected order never becomes a trade on the chart: its signal and plan are cancelled."""
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        side_u = str(side or "").strip().upper()
        bias = "BULLISH" if side_u == "BUY" else ("BEARISH" if side_u == "SELL" else "NEUTRAL")
        codes = [str(c) for c in (block_reasons or ())]
        lbl = f"{status} {side_u} {sym}" + (f": {', '.join(codes)}" if codes else "")
        with self._lock:
            for obj in self._decision_objects(sym, tf, decision_id):
                self.registry.cancel(obj["id"], reason=str(status).lower())
            self.viewport.update(cursor_t=t if t is not None else ..., cursor_price=float(price),
                                 cursor_action="ORDER_REJECTED", cursor_label=lbl,
                                 cursor_stage="EXECUTE", cursor_confidence=None)
            ev_meta: Dict[str, Any] = {"side": side_u, "position_size": float(position_size),
                                       "status": str(status), "block_reasons": codes,
                                       "decision_id": decision_id}
            if isinstance(meta, dict):
                ev_meta.update(meta)
            return self.activity.emit("ORDER_REJECTED", sym, tf, lbl, price=float(price), t=t, bias=bias,
                                      meta=ev_meta)

    # ------------------------------------------- LIVE AUTO order lifecycle (magic)
    def notify_live_rejected(self, side: str, price: float, position_size: float, *, reason: str = "",
                             symbol: Optional[str] = None, timeframe: Optional[str] = None,
                             decision_id: Optional[str] = None, ticket: Any = None,
                             t: Optional[float] = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """The broker refused a REAL LIVE AUTO order: chart shows the rejected order, never a fill."""
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        side_u = str(side or "").strip().upper()
        bias = "BULLISH" if side_u == "BUY" else ("BEARISH" if side_u == "SELL" else "NEUTRAL")
        px = float(price or 0.0)
        lbl = f"LIVE_REJECTED {side_u} {sym}" + (f": {reason}" if reason else "")
        with self._lock:
            self.viewport.update(cursor_t=t if t is not None else ..., cursor_price=px or ...,
                                 cursor_action="ORDER_REJECTED", cursor_label=lbl,
                                 cursor_stage="EXECUTE", cursor_confidence=None)
            ev_meta: Dict[str, Any] = {"side": side_u, "position_size": float(position_size),
                                       "status": "LIVE_REJECTED", "block_reasons": [str(reason or "broker_rejected")],
                                       "decision_id": decision_id, "ticket": ticket, "live": True}
            if isinstance(meta, dict):
                ev_meta.update(meta)
            return self.activity.emit("LIVE_REJECTED", sym, tf, lbl, price=px or None, t=t, bias=bias, meta=ev_meta)

    # ------------------------------------------- LIVE AUTO order lifecycle (magic)
    _live_magic: Optional[int] = None       # set from the app so LIVE markers carry the app's magic
    _live_markers: Dict[str, str] = {}      # ticket key -> order_marker object id
    _live_markers_lock = threading.RLock()

    def set_live_magic(self, magic: Optional[int]) -> None:
        try:
            self._live_magic = int(magic) if magic is not None else None
        except (TypeError, ValueError):
            self._live_magic = None
        if self._live_magic is not None:
            for obj in self.registry.list_objects(kind="order_marker"):
                ticket = (obj.get("meta") or {}).get("ticket")
                if ticket is not None:
                    self._live_markers[str(ticket)] = obj["id"]

    def live_marker_for_ticket(self, ticket: Any) -> Optional[Dict[str, Any]]:
        with self._live_markers_lock:
            oid = self._lookup_live_marker(ticket)
        return self.registry.get(oid) if oid else None

    def _remember_live_marker(self, ticket: Any, object_id: str) -> None:
        if ticket is not None:
            with self._live_markers_lock:
                self._live_markers[str(ticket)] = object_id

    def _lookup_live_marker(self, ticket: Any) -> Optional[str]:
        if ticket is None:
            return None
        with self._live_markers_lock:
            oid = self._live_markers.get(str(ticket))
        return oid if oid and self.registry.get(oid) is not None else None

    def notify_live_order_opened(self, side: str, price: float, position_size: float, *, sl: float = 0.0,
                                 tp: float = 0.0, ticket: Any = None, symbol: Optional[str] = None,
                                 timeframe: Optional[str] = None, decision_id: Optional[str] = None,
                                 t: Optional[float] = None, phase: str = "filled") -> Dict[str, Any]:
        """A real LIVE AUTO order was accepted by the broker: draw its marker and emit the fill event.

        ``phase`` is ``"filled"`` (new order), ``"confirmed"`` (broker positions echo) or ``"restored"``.
        """
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        side_u = str(side or "").strip().upper()
        bias = "BULLISH" if side_u == "BUY" else "BEARISH"
        px = float(price)
        lot = float(position_size)
        lbl = f"Filled {side_u} {lot:g} lot @ {px:g} (LIVE)"
        with self._lock:
            existing = self._lookup_live_marker(ticket)
            spec: Dict[str, Any] = {
                "kind": "order_marker",
                "symbol": sym,
                "timeframe": tf,
                "dedup_key": f"live_order:{ticket if ticket is not None else sym + ':' + str(int(px))}",
                "coords": {"t0": t, "t1": t, "p0": sl if sl else None, "p1": tp if tp else None, "price": px},
                "label": lbl,
                "state": "active",
                "source": {"agent_id": "agi_core", "strategy_id": "live_auto", "decision_id": decision_id,
                           "origin": "live_auto"},
                "meta": {"ticket": ticket, "side": side_u, "entry": px, "sl": float(sl or 0.0),
                         "tp": float(tp or 0.0), "position_size": lot, "lot": lot, "status": "filled",
                         "magic": self._live_magic, "live": True, "opened_at_t": t,
                         "filled": True, "fill_price": px, "seen_open": True},
            }
            if existing is not None:
                spec["id"] = existing
            obj = self.registry.upsert(spec)
            self._remember_live_marker(ticket, obj["id"])
            cursor_obj = self.viewport.to_dict()["ai_cursor"]
            self.viewport.update(cursor_t=t if t is not None else ..., cursor_price=px,
                                 cursor_action="ORDER_FILLED", cursor_label=lbl,
                                 cursor_stage="EXECUTE", cursor_confidence=None)
            ev_meta: Dict[str, Any] = {
                "side": side_u, "position_size": lot, "sl": float(sl or 0.0), "tp": float(tp or 0.0),
                "ticket": ticket, "decision_id": decision_id, "live": True,
                "magic": self._live_magic, "order_marker_id": obj["id"], "phase": phase,
            }
            if phase == "restored":
                ev_meta["restored"] = True
                ev_meta["cursor"] = cursor_obj
            return self.activity.emit("ORDER_FILLED", sym, tf, lbl, price=px, t=t, object_id=obj["id"],
                                      bias=bias, meta=ev_meta)

    def notify_live_marker_filled(self, ticket: Any, *, price: Optional[float] = None,
                                  decision_id: Optional[str] = None,
                                  t: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """A tracked LIVE order first confirmed open at the broker: mark it filled once."""
        with self._lock:
            oid = self._lookup_live_marker(ticket)
            if oid is None:
                return None
            obj = self.registry.get(oid)
            if obj is None or (obj.get("meta") or {}).get("seen_open"):
                return None
            meta = dict(obj.get("meta") or {}, seen_open=True)
            self.registry.update(oid, state="active", meta=meta)
            return self.notify_live_order_opened(
                str(meta.get("side") or ""), float(price or obj["coords"].get("price") or 0.0),
                float(meta.get("position_size") or 0.0),
                sl=float(meta.get("sl") or 0.0), tp=float(meta.get("tp") or 0.0), ticket=ticket,
                symbol=obj["symbol"], timeframe=obj["timeframe"], decision_id=decision_id or meta.get("decision_id"),
                t=t, phase="confirmed")

    def notify_live_marker_closed(self, ticket: Any, exit_price: float, *, reason: str = "",
                                  pnl: Optional[float] = None, t: Optional[float] = None,
                                  decision_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """A tracked LIVE position left the broker's open list: close its marker and emit CLOSING_POSITION."""
        with self._lock:
            oid = self._lookup_live_marker(ticket)
            if oid is None:
                return None
            obj = self.registry.get(oid)
            if obj is None:
                return None
            meta = dict(obj.get("meta") or {})
            sym, tf = obj["symbol"], obj["timeframe"]
            px = float(exit_price or obj["coords"].get("price") or 0.0)
            self.registry.update(oid, state="consumed", meta=dict(
                meta, closed_price=px, close_reason=reason, pnl=pnl, closed_at_t=t, status="closed"))
            lbl = (f"Closed LIVE {meta.get('side') or ''} @ {px:g}"
                   + (f" ({pnl:+.2f})" if pnl is not None else "") + (f" · {reason}" if reason else ""))
            self.viewport.update(cursor_t=t if t is not None else ..., cursor_price=px,
                                 cursor_action="CLOSING_POSITION", cursor_label=lbl,
                                 cursor_stage="MANAGE", cursor_confidence=None)
            return self.activity.emit(
                "CLOSING_POSITION", sym, tf, lbl,
                price=px, t=t, object_id=oid, bias=obj.get("bias"),
                meta={"ticket": ticket, "side": meta.get("side"), "pnl": pnl, "reason": reason,
                      "decision_id": decision_id or meta.get("decision_id"), "live": True,
                      "magic": self._live_magic, "order_marker_id": oid})

    def restore_live_markers(self, tracked_open: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Rebuild LIVE order markers from persisted tracked positions (reload / restart)."""
        out: List[Dict[str, Any]] = []
        with self._lock:
            for tr in tracked_open or []:
                if not isinstance(tr, dict) or tr.get("ticket") is None:
                    continue
                if self._live_magic is not None:
                    raw_m = tr.get("magic")
                    if raw_m is None or raw_m == "":
                        continue
                    try:
                        if int(float(raw_m)) != int(self._live_magic):
                            continue
                    except (TypeError, ValueError):
                        continue
                sym = str(tr.get("symbol") or self.viewport.symbol)
                tf = str(tr.get("timeframe") or self.viewport.timeframe).strip().upper()
                side_u = str(tr.get("side") or "").strip().upper()
                px = float(tr.get("entry") or 0.0)
                lot = float(tr.get("lot") or tr.get("volume") or 0.0)
                sl, tp = float(tr.get("sl") or 0.0), float(tr.get("tp") or 0.0)
                obj = self.registry.upsert({
                    "kind": "order_marker", "symbol": sym, "timeframe": tf,
                    "dedup_key": f"live_order:{tr.get('ticket')}",
                    "coords": {"t0": tr.get("opened_ts"), "t1": tr.get("opened_ts"),
                               "p0": sl if sl else None, "p1": tp if tp else None, "price": px},
                    "label": f"Filled {side_u} {lot:g} lot @ {px:g} (LIVE)",
                    "bias": "BULLISH" if side_u == "BUY" else "BEARISH",
                    "state": "active",
                    "source": {"agent_id": "agi_core", "strategy_id": "live_auto",
                               "decision_id": tr.get("decision_id"), "origin": "live_auto"},
                    "meta": {"ticket": tr.get("ticket"), "side": side_u, "entry": px, "sl": sl, "tp": tp,
                             "position_size": lot, "lot": lot, "status": "filled", "magic": self._live_magic,
                             "live": True, "opened_at_t": tr.get("opened_ts"), "filled": True,
                             "fill_price": px, "seen_open": bool(tr.get("seen_open"))},
                })
                self._remember_live_marker(tr.get("ticket"), obj["id"])
                out.append(obj)
        return out

    # ------------------------------------------- autonomous market analysis sync
    def sync_market_analysis(self, symbol: str, timeframe: str, bars: Any,
                             mtf_bars: Optional[Dict[str, Any]] = None,
                             verdict: Optional[Dict[str, Any]] = None, *,
                             point: float = 0.01, digits: int = 2) -> Dict[str, Any]:
        """Reconcile existing chart objects, run SMC/MTF detection, upsert objects, and project trade plans."""
        sym, tf = self._resolve_sym_tf(symbol, timeframe)
        closed_bars = structure._norm_bars(bars)
        decision_id = str(verdict["id"]) if (isinstance(verdict, dict) and verdict.get("id")) else None

        with self._lock, self.registry.batch():
            prev_sym = self.viewport.symbol
            prev_tf = self.viewport.timeframe
            prev_bias = self.viewport.bias
            if tf != prev_tf or sym != prev_sym:
                self.viewport.update(symbol=sym, timeframe=tf)
                if tf != prev_tf:
                    self.activity.emit("SWITCHING_TIMEFRAME", sym, tf, f"Timeframe {prev_tf} → {tf} ({sym})",
                                       meta={"previous_timeframe": prev_tf})

            # 1. Reconcile active objects on LTF + any supplied HTFs
            reconciled_ltf = self.registry.reconcile_with_bars(sym, tf, closed_bars)
            reconciled_htf: Dict[str, Dict[str, Any]] = {}
            if isinstance(mtf_bars, dict):
                for htf_name, htf_raw in mtf_bars.items():
                    htf_u = str(htf_name).strip().upper()
                    if htf_u and htf_u != tf and htf_raw:
                        reconciled_htf[htf_u] = self.registry.reconcile_with_bars(sym, htf_u, htf_raw)

            # 2. Run SMC + MTF confluence detectors
            analysis = smc_detectors.analyze_mtf_confluence(
                sym, tf, closed_bars, mtf_bars=mtf_bars,
                point=point, digits=digits, decision_id=decision_id,
            )

            # 3. Emit BIAS_CHANGED when structural bias shifts
            new_bias = analysis["overall_bias"]
            if new_bias != prev_bias:
                last_px = closed_bars[-1]["c"] if closed_bars else None
                last_t = closed_bars[-1]["t"] if closed_bars else None
                self.viewport.update(bias=new_bias)
                self.activity.emit(
                    "BIAS_CHANGED", sym, tf,
                    f"Bias {prev_bias} → {new_bias} ({analysis['alignment']})",
                    price=last_px, t=last_t, bias=new_bias,
                    meta={"previous_bias": prev_bias, "new_bias": new_bias,
                          "alignment": analysis["alignment"],
                          "confluence_score": analysis["confluence_score"]},
                )

            # 4. Upsert detected SMC & MTF objects (deduplicated across ticks, stable identities)
            last_bar_t = float(closed_bars[-1]["t"]) if closed_bars else None
            last_close = float(closed_bars[-1]["c"]) if closed_bars else None
            last_t_by_tf: Dict[str, Optional[float]] = {tf: last_bar_t}
            if isinstance(mtf_bars, dict):
                for htf_name, htf_raw in mtf_bars.items():
                    hb = structure._norm_bars(htf_raw) if htf_raw else []
                    if hb:
                        last_t_by_tf[str(htf_name).strip().upper()] = float(hb[-1]["t"])

            created_ids: List[str] = []
            updated_ids: List[str] = []
            referenced: Dict[str, set] = {}
            new_active_by_kind: Dict[str, Dict[str, Any]] = {}
            for spec in analysis["registry_objects"]:
                if not self._stabilize_analysis_spec(spec, last_t_by_tf, referenced):
                    continue
                obj, is_new = self.registry.upsert_with_status(spec)
                if is_new:
                    created_ids.append(obj["id"])
                    if obj["state"] == "active":
                        new_active_by_kind[obj["kind"]] = obj
                else:
                    updated_ids.append(obj["id"])
            # The latest analysis is the whole truth: detector objects it no longer shows expire.
            expired_ids: List[str] = []
            for synced_tf, keys in referenced.items():
                dead = self.registry.expire_unreferenced(sym, synced_tf, ANALYSIS_KINDS, keys, "not_in_latest_analysis")
                expired_ids.extend(o["id"] for o in dead)
                for o in dead:
                    ev = self.activity.emit(
                        "OBJECT_REMOVED", o["symbol"], o["timeframe"], f"Expired {o['kind']}: {o.get('label') or o['id']}",
                        price=(o.get("coords") or {}).get("price"),
                        t=(o.get("coords") or {}).get("t1") or (o.get("coords") or {}).get("t0"),
                        object_id=o["id"], bias=o.get("bias"),
                        meta={"object_event": "OBJECT_REMOVED", "kind": o["kind"], "via": "expire_unreferenced",
                              "reason": "not_in_latest_analysis"})

            # Emit concise activity badges for the latest newly discovered active patterns
            if "liquidity_sweep" in new_active_by_kind:
                swp_obj = new_active_by_kind["liquidity_sweep"]
                self.activity.emit(
                    "LIQUIDITY_SWEEP_DETECTED", sym, swp_obj["timeframe"], swp_obj["label"],
                    price=swp_obj["coords"].get("price"), t=swp_obj["coords"].get("t1"),
                    object_id=swp_obj["id"], bias=swp_obj["bias"],
                    meta={"object_event": "OBJECT_DRAWN", "kind": swp_obj["kind"]},
                )
            if "order_block" in new_active_by_kind:
                ob_obj = new_active_by_kind["order_block"]
                self.activity.emit(
                    "MARKING_ORDER_BLOCK", sym, ob_obj["timeframe"], ob_obj["label"],
                    price=ob_obj["coords"].get("price"), t=ob_obj["coords"].get("t1"),
                    object_id=ob_obj["id"], bias=ob_obj["bias"],
                    meta={"object_event": "OBJECT_DRAWN", "kind": ob_obj["kind"]},
                )
            if "fvg" in new_active_by_kind:
                fvg_obj = new_active_by_kind["fvg"]
                self.activity.emit(
                    "MARKING_FVG", sym, fvg_obj["timeframe"], fvg_obj["label"],
                    price=fvg_obj["coords"].get("price"), t=fvg_obj["coords"].get("t1"),
                    object_id=fvg_obj["id"], bias=fvg_obj["bias"],
                    meta={"object_event": "OBJECT_DRAWN", "kind": fvg_obj["kind"]},
                )

            # 4b. Current bias: one object per symbol/timeframe, updated in place every pass
            active_by_kind = self.active_by_kind(sym)
            bias_obj = None
            if last_bar_t is not None:
                source = dict(_AGENT_SOURCE, decision_id=decision_id)
                bias_obj = self.registry.upsert({
                    "kind": "bias_marker",
                    "symbol": sym,
                    "timeframe": tf,
                    "dedup_key": BIAS_KEY,
                    "coords": {"t0": float(closed_bars[-min(len(closed_bars), 80)]["t"]), "t1": last_bar_t,
                               "p0": last_close, "p1": last_close, "price": last_close},
                    "label": f"Bias {new_bias} · {analysis['alignment']} · confl {analysis['confluence_score']:.2f}",
                    "bias": new_bias,
                    "probability": float(analysis["confluence_score"]),
                    "state": "active",
                    "source": source,
                    "meta": {
                        "ltf_bias": analysis["ltf_bias"],
                        "htf_bias": analysis["htf_bias"],
                        "htf_biases": dict(analysis["htf_biases"]),
                        "alignment": analysis["alignment"],
                        "confluence_score": analysis["confluence_score"],
                        "confluent_matches": len(analysis["confluent_matches"]),
                        "active_by_kind": dict(active_by_kind),
                        "formed_at_t": last_bar_t,
                    },
                })

            # 4c. Watched zones: the nearest active points of interest, re-ranked every pass
            watched = self._rank_pois(sym, last_close, WATCHED_KINDS)[:WATCHED_ZONE_LIMIT]
            keep_watch: set = set()
            watched_ids: List[str] = []
            for rank, (poi, score) in enumerate(watched, 1):
                c = poi["coords"]
                low, high = sorted(float(c[k]) for k in ("p0", "p1"))
                key = f"{WATCH_KEY_PREFIX}{poi['timeframe']}:{poi['kind']}:{poi['dedup_key']}"
                keep_watch.add(key)
                tf_tag = "" if poi["label"].startswith(f"[{poi['timeframe']}]") else (
                    f" [{poi['timeframe']}]" if poi["timeframe"] != tf else "")
                wz = self.registry.upsert({
                    "kind": "focus_region",
                    "symbol": sym,
                    "timeframe": tf,
                    "dedup_key": key,
                    "coords": {"t0": c.get("t0"), "t1": c.get("t1"), "p0": low, "p1": high, "price": c.get("price")},
                    "label": f"Watching {poi['label']}{tf_tag}",
                    "bias": poi["bias"],
                    "probability": poi["probability"],
                    "state": "active",
                    "source": dict(_AGENT_SOURCE, decision_id=decision_id),
                    "meta": {
                        "watch_rank": rank,
                        "distance_score": round(score, 4),
                        "source_object_id": poi["id"],
                        "source_kind": poi["kind"],
                        "source_dedup_key": poi["dedup_key"],
                        "source_timeframe": poi["timeframe"],
                        "watched_at_t": last_bar_t,
                    },
                })
                watched_ids.append(wz["id"])
            for stale_wz in self.registry.list_objects(symbol=sym, timeframe=tf, kind="focus_region", state="active"):
                if stale_wz["dedup_key"].startswith(WATCH_KEY_PREFIX) and stale_wz["dedup_key"] not in keep_watch:
                    self.registry.delete(stale_wz["id"])

            # 5. Update visible range & focus AI cursor on nearest active POI
            focus_obj = self._pick_focus_poi(sym, closed_bars[-1]["c"] if closed_bars else None)
            if closed_bars:
                vis_window = closed_bars[-min(len(closed_bars), 80):]
                vis_from = vis_window[0]["t"]
                vis_to = vis_window[-1]["t"]
                last_close = closed_bars[-1]["c"]
                if focus_obj is not None:
                    fc = focus_obj["coords"]
                    f_low = fc.get("p0") if fc.get("p0") is not None else fc.get("price")
                    f_high = fc.get("p1") if fc.get("p1") is not None else fc.get("price")
                    f_mid = fc.get("price") if fc.get("price") is not None else last_close
                    f_lbl = f"Watching {focus_obj['label']}"
                    f_stage = "ANALYZE"
                    f_conf = float(focus_obj.get("probability") or 0.5)
                else:
                    f_low = min(b["l"] for b in vis_window[-20:])
                    f_high = max(b["h"] for b in vis_window[-20:])
                    f_mid = last_close
                    f_lbl = f"Observing {sym} {tf} @ {last_close:g}"
                    f_stage = "OBSERVE"
                    f_conf = float(analysis.get("confluence_score") or 0.0) or None
                prev_cursor = self.viewport.to_dict().get("ai_cursor") or {}
                self.viewport.update(
                    symbol=sym, timeframe=tf, bias=new_bias,
                    visible_from_t=vis_from, visible_to_t=vis_to,
                    focus_price_low=f_low, focus_price_high=f_high,
                    cursor_t=vis_to, cursor_price=f_mid,
                    cursor_action="OBSERVING_ZONE", cursor_label=f_lbl,
                    cursor_stage=f_stage, cursor_confidence=f_conf,
                )
                focus_key = (prev_cursor.get("t"), prev_cursor.get("price"), prev_cursor.get("label"))
                if focus_key != (vis_to, f_mid, _compact_label(f_lbl)):
                    self.activity.emit(
                        "ANALYSIS_FOCUS", sym, tf, f_lbl,
                        price=f_mid, t=vis_to,
                        object_id=focus_obj["id"] if focus_obj is not None else None,
                        bias=focus_obj["bias"] if focus_obj is not None else new_bias,
                        meta={"stage": f_stage, "confidence": f_conf},
                    )
                if created_ids and focus_obj is not None:
                    self.activity.emit("OBSERVING_ZONE", sym, tf, f_lbl,
                                       price=f_mid, t=vis_to,
                                       object_id=focus_obj["id"], bias=focus_obj["bias"])

            # 6. Project actionable Council / Agent verdict onto the chart
            projected_plan: Optional[Dict[str, Any]] = None
            if isinstance(verdict, dict):
                v_action = str(verdict.get("action") or "").upper()
                v_risk = verdict.get("risk") if isinstance(verdict.get("risk"), dict) else {}
                v_veto = bool(v_risk.get("veto", False))
                v_entry = float(verdict.get("entry") or 0.0)
                v_sl = float(verdict.get("sl") or 0.0)
                v_tp = float(verdict.get("tp") or 0.0)
                v_lot = float(verdict.get("lot") or verdict.get("position_size") or 0.01)
                if v_action in ("BUY", "SELL") and not v_veto and v_entry > 0 and v_sl > 0 and v_tp > 0 and v_lot > 0:
                    valid_dir = (v_sl < v_entry < v_tp) if v_action == "BUY" else (v_tp < v_entry < v_sl)
                    if valid_dir:
                        bar_t = last_bar_t
                        step = TF_SECONDS.get(tf, 300)
                        proj_t1 = (bar_t + 16 * step) if bar_t is not None else None
                        # The latest decision supersedes earlier unfilled signals/plans on this chart.
                        for old in self.registry.list_objects(symbol=sym, timeframe=tf, state="active"):
                            if (old["kind"] in ("signal_marker", "entry_plan")
                                    and old["source"].get("decision_id") != decision_id
                                    and not old["meta"].get("filled")):
                                self.registry.update(old["id"], state="cancelled", meta={
                                    "transition_reason": "superseded_by_newer_decision",
                                    "superseded_by": decision_id,
                                })
                        sig_key = f"signal:{decision_id or (int(bar_t) if bar_t else v_action)}"
                        self.registry.upsert({
                            "kind": "signal_marker",
                            "symbol": sym,
                            "timeframe": tf,
                            "dedup_key": sig_key,
                            "coords": {"t0": bar_t, "t1": bar_t, "p0": v_entry, "p1": v_entry, "price": v_entry},
                            "label": f"SIGNAL {v_action} @ {v_entry:g}",
                            "bias": "BULLISH" if v_action == "BUY" else "BEARISH",
                            "probability": float(verdict.get("confidence") or 0.7),
                            "state": "active",
                            "source": {"agent_id": "agi_council", "strategy_id": "council_smc",
                                       "decision_id": decision_id, "origin": "council_verdict"},
                            "meta": {"action": v_action, "formed_at_t": bar_t,
                                     "confidence": verdict.get("confidence"),
                                     "uncertainty": verdict.get("uncertainty"),
                                     "rr": v_risk.get("rr")},
                        })
                        projected_plan = self.mark_entry_sl_tp(
                            side=v_action,
                            entry=v_entry,
                            sl=v_sl,
                            tp=v_tp,
                            position_size=v_lot,
                            rr=v_risk.get("rr"),
                            symbol=sym,
                            timeframe=tf,
                            t0=bar_t,
                            t1=proj_t1,
                            probability=float(verdict.get("confidence") or 0.75),
                            dedup_key=f"entry_plan:{decision_id or 'latest'}",
                            source={"agent_id": "agi_council", "strategy_id": "council_smc",
                                    "decision_id": decision_id, "origin": "council_verdict"},
                            meta={"risk_pct": verdict.get("risk_pct"), "regime": verdict.get("regime"),
                                  "confidence": verdict.get("confidence"),
                                  "uncertainty": verdict.get("uncertainty")},
                        )

            vp_dict = self.viewport.to_dict()
            # Counted after every upsert of this pass, so the view matches the registry.
            active_by_kind = self.active_by_kind(sym)
            return {
                "symbol": sym,
                "timeframe": tf,
                "bias": new_bias,
                "alignment": analysis["alignment"],
                "confluence_score": analysis["confluence_score"],
                "confluent_matches": analysis["confluent_matches"],
                "created_count": len(created_ids),
                "updated_count": len(updated_ids),
                "created_ids": created_ids,
                "updated_ids": updated_ids,
                "expired_ids": expired_ids,
                "active_by_kind": dict(active_by_kind),
                "bias_object_id": bias_obj["id"] if bias_obj else None,
                "watched_ids": watched_ids,
                "reconciled": reconciled_ltf,
                "reconciled_htf": reconciled_htf,
                "projected_plan": projected_plan,
                "active_object_count": self.registry.active_count(symbol=sym),
                "viewport": vp_dict,
                "ai_cursor": vp_dict["ai_cursor"],
            }

    def _stabilize_analysis_spec(self, spec: Dict[str, Any], last_t_by_tf: Dict[str, Optional[float]],
                                 referenced: Dict[str, set]) -> bool:
        """Give detector output a stable identity; returns False when the object must stay untouched.

        Support/resistance keys are ATR-bucketed and drift every bar, so a detected zone reuses the key
        of the object whose price range it overlaps. A level that was broken or changed role restarts
        its history at the current bar. Any other object the registry already closed is never revived.
        """
        kind, tf = spec["kind"], spec["timeframe"]
        if kind not in ANALYSIS_KINDS:
            return True
        claimed = referenced.setdefault(tf, set())
        if kind == "support_resistance":
            low, high = sorted(float(spec["coords"][k]) for k in ("p0", "p1"))
            match = None
            for ex in self.registry.list_objects(symbol=spec["symbol"], timeframe=tf, kind=kind):
                if ex["dedup_key"] in claimed:
                    continue
                ex_low, ex_high = sorted(float(ex["coords"].get(k) or 0.0) for k in ("p0", "p1"))
                if ex_low <= high and ex_high >= low:
                    match = ex
            if match is not None:
                spec["dedup_key"] = match["dedup_key"]
                reset_t = (match.get("meta") or {}).get("role_reset_at_t")
                if match["state"] != "active" or match["bias"] != spec["bias"]:
                    reset_t = last_t_by_tf.get(tf)
                    spec["meta"]["reactivated_at_t"] = reset_t
                    spec["meta"]["transition_reason"] = "reactivated_by_analysis"
                if reset_t is not None:
                    spec["coords"]["t0"] = reset_t
                    spec["meta"]["formed_at_t"] = reset_t
                    spec["meta"]["role_reset_at_t"] = reset_t
        claimed.add(spec["dedup_key"])
        existing = self.registry.find_by_dedup(spec["symbol"], tf, kind, spec["dedup_key"])
        if existing is not None and existing["state"] in TERMINAL_STATES and spec.get("state", "active") == "active":
            return kind == "support_resistance"
        return True

    def active_by_kind(self, symbol: Optional[str] = None) -> Dict[str, int]:
        """Active object count per kind for a symbol (all timeframes)."""
        out: Dict[str, int] = {}
        for o in self.registry.list_objects(symbol=symbol, state="active"):
            out[o["kind"]] = out.get(o["kind"], 0) + 1
        return out

    def _rank_pois(self, symbol: str, last_close: Optional[float],
                   kinds: Sequence[str]) -> List[Tuple[Dict[str, Any], float]]:
        """Active points of interest of ``kinds`` sorted by price distance weighted by probability."""
        pois = [o for o in self.registry.list_objects(symbol=symbol, state="active") if o["kind"] in kinds]
        if last_close is None:
            return [(o, 0.0) for o in pois]
        ranked: List[Tuple[Dict[str, Any], float]] = []
        for o in pois:
            px = o["coords"].get("price")
            px = float(px) if px is not None else last_close
            ranked.append((o, abs(px - last_close) / max(float(o.get("probability") or 0.5), 0.1)))
        ranked.sort(key=lambda item: item[1])
        return ranked

    def _pick_focus_poi(self, symbol: str, last_close: Optional[float]) -> Optional[Dict[str, Any]]:
        ranked = self._rank_pois(symbol, last_close, ("order_block", "fvg", "liquidity_zone", "liquidity_sweep", "entry_plan"))
        if not ranked:
            return None
        return ranked[-1][0] if last_close is None else ranked[0][0]

    def workspace_summary(self) -> Dict[str, Any]:
        vp = self.viewport.to_dict()
        sym = vp["symbol"]
        bias_obj = self.registry.find_by_dedup(sym, vp["timeframe"], "bias_marker", BIAS_KEY)
        bias: Optional[Dict[str, Any]] = None
        if bias_obj is not None:
            bm = bias_obj.get("meta") or {}
            bias = {
                "bias": bias_obj["bias"],
                "alignment": bm.get("alignment"),
                "confluence_score": bm.get("confluence_score"),
                "ltf_bias": bm.get("ltf_bias"),
                "htf_bias": bm.get("htf_bias"),
                "htf_biases": dict(bm.get("htf_biases") or {}),
                "bar_t": (bias_obj.get("coords") or {}).get("t1"),
                "object_id": bias_obj["id"],
                "updated_at": bias_obj.get("updated_at"),
            }
        watched: List[Dict[str, Any]] = []
        active_by_kind: Dict[str, int] = {}
        for o in self.registry.list_objects(symbol=sym, state="active"):
            active_by_kind[o["kind"]] = active_by_kind.get(o["kind"], 0) + 1
            if o["kind"] == "focus_region" and o["dedup_key"].startswith(WATCH_KEY_PREFIX):
                c = o["coords"]
                watched.append({
                    "id": o["id"],
                    "label": o["label"],
                    "timeframe": o["meta"].get("source_timeframe"),
                    "source_kind": o["meta"].get("source_kind"),
                    "source_object_id": o["meta"].get("source_object_id"),
                    "watch_rank": o["meta"].get("watch_rank"),
                    "low": min(c.get("p0"), c.get("p1")),
                    "high": max(c.get("p0"), c.get("p1")),
                    "price": c.get("price"),
                    "bias": o["bias"],
                })
        watched.sort(key=lambda z: z["watch_rank"] or 99)
        return {
            "only_view": True,
            "viewport": vp,
            "active_object_count": self.registry.active_count(symbol=sym),
            "active_by_kind": active_by_kind,
            "bias": bias,
            "watched_zones": watched,
            "latest_activity": self.activity.latest(),
            "ai_cursor": vp["ai_cursor"],
        }
