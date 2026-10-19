"""Multi-Timeframe Data Engine & Vectorized Gold Indicators (`data_engine.py`).

Implements exact Wilder-seeded indicators (`ATR`, `RSI`), `EMA`, Session-Anchored `VWAP`
with standard deviation bands, Asian Session Liquidity Box (`00:00–09:00`), and the
empirical 8-week trailing Maximum Adverse Excursion (`regime8_mae_usd`) metric from
`orca/dca-bot`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Optional

import numpy as np
import pandas as pd

from gold_trading_system.mt5_bridge import MT5GoldBridge, SymbolLiveQuote


def calc_ema(series: pd.Series | np.ndarray, period: int) -> np.ndarray:
    """Compute standard Exponential Moving Average."""
    s = pd.Series(series, dtype="float64")
    return s.ewm(span=period, adjust=False).mean().to_numpy()


def calc_wilder_atr(
    high: pd.Series | np.ndarray,
    low: pd.Series | np.ndarray,
    close: pd.Series | np.ndarray,
    period: int = 14,
) -> np.ndarray:
    """Compute Wilder's Average True Range matching MQL5 `iATR`."""
    h = np.asarray(high, dtype="float64")
    l = np.asarray(low, dtype="float64")
    c = np.asarray(close, dtype="float64")
    n = len(c)
    if n == 0:
        return np.array([], dtype="float64")

    tr = np.empty(n, dtype="float64")
    tr[0] = h[0] - l[0]
    if n > 1:
        prev_c = c[:-1]
        tr[1:] = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - prev_c), np.abs(l[1:] - prev_c)))

    atr = np.empty(n, dtype="float64")
    if n <= period:
        return pd.Series(tr).expanding().mean().to_numpy()

    atr[:period] = np.nan
    atr[period - 1] = np.mean(tr[:period])
    alpha = 1.0 / float(period)
    for i in range(period, n):
        atr[i] = atr[i - 1] * (1.0 - alpha) + tr[i] * alpha
    # Fill leading NaNs with expanding mean so early bars remain usable
    lead_mean = pd.Series(tr[: period - 1]).expanding().mean().to_numpy()
    atr[: period - 1] = lead_mean
    return atr


def calc_wilder_rsi(close: pd.Series | np.ndarray, period: int = 14) -> np.ndarray:
    """Compute Wilder's RSI matching MQL5 `iRSI`."""
    c = np.asarray(close, dtype="float64")
    n = len(c)
    if n < 2:
        return np.full(n, 50.0, dtype="float64")

    deltas = np.diff(c, prepend=c[0])
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)

    avg_gain = np.zeros(n, dtype="float64")
    avg_loss = np.zeros(n, dtype="float64")

    if n <= period:
        return np.full(n, 50.0, dtype="float64")

    avg_gain[period] = np.mean(gains[1 : period + 1])
    avg_loss[period] = np.mean(losses[1 : period + 1])
    alpha = 1.0 / float(period)

    for i in range(period + 1, n):
        avg_gain[i] = avg_gain[i - 1] * (1.0 - alpha) + gains[i] * alpha
        avg_loss[i] = avg_loss[i - 1] * (1.0 - alpha) + losses[i] * alpha

    rsi = np.full(n, 50.0, dtype="float64")
    for i in range(period, n):
        if avg_loss[i] == 0:
            rsi[i] = 100.0
        else:
            rs = avg_gain[i] / avg_loss[i]
            rsi[i] = 100.0 - (100.0 / (1.0 + rs))
    return rsi


def calc_session_vwap_bands(df: pd.DataFrame) -> Dict[str, float]:
    """Compute daily session-anchored VWAP and ±1.5σ / ±2.0σ bands."""
    if df.empty:
        return {
            "vwap": 0.0,
            "vwap_std": 0.0,
            "upper_1_5": 0.0,
            "lower_1_5": 0.0,
            "upper_2_0": 0.0,
            "lower_2_0": 0.0,
        }
    times = pd.to_datetime(df["time"], utc=True)
    last_day = times.iloc[-1].date()
    day_df = df.loc[times.dt.date == last_day].copy()
    if len(day_df) < 3:
        day_df = df.tail(min(len(df), 32)).copy()

    typical = (
        day_df["high"].to_numpy(dtype="float64")
        + day_df["low"].to_numpy(dtype="float64")
        + day_df["close"].to_numpy(dtype="float64")
    ) / 3.0
    vol = np.maximum(day_df["tick_volume"].to_numpy(dtype="float64"), 1.0)
    cum_vol = np.sum(vol)
    vwap = float(np.sum(typical * vol) / cum_vol)
    variance = float(np.sum(vol * ((typical - vwap) ** 2)) / cum_vol)
    std = float(np.sqrt(max(variance, 1e-8)))

    return {
        "vwap": round(vwap, 3),
        "vwap_std": round(std, 3),
        "upper_1_5": round(vwap + 1.5 * std, 3),
        "lower_1_5": round(vwap - 1.5 * std, 3),
        "upper_2_0": round(vwap + 2.0 * std, 3),
        "lower_2_0": round(vwap - 2.0 * std, 3),
    }


def calc_asian_session_box(df_m15_or_h1: pd.DataFrame, point: float = 0.001) -> Dict[str, float]:
    """Compute Asian Session Liquidity Box (`00:00` to `09:00` UTC/Server) for current day."""
    if df_m15_or_h1.empty:
        return {
            "box_valid": 0.0,
            "box_high": 0.0,
            "box_low": 0.0,
            "box_range_usd": 0.0,
            "box_range_points": 0.0,
        }
    times = pd.to_datetime(df_m15_or_h1["time"], utc=True)
    last_date = times.iloc[-1].date()
    mask = (times.dt.date == last_date) & (times.dt.hour >= 0) & (times.dt.hour < 9)
    asian = df_m15_or_h1.loc[mask]

    if len(asian) < 2:
        # Use previous trading day's Asian session if current day just started
        unique_dates = sorted(times.dt.date.unique())
        if len(unique_dates) >= 2:
            prev_date = unique_dates[-2]
            mask = (times.dt.date == prev_date) & (times.dt.hour >= 0) & (times.dt.hour < 9)
            asian = df_m15_or_h1.loc[mask]

    if len(asian) < 2:
        return {
            "box_valid": 0.0,
            "box_high": 0.0,
            "box_low": 0.0,
            "box_range_usd": 0.0,
            "box_range_points": 0.0,
        }

    box_high = float(asian["high"].max())
    box_low = float(asian["low"].min())
    box_range_usd = round(box_high - box_low, 3)
    box_range_pts = round(box_range_usd / point, 0)
    return {
        "box_valid": 1.0,
        "box_high": round(box_high, 3),
        "box_low": round(box_low, 3),
        "box_range_usd": box_range_usd,
        "box_range_points": box_range_pts,
    }


def calc_regime8_mae_usd(df_h1_or_d1: pd.DataFrame) -> float:
    """Estimate trailing 8-week Maximum Adverse Excursion (`regime8`) in USD.

    In `orca/dca-bot`, `regime8 > $88-$90` identifies extreme volatility/liquidation
    regimes where uncapped grids fail and position sizing must be dimmed.
    """
    if df_h1_or_d1.empty or len(df_h1_or_d1) < 10:
        return 45.0
    highs = df_h1_or_d1["high"].to_numpy(dtype="float64")
    lows = df_h1_or_d1["low"].to_numpy(dtype="float64")
    # Rolling 24-bar (or 5-day) swing range quantile as proxy for weekly adverse excursion
    window = min(40, max(5, len(highs) // 4))
    s_high = pd.Series(highs).rolling(window).max()
    s_low = pd.Series(lows).rolling(window).min()
    swings = (s_high - s_low).dropna()
    if swings.empty:
        return float(np.max(highs) - np.min(lows))
    return round(float(np.percentile(swings.to_numpy(), 80)), 2)


@dataclass
class MultiTimeframeGoldSnapshot:
    """Complete multi-timeframe feature & market regime snapshot for XAUUSD."""

    symbol: str
    timestamp: datetime
    bid: float
    ask: float
    spread_points: int
    spread_usd: float
    swap_long_points: float
    swap_short_points: float
    # M1 / M5 fast structure
    m5_ema10: float
    m5_ema30: float
    m5_rsi14: float
    m5_atr14: float
    # M15 intraday core
    m15_close: float
    m15_ema50: float
    m15_ema200: float
    m15_rsi14: float
    m15_atr14: float
    # H1 / H4 / D1 macro structure
    h1_ema30: float
    h1_rsi14: float
    h1_atr14: float
    h4_ema200: float
    d1_atr20: float
    d1_today_range_usd: float
    # Session & VWAP features
    asian_box_valid: bool
    asian_box_high: float
    asian_box_low: float
    asian_box_range_usd: float
    asian_box_range_points: float
    vwap: float
    vwap_std: float
    vwap_upper_1_5: float
    vwap_lower_1_5: float
    vwap_upper_2_0: float
    vwap_lower_2_0: float
    # Volatility regime metric
    regime8_mae_usd: float
    detected_regime: str
    data_quality_ok: bool
    data_notes: Dict[str, float | str] = field(default_factory=dict)

    def to_compact_state_string(self) -> str:
        """Compact state representation for Laya System-1 and FCC System-2 agents."""
        return (
            f"{self.symbol} @ {self.bid:.2f}/{self.ask:.2f} (spread={self.spread_usd:.2f} USD / {self.spread_points} pts) | "
            f"Regime={self.detected_regime} | H4_EMA200={self.h4_ema200:.2f} | M15_EMA200={self.m15_ema200:.2f} | "
            f"H1_RSI14={self.h1_rsi14:.1f} | M15_RSI14={self.m15_rsi14:.1f} | H1_ATR14={self.h1_atr14:.2f} | "
            f"D1_ATR20={self.d1_atr20:.2f} (TodayRange={self.d1_today_range_usd:.2f}) | "
            f"AsianBox=[{self.asian_box_low:.2f}..{self.asian_box_high:.2f}] ({self.asian_box_range_usd:.2f} USD) | "
            f"VWAP={self.vwap:.2f} [1.5s: {self.vwap_lower_1_5:.2f}..{self.vwap_upper_1_5:.2f}] | "
            f"Regime8_MAE={self.regime8_mae_usd:.2f} USD"
        )


class GoldDataEngine:
    """Builds validated multi-timeframe snapshots from live MT5 or historical bars."""

    def __init__(self, bridge: MT5GoldBridge) -> None:
        self.bridge = bridge

    def build_snapshot(self, prefer_live: bool = True) -> MultiTimeframeGoldSnapshot:
        """Fetch M5, M15, H1, H4, D1 bars and compute all Gold features deterministically."""
        quote = self.bridge.get_live_quote()
        df_m5 = self.bridge.fetch_bars("M5", count=250, prefer_live=prefer_live)
        df_m15 = self.bridge.fetch_bars("M15", count=300, prefer_live=prefer_live)
        df_h1 = self.bridge.fetch_bars("H1", count=300, prefer_live=prefer_live)
        df_h4 = self.bridge.fetch_bars("H4", count=250, prefer_live=prefer_live)
        df_d1 = self.bridge.fetch_bars("D1", count=120, prefer_live=prefer_live)

        return self.build_snapshot_from_frames(
            df_m5=df_m5,
            df_m15=df_m15,
            df_h1=df_h1,
            df_h4=df_h4,
            df_d1=df_d1,
            quote=quote,
        )

    def build_snapshot_from_frames(
        self,
        df_m5: pd.DataFrame,
        df_m15: pd.DataFrame,
        df_h1: pd.DataFrame,
        df_h4: pd.DataFrame,
        df_d1: pd.DataFrame,
        quote: Optional[SymbolLiveQuote] = None,
    ) -> MultiTimeframeGoldSnapshot:
        """Compute multi-timeframe snapshot from provided OHLCV frames (used in both live and backtest)."""
        sym = quote.symbol if quote else self.bridge.resolve_gold_symbol()
        point = quote.point if quote else self.bridge.config.symbol_spec.point

        m15_close = float(df_m15["close"].iloc[-1]) if not df_m15.empty else (quote.bid if quote else 4160.0)
        bid = quote.bid if quote else m15_close
        ask = quote.ask if quote else round(m15_close + 240 * point, 3)
        spread_pts = quote.spread_points if quote else 240
        spread_usd = quote.spread_usd if quote else round(240 * point, 3)
        ts = (
            quote.timestamp
            if quote
            else (
                pd.to_datetime(df_m15["time"].iloc[-1], utc=True).to_pydatetime()
                if not df_m15.empty
                else datetime.now(timezone.utc)
            )
        )

        # M5 indicators
        m5_ema10 = float(calc_ema(df_m5["close"], 10)[-1]) if len(df_m5) >= 10 else m15_close
        m5_ema30 = float(calc_ema(df_m5["close"], 30)[-1]) if len(df_m5) >= 30 else m15_close
        m5_rsi14 = float(calc_wilder_rsi(df_m5["close"], 14)[-1]) if len(df_m5) >= 15 else 50.0
        m5_atr14 = float(calc_wilder_atr(df_m5["high"], df_m5["low"], df_m5["close"], 14)[-1]) if len(df_m5) >= 15 else 2.5

        # M15 indicators
        m15_ema50 = float(calc_ema(df_m15["close"], 50)[-1]) if len(df_m15) >= 20 else m15_close
        m15_ema200 = float(calc_ema(df_m15["close"], 200)[-1]) if len(df_m15) >= 50 else m15_close
        m15_rsi14 = float(calc_wilder_rsi(df_m15["close"], 14)[-1]) if len(df_m15) >= 15 else 50.0
        m15_atr14 = float(calc_wilder_atr(df_m15["high"], df_m15["low"], df_m15["close"], 14)[-1]) if len(df_m15) >= 15 else 4.5

        # H1 / H4 / D1 indicators
        h1_ema30 = float(calc_ema(df_h1["close"], 30)[-1]) if len(df_h1) >= 20 else m15_close
        h1_rsi14 = float(calc_wilder_rsi(df_h1["close"], 14)[-1]) if len(df_h1) >= 15 else 50.0
        h1_atr14 = float(calc_wilder_atr(df_h1["high"], df_h1["low"], df_h1["close"], 14)[-1]) if len(df_h1) >= 15 else 10.0

        h4_ema200 = float(calc_ema(df_h4["close"], 200)[-1]) if len(df_h4) >= 30 else m15_close
        d1_atr20 = float(calc_wilder_atr(df_d1["high"], df_d1["low"], df_d1["close"], 20)[-1]) if len(df_d1) >= 20 else 42.0
        d1_today_range = (
            float(df_d1["high"].iloc[-1] - df_d1["low"].iloc[-1])
            if not df_d1.empty
            else h1_atr14 * 2.5
        )

        box = calc_asian_session_box(df_m15 if not df_m15.empty else df_h1, point=point)
        vwap_info = calc_session_vwap_bands(df_m15 if not df_m15.empty else df_h1)
        regime8_mae = calc_regime8_mae_usd(df_h1 if not df_h1.empty else df_m15)

        # Classify market regime deterministically
        trend_dist_atr = abs(m15_close - h4_ema200) / max(h1_atr14, 1.0)
        if regime8_mae >= self.bridge.config.risk.regime8_mae_danger_threshold_usd * 1.35:
            regime = "EXTREME_VOLATILITY_CAUTION"
        elif m15_close > h4_ema200 and m15_close > m15_ema200 and trend_dist_atr >= 0.35:
            regime = "TRENDING_BULL"
        elif m15_close < h4_ema200 and m15_close < m15_ema200 and trend_dist_atr >= 0.35:
            regime = "TRENDING_BEAR"
        else:
            regime = "RANGING_MEAN_REVERT"

        quality_ok = (
            not df_m15.empty
            and not df_h1.empty
            and bid > 1000.0
            and ask >= bid
            and h1_atr14 > 0.1
        )

        return MultiTimeframeGoldSnapshot(
            symbol=sym,
            timestamp=ts,
            bid=round(bid, 3),
            ask=round(ask, 3),
            spread_points=spread_pts,
            spread_usd=round(spread_usd, 3),
            swap_long_points=quote.swap_long if quote else -516.5,
            swap_short_points=quote.swap_short if quote else 0.0,
            m5_ema10=round(m5_ema10, 3),
            m5_ema30=round(m5_ema30, 3),
            m5_rsi14=round(m5_rsi14, 2),
            m5_atr14=round(m5_atr14, 3),
            m15_close=round(m15_close, 3),
            m15_ema50=round(m15_ema50, 3),
            m15_ema200=round(m15_ema200, 3),
            m15_rsi14=round(m15_rsi14, 2),
            m15_atr14=round(m15_atr14, 3),
            h1_ema30=round(h1_ema30, 3),
            h1_rsi14=round(h1_rsi14, 2),
            h1_atr14=round(h1_atr14, 3),
            h4_ema200=round(h4_ema200, 3),
            d1_atr20=round(d1_atr20, 3),
            d1_today_range_usd=round(d1_today_range, 3),
            asian_box_valid=bool(box["box_valid"] > 0.5),
            asian_box_high=box["box_high"],
            asian_box_low=box["box_low"],
            asian_box_range_usd=box["box_range_usd"],
            asian_box_range_points=box["box_range_points"],
            vwap=vwap_info["vwap"],
            vwap_std=vwap_info["vwap_std"],
            vwap_upper_1_5=vwap_info["upper_1_5"],
            vwap_lower_1_5=vwap_info["lower_1_5"],
            vwap_upper_2_0=vwap_info["upper_2_0"],
            vwap_lower_2_0=vwap_info["lower_2_0"],
            regime8_mae_usd=regime8_mae,
            detected_regime=regime,
            data_quality_ok=quality_ok,
        )
