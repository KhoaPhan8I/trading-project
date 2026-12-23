"""USD Macro Economic Calendar & Event-Risk Guard (`macro_calendar.py`).

Inspired by `fxmacrodata-calendar` event-risk gating and adapted for 24/7 XAUUSD
autonomous trading:
1. Fetches upcoming USD macro releases from a zero-key public JSON feed (ForexFactory
   weekly feed) with strict finite-JSON and ISO timestamp validation.
2. Persists a short-TTL cache (`data/macro_calendar_cache.json`) so 30-second daemon
   cycles evaluate event windows in microseconds without network jitter.
3. Enforces a pre/post blackout window around Tier-1 USD High-Impact events (CPI, NFP,
   FOMC, PCE, GDP, PMI, Unemployment) plus a pre-event caution zone that reduces lot size.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import threading
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional


DEFAULT_CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


@dataclass
class MacroEvent:
    """Normalized high/medium-impact economic release event."""

    title: str
    country: str
    impact: str
    timestamp_utc: str
    forecast: str = ""
    previous: str = ""

    def parsed_time(self) -> Optional[datetime]:
        try:
            dt = datetime.fromisoformat(str(self.timestamp_utc))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            return None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class MacroCalendarAssessment:
    """Result of evaluating a UTC timestamp against upcoming macro releases."""

    allowed: bool
    blackout_active: bool
    caution_active: bool
    risk_multiplier: float
    reason: str
    feed_status: str  # "LIVE", "CACHED", "OFFLINE", "UNVERIFIED"
    active_event: Optional[Dict[str, Any]] = None
    next_high_impact_event: Optional[Dict[str, Any]] = None
    minutes_to_next_event: Optional[float] = None
    upcoming_events_24h: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _reject_non_finite(_val: str) -> None:
    raise ValueError("Non-finite JSON constant in calendar payload")


def _validate_finite(obj: Any) -> None:
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, float) and not math.isfinite(cur):
            raise ValueError("Non-finite float in calendar payload")
        if isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)


class MacroCalendarGuard:
    """Thread-safe macro event calendar cache and pre/post news guard."""

    def __init__(
        self,
        cache_path: Optional[Path | str] = None,
        feed_url: str = DEFAULT_CALENDAR_URL,
        cache_ttl_sec: int = 14400,
        request_timeout_sec: float = 6.0,
        offline: bool = False,
    ) -> None:
        self.cache_path = (
            Path(cache_path)
            if cache_path is not None
            else (Path.cwd() / "data" / "macro_calendar_cache.json")
        )
        self.feed_url = str(feed_url or DEFAULT_CALENDAR_URL).strip()
        self.cache_ttl_sec = max(300, int(cache_ttl_sec))
        self.request_timeout_sec = max(1.0, float(request_timeout_sec))
        self.offline = bool(offline)
        self._lock = threading.Lock()
        self._events: List[MacroEvent] = []
        self._last_fetch_epoch: float = 0.0
        self._feed_status: str = "OFFLINE" if self.offline else "UNVERIFIED"
        self._last_error: str = ""
        self._load_cache()

    def _load_cache(self) -> None:
        if not self.cache_path.is_file():
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            fetched_at = float(raw.get("fetched_epoch", 0.0) or 0.0)
            items = raw.get("events", [])
            parsed: List[MacroEvent] = []
            for row in items:
                if not isinstance(row, dict):
                    continue
                ev = MacroEvent(
                    title=str(row.get("title", "")).strip(),
                    country=str(row.get("country", "")).strip().upper(),
                    impact=str(row.get("impact", "")).strip(),
                    timestamp_utc=str(row.get("timestamp_utc", "")).strip(),
                    forecast=str(row.get("forecast", "") or "").strip(),
                    previous=str(row.get("previous", "") or "").strip(),
                )
                if ev.title and ev.parsed_time() is not None:
                    parsed.append(ev)
            self._events = parsed
            self._last_fetch_epoch = fetched_at
            if parsed:
                self._feed_status = "CACHED"
        except Exception:
            pass

    def _save_cache(self, events: List[MacroEvent], fetched_epoch: float) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            payload = {
                "fetched_epoch": fetched_epoch,
                "fetched_utc": datetime.fromtimestamp(fetched_epoch, tz=timezone.utc).isoformat(),
                "feed_url": self.feed_url,
                "events": [e.to_dict() for e in events],
            }
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.cache_path)
        except Exception:
            pass

    def set_events(self, events: List[MacroEvent], status: str = "CACHED") -> None:
        """Directly seed events (useful for deterministic unit tests and manual overrides)."""
        with self._lock:
            self._events = list(events)
            self._last_fetch_epoch = datetime.now(timezone.utc).timestamp()
            self._feed_status = status

    @staticmethod
    def _parse_feed_payload(raw_bytes: bytes) -> List[MacroEvent]:
        data = json.loads(raw_bytes.decode("utf-8", errors="replace"), parse_constant=_reject_non_finite)
        _validate_finite(data)
        if not isinstance(data, list):
            raise ValueError("Expected JSON list from macro calendar feed")

        parsed: List[MacroEvent] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            country = str(item.get("country", "")).strip().upper()
            impact = str(item.get("impact", "")).strip().title()
            title = str(item.get("title", "")).strip()
            raw_date = str(item.get("date", "") or item.get("timestamp_utc", "")).strip()
            if country != "USD" or impact not in ("High", "Medium") or not title or not raw_date:
                continue
            try:
                dt = datetime.fromisoformat(raw_date)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                utc_iso = dt.astimezone(timezone.utc).isoformat()
            except Exception:
                continue
            parsed.append(
                MacroEvent(
                    title=title,
                    country=country,
                    impact=impact,
                    timestamp_utc=utc_iso,
                    forecast=str(item.get("forecast", "") or "").strip(),
                    previous=str(item.get("previous", "") or "").strip(),
                )
            )
        parsed.sort(key=lambda e: e.timestamp_utc)
        return parsed

    def refresh_if_stale(self, force: bool = False) -> str:
        """Refresh USD macro events from remote feed when TTL has expired."""
        with self._lock:
            if self.offline:
                return "OFFLINE"
            now_epoch = datetime.now(timezone.utc).timestamp()
            age = now_epoch - self._last_fetch_epoch
            if not force and self._events and age < self.cache_ttl_sec:
                return self._feed_status

            req = urllib.request.Request(
                self.feed_url,
                headers={"User-Agent": "GoldTradingSystem/1.0"},
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.request_timeout_sec) as resp:
                    if getattr(resp, "status", 200) != 200:
                        raise RuntimeError(f"HTTP {resp.status}")
                    raw_bytes = resp.read()
                events = self._parse_feed_payload(raw_bytes)
                self._events = events
                self._last_fetch_epoch = now_epoch
                self._feed_status = "LIVE"
                self._last_error = ""
                self._save_cache(events, now_epoch)
            except Exception as exc:
                self._last_error = str(exc)
                if self._events:
                    self._feed_status = "CACHED"
                else:
                    self._feed_status = "UNVERIFIED"
            return self._feed_status

    def evaluate(
        self,
        now_utc: Optional[datetime] = None,
        pre_blackout_minutes: int = 20,
        post_blackout_minutes: int = 15,
        caution_window_minutes: int = 60,
        caution_risk_mult: float = 0.50,
        auto_refresh: bool = True,
    ) -> MacroCalendarAssessment:
        """Check whether `now_utc` falls near any Tier-1 High-Impact USD release."""
        if now_utc is None:
            now_dt = datetime.now(timezone.utc)
        elif now_utc.tzinfo is None:
            now_dt = now_utc.replace(tzinfo=timezone.utc)
        else:
            now_dt = now_utc.astimezone(timezone.utc)

        if auto_refresh and not self.offline:
            self.refresh_if_stale()

        with self._lock:
            events_copy = list(self._events)
            status_copy = self._feed_status

        high_events = [
            ev for ev in events_copy if ev.country == "USD" and ev.impact.lower() == "high"
        ]

        active_blackout_ev: Optional[MacroEvent] = None
        active_caution_ev: Optional[MacroEvent] = None
        next_ev: Optional[MacroEvent] = None
        min_future_delta: Optional[float] = None
        upcoming_24h: List[Dict[str, Any]] = []

        for ev in high_events:
            ev_dt = ev.parsed_time()
            if ev_dt is None:
                continue
            diff_min = (ev_dt - now_dt).total_seconds() / 60.0
            if -float(post_blackout_minutes) <= diff_min <= float(pre_blackout_minutes):
                active_blackout_ev = ev
            elif float(pre_blackout_minutes) < diff_min <= float(caution_window_minutes):
                if active_caution_ev is None:
                    active_caution_ev = ev

            if diff_min >= -float(post_blackout_minutes):
                if min_future_delta is None or diff_min < min_future_delta:
                    min_future_delta = round(diff_min, 1)
                    next_ev = ev
                if diff_min <= 1440.0:
                    d = ev.to_dict()
                    d["minutes_from_now"] = round(diff_min, 1)
                    upcoming_24h.append(d)

        if active_blackout_ev is not None:
            ev_d = active_blackout_ev.to_dict()
            return MacroCalendarAssessment(
                allowed=False,
                blackout_active=True,
                caution_active=False,
                risk_multiplier=0.0,
                reason=(
                    f"USD High-Impact news blackout: '{active_blackout_ev.title}' "
                    f"at {active_blackout_ev.timestamp_utc} (window -{pre_blackout_minutes}m/+{post_blackout_minutes}m)."
                ),
                feed_status=status_copy,
                active_event=ev_d,
                next_high_impact_event=ev_d,
                minutes_to_next_event=min_future_delta,
                upcoming_events_24h=upcoming_24h[:5],
            )

        if active_caution_ev is not None:
            ev_d = active_caution_ev.to_dict()
            return MacroCalendarAssessment(
                allowed=True,
                blackout_active=False,
                caution_active=True,
                risk_multiplier=max(0.25, min(1.0, float(caution_risk_mult))),
                reason=(
                    f"Pre-news caution window: '{active_caution_ev.title}' "
                    f"in {min_future_delta}m; lot size scaled {caution_risk_mult:.2f}x."
                ),
                feed_status=status_copy,
                active_event=ev_d,
                next_high_impact_event=next_ev.to_dict() if next_ev else ev_d,
                minutes_to_next_event=min_future_delta,
                upcoming_events_24h=upcoming_24h[:5],
            )

        return MacroCalendarAssessment(
            allowed=True,
            blackout_active=False,
            caution_active=False,
            risk_multiplier=1.0,
            reason="Clear of Tier-1 USD High-Impact macro news blackout.",
            feed_status=status_copy,
            active_event=None,
            next_high_impact_event=next_ev.to_dict() if next_ev else None,
            minutes_to_next_event=min_future_delta,
            upcoming_events_24h=upcoming_24h[:5],
        )
