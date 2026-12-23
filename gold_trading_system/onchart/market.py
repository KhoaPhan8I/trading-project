"""Market context sources for the on-chart AGI engine.

- ``compute_indicators``: pure-Python deterministic EMA/RSI/ATR/swing helpers
  (no numpy dependency, identical results in tests and live).
- ``MockMarketSource``: deterministic synthetic XAUUSD bars for the complete
  on-chart demo without MT5 or a live tick feed (``--mock``).
- ``MT5MarketSource``: real MetaTrader5 quotes/bars; raises when MT5 Python is
  unavailable or the terminal is offline (engine turns that into WAIT + error).
"""
from __future__ import annotations

import math
import random
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

TIMEFRAME_SECONDS = {
    "M1": 60, "M5": 300, "M15": 900, "M30": 1800,
    "H1": 3600, "H4": 14400, "D1": 86400,
}


def timeframe_to_seconds(timeframe: str) -> int:
    return int(TIMEFRAME_SECONDS.get(str(timeframe).upper(), 900))


def _sma(values: List[float], period: int) -> Optional[float]:
    if len(values) < period or period <= 0:
        return None
    return sum(values[-period:]) / period


def _ema(values: List[float], period: int) -> Optional[float]:
    if len(values) < period or period <= 0:
        return None
    seed = sum(values[:period]) / period
    k = 2.0 / (period + 1.0)
    ema = seed
    for v in values[period:]:
        ema = v * k + ema * (1.0 - k)
    return ema


def _rsi(closes: List[float], period: int = 14) -> Optional[float]:
    if len(closes) <= period:
        return None
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        if d >= 0:
            gains += d
        else:
            losses -= d
    avg_gain = gains / period
    avg_loss = losses / period
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        gain = max(d, 0.0)
        loss = max(-d, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss <= 1e-12:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _atr(bars: List[Dict[str, float]], period: int = 14) -> Optional[float]:
    if len(bars) <= period:
        return None
    trs: List[float] = []
    for i in range(1, len(bars)):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        pc = float(bars[i - 1]["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < period:
        return None
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def compute_indicators(bars: List[Dict[str, float]]) -> Dict[str, float]:
    """Compute a compact deterministic indicator bundle from OHLC bars."""
    if not bars:
        return {}
    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    close = closes[-1]
    ema20 = _ema(closes, 20)
    ema50 = _ema(closes, 50)
    rsi14 = _rsi(closes, 14)
    atr14 = _atr(bars, 14)
    swing = 20
    recent_high = max(highs[-swing:]) if len(highs) >= 1 else close
    recent_low = min(lows[-swing:]) if len(lows) >= 1 else close
    mom_base = closes[-9] if len(closes) > 8 and closes[-9] != 0 else close
    out: Dict[str, float] = {
        "close": round(close, 4),
        "ema20": round(ema20, 4) if ema20 is not None else round(close, 4),
        "ema50": round(ema50, 4) if ema50 is not None else round(close, 4),
        "rsi14": round(rsi14, 2) if rsi14 is not None else 50.0,
        "atr14": round(atr14, 4) if atr14 is not None else max(round(close * 0.001, 4), 0.5),
        "high20": round(recent_high, 4),
        "low20": round(recent_low, 4),
        "momentum_pct": round((close - mom_base) / mom_base * 100.0, 4) if mom_base else 0.0,
    }
    trend_up = out["ema20"] > out["ema50"]
    out["trend"] = 1.0 if trend_up else (-1.0 if out["ema20"] < out["ema50"] else 0.0)
    return out


class MockMarketSource:
    """Deterministic synthetic XAUUSD feed for the on-chain demo (no MT5)."""

    def __init__(self, symbol: str = "XAUUSDc", timeframe: str = "M15",
                 seed: int = 20261224, start_price: float = 2650.0,
                 bars_seed: int = 160, drift: float = 0.22, spread: float = 0.25) -> None:
        self.symbol = symbol
        self.timeframe = timeframe
        self.seed = int(seed)
        self.rng = random.Random(self.seed)
        self.spread = float(spread)
        self.tf_sec = timeframe_to_seconds(timeframe)
        self.step_index = 0
        self.bars: List[Dict[str, Any]] = []
        price = float(start_price)
        now_bar = int(time.time() // self.tf_sec) * self.tf_sec - bars_seed * self.tf_sec
        # Seed history with an upward drift + small bounded noise (bullish demo).
        rng = random.Random(self.seed)
        self._drift_rng = random.Random(self.seed + 7)
        for i in range(bars_seed):
            t = now_bar + i * self.tf_sec
            drift = drift if i % 23 not in (9, 10) else -drift * 0.6
            o = price
            move = drift + rng.uniform(-0.55, 0.62)
            c = max(1.0, o + move)
            hi = max(o, c) + rng.uniform(0.05, 0.55)
            lo = min(o, c) - rng.uniform(0.05, 0.55)
            self.bars.append({
                "time": t, "open": round(o, 2), "high": round(hi, 2),
                "low": round(lo, 2), "close": round(c, 2), "volume": rng.randint(80, 900),
            })
            price = c

    def _append_bar(self) -> None:
        self.step_index += 1
        rng = self._drift_rng
        self.step_index_last = getattr(self, "step_index_last", 0)
        last_t = self.bars[-1]["time"]
        t = last_t + self.tf_sec
        o = float(self.bars[-1]["close"])
        drift = 0.22 if self.step_index % 11 != 0 else -0.10
        c = max(1.0, o + drift + rng.uniform(-0.45, 0.55))
        hi = max(o, c) + rng.uniform(0.05, 0.45)
        lo = min(o, c) - rng.uniform(0.05, 0.45)
        self.bars.append({
            "time": t, "open": round(o, 2), "high": round(hi, 2),
            "low": round(lo, 2), "close": round(c, 2), "volume": rng.randint(80, 900),
        })
        if len(self.bars) > 400:
            self.bars = self.bars[-300:]

    def get_context(self) -> Dict[str, Any]:
        self._append_bar()
        recent = self.bars[-80:]
        indicators = compute_indicators(recent)
        close = float(recent[-1]["close"])
        bid = round(close, 2)
        ask = round(close + self.spread, 2)
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "source": "mock",
            "bar_time": int(recent[-1]["time"]),
            "bid": bid,
            "ask": ask,
            "spread": round(ask - bid, 3),
            "bars": [
                {"t": int(b["time"]), "o": b["open"], "h": b["high"],
                 "l": b["low"], "c": b["close"]}
                for b in recent[-30:]
            ],
            "indicators": indicators,
        }


class MT5MarketSource:
    """Real MetaTrader5 quote/bar source.  Import is lazy and failure loud."""

    def __init__(self, symbol: str = "XAUUSDc", timeframe: str = "M15") -> None:
        self.symbol = symbol
        self.timeframe = timeframe
        self._mt5 = None

    def _module(self) -> Any:
        if self._mt5 is None:
            try:
                import MetaTrader5 as mt5  # type: ignore
            except Exception as exc:  # pragma: no cover - depends on host
                raise RuntimeError(f"MetaTrader5 python package unavailable: {exc}") from exc
            self._mt5 = mt5
        return self._mt5

    def get_context(self) -> Dict[str, Any]:
        mt5 = self._module()
        if not mt5.initialize():
            raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}")
        tf_map = {
            "M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5, "M15": mt5.TIMEFRAME_M15,
            "M30": mt5.TIMEFRAME_M30, "H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4,
            "D1": mt5.TIMEFRAME_D1,
        }
        tf = tf_map.get(self.timeframe.upper(), mt5.TIMEFRAME_M15)
        rates = mt5.copy_rates_from_pos(self.symbol, tf, 0, 120)
        if rates is None or len(rates) < 10:
            raise RuntimeError(f"MT5 returned no bars for {self.symbol}: {mt5.last_error()}")
        tick = mt5.symbol_info_tick(self.symbol)
        if tick is None or not getattr(tick, "bid", 0) or not getattr(tick, "ask", 0):
            raise RuntimeError(f"MT5 returned no tick for {self.symbol}")
        bars = [
            {"t": int(r["time"]), "o": float(r["open"]), "h": float(r["high"]),
             "l": float(r["low"]), "c": float(r["close"])}
            for r in rates
        ]
        indicators = compute_indicators([{"open": b["o"], "high": b["h"], "low": b["l"], "close": b["c"]} for b in bars])
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "source": "mt5",
            "bar_time": bars[-1]["t"],
            "bid": round(float(tick.bid), 4),
            "ask": round(float(tick.ask), 4),
            "spread": round(max(0.0, float(tick.ask) - float(tick.bid)), 4),
            "bars": bars[-30:],
            "indicators": indicators,
        }
