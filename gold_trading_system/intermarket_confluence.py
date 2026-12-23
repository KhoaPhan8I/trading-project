"""Intermarket confluence scoring + macro-event archive/replay for XAUUSD.

Port of two ideas from the synthesis report (§4.2 #5):
1. `IntermarketConfluenceEngine` (old workspace `confluence_engine.py`): deterministic
   score in [-100, +100] from DXY / US10Y / USOIL / XAUUSD order-block context,
   with +-50 thresholds. Ported as pure scoring functions so it is unit-testable
   without a TradingView JSON file.
2. `MacroEventArchive`: historical macro-event CSV archive (UTC, impact, currency)
   loadable by backtests for news-blackout replay. `MacroCalendarGuard` consumes it
   through `load_archive()`, giving the backtester the same event windows as live.

Source attribution: confluence scoring adapted from `.zcode/workspace/tradingview mcp/
confluence_engine.py`; CSV schema follows `goldbot/backtest/build_news.py`.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from gold_trading_system.macro_calendar import MacroCalendarGuard, MacroEvent

DEFAULT_CONFLUENCE_THRESHOLD = 50.0

# Factor weights copied from the source engine (-100..+100 scale).
DXY_WEIGHT = 35.0
US10Y_WEIGHT = 30.0
USOIL_WEIGHT = 15.0
XAUUSD_WEIGHT = 20.0


@dataclass
class ConfluenceAssessment:
    score: float
    threshold: float
    gold_zone_status: str
    recommendation: str
    trade_direction: Optional[str]
    factors: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    @property
    def bullish(self) -> bool:
        return self.score >= self.threshold and self.trade_direction == "BUY"

    @property
    def bearish(self) -> bool:
        return self.score <= -self.threshold and self.trade_direction == "SELL"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "confluence_score": round(self.score, 1),
            "threshold": self.threshold,
            "gold_zone_status": self.gold_zone_status,
            "recommendation": self.recommendation,
            "trade_direction": self.trade_direction,
            "factors": self.factors,
        }


def _bias_from_order_block(symbol: str, ob_type: str, weight: float, reason: str) -> Dict[str, Any]:
    low = str(ob_type or "").lower()
    if "bearish" in low:
        return {"bias": "BULLISH_FOR_GOLD", "weight": +weight, "reason": reason}
    if "bullish" in low:
        return {"bias": "BEARISH_FOR_GOLD", "weight": -weight, "reason": reason}
    return {"bias": "NEUTRAL", "weight": 0.0, "reason": f"{symbol} OB has no directional bias"}


def score_intermarket_context(
    *,
    dxy_order_block_type: Optional[str] = None,
    us10y_order_block_type: Optional[str] = None,
    usoil_order_block_type: Optional[str] = None,
    xauusd_inside_order_block: bool = False,
    xauusd_order_block_type: Optional[str] = None,
    threshold: float = DEFAULT_CONFLUENCE_THRESHOLD,
) -> ConfluenceAssessment:
    """Deterministic intermarket score from signed order-block context.

    Weights match the source engine: DXY +-35, US10Y +-30, USOIL +-15, XAUUSD +-20.
    DXY and US10Y are inverse to gold; USOIL is positive (inflation proxy).
    """
    score = 0.0
    factors: Dict[str, Dict[str, Any]] = {}

    if dxy_order_block_type:
        f = _bias_from_order_block("DXY", dxy_order_block_type, DXY_WEIGHT, f"DXY at {dxy_order_block_type} OB")
    else:
        f = {"bias": "NEUTRAL", "weight": 0.0, "reason": "No DXY data"}
    score += f["weight"]
    factors["DXY"] = f

    if us10y_order_block_type:
        f = _bias_from_order_block("US10Y", us10y_order_block_type, US10Y_WEIGHT, f"Yields at {us10y_order_block_type} OB")
    else:
        f = {"bias": "NEUTRAL", "weight": 0.0, "reason": "No US10Y data"}
    score += f["weight"]
    factors["US10Y"] = f

    if usoil_order_block_type:
        low = str(usoil_order_block_type or "").lower()
        if "bullish" in low:
            f = {"bias": "BULLISH_FOR_GOLD", "weight": +USOIL_WEIGHT, "reason": "Oil at Bullish OB (inflation hedge)"}
        elif "bearish" in low:
            f = {"bias": "BEARISH_FOR_GOLD", "weight": -USOIL_WEIGHT, "reason": "Oil at Bearish OB"}
        else:
            f = {"bias": "NEUTRAL", "weight": 0.0, "reason": "Oil OB has no directional bias"}
    else:
        f = {"bias": "NEUTRAL", "weight": 0.0, "reason": "No USOIL data"}
    score += f["weight"]
    factors["USOIL"] = f

    gold_signal = "NEUTRAL"
    if xauusd_inside_order_block and xauusd_order_block_type:
        low = str(xauusd_order_block_type).lower()
        if "bullish" in low:
            score += XAUUSD_WEIGHT
            gold_signal = "BUY_ZONE"
            factors["XAUUSD"] = {"bias": "BULLISH_OB", "weight": +XAUUSD_WEIGHT, "reason": "Price inside Bullish OB zone"}
        elif "bearish" in low:
            score -= XAUUSD_WEIGHT
            gold_signal = "SELL_ZONE"
            factors["XAUUSD"] = {"bias": "BEARISH_OB", "weight": -XAUUSD_WEIGHT, "reason": "Price inside Bearish OB zone"}
        else:
            factors["XAUUSD"] = {"bias": "NEUTRAL_OB", "weight": 0.0, "reason": "OB has no directional bias"}
    elif xauusd_order_block_type is not None:
        factors["XAUUSD"] = {"bias": "OUTSIDE_OB", "weight": 0.0, "reason": "Price not currently inside key OB"}
    else:
        factors["XAUUSD"] = {"bias": "NO_DATA", "weight": 0.0, "reason": "No XAUUSD data"}

    recommendation = "HOLD_WAIT"
    trade_direction: Optional[str] = None
    if score >= threshold and gold_signal == "BUY_ZONE":
        recommendation = "HIGH_CONFLUENCE_BUY"
        trade_direction = "BUY"
    elif score <= -threshold and gold_signal == "SELL_ZONE":
        recommendation = "HIGH_CONFLUENCE_SELL"
        trade_direction = "SELL"
    elif gold_signal != "NEUTRAL":
        recommendation = "INTERMARKET_CONFLICT_FILTERED"

    return ConfluenceAssessment(
        score=round(score, 1),
        threshold=float(threshold),
        gold_zone_status=gold_signal,
        recommendation=recommendation,
        trade_direction=trade_direction,
        factors=factors,
    )


def evaluate_smc_feed(feed: Dict[str, Any], threshold: float = DEFAULT_CONFLUENCE_THRESHOLD) -> ConfluenceAssessment:
    """Score a TradingView `smc_multi_feed.json`-style feed dict via the pure scorer."""
    def _find(aliases: Iterable[str]) -> Optional[Dict[str, Any]]:
        for key, val in (feed or {}).items():
            for alias in aliases:
                if alias.lower() in str(key).lower() and isinstance(val, dict):
                    return val
        return None

    def _ob_type(d: Optional[Dict[str, Any]]) -> Optional[str]:
        if not d:
            return None
        ob = d.get("nearest_order_block")
        if isinstance(ob, dict):
            return str(ob.get("type", "")) or None
        return None

    dxy = _find(["DXY", "USDX", "CAPITALCOM:DXY", "TVC:DXY"])
    us10y = _find(["US10Y", "TVC:US10Y"])
    oil = _find(["OIL", "USOIL", "EASYMARKETS:OILUSD", "TVC:USOIL"])
    gold = _find(["XAUUSD", "GOLD", "OANDA:XAUUSD", "FOREXCOM:XAUUSD"])

    return score_intermarket_context(
        dxy_order_block_type=_ob_type(dxy),
        us10y_order_block_type=_ob_type(us10y),
        usoil_order_block_type=_ob_type(oil),
        xauusd_inside_order_block=bool(gold.get("price_inside_ob", False)) if gold else False,
        xauusd_order_block_type=_ob_type(gold),
        threshold=threshold,
    )


class MacroEventArchive:
    """Load/save CSV macro event archive (`time_utc,title,country,impact`).

    Used by backtests to replay news-blackout windows and by `MacroCalendarGuard`
    to evaluate historical timestamps with the same ±window logic as live.
    """

    def __init__(self, path: Optional[Path | str] = None) -> None:
        self.path = Path(path) if path is not None else None

    @staticmethod
    def parse_rows(rows: Iterable[Dict[str, Any]]) -> List[MacroEvent]:
        events: List[MacroEvent] = []
        for row in rows:
            ts = str(row.get("time_utc") or row.get("timestamp_utc") or "").strip()
            if not ts:
                continue
            try:
                dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            except Exception:
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
            events.append(
                MacroEvent(
                    title=str(row.get("title") or row.get("event") or "Untitled"),
                    country=str(row.get("country") or row.get("currency") or "USD").upper(),
                    impact=str(row.get("impact") or "high").lower(),
                    timestamp_utc=dt.isoformat(),
                    forecast=str(row.get("forecast") or ""),
                    previous=str(row.get("previous") or ""),
                )
            )
        events.sort(key=lambda e: e.timestamp_utc)
        return events

    def load(self) -> List[MacroEvent]:
        if self.path is None or not self.path.is_file():
            return []
        with self.path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            return self.parse_rows(reader)

    def load_into_guard(self, guard: MacroCalendarGuard) -> int:
        events = self.load()
        if events:
            guard.set_events(events, status="ARCHIVE")
        return len(events)


def is_news_blackout(
    ts_utc: datetime,
    events: List[MacroEvent],
    pre_minutes: int = 20,
    post_minutes: int = 15,
    country: str = "USD",
) -> bool:
    """True when `ts_utc` falls within [-post, +pre] minutes of a high-impact event."""
    if ts_utc.tzinfo is None:
        ts_utc = ts_utc.replace(tzinfo=timezone.utc)
    else:
        ts_utc = ts_utc.astimezone(timezone.utc)
    for ev in events:
        if ev.country.upper() != country.upper() or ev.impact.lower() != "high":
            continue
        ev_dt = ev.parsed_time()
        if ev_dt is None:
            continue
        delta_min = (ts_utc - ev_dt).total_seconds() / 60.0
        if -float(post_minutes) <= delta_min <= float(pre_minutes):
            return True
    return False
