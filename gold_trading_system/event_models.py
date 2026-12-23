"""Event/state-machine price-action models + no-lookahead invariant harness.

Ported from C:/Users/khoa phan/repos/trading-models/src/tme (core + models) and
its tests/test_no_lookahead.py.  Every primitive is strictly causal: a swing at
pivot p is only *confirmed* at bar p + right, an FVG is only formed at the
close of its third bar, and every state transition is stamped with the bar that
made it knowable.  A prefix of the data therefore reproduces the full run's
events exactly (the prefix invariant checked by the test suite).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

SIDE_HIGH = "high"
SIDE_LOW = "low"

DIR_LONG = "long"
DIR_SHORT = "short"


def _opposite(direction: str) -> str:
    return DIR_SHORT if direction == DIR_LONG else DIR_LONG


@dataclass
class Swing:
    id: str
    side: str
    price: float
    pivot_idx: int
    pivot_time: Any
    confirm_idx: int
    confirm_time: Any
    label: Optional[str] = None


@dataclass(frozen=True)
class StructureEvent:
    idx: int
    time: Any
    kind: str  # BOS | MSS
    direction: str
    level: float
    swing: Swing


@dataclass
class FVG:
    id: str
    direction: str
    top: float
    bottom: float
    mid: float
    formed_idx: int
    formed_time: Any
    size: float
    size_atr: float
    status: str = "active"
    first_touch_idx: Optional[int] = None
    filled_idx: Optional[int] = None
    max_fill_ratio: float = 0.0

    @property
    def active(self) -> bool:
        return self.status in ("active", "partial")


@dataclass(frozen=True)
class Transition:
    setup_id: str
    model: str
    frm: str
    to: str
    idx: int
    time: Any
    note: str = ""


@dataclass
class SetupEvent:
    setup_id: str
    model: str
    direction: str
    state: str
    start_idx: int
    trigger_idx: Optional[int]
    anchor_level: float
    note: str = ""


class DetectionLog:
    def __init__(self) -> None:
        self.entries: List[Transition] = []

    def add(
        self,
        setup_id: str,
        model: str,
        frm: str,
        to: str,
        idx: int,
        time: Any,
        note: str = "",
    ) -> None:
        self.entries.append(Transition(setup_id, model, frm, to, idx, time, note))


class SwingDetector:
    """Confirmed pivot highs/lows; pivot p exists only after bar p + right."""

    def __init__(self, left: int = 3, right: int = 3) -> None:
        self.left = left
        self.right = right
        self.swings: List[Swing] = []
        self._last_by_side: Dict[str, Optional[Swing]] = {SIDE_HIGH: None, SIDE_LOW: None}
        self._seq = 0

    def update(self, i: int, times: Any, highs: Any, lows: Any) -> List[Swing]:
        out: List[Swing] = []
        p = i - self.right
        if p - self.left < 0:
            return out
        for side, series in ((SIDE_HIGH, highs), (SIDE_LOW, lows)):
            if self._is_pivot(p, series, side):
                out.append(self._make(p, float(series[p]), side, i, times))
        return out

    def _is_pivot(self, p: int, series: Any, side: str) -> bool:
        left = range(p - self.left, p)
        right = range(p + 1, p + self.right + 1)
        v = float(series[p])
        if side == SIDE_HIGH:
            if any(float(series[j]) >= v for j in right):
                return False
            return all(float(series[j]) <= v for j in left)
        if any(float(series[j]) <= v for j in right):
            return False
        return all(float(series[j]) >= v for j in left)

    def _make(self, p: int, price: float, side: str, confirm_idx: int, times: Any) -> Swing:
        prev = self._last_by_side[side]
        if side == SIDE_HIGH:
            label = None if prev is None else ("HH" if price > prev.price else "LH")
        else:
            label = None if prev is None else ("HL" if price > prev.price else "LL")
        self._seq += 1
        swing = Swing(
            id=f"sw{self._seq}",
            side=side,
            price=price,
            pivot_idx=p,
            pivot_time=times[p],
            confirm_idx=confirm_idx,
            confirm_time=times[confirm_idx],
            label=label,
        )
        self._last_by_side[side] = swing
        self.swings.append(swing)
        return swing


class StructureTracker:
    """BOS / MSS from close breaks of the most recent unbroken confirmed swing."""

    def __init__(self) -> None:
        self.trend = "none"
        self.events: List[StructureEvent] = []
        self._unbroken_highs: List[Swing] = []
        self._unbroken_lows: List[Swing] = []

    def on_swing(self, swing: Swing) -> None:
        if swing.side == SIDE_HIGH:
            self._unbroken_highs.append(swing)
        else:
            self._unbroken_lows.append(swing)

    def update(self, i: int, close: float, times: Any) -> List[StructureEvent]:
        events: List[StructureEvent] = []
        events += self._check_side(i, close, DIR_LONG, self._unbroken_highs, "bull", times)
        events += self._check_side(i, close, DIR_SHORT, self._unbroken_lows, "bear", times)
        return events

    def _check_side(
        self,
        i: int,
        close: float,
        direction: str,
        stack: List[Swing],
        new_trend: str,
        times: Any,
    ) -> List[StructureEvent]:
        out: List[StructureEvent] = []
        while stack and (close > stack[-1].price if direction == DIR_LONG else close < stack[-1].price):
            swing = stack.pop()
            opposite = (self.trend == "bull" and new_trend == "bear") or (
                self.trend == "bear" and new_trend == "bull"
            )
            kind = "MSS" if opposite else "BOS"
            self.trend = new_trend
            ev = StructureEvent(
                idx=i,
                time=times[i],
                kind=kind,
                direction=direction,
                level=swing.price,
                swing=swing,
            )
            self.events.append(ev)
            out.append(ev)
        return out


class FVGDetector:
    """3-bar imbalance detection + mitigation tracking (strictly forward)."""

    def __init__(self, min_size_atr: float = 0.0) -> None:
        self.min_size_atr = min_size_atr
        self.fvgs: List[FVG] = []
        self._seq = 0

    def update(
        self,
        i: int,
        opens: Any,
        highs: Any,
        lows: Any,
        closes: Any,
        atr: float,
        times: Any,
    ) -> List[FVG]:
        new = self._detect(i, opens, highs, lows, closes, atr, times)
        self._update_mitigation(i, highs, lows, times)
        return new

    def _detect(self, i: int, opens: Any, highs: Any, lows: Any, closes: Any, atr: float, times: Any) -> List[FVG]:
        if i < 2 or atr <= 0:
            return []
        out: List[FVG] = []
        if float(lows[i]) > float(highs[i - 2]):
            gap = float(lows[i]) - float(highs[i - 2])
            if gap / atr >= self.min_size_atr and float(closes[i - 1]) > float(opens[i - 1]):
                out.append(self._make(i, DIR_LONG, float(lows[i]), float(highs[i - 2]), gap, atr, times))
        if float(highs[i]) < float(lows[i - 2]):
            gap = float(lows[i - 2]) - float(highs[i])
            if gap / atr >= self.min_size_atr and float(closes[i - 1]) < float(opens[i - 1]):
                out.append(self._make(i, DIR_SHORT, float(lows[i - 2]), float(highs[i]), gap, atr, times))
        return out

    def _make(self, i: int, direction: str, top: float, bottom: float, gap: float, atr: float, times: Any) -> FVG:
        self._seq += 1
        f = FVG(
            id=f"fvg{self._seq}",
            direction=direction,
            top=top,
            bottom=bottom,
            mid=(top + bottom) / 2.0,
            formed_idx=i,
            formed_time=times[i],
            size=gap,
            size_atr=gap / atr,
        )
        self.fvgs.append(f)
        return f

    def _update_mitigation(self, i: int, highs: Any, lows: Any, times: Any) -> None:
        for f in self.fvgs:
            if not f.active or f.formed_idx == i:
                continue
            hi, lo = float(highs[i]), float(lows[i])
            if f.direction == DIR_LONG:
                if lo <= f.top:
                    if f.first_touch_idx is None:
                        f.first_touch_idx = i
                    ratio = min(1.0, (f.top - lo) / f.size) if f.size > 0 else 1.0
                    f.max_fill_ratio = max(f.max_fill_ratio, ratio)
                    if lo <= f.bottom:
                        f.status = "full_filled"
                        f.filled_idx = i
                    elif f.status == "active":
                        f.status = "partial"
            else:
                if hi >= f.bottom:
                    if f.first_touch_idx is None:
                        f.first_touch_idx = i
                    ratio = min(1.0, (hi - f.bottom) / f.size) if f.size > 0 else 1.0
                    f.max_fill_ratio = max(f.max_fill_ratio, ratio)
                    if hi >= f.top:
                        f.status = "full_filled"
                        f.filled_idx = i
                    elif f.status == "active":
                        f.status = "partial"


class LiquiditySweepModel:
    """Liquidity sweep state machine: SWEPT -> RECLAIMED -> DISPLACEMENT -> MSS_CONFIRMED -> TRIGGERED."""

    name = "liquidity_sweep"

    def __init__(
        self,
        max_depth_atr: float = 2.5,
        displacement_body_atr: float = 0.8,
        log: Optional[DetectionLog] = None,
    ) -> None:
        self.max_depth_atr = max_depth_atr
        self.displacement_body_atr = displacement_body_atr
        self.log = log if log is not None else DetectionLog()
        self.emitted: List[SetupEvent] = []
        self._cands: List[Dict[str, Any]] = []
        self._seq = 0

    def next_id(self) -> str:
        self._seq += 1
        return f"{self.name}#default#{self._seq}"

    def _add(self, cand: Dict[str, Any], frm: str, to: str, idx: int, time: Any, note: str = "") -> None:
        self.log.add(cand["setup_id"], self.name, frm, to, idx, time, note)

    def on_bar(
        self,
        i: int,
        open_: float,
        high: float,
        low: float,
        close: float,
        atr: float,
        time: Any,
        swings: List[Swing],
        structure_events: List[StructureEvent],
    ) -> List[SetupEvent]:
        out: List[SetupEvent] = []
        out += self._spawn(i, high, low, close, atr, time, swings)
        out += self._advance(i, open_, high, low, close, atr, time, structure_events)
        return out

    def _spawn(self, i: int, high: float, low: float, close: float, atr: float, time: Any, swings: List[Swing]) -> List[SetupEvent]:
        out: List[SetupEvent] = []
        if atr <= 0:
            return out
        for sw in swings:
            if sw.confirm_idx != i:
                continue
            if sw.side == SIDE_HIGH and high > sw.price and close < sw.price:
                depth = high - sw.price
                cand = self._make_cand(i, time, sw, DIR_SHORT, depth, atr, "wick")
                if cand is not None:
                    out.append(cand)
            elif sw.side == SIDE_LOW and low < sw.price and close > sw.price:
                depth = sw.price - low
                cand = self._make_cand(i, time, sw, DIR_LONG, depth, atr, "wick")
                if cand is not None:
                    out.append(cand)
        return out

    def _make_cand(self, i: int, time: Any, sw: Swing, direction: str, depth: float, atr: float, kind: str) -> Optional[SetupEvent]:
        if depth / atr > self.max_depth_atr:
            return None
        cand = {
            "setup_id": self.next_id(),
            "direction": direction,
            "state": "SWEPT",
            "start_idx": i,
            "level": sw.price,
            "anchor_level": sw.price,
            "depth": depth,
            "atr": atr,
            "kind": kind,
            "reclaimed": False,
            "displaced": False,
            "mss": False,
        }
        self._cands.append(cand)
        self.log.add(cand["setup_id"], self.name, "NEW", "SWEPT", i, time, kind)
        return SetupEvent(
            setup_id=cand["setup_id"],
            model=self.name,
            direction=direction,
            state="SWEPT",
            start_idx=i,
            trigger_idx=None,
            anchor_level=sw.price,
        )

    def _advance(
        self,
        i: int,
        open_: float,
        high: float,
        low: float,
        close: float,
        atr: float,
        time: Any,
        structure_events: List[StructureEvent],
    ) -> List[SetupEvent]:
        out: List[SetupEvent] = []
        for c in self._cands:
            if c["start_idx"] >= i or c["state"] == "TRIGGERED":
                continue
            d = c["direction"]
            level = c["level"]
            if not c["reclaimed"]:
                if (d == DIR_LONG and close > level) or (d == DIR_SHORT and close < level):
                    c["reclaimed"] = True
                    c["state"] = "RECLAIMED"
                    self._add(c, "SWEPT", "RECLAIMED", i, time)
                    continue
                if (d == DIR_LONG and close < low) or (d == DIR_SHORT and close > high):
                    c["state"] = "INVALIDATED"
                    self._add(c, c["state"], "INVALIDATED", i, time, "NO_RECLAIM")
                    continue
            if c["state"] == "RECLAIMED":
                body = abs(close - open_)
                if body / atr >= self.displacement_body_atr and (
                    (d == DIR_LONG and close > open_) or (d == DIR_SHORT and close < open_)
                ):
                    c["displaced"] = True
                    c["state"] = "DISPLACEMENT"
                    self._add(c, "RECLAIMED", "DISPLACEMENT", i, time)
            if c["state"] == "DISPLACEMENT":
                for ev in structure_events:
                    if ev.idx == i and ev.direction == d:
                        c["mss"] = True
                        c["state"] = "MSS_CONFIRMED"
                        self._add(c, "DISPLACEMENT", "MSS_CONFIRMED", i, time, ev.kind)
                        break
            if c["state"] == "MSS_CONFIRMED":
                if c["direction"] == DIR_LONG and low <= level:
                    c["state"] = "TRIGGERED"
                    c["trigger_idx"] = i
                    self._add(c, "MSS_CONFIRMED", "TRIGGERED", i, time)
                    out.append(
                        SetupEvent(
                            setup_id=c["setup_id"],
                            model=self.name,
                            direction=d,
                            state="TRIGGERED",
                            start_idx=c["start_idx"],
                            trigger_idx=i,
                            anchor_level=level,
                        )
                    )
                elif c["direction"] == DIR_SHORT and high >= level:
                    c["state"] = "TRIGGERED"
                    c["trigger_idx"] = i
                    self._add(c, "MSS_CONFIRMED", "TRIGGERED", i, time)
                    out.append(
                        SetupEvent(
                            setup_id=c["setup_id"],
                            model=self.name,
                            direction=d,
                            state="TRIGGERED",
                            start_idx=c["start_idx"],
                            trigger_idx=i,
                            anchor_level=level,
                        )
                    )
        return out


@dataclass
class EventModelResult:
    swings: List[Swing] = field(default_factory=list)
    structure_events: List[StructureEvent] = field(default_factory=list)
    fvgs: List[FVG] = field(default_factory=list)
    setups: List[SetupEvent] = field(default_factory=list)
    log: DetectionLog = field(default_factory=DetectionLog)
    sweep_model: Optional[LiquiditySweepModel] = None


def run_event_models(
    bars: pd.DataFrame,
    left: int = 3,
    right: int = 3,
    atr_period: int = 14,
) -> EventModelResult:
    """Run the causal event stack over OHLC bars (columns open/high/low/close + time)."""
    times = list(bars["time"]) if "time" in bars.columns else list(range(len(bars)))
    opens = bars["open"].tolist()
    highs = bars["high"].tolist()
    lows = bars["low"].tolist()
    closes = bars["close"].tolist()

    swings_det = SwingDetector(left=left, right=right)
    structure = StructureTracker()
    fvg_det = FVGDetector()
    sweep = LiquiditySweepModel()
    result = EventModelResult(sweep_model=sweep)

    prev_close: Optional[float] = None
    tr_values: List[float] = []
    for i in range(len(bars)):
        if prev_close is not None:
            tr = max(highs[i] - lows[i], abs(highs[i] - prev_close), abs(lows[i] - prev_close))
        else:
            tr = highs[i] - lows[i]
        tr_values.append(tr)
        if len(tr_values) >= atr_period:
            atr = sum(tr_values[-atr_period:]) / atr_period
        else:
            atr = sum(tr_values) / len(tr_values)

        new_swings = swings_det.update(i, times, highs, lows)
        result.swings.extend(new_swings)
        for sw in new_swings:
            structure.on_swing(sw)
        struct_events = structure.update(i, float(closes[i]), times)
        result.structure_events.extend(struct_events)
        fvg_det.update(i, opens, highs, lows, closes, atr, times)
        result.fvgs = fvg_det.fvgs
        result.setups.extend(
            sweep.on_bar(
                i,
                float(opens[i]),
                float(highs[i]),
                float(lows[i]),
                float(closes[i]),
                atr,
                times[i],
                new_swings,
                struct_events,
            )
        )
        prev_close = float(closes[i])
    result.log = sweep.log
    return result


def prefix_signature(result: EventModelResult, max_idx: int) -> List[Tuple[Any, ...]]:
    """Comparable signature of everything knowable before bar `max_idx`."""
    sig: List[Tuple[Any, ...]] = []
    for s in result.swings:
        if s.confirm_idx < max_idx:
            sig.append(("swing", s.side, s.pivot_idx, s.confirm_idx, round(s.price, 6), s.label))
    for ev in result.structure_events:
        if ev.idx < max_idx:
            sig.append(("structure", ev.kind, ev.idx, ev.direction, round(ev.level, 6)))
    for f in result.fvgs:
        if f.formed_idx < max_idx:
            # mitigation state at max_idx must not depend on future bars
            filled_at = f.filled_idx if (f.filled_idx is not None and f.filled_idx < max_idx) else None
            sig.append(("fvg", f.direction, f.formed_idx, round(f.top, 6), round(f.bottom, 6), filled_at))
    for s in result.setups:
        if s.start_idx < max_idx:
            trig = s.trigger_idx if (s.trigger_idx is not None and s.trigger_idx < max_idx) else None
            sig.append(("setup", s.setup_id, s.state, s.start_idx, trig, s.direction))
    for t in result.log.entries:
        if t.idx < max_idx:
            sig.append(("log", t.setup_id, t.frm, t.to, t.idx, t.note))
    return sig


def evaluate_event_gate(
    bars: pd.DataFrame,
    direction: str,
    lookback_bars: int = 50,
    left: int = 3,
    right: int = 3,
) -> Dict[str, Any]:
    """Candidate-gating helper: check the last `lookback_bars` for a TRIGGERED setup."""
    if bars is None or len(bars) < max(lookback_bars, right * 2 + 2):
        return {"event_gate_ok": False, "event_gate_reason": "insufficient_bars", "event_setups": 0}
    tail = bars.iloc[-lookback_bars:]
    res = run_event_models(tail, left=left, right=right)
    want = DIR_LONG if str(direction).upper() == "BUY" else DIR_SHORT
    triggered = [
        s
        for s in res.setups
        if s.state == "TRIGGERED" and s.direction == want and s.trigger_idx is not None
        and s.trigger_idx >= len(tail) - 3
    ]
    if triggered:
        return {
            "event_gate_ok": True,
            "event_gate_reason": "triggered_setup",
            "event_setups": len(triggered),
            "event_setup_id": triggered[-1].setup_id,
            "event_anchor_level": triggered[-1].anchor_level,
        }
    return {
        "event_gate_ok": False,
        "event_gate_reason": "no_recent_triggered_setup",
        "event_setups": 0,
    }
