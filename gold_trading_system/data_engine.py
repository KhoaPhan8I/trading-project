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


def drop_forming_bar(df: pd.DataFrame, bar_minutes: int, now: datetime) -> pd.DataFrame:
    """Drop the last bar when its period has not closed yet.

    Live MT5 rates include the bar that is still printing. Indicators and
    signal fields must use the last closed bar, matching the backtest.
    """
    if df is None or df.empty or "time" not in df.columns:
        return df
    opened = pd.to_datetime(df["time"].iloc[-1], utc=True)
    as_of = pd.Timestamp(now)
    if as_of.tzinfo is None:
        as_of = as_of.tz_localize("UTC")
    else:
        as_of = as_of.tz_convert("UTC")
    if as_of < opened + pd.Timedelta(minutes=bar_minutes):
        return df.iloc[:-1].copy()
    return df


# EMA200 seeded on the first price still carries that seed until the window is long.
# 2000 closed M15 bars leave less than a cent of a $100 seed. 300 bars do not.
M15_HISTORY_BARS = 2000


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


def calc_session_vwap_bands(df: pd.DataFrame, digits: int = 3) -> Dict[str, float]:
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
        "vwap": round(vwap, digits),
        "vwap_std": round(std, digits),
        "upper_1_5": round(vwap + 1.5 * std, digits),
        "lower_1_5": round(vwap - 1.5 * std, digits),
        "upper_2_0": round(vwap + 2.0 * std, digits),
        "lower_2_0": round(vwap - 2.0 * std, digits),
    }


def calc_asian_session_box(df_m15_or_h1: pd.DataFrame, point: float = 0.001, digits: int = 3) -> Dict[str, float]:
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
    box_range_usd = round(box_high - box_low, digits)
    box_range_pts = round(box_range_usd / point, 0)
    return {
        "box_valid": 1.0,
        "box_high": round(box_high, digits),
        "box_low": round(box_low, digits),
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


def detect_fvg_imbalances(
    df: pd.DataFrame, atr: float, min_atr_mult: float = 0.20, digits: int = 3
) -> Dict[str, Any]:
    """Detect 3-bar Fair Value Gaps (FVG) and active mitigation status on closed bars."""
    res: Dict[str, Any] = {
        "bullish_fvg_active": False,
        "bullish_fvg_top": 0.0,
        "bullish_fvg_bottom": 0.0,
        "bullish_fvg_size_usd": 0.0,
        "bearish_fvg_active": False,
        "bearish_fvg_top": 0.0,
        "bearish_fvg_bottom": 0.0,
        "bearish_fvg_size_usd": 0.0,
    }
    n = len(df)
    if n < 3 or atr <= 0:
        return res

    opens = df["open"].to_numpy(dtype="float64")
    highs = df["high"].to_numpy(dtype="float64")
    lows = df["low"].to_numpy(dtype="float64")
    closes = df["close"].to_numpy(dtype="float64")

    min_gap = min_atr_mult * atr
    start_idx = max(2, n - 35)

    # Detect newest active bullish FVG: low[i] > high[i-2], middle candle bullish
    for i in range(n - 1, start_idx - 1, -1):
        if lows[i] > highs[i - 2] and closes[i - 1] > opens[i - 1]:
            gap = lows[i] - highs[i - 2]
            if gap >= min_gap:
                top = float(lows[i])
                bottom = float(highs[i - 2])
                fully_mitigated = False
                for j in range(i + 1, n):
                    if lows[j] <= bottom:
                        fully_mitigated = True
                        break
                if not fully_mitigated:
                    res["bullish_fvg_active"] = True
                    res["bullish_fvg_top"] = round(top, digits)
                    res["bullish_fvg_bottom"] = round(bottom, digits)
                    res["bullish_fvg_size_usd"] = round(gap, digits)
                    break

    # Detect newest active bearish FVG: high[i] < low[i-2], middle candle bearish
    for i in range(n - 1, start_idx - 1, -1):
        if highs[i] < lows[i - 2] and closes[i - 1] < opens[i - 1]:
            gap = lows[i - 2] - highs[i]
            if gap >= min_gap:
                top = float(lows[i - 2])
                bottom = float(highs[i])
                fully_mitigated = False
                for j in range(i + 1, n):
                    if highs[j] >= top:
                        fully_mitigated = True
                        break
                if not fully_mitigated:
                    res["bearish_fvg_active"] = True
                    res["bearish_fvg_top"] = round(top, digits)
                    res["bearish_fvg_bottom"] = round(bottom, digits)
                    res["bearish_fvg_size_usd"] = round(gap, digits)
                    break

    return res


def detect_liquidity_sweeps(
    df: pd.DataFrame, asian_box: Dict[str, float], atr: float, digits: int = 3
) -> Dict[str, Any]:
    """Detect institutional liquidity sweeps (Turtle Soup raids) and reclaims with wick absorption audit."""
    res: Dict[str, Any] = {
        "sweep_detected": False,
        "sweep_side": "NONE",
        "sweep_level": 0.0,
        "sweep_extreme": 0.0,
        "sweep_penetration_atr": 0.0,
        "sweep_wick_ratio": 0.0,
        "sweep_reclaimed": False,
        "sweep_type": "NONE",
    }
    n = len(df)
    if n < 5 or atr <= 0:
        return res

    opens = df["open"].to_numpy(dtype="float64") if "open" in df.columns else df["close"].to_numpy(dtype="float64")
    highs = df["high"].to_numpy(dtype="float64")
    lows = df["low"].to_numpy(dtype="float64")
    closes = df["close"].to_numpy(dtype="float64")

    # 1. Check Asian Box Liquidity Sweeps
    if asian_box.get("box_valid", 0.0) > 0.5:
        box_high = float(asian_box["box_high"])
        box_low = float(asian_box["box_low"])

        # Check last 4 bars for Asian High sweep & reclaim (Buy-side liquidity raid)
        for idx in range(max(0, n - 4), n):
            if highs[idx] > box_high and closes[-1] < box_high:
                sweep_extreme = float(np.max(highs[max(0, n - 4) : n]))
                pen_atr = (sweep_extreme - box_high) / max(1e-6, atr)
                bar_range = max(1e-6, highs[idx] - lows[idx])
                upper_wick = highs[idx] - max(opens[idx], closes[idx])
                wick_ratio = upper_wick / bar_range

                # Certified institutional filter: depth 0.05..1.50 ATR and rejection wick >= 15%
                if 0.05 <= pen_atr <= 1.50 and wick_ratio >= 0.15:
                    res["sweep_detected"] = True
                    res["sweep_side"] = "BUY_SIDE_SWEPT"
                    res["sweep_level"] = round(box_high, digits)
                    res["sweep_extreme"] = round(sweep_extreme, digits)
                    res["sweep_penetration_atr"] = round(pen_atr, 2)
                    res["sweep_wick_ratio"] = round(wick_ratio, 2)
                    res["sweep_reclaimed"] = True
                    res["sweep_type"] = "ASIAN_HIGH"
                    return res

        # Check last 4 bars for Asian Low sweep & reclaim (Sell-side liquidity raid)
        for idx in range(max(0, n - 4), n):
            if lows[idx] < box_low and closes[-1] > box_low:
                sweep_extreme = float(np.min(lows[max(0, n - 4) : n]))
                pen_atr = (box_low - sweep_extreme) / max(1e-6, atr)
                bar_range = max(1e-6, highs[idx] - lows[idx])
                lower_wick = min(opens[idx], closes[idx]) - lows[idx]
                wick_ratio = lower_wick / bar_range

                if 0.05 <= pen_atr <= 1.50 and wick_ratio >= 0.15:
                    res["sweep_detected"] = True
                    res["sweep_side"] = "SELL_SIDE_SWEPT"
                    res["sweep_level"] = round(box_low, digits)
                    res["sweep_extreme"] = round(sweep_extreme, digits)
                    res["sweep_penetration_atr"] = round(pen_atr, 2)
                    res["sweep_wick_ratio"] = round(wick_ratio, 2)
                    res["sweep_reclaimed"] = True
                    res["sweep_type"] = "ASIAN_LOW"
                    return res

    # 2. Check Recent Swing High / Swing Low Sweeps
    lookback = min(25, n - 5)
    hist_highs = highs[-lookback - 4 : -4]
    hist_lows = lows[-lookback - 4 : -4]
    if len(hist_highs) >= 5:
        swing_high = float(np.max(hist_highs))
        swing_low = float(np.min(hist_lows))
        recent_window = min(4, n)

        for idx in range(n - recent_window, n):
            if highs[idx] > swing_high and closes[-1] < swing_high:
                sweep_extreme = float(np.max(highs[n - recent_window : n]))
                pen_atr = (sweep_extreme - swing_high) / max(1e-6, atr)
                bar_range = max(1e-6, highs[idx] - lows[idx])
                upper_wick = highs[idx] - max(opens[idx], closes[idx])
                wick_ratio = upper_wick / bar_range

                if 0.05 <= pen_atr <= 1.50 and wick_ratio >= 0.15:
                    res["sweep_detected"] = True
                    res["sweep_side"] = "BUY_SIDE_SWEPT"
                    res["sweep_level"] = round(swing_high, digits)
                    res["sweep_extreme"] = round(sweep_extreme, digits)
                    res["sweep_penetration_atr"] = round(pen_atr, 2)
                    res["sweep_wick_ratio"] = round(wick_ratio, 2)
                    res["sweep_reclaimed"] = True
                    res["sweep_type"] = "SWING_HIGH"
                    return res

        for idx in range(n - recent_window, n):
            if lows[idx] < swing_low and closes[-1] > swing_low:
                sweep_extreme = float(np.min(lows[n - recent_window : n]))
                pen_atr = (swing_low - sweep_extreme) / max(1e-6, atr)
                bar_range = max(1e-6, highs[idx] - lows[idx])
                lower_wick = min(opens[idx], closes[idx]) - lows[idx]
                wick_ratio = lower_wick / bar_range

                if 0.05 <= pen_atr <= 1.50 and wick_ratio >= 0.15:
                    res["sweep_detected"] = True
                    res["sweep_side"] = "SELL_SIDE_SWEPT"
                    res["sweep_level"] = round(swing_low, digits)
                    res["sweep_extreme"] = round(sweep_extreme, digits)
                    res["sweep_penetration_atr"] = round(pen_atr, 2)
                    res["sweep_wick_ratio"] = round(wick_ratio, 2)
                    res["sweep_reclaimed"] = True
                    res["sweep_type"] = "SWING_LOW"
                    return res

    return res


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
    # Causal M15 trigger state. Defaults keep older fixtures from inventing a breakout.
    m15_prev_close: float = 0.0
    m15_prev2_close: float = 0.0
    m15_ema20: float = 0.0
    m15_ema200_slope: float = 0.0
    m15_prev_high: float = 0.0
    m15_prev_low: float = 0.0
    m15_prev2_high: float = 0.0
    m15_prev2_low: float = 0.0
    m15_prev_rsi: float = 50.0
    m15_closed_bars: int = 0
    # Institutional Order Flow & Liquidity features
    bullish_fvg_active: bool = False
    bullish_fvg_top: float = 0.0
    bullish_fvg_bottom: float = 0.0
    bullish_fvg_size_usd: float = 0.0
    bearish_fvg_active: bool = False
    bearish_fvg_top: float = 0.0
    bearish_fvg_bottom: float = 0.0
    bearish_fvg_size_usd: float = 0.0
    liquidity_sweep_detected: bool = False
    liquidity_sweep_side: str = "NONE"
    liquidity_sweep_level: float = 0.0
    liquidity_sweep_reclaimed: bool = False
    liquidity_sweep_type: str = "NONE"
    liquidity_sweep_extreme: float = 0.0
    liquidity_sweep_penetration_atr: float = 0.0
    liquidity_sweep_wick_ratio: float = 0.0
    # Multi-timeframe H4 Institutional Breakout Pullback features
    h4_close: float = 0.0
    h4_ema50: float = 0.0
    h4_rsi14: float = 50.0
    h4_atr14: float = 15.0
    h4_donchian_high_20: float = 0.0
    h4_donchian_low_20: float = 0.0
    h4_breakout_up_detected: bool = False
    h4_breakout_down_detected: bool = False
    # Multi-timeframe M30 Institutional VWAP Pullback features
    m30_close: float = 0.0
    m30_open: float = 0.0
    m30_high: float = 0.0
    m30_low: float = 0.0
    m30_prev_low: float = 0.0
    m30_prev_high: float = 0.0
    m30_vwap: float = 0.0
    m30_vwap_std: float = 0.0
    m30_atr14: float = 7.0
    h4_macro_trend_dir: int = 0  # +1 Bull (H4>EMA50>EMA200), -1 Bear (H4<EMA50<EMA200), 0 Neutral
    # Closed higher-timeframe & M15 momentum/squeeze extensions
    m15_open: float = 0.0
    m15_high: float = 0.0
    m15_low: float = 0.0
    m15_adx14: float = 0.0
    m15_swing_low_4: float = 0.0
    m15_swing_high_4: float = 0.0
    h1_open: float = 0.0
    h1_high: float = 0.0
    h1_low: float = 0.0
    h1_close: float = 0.0
    h1_prev_close: float = 0.0
    h1_ema20: float = 0.0
    h1_ema50: float = 0.0
    h1_ema200: float = 0.0
    h1_adx14: float = 0.0
    h1_ema20_slope5: float = 0.0
    h1_donchian_high_20: float = 0.0
    h1_donchian_low_20: float = 0.0
    h1_donchian_high_40: float = 0.0
    h1_donchian_low_40: float = 0.0
    h1_squeeze_up_break: bool = False
    h1_squeeze_down_break: bool = False
    h1_new_bar_open: bool = False
    h4_ema20: float = 0.0
    h4_adx14: float = 0.0
    h4_ema20_slope5: float = 0.0
    d1_close: float = 0.0
    d1_ema20: float = 0.0
    d1_ema50: float = 0.0

    @property
    def order_flow(self) -> Dict[str, Any]:
        """Structured dictionary of institutional order flow, FVG, and liquidity sweeps."""
        return {
            "bullish_fvg_active": self.bullish_fvg_active,
            "bullish_fvg_top": self.bullish_fvg_top,
            "bullish_fvg_bottom": self.bullish_fvg_bottom,
            "bullish_fvg_size_usd": self.bullish_fvg_size_usd,
            "bearish_fvg_active": self.bearish_fvg_active,
            "bearish_fvg_top": self.bearish_fvg_top,
            "bearish_fvg_bottom": self.bearish_fvg_bottom,
            "bearish_fvg_size_usd": self.bearish_fvg_size_usd,
            "liquidity_sweep_detected": self.liquidity_sweep_detected,
            "liquidity_sweep_side": self.liquidity_sweep_side,
            "liquidity_sweep_level": self.liquidity_sweep_level,
            "liquidity_sweep_reclaimed": self.liquidity_sweep_reclaimed,
            "liquidity_sweep_type": self.liquidity_sweep_type,
            "liquidity_sweeps": {
                "detected": self.liquidity_sweep_detected,
                "side": self.liquidity_sweep_side,
                "level": self.liquidity_sweep_level,
                "reclaimed": self.liquidity_sweep_reclaimed,
                "type": self.liquidity_sweep_type,
            },
            "fvg_imbalances": {
                "bullish_active": self.bullish_fvg_active,
                "bearish_active": self.bearish_fvg_active,
                "unmitigated_fvgs": (
                    [{"side": "BULL", "top": self.bullish_fvg_top, "bottom": self.bullish_fvg_bottom}]
                    if self.bullish_fvg_active
                    else []
                )
                + (
                    [{"side": "BEAR", "top": self.bearish_fvg_top, "bottom": self.bearish_fvg_bottom}]
                    if self.bearish_fvg_active
                    else []
                ),
            },
        }

    def to_compact_state_string(self) -> str:
        """Compact state representation for Laya System-1 and FCC System-2 agents."""
        ref = self.bid if self.bid > 0 else 2350.0
        d = 5 if ref < 10.0 else (3 if ref < 1000.0 else 2)
        fvg_str = f"Bull:{self.bullish_fvg_active} Bear:{self.bearish_fvg_active}"
        sweep_str = (
            f"{self.liquidity_sweep_side}@{self.liquidity_sweep_level:.{d}f}"
            if self.liquidity_sweep_detected
            else "NONE"
        )
        return (
            f"{self.symbol} @ {self.bid:.{d}f}/{self.ask:.{d}f} (spread={self.spread_usd:.{d}f} / {self.spread_points} pts) | "
            f"Regime={self.detected_regime} | H4_EMA200={self.h4_ema200:.{d}f} | M15_EMA200={self.m15_ema200:.{d}f} | "
            f"H1_RSI14={self.h1_rsi14:.1f} | M15_RSI14={self.m15_rsi14:.1f} | H1_ATR14={self.h1_atr14:.{d}f} | "
            f"D1_ATR20={self.d1_atr20:.{d}f} (TodayRange={self.d1_today_range_usd:.{d}f}) | "
            f"AsianBox=[{self.asian_box_low:.{d}f}..{self.asian_box_high:.{d}f}] ({self.asian_box_range_usd:.{d}f}) | "
            f"VWAP={self.vwap:.{d}f} [1.5s: {self.vwap_lower_1_5:.{d}f}..{self.vwap_upper_1_5:.{d}f}] | "
            f"M30_VWAP={self.m30_vwap:.{d}f} (std={self.m30_vwap_std:.{d}f}) | "
            f"H4_Donchian=[{self.h4_donchian_low_20:.{d}f}..{self.h4_donchian_high_20:.{d}f}] | "
            f"FVG=[{fvg_str}] | Sweep=[{sweep_str}] | "
            f"Regime8_MAE={self.regime8_mae_usd:.2f} USD"
        )


class GoldDataEngine:
    """Builds validated multi-timeframe snapshots from live MT5 or historical bars."""

    def __init__(self, bridge: MT5GoldBridge) -> None:
        self.bridge = bridge

    def build_snapshot(
        self, prefer_live: bool = True, symbol: Optional[str] = None
    ) -> MultiTimeframeGoldSnapshot:
        """Fetch M5, M15, H1, H4, D1 bars and compute all features deterministically."""
        sym = self.bridge.resolve_symbol(symbol)
        quote = self.bridge.get_live_quote(symbol=sym)
        df_m5 = self.bridge.fetch_bars("M5", count=255, prefer_live=prefer_live, symbol=sym)
        df_m15 = self.bridge.fetch_bars("M15", count=M15_HISTORY_BARS + 5, prefer_live=prefer_live, symbol=sym)
        df_h1 = self.bridge.fetch_bars("H1", count=305, prefer_live=prefer_live, symbol=sym)
        df_h4 = self.bridge.fetch_bars("H4", count=255, prefer_live=prefer_live, symbol=sym)
        df_d1 = self.bridge.fetch_bars("D1", count=125, prefer_live=prefer_live, symbol=sym)

        return self.build_snapshot_from_frames(
            df_m5=df_m5,
            df_m15=df_m15,
            df_h1=df_h1,
            df_h4=df_h4,
            df_d1=df_d1,
            quote=quote,
            symbol=sym,
        )

    def build_snapshot_from_frames(
        self,
        df_m5: pd.DataFrame,
        df_m15: pd.DataFrame,
        df_h1: pd.DataFrame,
        df_h4: pd.DataFrame,
        df_d1: pd.DataFrame,
        quote: Optional[SymbolLiveQuote] = None,
        symbol: Optional[str] = None,
    ) -> MultiTimeframeGoldSnapshot:
        """Compute multi-timeframe snapshot from provided OHLCV frames (used in both live and backtest)."""
        as_of = quote.timestamp if quote is not None else datetime.now(timezone.utc)
        df_m5 = drop_forming_bar(df_m5, 5, as_of)
        df_m15 = drop_forming_bar(df_m15, 15, as_of)
        df_h1 = drop_forming_bar(df_h1, 60, as_of)
        df_h4 = drop_forming_bar(df_h4, 240, as_of)
        df_d1 = drop_forming_bar(df_d1, 1440, as_of)

        sym = symbol or (quote.symbol if quote else self.bridge.resolve_symbol())
        spec = self.bridge.get_symbol_spec(sym)
        point = quote.point if quote else spec.point
        digits = max(int(getattr(spec, "digits", 3) or 3), 2)

        m15_close = float(df_m15["close"].iloc[-1]) if not df_m15.empty else (quote.bid if quote else 4160.0)
        bid = quote.bid if quote else m15_close
        ask = quote.ask if quote else round(m15_close + 240 * point, digits)
        spread_pts = quote.spread_points if quote else 240
        spread_usd = quote.spread_usd if quote else round(240 * point, digits)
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
        m15_ema20_arr = calc_ema(df_m15["close"], 20) if len(df_m15) >= 20 else np.array([])
        m15_ema200_arr = calc_ema(df_m15["close"], 200) if len(df_m15) >= 50 else np.array([])
        m15_rsi_arr = calc_wilder_rsi(df_m15["close"], 14) if len(df_m15) >= 15 else np.array([])
        m15_ema50 = float(calc_ema(df_m15["close"], 50)[-1]) if len(df_m15) >= 20 else m15_close
        m15_ema200 = float(m15_ema200_arr[-1]) if len(m15_ema200_arr) else m15_close
        m15_ema20 = float(m15_ema20_arr[-1]) if len(m15_ema20_arr) else m15_close
        m15_rsi14 = float(m15_rsi_arr[-1]) if len(m15_rsi_arr) else 50.0
        m15_atr14 = float(calc_wilder_atr(df_m15["high"], df_m15["low"], df_m15["close"], 14)[-1]) if len(df_m15) >= 15 else 4.5
        m15_prev_close = float(df_m15["close"].iloc[-2]) if len(df_m15) >= 2 else m15_close
        m15_prev2_close = float(df_m15["close"].iloc[-3]) if len(df_m15) >= 3 else m15_prev_close
        m15_prev_high = float(df_m15["high"].iloc[-2]) if len(df_m15) >= 2 else m15_close
        m15_prev_low = float(df_m15["low"].iloc[-2]) if len(df_m15) >= 2 else m15_close
        m15_prev2_high = float(df_m15["high"].iloc[-3]) if len(df_m15) >= 3 else m15_prev_high
        m15_prev2_low = float(df_m15["low"].iloc[-3]) if len(df_m15) >= 3 else m15_prev_low
        m15_prev_rsi = float(m15_rsi_arr[-2]) if len(m15_rsi_arr) >= 2 else m15_rsi14
        m15_ema200_slope = (
            float(m15_ema200_arr[-1] - m15_ema200_arr[-9])
            if len(m15_ema200_arr) >= 9
            else 0.0
        )

        # H1 / H4 / D1 indicators
        h1_ema30 = float(calc_ema(df_h1["close"], 30)[-1]) if len(df_h1) >= 20 else m15_close
        h1_rsi14 = float(calc_wilder_rsi(df_h1["close"], 14)[-1]) if len(df_h1) >= 15 else 50.0
        h1_atr14 = float(calc_wilder_atr(df_h1["high"], df_h1["low"], df_h1["close"], 14)[-1]) if len(df_h1) >= 15 else 10.0

        h4_close = float(df_h4["close"].iloc[-1]) if not df_h4.empty else m15_close
        h4_ema50 = float(calc_ema(df_h4["close"], 50)[-1]) if len(df_h4) >= 20 else h4_close
        h4_ema200 = float(calc_ema(df_h4["close"], 200)[-1]) if len(df_h4) >= 30 else m15_close
        h4_rsi14 = float(calc_wilder_rsi(df_h4["close"], 14)[-1]) if len(df_h4) >= 15 else 50.0
        h4_atr14 = float(calc_wilder_atr(df_h4["high"], df_h4["low"], df_h4["close"], 14)[-1]) if len(df_h4) >= 15 else 15.0

        if len(df_h4) >= 25:
            # Decoupled 20-bar Donchian window strictly prior to the 5-bar breakout+pullback window
            h4_donchian_high_20 = float(np.max(df_h4["high"].iloc[-25:-5]))
            h4_donchian_low_20 = float(np.min(df_h4["low"].iloc[-25:-5]))
            h4_breakout_up = any(
                float(df_h4["close"].iloc[-k]) > h4_donchian_high_20 + 0.25 * h4_atr14
                for k in (2, 3, 4, 5)
                if k <= len(df_h4)
            )
            h4_breakout_down = any(
                float(df_h4["close"].iloc[-k]) < h4_donchian_low_20 - 0.25 * h4_atr14
                for k in (2, 3, 4, 5)
                if k <= len(df_h4)
            )
        elif len(df_h4) >= 22:
            h4_donchian_high_20 = float(np.max(df_h4["high"].iloc[:-5]))
            h4_donchian_low_20 = float(np.min(df_h4["low"].iloc[:-5]))
            h4_breakout_up = any(
                float(df_h4["close"].iloc[-k]) > h4_donchian_high_20 + 0.25 * h4_atr14
                for k in (2, 3, 4, 5)
                if k <= len(df_h4)
            )
            h4_breakout_down = any(
                float(df_h4["close"].iloc[-k]) < h4_donchian_low_20 - 0.25 * h4_atr14
                for k in (2, 3, 4, 5)
                if k <= len(df_h4)
            )
        else:
            h4_donchian_high_20 = h4_close + 20.0 * max(point * 100.0, 0.001)
            h4_donchian_low_20 = h4_close - 20.0 * max(point * 100.0, 0.001)
            h4_breakout_up = False
            h4_breakout_down = False

        # Macro trend alignment
        if h4_close > h4_ema50 > h4_ema200:
            h4_macro_trend_dir = 1
        elif h4_close < h4_ema50 < h4_ema200:
            h4_macro_trend_dir = -1
        else:
            h4_macro_trend_dir = 0

        # Resample M30 for M30 Institutional VWAP Pullback
        m30_close = m15_close
        m30_open = m15_close
        m30_high = m15_close
        m30_low = m15_close
        m30_prev_low = m15_close
        m30_prev_high = m15_close
        m30_vwap = m15_close
        m30_vwap_std = max(m15_atr14 * 0.5, point * 10.0)
        m30_atr14 = m15_atr14 * 1.4

        if not df_m15.empty and len(df_m15) >= 20:
            try:
                indexed_m15 = df_m15.set_index("time")
                agg_dict = {"open": "first", "high": "max", "low": "min", "close": "last"}
                if "tick_volume" in indexed_m15.columns:
                    agg_dict["tick_volume"] = "sum"
                df_m30 = indexed_m15.resample("30min", label="left", closed="left").agg(agg_dict).dropna(subset=["close"]).reset_index()
                if len(df_m30) >= 15:
                    m30_close = float(df_m30["close"].iloc[-1])
                    m30_open = float(df_m30["open"].iloc[-1])
                    m30_high = float(df_m30["high"].iloc[-1])
                    m30_low = float(df_m30["low"].iloc[-1])
                    m30_prev_low = float(df_m30["low"].iloc[-2]) if len(df_m30) >= 2 else m30_low
                    m30_prev_high = float(df_m30["high"].iloc[-2]) if len(df_m30) >= 2 else m30_high
                    m30_atr14_arr = calc_wilder_atr(df_m30["high"], df_m30["low"], df_m30["close"], 14)
                    m30_atr14 = float(m30_atr14_arr[-1]) if len(m30_atr14_arr) >= 1 else m30_atr14

                    # Daily VWAP on M30 with rolling fallback near 00:00 UTC midnight reset
                    m30_times = pd.to_datetime(df_m30["time"], utc=True)
                    cur_day = m30_times.iloc[-1].date()
                    day_m30 = df_m30[m30_times.dt.date == cur_day]
                    if len(day_m30) < 3:
                        day_m30 = df_m30.tail(min(len(df_m30), 24))
                    if len(day_m30) >= 2:
                        typ_m30 = (day_m30["high"] + day_m30["low"] + day_m30["close"]) / 3.0
                        vol_m30 = np.maximum(day_m30["tick_volume"].to_numpy(dtype="float64") if "tick_volume" in day_m30.columns else np.ones(len(day_m30)), 1.0)
                        tot_vol = float(np.sum(vol_m30))
                        if tot_vol > 0:
                            m30_vwap = float(np.sum(typ_m30 * vol_m30) / tot_vol)
                            m30_vwap_std = float(np.sqrt(max(np.sum(vol_m30 * (typ_m30 - m30_vwap) ** 2) / tot_vol, 1e-10)))
            except Exception:
                pass

        d1_atr20 = float(calc_wilder_atr(df_d1["high"], df_d1["low"], df_d1["close"], 20)[-1]) if len(df_d1) >= 20 else 42.0
        d1_today_range = (
            float(df_d1["high"].iloc[-1] - df_d1["low"].iloc[-1])
            if not df_d1.empty
            else h1_atr14 * 2.5
        )

        # --- Closed M15 / H1 / H4 / D1 Extensions for High-PF XAUUSDc Alpha Strategies ---
        m15_open = float(df_m15["open"].iloc[-1]) if not df_m15.empty else m15_close
        m15_high = float(df_m15["high"].iloc[-1]) if not df_m15.empty else m15_close
        m15_low = float(df_m15["low"].iloc[-1]) if not df_m15.empty else m15_close
        m15_adx14 = (
            float(
                calc_adx(
                    df_m15["high"].to_numpy(dtype="float64"),
                    df_m15["low"].to_numpy(dtype="float64"),
                    df_m15["close"].to_numpy(dtype="float64"),
                    14,
                )[-1]
            )
            if len(df_m15) >= 29
            else 0.0
        )
        m15_swing_low_4 = float(np.min(df_m15["low"].iloc[-4:])) if len(df_m15) >= 4 else m15_low
        m15_swing_high_4 = float(np.max(df_m15["high"].iloc[-4:])) if len(df_m15) >= 4 else m15_high

        if not df_h1.empty:
            h1_o_arr = df_h1["open"].to_numpy(dtype="float64")
            h1_h_arr = df_h1["high"].to_numpy(dtype="float64")
            h1_l_arr = df_h1["low"].to_numpy(dtype="float64")
            h1_c_arr = df_h1["close"].to_numpy(dtype="float64")
            h1_open = float(h1_o_arr[-1])
            h1_high = float(h1_h_arr[-1])
            h1_low = float(h1_l_arr[-1])
            h1_close = float(h1_c_arr[-1])
            h1_prev_close = float(h1_c_arr[-2]) if len(h1_c_arr) >= 2 else h1_close
            h1_e20_arr = calc_ema(h1_c_arr, 20)
            h1_ema20 = float(h1_e20_arr[-1])
            h1_ema20_slope5 = float(h1_e20_arr[-1] - h1_e20_arr[-6]) if len(h1_e20_arr) >= 6 else 0.0
            h1_ema50 = float(calc_ema(h1_c_arr, 50)[-1]) if len(h1_c_arr) >= 20 else h1_close
            h1_ema200 = float(calc_ema(h1_c_arr, 200)[-1]) if len(h1_c_arr) >= 30 else h1_close
            h1_adx14 = float(calc_adx(h1_h_arr, h1_l_arr, h1_c_arr, 14)[-1]) if len(h1_c_arr) >= 29 else 0.0
            h1_donchian_high_20 = float(np.max(h1_h_arr[-21:-1])) if len(h1_h_arr) >= 21 else 0.0
            h1_donchian_low_20 = float(np.min(h1_l_arr[-21:-1])) if len(h1_l_arr) >= 21 else 0.0
            h1_donchian_high_40 = float(np.max(h1_h_arr[-41:-1])) if len(h1_h_arr) >= 41 else 0.0
            h1_donchian_low_40 = float(np.min(h1_l_arr[-41:-1])) if len(h1_l_arr) >= 41 else 0.0
            h1_squeeze_up_break = False
            h1_squeeze_down_break = False
            if len(h1_c_arr) >= 29:
                h1_atr_arr = calc_wilder_atr(h1_h_arr, h1_l_arr, h1_c_arr, 14)
                h1_sma20 = pd.Series(h1_c_arr).rolling(20).mean().to_numpy()
                h1_std20 = pd.Series(h1_c_arr).rolling(20).std().to_numpy()
                h1_bbu = h1_sma20 + 2.0 * h1_std20
                h1_bbd = h1_sma20 - 2.0 * h1_std20
                h1_kcu = h1_e20_arr + 1.5 * h1_atr_arr
                h1_kcd = h1_e20_arr - 1.5 * h1_atr_arr
                h1_sqz = (h1_bbu < h1_kcu) & (h1_bbd > h1_kcd)
                was_squeezed = bool(np.any(h1_sqz[-9:-1]))
                if was_squeezed and np.isfinite(h1_bbu[-1]) and np.isfinite(h1_bbd[-1]):
                    h1_squeeze_up_break = bool((h1_close > float(h1_bbu[-1])) and (h1_close > h1_open))
                    h1_squeeze_down_break = bool((h1_close < float(h1_bbd[-1])) and (h1_close < h1_open))
        else:
            h1_open = h1_high = h1_low = h1_close = h1_prev_close = m15_close
            h1_ema20 = h1_ema50 = h1_ema200 = m15_close
            h1_ema20_slope5 = h1_adx14 = 0.0
            h1_donchian_high_20 = h1_donchian_low_20 = 0.0
            h1_donchian_high_40 = h1_donchian_low_40 = 0.0
            h1_squeeze_up_break = h1_squeeze_down_break = False

        h1_new_bar_open = False
        if not df_h1.empty and "time" in df_h1.columns:
            try:
                last_h1_ts = pd.Timestamp(df_h1["time"].iloc[-1])
                if last_h1_ts.tzinfo is None:
                    last_h1_ts = last_h1_ts.tz_localize("UTC")
                else:
                    last_h1_ts = last_h1_ts.tz_convert("UTC")
                h1_closed_ts = last_h1_ts + pd.Timedelta(hours=1)
                if quote is not None and getattr(quote, "timestamp", None) is not None:
                    q_eval_ts = pd.Timestamp(quote.timestamp)
                    if q_eval_ts.tzinfo is None:
                        q_eval_ts = q_eval_ts.tz_localize("UTC")
                    else:
                        q_eval_ts = q_eval_ts.tz_convert("UTC")
                    sec_since_h1 = (q_eval_ts - h1_closed_ts).total_seconds()
                    h1_new_bar_open = bool(0.0 <= sec_since_h1 < 900.0)
                elif not df_m15.empty and "time" in df_m15.columns:
                    last_m15_ts = pd.Timestamp(df_m15["time"].iloc[-1])
                    if last_m15_ts.tzinfo is None:
                        last_m15_ts = last_m15_ts.tz_localize("UTC")
                    else:
                        last_m15_ts = last_m15_ts.tz_convert("UTC")
                    m15_closed_ts = last_m15_ts + pd.Timedelta(minutes=15)
                    h1_new_bar_open = bool(abs((m15_closed_ts - h1_closed_ts).total_seconds()) < 90.0)
            except Exception:
                h1_new_bar_open = False

        if not df_h4.empty:
            h4_h_arr = df_h4["high"].to_numpy(dtype="float64")
            h4_l_arr = df_h4["low"].to_numpy(dtype="float64")
            h4_c_arr = df_h4["close"].to_numpy(dtype="float64")
            h4_e20_arr = calc_ema(h4_c_arr, 20)
            h4_ema20 = float(h4_e20_arr[-1])
            h4_ema20_slope5 = float(h4_e20_arr[-1] - h4_e20_arr[-6]) if len(h4_e20_arr) >= 6 else 0.0
            h4_adx14 = float(calc_adx(h4_h_arr, h4_l_arr, h4_c_arr, 14)[-1]) if len(h4_c_arr) >= 29 else 0.0
        else:
            h4_ema20 = h4_close
            h4_ema20_slope5 = h4_adx14 = 0.0

        if not df_d1.empty:
            d1_c_arr = df_d1["close"].to_numpy(dtype="float64")
            d1_close = float(d1_c_arr[-1])
            d1_ema20 = float(calc_ema(d1_c_arr, 20)[-1]) if len(d1_c_arr) >= 15 else d1_close
            d1_ema50 = float(calc_ema(d1_c_arr, 50)[-1]) if len(d1_c_arr) >= 20 else d1_close
        else:
            d1_close = d1_ema20 = d1_ema50 = h4_close

        box = calc_asian_session_box(df_m15 if not df_m15.empty else df_h1, point=point, digits=digits)
        vwap_info = calc_session_vwap_bands(df_m15 if not df_m15.empty else df_h1, digits=digits)
        regime8_mae = calc_regime8_mae_usd(df_h1 if not df_h1.empty else df_m15)
        fvg_info = detect_fvg_imbalances(df_m15 if not df_m15.empty else df_h1, atr=m15_atr14, digits=digits)
        sweep_info = detect_liquidity_sweeps(df_m15 if not df_m15.empty else df_h1, asian_box=box, atr=m15_atr14, digits=digits)

        # Classify market regime deterministically using asset-appropriate volatility thresholds
        is_gold_sym = "XAU" in sym.upper() or "GOLD" in sym.upper()
        is_crypto_sym = any(c in sym.upper() for c in ("BTC", "ETH", "SOL", "XRP"))
        if is_gold_sym:
            extreme_mae_threshold = self.bridge.config.risk.regime8_mae_danger_threshold_usd * 1.35
        elif is_crypto_sym:
            extreme_mae_threshold = max(bid * 0.065, 500.0)
        else:
            extreme_mae_threshold = max(bid * 0.025, 0.02)

        trend_dist_atr = abs(m15_close - h4_ema200) / max(h1_atr14, 1e-6)
        if regime8_mae >= extreme_mae_threshold:
            regime = "EXTREME_VOLATILITY_CAUTION"
        elif m15_close > h4_ema200 and m15_close > m15_ema200 and trend_dist_atr >= 0.35:
            regime = "TRENDING_BULL"
        elif m15_close < h4_ema200 and m15_close < m15_ema200 and trend_dist_atr >= 0.35:
            regime = "TRENDING_BEAR"
        else:
            regime = "RANGING_MEAN_REVERT"

        min_price = 500.0 if is_gold_sym else 1e-6
        min_h1_atr = 0.1 if is_gold_sym else 1e-6
        quality_issues: list[str] = []
        if df_m15.empty:
            quality_issues.append("empty_m15")
        if df_h1.empty:
            quality_issues.append("empty_h1")
        if not (np.isfinite(bid) and np.isfinite(ask) and np.isfinite(m15_close) and np.isfinite(h1_atr14)):
            quality_issues.append("non_finite_quote_or_atr")
        if bid <= min_price or ask < bid or h1_atr14 <= min_h1_atr:
            quality_issues.append("invalid_price_or_atr_bounds")

        if not df_m15.empty:
            ohlc_cols = [c for c in ("open", "high", "low", "close") if c in df_m15.columns]
            if ohlc_cols:
                arr = df_m15[ohlc_cols].to_numpy(dtype="float64")
                if not np.all(np.isfinite(arr)):
                    quality_issues.append("nan_or_inf_in_m15_ohlc")
            if "time" in df_m15.columns:
                m15_times = pd.to_datetime(df_m15["time"], utc=True)
                if not m15_times.is_monotonic_increasing:
                    quality_issues.append("non_monotonic_m15_timestamps")
                if quote is not None and getattr(quote, "timestamp", None) is not None:
                    q_ts = pd.Timestamp(quote.timestamp)
                    if q_ts.tzinfo is None:
                        q_ts = q_ts.tz_localize("UTC")
                    else:
                        q_ts = q_ts.tz_convert("UTC")
                    last_bar_ts = m15_times.iloc[-1]
                    gap_hours = (q_ts - last_bar_ts).total_seconds() / 3600.0
                    stale_limit_h = 6.0 if is_crypto_sym else 60.0
                    if gap_hours > stale_limit_h:
                        quality_issues.append(f"stale_m15_bars_{gap_hours:.1f}h")
            if quote is not None and np.isfinite(m15_close) and m15_close > 0:
                price_div = abs(bid - m15_close)
                div_limit = max(0.05 * m15_close, (12.0 * m15_atr14 if np.isfinite(m15_atr14) and m15_atr14 > 0 else 0.0))
                if price_div > div_limit:
                    quality_issues.append(f"m15_close_quote_divergence_{price_div / m15_close:.2%}")

        quality_ok = len(quality_issues) == 0
        notes: Dict[str, float | str] = {}
        if quality_issues:
            notes["quality_issues"] = ",".join(quality_issues)

        return MultiTimeframeGoldSnapshot(
            symbol=sym,
            timestamp=ts,
            bid=round(bid, digits),
            ask=round(ask, digits),
            spread_points=spread_pts,
            spread_usd=round(spread_usd, digits),
            swap_long_points=quote.swap_long if quote else -516.5,
            swap_short_points=quote.swap_short if quote else 0.0,
            m5_ema10=round(m5_ema10, digits),
            m5_ema30=round(m5_ema30, digits),
            m5_rsi14=round(m5_rsi14, 2),
            m5_atr14=round(m5_atr14, digits),
            m15_close=round(m15_close, digits),
            m15_ema50=round(m15_ema50, digits),
            m15_ema200=round(m15_ema200, digits),
            m15_rsi14=round(m15_rsi14, 2),
            m15_atr14=round(m15_atr14, digits),
            m15_prev_close=round(m15_prev_close, digits),
            m15_prev2_close=round(m15_prev2_close, digits),
            m15_ema20=round(m15_ema20, digits),
            m15_ema200_slope=round(m15_ema200_slope, digits),
            m15_prev_high=round(m15_prev_high, digits),
            m15_prev_low=round(m15_prev_low, digits),
            m15_prev2_high=round(m15_prev2_high, digits),
            m15_prev2_low=round(m15_prev2_low, digits),
            m15_prev_rsi=round(m15_prev_rsi, 2),
            m15_closed_bars=int(len(df_m15)),
            h1_ema30=round(h1_ema30, digits),
            h1_rsi14=round(h1_rsi14, 2),
            h1_atr14=round(h1_atr14, digits),
            h4_ema200=round(h4_ema200, digits),
            d1_atr20=round(d1_atr20, digits),
            d1_today_range_usd=round(d1_today_range, digits),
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
            data_notes=notes,
            bullish_fvg_active=bool(fvg_info["bullish_fvg_active"]),
            bullish_fvg_top=float(fvg_info["bullish_fvg_top"]),
            bullish_fvg_bottom=float(fvg_info["bullish_fvg_bottom"]),
            bullish_fvg_size_usd=float(fvg_info["bullish_fvg_size_usd"]),
            bearish_fvg_active=bool(fvg_info["bearish_fvg_active"]),
            bearish_fvg_top=float(fvg_info["bearish_fvg_top"]),
            bearish_fvg_bottom=float(fvg_info["bearish_fvg_bottom"]),
            bearish_fvg_size_usd=float(fvg_info["bearish_fvg_size_usd"]),
            liquidity_sweep_detected=bool(sweep_info["sweep_detected"]),
            liquidity_sweep_side=str(sweep_info["sweep_side"]),
            liquidity_sweep_level=float(sweep_info["sweep_level"]),
            liquidity_sweep_reclaimed=bool(sweep_info["sweep_reclaimed"]),
            liquidity_sweep_type=str(sweep_info["sweep_type"]),
            liquidity_sweep_extreme=float(sweep_info.get("sweep_extreme", 0.0)),
            liquidity_sweep_penetration_atr=float(sweep_info.get("sweep_penetration_atr", 0.0)),
            liquidity_sweep_wick_ratio=float(sweep_info.get("sweep_wick_ratio", 0.0)),
            h4_close=round(h4_close, digits),
            h4_ema50=round(h4_ema50, digits),
            h4_rsi14=round(h4_rsi14, 2),
            h4_atr14=round(h4_atr14, digits),
            h4_donchian_high_20=round(h4_donchian_high_20, digits),
            h4_donchian_low_20=round(h4_donchian_low_20, digits),
            h4_breakout_up_detected=bool(h4_breakout_up),
            h4_breakout_down_detected=bool(h4_breakout_down),
            m30_close=round(m30_close, digits),
            m30_open=round(m30_open, digits),
            m30_high=round(m30_high, digits),
            m30_low=round(m30_low, digits),
            m30_prev_low=round(m30_prev_low, digits),
            m30_prev_high=round(m30_prev_high, digits),
            m30_vwap=round(m30_vwap, digits),
            m30_vwap_std=round(m30_vwap_std, digits),
            m30_atr14=round(m30_atr14, digits),
            h4_macro_trend_dir=int(h4_macro_trend_dir),
            m15_open=round(m15_open, digits),
            m15_high=round(m15_high, digits),
            m15_low=round(m15_low, digits),
            m15_adx14=round(m15_adx14, 2),
            m15_swing_low_4=round(m15_swing_low_4, digits),
            m15_swing_high_4=round(m15_swing_high_4, digits),
            h1_open=round(h1_open, digits),
            h1_high=round(h1_high, digits),
            h1_low=round(h1_low, digits),
            h1_close=round(h1_close, digits),
            h1_prev_close=round(h1_prev_close, digits),
            h1_ema20=round(h1_ema20, digits),
            h1_ema50=round(h1_ema50, digits),
            h1_ema200=round(h1_ema200, digits),
            h1_adx14=round(h1_adx14, 2),
            h1_ema20_slope5=round(h1_ema20_slope5, digits),
            h1_donchian_high_20=round(h1_donchian_high_20, digits),
            h1_donchian_low_20=round(h1_donchian_low_20, digits),
            h1_donchian_high_40=round(h1_donchian_high_40, digits),
            h1_donchian_low_40=round(h1_donchian_low_40, digits),
            h1_squeeze_up_break=bool(h1_squeeze_up_break),
            h1_squeeze_down_break=bool(h1_squeeze_down_break),
            h1_new_bar_open=bool(h1_new_bar_open),
            h4_ema20=round(h4_ema20, digits),
            h4_adx14=round(h4_adx14, 2),
            h4_ema20_slope5=round(h4_ema20_slope5, digits),
            d1_close=round(d1_close, digits),
            d1_ema20=round(d1_ema20, digits),
            d1_ema50=round(d1_ema50, digits),
        )


def calc_adx(
    high: pd.Series | np.ndarray,
    low: pd.Series | np.ndarray,
    close: pd.Series | np.ndarray,
    period: int = 14,
) -> np.ndarray:
    """Wilder ADX(period) on high/low/close arrays."""
    h = np.asarray(high, dtype="float64")
    l = np.asarray(low, dtype="float64")
    c = np.asarray(close, dtype="float64")
    n = len(c)
    if n == 0:
        return np.zeros(0, dtype="float64")
    up = np.diff(h, prepend=h[0])
    dn = -np.diff(l, prepend=l[0])
    plus_dm = np.where((up > dn) & (up > 0.0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0.0), dn, 0.0)
    tr = np.empty(n, dtype="float64")
    tr[0] = h[0] - l[0]
    if n > 1:
        tr[1:] = np.maximum(
            h[1:] - l[1:],
            np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])),
        )

    def _rma(x: np.ndarray, p: int) -> np.ndarray:
        out = np.zeros(n, dtype="float64")
        if n <= p or p <= 0:
            return out
        out[p - 1] = float(np.mean(x[:p]))
        alpha = 1.0 / float(p)
        for i in range(p, n):
            out[i] = out[i - 1] * (1.0 - alpha) + x[i] * alpha
        return out

    atr = np.maximum(_rma(tr, period), 1e-8)
    pdi = 100.0 * _rma(plus_dm, period) / atr
    mdi = 100.0 * _rma(minus_dm, period) / atr
    dx = 100.0 * np.abs(pdi - mdi) / np.maximum(pdi + mdi, 1e-8)
    return _rma(dx, period)

# ---------------------------------------------------------------------------
# Kalman / local-linear-trend features (ported from Quant_Trading, MIT)
# ---------------------------------------------------------------------------

class LocalTrendKalman:
    """Two-state (level, velocity) Kalman filter with ATR-scaled Q/R.

    State: x = [level, velocity]; F = [[1, 1], [0, 1]], H = [1, 0].
    Q and R scale with ATR^2 so the filter is price-scale invariant.
    """

    def __init__(self, process_scale: float = 1e-3, measurement_scale: float = 1.0):
        if process_scale <= 0 or measurement_scale <= 0:
            raise ValueError("process_scale and measurement_scale must be positive")
        self.process_scale = float(process_scale)
        self.measurement_scale = float(measurement_scale)

    def filter(self, prices, atr):
        y = np.asarray(prices, dtype=float)
        a = np.asarray(atr, dtype=float)
        n = len(y)
        level = np.full(n, np.nan)
        velocity = np.full(n, np.nan)
        innov_z = np.zeros(n)
        if n == 0:
            return {"level": level, "velocity": velocity, "innov_z": innov_z}
        x0, x1 = float(y[0]), 0.0
        p00, p01, p11 = 1.0, 0.0, 1.0
        level[0], velocity[0] = x0, x1
        for k in range(1, n):
            ak = float(a[k]) if k < len(a) else 1.0
            var = ak * ak if (ak > 0 and np.isfinite(ak)) else 1e-12
            qv = self.process_scale * var
            q00, q01, q11 = qv * 0.25, qv * 0.5, qv
            r = self.measurement_scale * var
            x0 = x0 + x1
            p00 = p00 + 2.0 * p01 + p11 + q00
            p01 = p01 + p11 + q01
            p11 = p11 + q11
            e = float(y[k]) - x0
            S = p00 + r
            innov_z[k] = e / np.sqrt(S) if S > 0 else 0.0
            k0 = p00 / S
            k1 = p01 / S
            x0 = x0 + k0 * e
            x1 = x1 + k1 * e
            p11 = p11 - k1 * p01
            p00 = (1.0 - k0) * p00
            p01 = (1.0 - k0) * p01
            level[k], velocity[k] = x0, x1
        return {"level": level, "velocity": velocity, "innov_z": innov_z}


def calc_kalman_trend(
    close: pd.Series | np.ndarray,
    atr: pd.Series | np.ndarray,
    process_scale: float = 1e-3,
    measurement_scale: float = 1.0,
) -> Dict[str, float]:
    """Last-bar Kalman trend features: level, velocity (per-bar slope), normalized slope, innov_z."""
    c = np.asarray(close, dtype=float)
    a = np.asarray(atr, dtype=float)
    if c.size == 0:
        return {"level": 0.0, "velocity": 0.0, "slope_pct": 0.0, "innov_z": 0.0, "direction": 0}
    out = LocalTrendKalman(process_scale, measurement_scale).filter(c, a)
    level = float(out["level"][-1])
    velocity = float(out["velocity"][-1])
    slope_pct = (velocity / level * 100.0) if level else 0.0
    return {
        "level": level,
        "velocity": velocity,
        "slope_pct": slope_pct,
        "innov_z": float(out["innov_z"][-1]),
        "direction": 1 if velocity > 0 else (-1 if velocity < 0 else 0),
    }


# ---------------------------------------------------------------------------
# Volume-profile / tick-density features (ported from Quant_Trading, MIT)
# ---------------------------------------------------------------------------

def calc_volume_profile(
    high: pd.Series | np.ndarray,
    low: pd.Series | np.ndarray,
    tick_volume: pd.Series | np.ndarray,
    row_size: float = 0.10,
    value_area_pct: float = 0.70,
) -> Dict[str, float]:
    """Tick-density volume profile (POC / VAH / VAL) on OHLC bars.

    Each bar's tick_volume is spread uniformly across the price rows its high-low
    spans (gold CFD has no true volume; tick_volume is quote-update count).
    """
    h = np.asarray(high, dtype=float)
    l = np.asarray(low, dtype=float)
    v = np.asarray(tick_volume, dtype=float)
    if h.size == 0 or row_size <= 0:
        return {"poc": 0.0, "vah": 0.0, "val": 0.0, "rows": 0}
    min_row = int(np.floor(np.min(l) / row_size))
    max_row = int(np.floor(np.max(h) / row_size))
    n_rows = max_row - min_row + 1
    if n_rows <= 0 or n_rows > 100000:
        return {"poc": 0.0, "vah": 0.0, "val": 0.0, "rows": 0}
    volumes = np.zeros(n_rows, dtype=float)
    for hi, lo, vol in zip(h, l, v):
        r0 = int(np.floor(lo / row_size)) - min_row
        r1 = int(np.floor(hi / row_size)) - min_row
        span = r1 - r0 + 1
        if span <= 0:
            continue
        volumes[r0:r1 + 1] += vol / span
    total = float(volumes.sum())
    if total <= 0:
        return {"poc": 0.0, "vah": 0.0, "val": 0.0, "rows": n_rows}
    poc_i = int(np.argmax(volumes))
    target = total * float(value_area_pct)
    lo_i = hi_i = poc_i
    acc = float(volumes[poc_i])
    while acc < target and (lo_i > 0 or hi_i < n_rows - 1):
        up = volumes[hi_i + 1] if hi_i < n_rows - 1 else -1.0
        dn = volumes[lo_i - 1] if lo_i > 0 else -1.0
        if up >= dn:
            hi_i += 1
            acc += float(up)
        else:
            lo_i -= 1
            acc += float(dn)
    return {
        "poc": round((min_row + poc_i + 0.5) * row_size, 6),
        "vah": round((min_row + hi_i + 1.0) * row_size, 6),
        "val": round((min_row + lo_i) * row_size, 6),
        "rows": n_rows,
    }
