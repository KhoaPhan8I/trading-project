"""ChartObjectRegistry — identity, deduplication, persistence, and bar lifecycle for SuperChart objects.

Stdlib only. Tracks every annotation/zone/plan drawn by the AGI Agent Core on
the SuperChart with mandatory provenance metadata, deduplicates repeated ticks by
``(symbol, timeframe, kind, dedup_key)``, persists bounded JSON atomically under
``state_dir``, and reconciles active objects against newly closed candles.
"""
from __future__ import annotations

import copy
import json
import math
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import structure

VALID_KINDS: Tuple[str, ...] = (
    "horizontal_line",
    "trendline",
    "price_zone",
    "liquidity_zone",
    "liquidity_sweep",
    "fvg",
    "order_block",
    "support_resistance",
    "bos_choch",
    "entry_plan",
    "signal_marker",
    "focus_region",
    "bias_marker",
    "order_marker",
)

ZONE_KINDS: Tuple[str, ...] = (
    "price_zone",
    "liquidity_zone",
    "fvg",
    "order_block",
    "support_resistance",
    "focus_region",
)

VALID_BIASES: Tuple[str, ...] = ("BULLISH", "BEARISH", "NEUTRAL")

VALID_STATES: Tuple[str, ...] = ("active", "mitigated", "expired", "cancelled", "consumed")
TERMINAL_STATES: Tuple[str, ...] = ("mitigated", "expired", "cancelled", "consumed")

_EPOCH_CUTOFF = 100_000_000.0  # distinguishes real Unix epochs (>=1973) from small synthetic bar times


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="microseconds")


def _parse_ts(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        f = float(value)
        return f if math.isfinite(f) else None
    s = str(value).strip()
    if not s:
        return None
    try:
        f = float(s)
        if math.isfinite(f):
            return f
    except ValueError:
        pass
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _opt_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("coordinate cannot be boolean")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError(f"non-finite coordinate: {value}")
    return f


def normalize_bias(value: Any) -> str:
    if value is None or value == "":
        return "NEUTRAL"
    s = str(value).strip().upper()
    if s in ("BULLISH", "BULL", "BUY", "LONG", "UP", "TREND_UP"):
        return "BULLISH"
    if s in ("BEARISH", "BEAR", "SELL", "SHORT", "DOWN", "TREND_DOWN"):
        return "BEARISH"
    if s in ("NEUTRAL", "NONE", "RANGE", "WAIT", "HOLD", "FLAT", "UNKNOWN"):
        return "NEUTRAL"
    raise ValueError(f"invalid bias: {value!r} (expected one of {VALID_BIASES})")


def normalize_state(value: Any) -> str:
    if value is None or value == "":
        return "active"
    s = str(value).strip().lower()
    if s not in VALID_STATES:
        raise ValueError(f"invalid state: {value!r} (expected one of {VALID_STATES})")
    return s


def normalize_probability(value: Any, default: float = 0.5) -> float:
    if value is None or value == "":
        return float(default)
    f = float(value)
    if not math.isfinite(f):
        return float(default)
    return round(max(0.0, min(1.0, f)), 4)


def normalize_coords(kind: str, raw: Optional[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    src = dict(raw or {})
    t0 = _opt_float(src.get("t0"))
    t1 = _opt_float(src.get("t1"))
    p0_raw = src.get("p0")
    if p0_raw is None and kind in ZONE_KINDS:
        p0_raw = src.get("low", src.get("bottom"))
    p1_raw = src.get("p1")
    if p1_raw is None and kind in ZONE_KINDS:
        p1_raw = src.get("high", src.get("top"))
    p0 = _opt_float(p0_raw)
    p1 = _opt_float(p1_raw)
    price = _opt_float(src.get("price"))

    if kind in ZONE_KINDS:
        if p0 is not None and p1 is not None and p0 > p1:
            p0, p1 = p1, p0
        if price is None and p0 is not None and p1 is not None:
            price = round((p0 + p1) / 2.0, 8)
        elif p0 is None and p1 is None and price is not None:
            p0 = price
            p1 = price
    elif kind == "horizontal_line":
        if price is None:
            price = p0 if p0 is not None else p1
        if price is not None:
            if p0 is None:
                p0 = price
            if p1 is None:
                p1 = price
    elif kind == "trendline":
        if price is None:
            price = p1 if p1 is not None else p0
    elif kind in ("signal_marker", "bos_choch", "liquidity_sweep"):
        if price is None:
            price = p1 if p1 is not None else p0

    return {"t0": t0, "t1": t1, "p0": p0, "p1": p1, "price": price}


def normalize_source(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    src = dict(raw or {})
    did = src.get("decision_id")
    return {
        "agent_id": str(src.get("agent_id") or "agi_core"),
        "strategy_id": str(src.get("strategy_id") or "smc_mtf"),
        "decision_id": str(did) if did not in (None, "") else None,
        "origin": str(src.get("origin") or "agent_controller"),
    }


def _atomic_write_json(path: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, path)


class ChartObjectRegistry:
    """Thread-safe, bounded, persistent registry of SuperChart drawings & annotations."""

    def __init__(self, state_dir: str, filename: str = "chart_objects.json",
                 max_objects: int = 500, clock: Callable[[], float] = time.time):
        self.state_dir = state_dir
        self.path = os.path.join(state_dir, filename)
        self.max_objects = max(32, int(max_objects))
        self.clock = clock
        self._lock = threading.RLock()
        self._objects: Dict[str, Dict[str, Any]] = {}
        self._order: List[str] = []
        self._dedup_index: Dict[Tuple[str, str, str, str], str] = {}
        self._batch_depth = 0
        self._dirty = False
        os.makedirs(self.state_dir, exist_ok=True)
        self.reload()

    # ------------------------------------------------------------ persistence
    def reload(self) -> None:
        with self._lock:
            self._objects.clear()
            self._order.clear()
            self._dedup_index.clear()
            if not os.path.isfile(self.path):
                return
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, ValueError):
                return
            items = raw.get("objects") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
            if not isinstance(items, list):
                return
            for item in items:
                if not isinstance(item, dict):
                    continue
                try:
                    obj = self._validate_and_normalize(item, preserve_timestamps=True)
                except ValueError:
                    continue
                oid = obj["id"]
                dkey = self._dedup_tuple(obj)
                old_id = self._dedup_index.get(dkey)
                if old_id and old_id in self._objects:
                    self._objects.pop(old_id, None)
                    try:
                        self._order.remove(old_id)
                    except ValueError:
                        pass
                self._objects[oid] = obj
                if oid not in self._order:
                    self._order.append(oid)
                self._dedup_index[dkey] = oid
            self._prune_locked()

    @contextmanager
    def batch(self):
        with self._lock:
            self._batch_depth += 1
        try:
            yield self
        finally:
            with self._lock:
                self._batch_depth = max(0, self._batch_depth - 1)
                if self._batch_depth == 0 and self._dirty:
                    self._dirty = False
                    self._save_locked()

    def _save_locked(self) -> None:
        if self._batch_depth > 0:
            self._dirty = True
            return
        payload = {
            "schema_version": 1,
            "updated_at": _iso(self.clock()),
            "count": len(self._order),
            "objects": [self._objects[oid] for oid in self._order if oid in self._objects],
        }
        try:
            _atomic_write_json(self.path, payload)
        except OSError:
            pass

    @staticmethod
    def _dedup_tuple(obj: Dict[str, Any]) -> Tuple[str, str, str, str]:
        return (obj["symbol"], obj["timeframe"], obj["kind"], obj["dedup_key"])

    def _prune_locked(self) -> None:
        if len(self._order) <= self.max_objects:
            return
        overflow = len(self._order) - self.max_objects
        # Reserve slots for order_marker kind objects: evict every other kind
        # (terminal first, then active) before touching any order_marker, so live
        # order markers survive the 500-object cap. Only fall back to evicting
        # order_markers themselves when no other candidates remain.
        evict: List[str] = []
        evict_set: set = set()

        def _take(candidates: List[str]) -> None:
            nonlocal overflow
            for oid in candidates:
                if overflow <= 0:
                    break
                if oid in evict_set:
                    continue
                evict.append(oid)
                evict_set.add(oid)
                overflow -= 1

        def _kind(oid: str) -> str:
            return str(self._objects.get(oid, {}).get("kind") or "")

        def _state(oid: str) -> str:
            return str(self._objects.get(oid, {}).get("state") or "")

        non_order_terminal = [oid for oid in self._order
                              if _kind(oid) != "order_marker" and _state(oid) in TERMINAL_STATES]
        non_order_active = [oid for oid in self._order
                            if _kind(oid) != "order_marker" and _state(oid) not in TERMINAL_STATES]
        order_terminal = [oid for oid in self._order
                          if _kind(oid) == "order_marker" and _state(oid) in TERMINAL_STATES]
        order_active = [oid for oid in self._order
                        if _kind(oid) == "order_marker" and _state(oid) not in TERMINAL_STATES]

        _take(non_order_terminal)
        _take(non_order_active)
        _take(order_terminal)
        _take(order_active)

        for oid in evict:
            obj = self._objects.pop(oid, None)
            if obj is not None:
                dkey = self._dedup_tuple(obj)
                if self._dedup_index.get(dkey) == oid:
                    self._dedup_index.pop(dkey, None)
            try:
                self._order.remove(oid)
            except ValueError:
                pass

    # ----------------------------------------------------------- validation
    def _validate_and_normalize(self, spec: Dict[str, Any],
                                existing: Optional[Dict[str, Any]] = None,
                                preserve_timestamps: bool = False) -> Dict[str, Any]:
        if not isinstance(spec, dict):
            raise ValueError("object spec must be a dict")
        now_ts = float(self.clock())
        now_iso = _iso(now_ts)

        kind = str(spec.get("kind") if spec.get("kind") is not None else (existing or {}).get("kind") or "").strip().lower()
        if kind not in VALID_KINDS:
            raise ValueError(f"invalid kind: {kind!r} (expected one of {VALID_KINDS})")

        symbol = str(spec.get("symbol") if spec.get("symbol") is not None else (existing or {}).get("symbol") or "").strip()
        if not symbol:
            raise ValueError("symbol is required")

        timeframe = str(spec.get("timeframe") if spec.get("timeframe") is not None else (existing or {}).get("timeframe") or "").strip().upper()
        if not timeframe:
            raise ValueError("timeframe is required")

        oid = str((existing or {}).get("id") or spec.get("id") or ("co_" + uuid.uuid4().hex[:12])).strip()
        dedup_raw = spec.get("dedup_key") if spec.get("dedup_key") is not None else (existing or {}).get("dedup_key")
        dedup_key = str(dedup_raw).strip() if dedup_raw not in (None, "") else oid

        raw_coords = spec.get("coords") if "coords" in spec else (existing or {}).get("coords")
        coords = normalize_coords(kind, raw_coords)

        label_raw = spec.get("label") if "label" in spec else (existing or {}).get("label")
        label = str(label_raw if label_raw is not None else "").strip()

        bias_raw = spec.get("bias") if "bias" in spec else (existing or {}).get("bias")
        bias = normalize_bias(bias_raw)

        prob_raw = spec.get("probability") if "probability" in spec else (existing or {}).get("probability")
        probability = normalize_probability(prob_raw, default=0.5)

        state_raw = spec.get("state") if "state" in spec else (existing or {}).get("state")
        state = normalize_state(state_raw)

        merged_source: Dict[str, Any] = {}
        if existing and isinstance(existing.get("source"), dict):
            merged_source.update(existing["source"])
        if isinstance(spec.get("source"), dict):
            merged_source.update(spec["source"])
        source = normalize_source(merged_source)

        merged_meta: Dict[str, Any] = {}
        if existing and isinstance(existing.get("meta"), dict):
            merged_meta.update(copy.deepcopy(existing["meta"]))
        if isinstance(spec.get("meta"), dict):
            merged_meta.update(copy.deepcopy(spec["meta"]))

        if preserve_timestamps and spec.get("created_at"):
            created_at = str(spec["created_at"])
        elif existing and existing.get("created_at"):
            created_at = str(existing["created_at"])
        else:
            created_ts = _parse_ts(spec.get("created_at"))
            created_at = _iso(created_ts) if created_ts is not None else now_iso

        if preserve_timestamps and spec.get("updated_at"):
            updated_at = str(spec["updated_at"])
        else:
            updated_at = now_iso

        if "expires_at" in spec:
            exp_raw = spec.get("expires_at")
        elif existing is not None:
            exp_raw = existing.get("expires_at")
        else:
            exp_raw = None

        expires_at: Optional[str] = None
        if exp_raw not in (None, ""):
            exp_ts = _parse_ts(exp_raw)
            if exp_ts is None:
                raise ValueError(f"invalid expires_at: {exp_raw!r}")
            expires_at = _iso(exp_ts)
            merged_meta["_expires_ts"] = exp_ts
            merged_meta["_expires_domain"] = "bar_time" if exp_ts < _EPOCH_CUTOFF else "epoch"
        else:
            merged_meta.pop("_expires_ts", None)
            merged_meta.pop("_expires_domain", None)

        return {
            "id": oid,
            "dedup_key": dedup_key,
            "kind": kind,
            "symbol": symbol,
            "timeframe": timeframe,
            "coords": coords,
            "label": label,
            "bias": bias,
            "probability": probability,
            "state": state,
            "source": source,
            "meta": merged_meta,
            "created_at": created_at,
            "updated_at": updated_at,
            "expires_at": expires_at,
        }

    # ------------------------------------------------------------ CRUD / API
    def upsert_with_status(self, spec: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Insert or update an object deduplicated by (symbol, timeframe, kind, dedup_key).

        Returns ``(object_copy, created_new)``.
        """
        with self._lock:
            probe = self._validate_and_normalize(spec)
            dkey = self._dedup_tuple(probe)
            existing_id = self._dedup_index.get(dkey)
            existing = self._objects.get(existing_id) if existing_id else None
            if existing is None and spec.get("id") and spec["id"] in self._objects:
                existing = self._objects[spec["id"]]
                old_dkey = self._dedup_tuple(existing)
                if self._dedup_index.get(old_dkey) == existing["id"]:
                    self._dedup_index.pop(old_dkey, None)

            created = existing is None
            obj = self._validate_and_normalize(spec, existing=existing)
            oid = obj["id"]
            self._objects[oid] = obj
            if oid not in self._order:
                self._order.append(oid)
            self._dedup_index[self._dedup_tuple(obj)] = oid
            self._prune_locked()
            self._save_locked()
            return copy.deepcopy(obj), created

    def upsert(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        obj, _created = self.upsert_with_status(spec)
        return obj

    def get(self, object_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            obj = self._objects.get(str(object_id))
            return copy.deepcopy(obj) if obj is not None else None

    def find_by_dedup(self, symbol: str, timeframe: str, kind: str, dedup_key: str) -> Optional[Dict[str, Any]]:
        key = (str(symbol).strip(), str(timeframe).strip().upper(), str(kind).strip().lower(), str(dedup_key).strip())
        with self._lock:
            oid = self._dedup_index.get(key)
            obj = self._objects.get(oid) if oid else None
            return copy.deepcopy(obj) if obj is not None else None

    def update(self, object_id: str, patch: Optional[Dict[str, Any]] = None, **kwargs: Any) -> Dict[str, Any]:
        updates: Dict[str, Any] = {}
        if isinstance(patch, dict):
            updates.update(patch)
        if kwargs:
            updates.update(kwargs)
        oid = str(object_id)
        with self._lock:
            existing = self._objects.get(oid)
            if existing is None:
                raise KeyError(f"chart object not found: {oid}")
            # Allow convenient top-level coordinate patches (price, t0, t1, p0, p1)
            coord_keys = ("t0", "t1", "p0", "p1", "price", "low", "high", "top", "bottom")
            if any(k in updates for k in coord_keys) and "coords" not in updates:
                merged_coords = dict(existing.get("coords") or {})
                for k in coord_keys:
                    if k in updates:
                        merged_coords[k] = updates.pop(k)
                updates["coords"] = merged_coords
            old_dkey = self._dedup_tuple(existing)
            updated = self._validate_and_normalize(updates, existing=existing)
            new_dkey = self._dedup_tuple(updated)
            if new_dkey != old_dkey:
                conflict_id = self._dedup_index.get(new_dkey)
                if conflict_id and conflict_id != oid:
                    raise ValueError(f"dedup collision on update: {new_dkey}")
                if self._dedup_index.get(old_dkey) == oid:
                    self._dedup_index.pop(old_dkey, None)
            self._objects[oid] = updated
            self._dedup_index[new_dkey] = oid
            self._save_locked()
            return copy.deepcopy(updated)

    def cancel(self, object_id: str, reason: str = "") -> Optional[Dict[str, Any]]:
        with self._lock:
            if str(object_id) not in self._objects:
                return None
            meta = {"cancel_reason": reason} if reason else {}
            return self.update(object_id, state="cancelled", meta=meta)

    def delete(self, object_id: str) -> bool:
        oid = str(object_id)
        with self._lock:
            obj = self._objects.pop(oid, None)
            if obj is None:
                return False
            dkey = self._dedup_tuple(obj)
            if self._dedup_index.get(dkey) == oid:
                self._dedup_index.pop(dkey, None)
            try:
                self._order.remove(oid)
            except ValueError:
                pass
            self._save_locked()
            return True

    def list_objects(self, symbol: Optional[str] = None, timeframe: Optional[str] = None,
                     state: Optional[str] = None, kind: Optional[str] = None,
                     limit: Optional[int] = None) -> List[Dict[str, Any]]:
        sym_f = str(symbol).strip() if symbol else None
        tf_f = str(timeframe).strip().upper() if timeframe else None
        st_f = str(state).strip().lower() if state else None
        kind_f = str(kind).strip().lower() if kind else None
        with self._lock:
            out: List[Dict[str, Any]] = []
            for oid in self._order:
                obj = self._objects.get(oid)
                if obj is None:
                    continue
                if sym_f and obj["symbol"] != sym_f:
                    continue
                if tf_f and obj["timeframe"] != tf_f:
                    continue
                if st_f and obj["state"] != st_f:
                    continue
                if kind_f and obj["kind"] != kind_f:
                    continue
                out.append(copy.deepcopy(obj))
            if limit is not None and int(limit) > 0:
                out = out[-int(limit):]
            return out

    def active_count(self, symbol: Optional[str] = None, timeframe: Optional[str] = None) -> int:
        sym_f = str(symbol).strip() if symbol else None
        tf_f = str(timeframe).strip().upper() if timeframe else None
        with self._lock:
            n = 0
            for oid in self._order:
                obj = self._objects.get(oid)
                if obj is None or obj.get("state") != "active":
                    continue
                if sym_f and obj["symbol"] != sym_f:
                    continue
                if tf_f and obj["timeframe"] != tf_f:
                    continue
                n += 1
            return n

    def expire_unreferenced(self, symbol: str, timeframe: str, kinds: Sequence[str],
                            keep_keys: Iterable[str], reason: str) -> List[Dict[str, Any]]:
        """Expire active objects of ``kinds`` whose dedup_key is not in ``keep_keys`` (one save)."""
        sym = str(symbol).strip()
        tf = str(timeframe).strip().upper()
        wanted = {str(k).strip().lower() for k in kinds}
        keep = {str(k) for k in keep_keys}
        now_iso = _iso(float(self.clock()))
        moved: List[Dict[str, Any]] = []
        with self._lock:
            for oid in list(self._order):
                obj = self._objects.get(oid)
                if (obj is None or obj["state"] != "active" or obj["symbol"] != sym
                        or obj["timeframe"] != tf or obj["kind"] not in wanted
                        or obj["dedup_key"] in keep):
                    continue
                obj["state"] = "expired"
                obj.setdefault("meta", {})["transition_reason"] = reason
                obj["updated_at"] = now_iso
                moved.append(copy.deepcopy(obj))
            if moved:
                self._save_locked()
        return moved

    # --------------------------------------------------------- reconciliation
    @staticmethod
    def _reference_bar_t(obj: Dict[str, Any]) -> Optional[float]:
        meta = obj.get("meta") or {}
        if meta.get("formed_at_t") is not None:
            try:
                return float(meta["formed_at_t"])
            except (TypeError, ValueError):
                pass
        coords = obj.get("coords") or {}
        kind = obj.get("kind")
        if kind in ("entry_plan", "price_zone", "focus_region", "horizontal_line", "support_resistance"):
            return coords.get("t0")
        if coords.get("t1") is not None:
            return coords.get("t1")
        return coords.get("t0")

    def reconcile_with_bars(self, symbol: str, timeframe: str, raw_bars: Any) -> Dict[str, Any]:
        """Transition active objects to mitigated/expired/consumed as new closed candles arrive."""
        sym = str(symbol).strip()
        tf = str(timeframe).strip().upper()
        bars = structure._norm_bars(raw_bars)
        counts = {"mitigated": 0, "expired": 0, "consumed": 0}
        transitioned: List[Dict[str, Any]] = []
        if not sym or not tf:
            return {"checked": 0, "transitioned": transitioned, "counts": counts}

        now_ts = float(self.clock())
        now_iso = _iso(now_ts)
        last_bar_t = float(bars[-1]["t"]) if bars else None

        with self._lock:
            checked = 0
            dirty = False
            for oid in list(self._order):
                obj = self._objects.get(oid)
                if obj is None or obj["state"] != "active":
                    continue
                if obj["symbol"] != sym or obj["timeframe"] != tf:
                    continue
                checked += 1

                ref_t = self._reference_bar_t(obj)
                if bars:
                    new_bars = [b for b in bars if (ref_t is None or b["t"] > ref_t)]
                else:
                    new_bars = []

                new_state, reason, meta_patch = self._evaluate_lifecycle(obj, new_bars, last_bar_t, now_ts)
                if meta_patch:
                    obj.setdefault("meta", {}).update(meta_patch)
                    obj["updated_at"] = now_iso
                    dirty = True
                if new_state and new_state != obj["state"]:
                    obj["state"] = new_state
                    obj.setdefault("meta", {})["transition_reason"] = reason
                    obj["updated_at"] = now_iso
                    if new_state in counts:
                        counts[new_state] += 1
                    transitioned.append({
                        "id": obj["id"],
                        "kind": obj["kind"],
                        "dedup_key": obj["dedup_key"],
                        "state": new_state,
                        "reason": reason,
                    })
                    dirty = True
            if dirty:
                self._save_locked()

        return {"checked": checked, "transitioned": transitioned, "counts": counts}

    @staticmethod
    def _evaluate_lifecycle(obj: Dict[str, Any], new_bars: List[Dict[str, float]],
                            last_bar_t: Optional[float],
                            now_ts: float) -> Tuple[Optional[str], str, Dict[str, Any]]:
        meta = obj.get("meta") or {}
        coords = obj.get("coords") or {}
        kind = obj["kind"]
        bias = obj["bias"]
        patch: Dict[str, Any] = {}

        # 1. Expiry check (wall-clock / bar-timestamp / ttl_bars)
        exp_ts = meta.get("_expires_ts")
        if exp_ts is None and obj.get("expires_at"):
            exp_ts = _parse_ts(obj["expires_at"])
        if exp_ts is not None:
            domain = meta.get("_expires_domain") or ("bar_time" if float(exp_ts) < _EPOCH_CUTOFF else "epoch")
            if domain == "bar_time":
                if last_bar_t is not None and last_bar_t >= float(exp_ts):
                    return "expired", "bar_time_expired", {"expired_at_t": last_bar_t}
            else:
                bar_expired = last_bar_t is not None and last_bar_t >= _EPOCH_CUTOFF and last_bar_t >= float(exp_ts)
                clock_expired = now_ts >= float(exp_ts)
                if bar_expired or clock_expired:
                    return "expired", "expires_at_reached", {"expired_at_t": last_bar_t or now_ts}

        ttl_bars = meta.get("ttl_bars")
        if ttl_bars is not None:
            try:
                max_bars = int(ttl_bars)
                if max_bars > 0 and len(new_bars) >= max_bars:
                    return "expired", "ttl_bars_elapsed", {"bars_elapsed": len(new_bars)}
            except (TypeError, ValueError):
                pass

        if not new_bars:
            return None, "", patch

        p0 = coords.get("p0")
        p1 = coords.get("p1")
        price = coords.get("price")

        # 2. Fair Value Gap (FVG) fill / mitigation
        if kind == "fvg" and p0 is not None and p1 is not None:
            low, high = min(p0, p1), max(p0, p1)
            span = max(high - low, 1e-9)
            for b in new_bars:
                if bias == "BULLISH":
                    if b["l"] < high:
                        fill = min(1.0, max(float(meta.get("fill_pct") or 0.0), (high - b["l"]) / span))
                        patch["fill_pct"] = round(fill, 4)
                        patch["unfilled_high"] = round(max(low, min(float(meta.get("unfilled_high", high)), b["l"])), 8)
                        patch["unfilled_low"] = low
                    if b["l"] <= low:
                        patch["fill_pct"] = 1.0
                        patch["mitigated_at_t"] = b["t"]
                        return "mitigated", "fvg_filled", patch
                elif bias == "BEARISH":
                    if b["h"] > low:
                        fill = min(1.0, max(float(meta.get("fill_pct") or 0.0), (b["h"] - low) / span))
                        patch["fill_pct"] = round(fill, 4)
                        patch["unfilled_low"] = round(min(high, max(float(meta.get("unfilled_low", low)), b["h"])), 8)
                        patch["unfilled_high"] = high
                    if b["h"] >= high:
                        patch["fill_pct"] = 1.0
                        patch["mitigated_at_t"] = b["t"]
                        return "mitigated", "fvg_filled", patch
                else:
                    if b["l"] <= low and b["h"] >= high:
                        patch["fill_pct"] = 1.0
                        patch["mitigated_at_t"] = b["t"]
                        return "mitigated", "fvg_filled", patch

        # 3. Order Block tap & invalidation (break)
        elif kind == "order_block" and p0 is not None and p1 is not None:
            low, high = min(p0, p1), max(p0, p1)
            touches = int(meta.get("touches") or 0)
            for b in new_bars:
                if bias == "BULLISH":
                    if b["c"] < low:
                        patch["mitigated_at_t"] = b["t"]
                        return "mitigated", "bullish_ob_broken", patch
                    if b["l"] <= high:
                        touches += 1
                        patch["tapped"] = True
                        patch["touches"] = touches
                elif bias == "BEARISH":
                    if b["c"] > high:
                        patch["mitigated_at_t"] = b["t"]
                        return "mitigated", "bearish_ob_broken", patch
                    if b["h"] >= low:
                        touches += 1
                        patch["tapped"] = True
                        patch["touches"] = touches

        # 4. Liquidity Zone sweep / consumption
        elif kind == "liquidity_zone":
            base_low = p0 if p0 is not None else price
            base_high = p1 if p1 is not None else price
            if base_low is not None and base_high is not None:
                low, high = min(base_low, base_high), max(base_low, base_high)
                pool_side = str(meta.get("pool_side") or "").upper()
                if not pool_side:
                    pool_kind = str(meta.get("pool_kind") or "").upper()
                    if pool_kind in ("EQH", "SESSION_HIGH", "BSL") or bias == "BEARISH":
                        pool_side = "BSL"
                    elif pool_kind in ("EQL", "SESSION_LOW", "SSL") or bias == "BULLISH":
                        pool_side = "SSL"
                for b in new_bars:
                    if pool_side == "BSL":
                        if b["h"] > high:
                            patch["consumed_at_t"] = b["t"]
                            patch["swept_wick_rejection"] = bool(b["c"] <= high)
                            return "consumed", "bsl_liquidity_swept", patch
                    elif pool_side == "SSL":
                        if b["l"] < low:
                            patch["consumed_at_t"] = b["t"]
                            patch["swept_wick_rejection"] = bool(b["c"] >= low)
                            return "consumed", "ssl_liquidity_swept", patch
                    else:
                        if (b["o"] <= high and b["h"] > high) or (b["o"] >= low and b["l"] < low):
                            patch["consumed_at_t"] = b["t"]
                            return "consumed", "liquidity_swept", patch

        # 5. Entry Plan (Entry / SL / TP)
        elif kind == "entry_plan":
            entry = float(meta.get("entry") if meta.get("entry") is not None else (price or 0.0))
            sl = float(meta.get("sl") if meta.get("sl") is not None else (p0 or 0.0))
            tp = float(meta.get("tp") if meta.get("tp") is not None else (p1 or 0.0))
            side = str(meta.get("side") or ("BUY" if bias == "BULLISH" else ("SELL" if bias == "BEARISH" else ""))).upper()
            if not side and entry > 0 and tp > 0:
                side = "BUY" if tp > entry else "SELL"
            triggered = bool(meta.get("triggered", False))
            for b in new_bars:
                if entry > 0 and b["l"] <= entry <= b["h"]:
                    triggered = True
                    patch["triggered"] = True
                if side == "BUY":
                    if sl > 0 and b["l"] <= sl:
                        patch["resolved_at_t"] = b["t"]
                        patch["outcome"] = "SL_HIT"
                        return "mitigated", "entry_plan_sl_hit", patch
                    if tp > 0 and b["h"] >= tp:
                        patch["resolved_at_t"] = b["t"]
                        patch["outcome"] = "TP_HIT"
                        patch["triggered"] = triggered or True
                        return "consumed", "entry_plan_tp_hit", patch
                elif side == "SELL":
                    if sl > 0 and b["h"] >= sl:
                        patch["resolved_at_t"] = b["t"]
                        patch["outcome"] = "SL_HIT"
                        return "mitigated", "entry_plan_sl_hit", patch
                    if tp > 0 and b["l"] <= tp:
                        patch["resolved_at_t"] = b["t"]
                        patch["outcome"] = "TP_HIT"
                        patch["triggered"] = triggered or True
                        return "consumed", "entry_plan_tp_hit", patch

        # 6. Directional Price Zone / Support-Resistance invalidation
        elif kind in ("price_zone", "support_resistance") and p0 is not None and p1 is not None:
            low, high = min(p0, p1), max(p0, p1)
            for b in new_bars:
                if bias == "BULLISH" and b["c"] < low:
                    patch["mitigated_at_t"] = b["t"]
                    return "mitigated", f"{kind}_broken_down", patch
                if bias == "BEARISH" and b["c"] > high:
                    patch["mitigated_at_t"] = b["t"]
                    return "mitigated", f"{kind}_broken_up", patch

        return None, "", patch
