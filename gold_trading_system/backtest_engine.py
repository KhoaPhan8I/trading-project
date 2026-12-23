"""Realistic Gold Backtest, Walk-Forward & Monte Carlo Validation Engine (`backtest_engine.py`).

Addresses the critical gap between naive backtests and live Exness execution:
1. Conservative Intrabar Fill Model: Checks High/Low extremes of each bar with pessimistic
   SL-first ordering (if both SL and TP are spanned within a bar, SL is assumed hit first).
2. Real Exness Friction Modeling:
   - Spread (`240` points = `$0.24` default or bar-specific spread)
   - Slippage (`50` points = `$0.05` per fill)
   - Asymmetric Swap (`swap_long = -516.5` pts/day with 3x Wednesday rollover, `swap_short = 0.0`)
3. Walk-Forward Analysis (In-Sample vs Out-of-Sample) & Monte Carlo Trade Permutation (500 runs)
4. Quant Score (`RecoveryFactor * sqrt(TotalTrades) * ProfitFactor`, ported from `ex5-backtest`).
"""
from __future__ import annotations

import json
import math
from bisect import bisect_right
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from gold_trading_system.config import (
    BrokerCheckState,
    BrokerSymbolSpec,
    ExecutionMode,
    SystemConfig,
    get_default_symbol_spec,
)
from gold_trading_system.mt5_bridge import AccountSnapshot, MT5GoldBridge, SymbolLiveQuote
from gold_trading_system.strategies import TREND_ATR_CEILING_USD
from gold_trading_system.data_engine import (
    M15_HISTORY_BARS,
    calc_ema,
    calc_wilder_atr,
    calc_wilder_rsi,
)


class _OfflineBacktestBridge(MT5GoldBridge):
    """Offline-isolated MT5GoldBridge stub used inside backtests so mt5.initialize() is never called."""

    def __init__(
        self, config: SystemConfig, symbol_spec: Optional[BrokerSymbolSpec] = None
    ) -> None:
        self.config = config
        self._mt5 = None
        self._connected = False
        self._connecting = False
        self._partial_tp_tickets: set[int] = set()
        self._offline_spec = symbol_spec or config.symbol_spec
        self._resolved_symbol: Optional[str] = self._offline_spec.symbol

    def connect(self) -> bool:
        self._connected = False
        return False

    def ensure_connected(self) -> bool:
        return False

    def resolve_gold_symbol(self) -> str:
        return self._offline_spec.symbol

    def resolve_symbol(self, symbol: Optional[str] = None) -> str:
        return (symbol or "").strip() or self._offline_spec.symbol

    def get_symbol_spec(self, symbol: str) -> BrokerSymbolSpec:
        sym = (symbol or "").strip()
        if not sym or sym.upper() == self._offline_spec.symbol.strip().upper():
            return self._offline_spec
        if hasattr(self.config, "get_symbol_spec"):
            return self.config.get_symbol_spec(sym)
        return get_default_symbol_spec(sym)

    def calculate_profit_for_move(
        self,
        lot: float,
        price_open: float,
        price_close: float,
        direction: str = "BUY",
        symbol: Optional[str] = None,
    ) -> float:
        spec = self.get_symbol_spec(symbol or self._offline_spec.symbol)
        if str(direction).strip().upper().startswith("BUY"):
            delta = float(price_close) - float(price_open)
        else:
            delta = float(price_open) - float(price_close)
        return round(float(lot) * float(spec.value_per_dollar_move_per_lot) * delta, 4)

    def calculate_margin_for_order(self, *args: Any, **kwargs: Any) -> float:
        return 0.0


def _resolve_offline_cache_path(
    cache_file: str | Path, config: Optional[SystemConfig] = None
) -> Path:
    cfg = config or SystemConfig()
    p = Path(cache_file)
    if p.is_absolute():
        if p.is_file():
            return p
        raise FileNotFoundError(f"Offline bar cache file not found: {p}")

    npz_dir = Path(cfg.historical_npz_dir)
    ws_dir = Path(cfg.workspace_root)
    candidates = [
        p,
        npz_dir / p,
        npz_dir.parent.parent / p,
        npz_dir.parent / p,
        ws_dir / p,
        ws_dir / "data" / p,
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError(
        f"Offline bar cache file '{cache_file}' not found in {[str(c) for c in candidates]}"
    )


def _normalize_bars_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "time" not in out.columns:
        for alt in ("timestamp", "datetime", "date", "t"):
            if alt in out.columns:
                out["time"] = out[alt]
                break
    if "time" not in out.columns:
        raise ValueError("Cached bars dataset missing 'time' column")

    if pd.api.types.is_numeric_dtype(out["time"]):
        max_ts = float(out["time"].dropna().max()) if not out["time"].dropna().empty else 0.0
        unit = "ms" if max_ts > 1e12 else "s"
        out["time"] = pd.to_datetime(out["time"], unit=unit, utc=True)
    else:
        out["time"] = pd.to_datetime(out["time"], utc=True)

    for col in ("open", "high", "low", "close"):
        out[col] = out[col].astype("float64")
    if "tick_volume" not in out.columns:
        if "volume" in out.columns:
            out["tick_volume"] = out["volume"].astype("float64")
        else:
            out["tick_volume"] = 100.0
    else:
        out["tick_volume"] = out["tick_volume"].astype("float64")
    if "spread" in out.columns:
        out["spread"] = out["spread"].astype("float64")

    out = out.dropna(subset=["time", "open", "high", "low", "close"])
    out = out.sort_values("time").drop_duplicates(subset=["time"], keep="last").reset_index(drop=True)
    return out


def load_offline_cached_bars(
    cache_file: str | Path,
    bars_count: int = 3500,
    timeframe: str = "M15",
    config: Optional[SystemConfig] = None,
    include_m5: bool = False,
) -> pd.DataFrame | Tuple[pd.DataFrame, Optional[pd.DataFrame]]:
    """Load offline historical bars from `.npz` (Gold) or `.json` (BTC/FX) without MT5."""
    selected = _resolve_offline_cache_path(cache_file, config=config)
    suffix = selected.suffix.lower()
    if suffix == ".npz":
        with np.load(selected, allow_pickle=False) as npz:
            key = "bars" if "bars" in npz else list(npz.files)[0]
            raw_df = pd.DataFrame(npz[key])
    elif suffix == ".json":
        payload = json.loads(selected.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            raw_df = pd.DataFrame(payload)
        elif isinstance(payload, dict):
            rows = None
            for k in ("bars", "data", "candles", "ohlcv"):
                if k in payload and isinstance(payload[k], list):
                    rows = payload[k]
                    break
            raw_df = pd.DataFrame(rows if rows is not None else payload)
        else:
            raise ValueError(f"Unsupported JSON structure in {selected}")
    else:
        raise ValueError(f"Unsupported offline cache format '{suffix}' for {selected}")

    df = _normalize_bars_dataframe(raw_df)
    if df.empty:
        return (df, None) if include_m5 else df

    tf_norm = (timeframe or "M15").strip().upper()
    tf_rules = {
        "M1": ("1min", 60.0),
        "M5": ("5min", 300.0),
        "M15": ("15min", 900.0),
        "M30": ("30min", 1800.0),
        "H1": ("1h", 3600.0),
        "H4": ("4h", 14400.0),
        "D1": ("1D", 86400.0),
    }
    rule, target_sec = tf_rules.get(tf_norm, ("15min", 900.0))
    diffs = df["time"].diff().dt.total_seconds().dropna()
    median_sec = float(diffs.median()) if not diffs.empty else target_sec

    agg_dict: Dict[str, str] = {
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "tick_volume": "sum",
    }
    if "spread" in df.columns:
        agg_dict["spread"] = "mean"

    if median_sec < target_sec * 0.8:
        df_target = (
            df.set_index("time")
            .resample(rule, label="left", closed="left")
            .agg(agg_dict)
            .dropna(subset=["close"])
            .reset_index()
        )
    else:
        df_target = df.copy()

    if bars_count > 0 and len(df_target) > bars_count:
        df_target = df_target.tail(int(bars_count)).reset_index(drop=True)
    else:
        df_target = df_target.reset_index(drop=True)

    if not include_m5:
        return df_target

    df_m5: Optional[pd.DataFrame] = None
    if median_sec <= 120.0:
        df_m5_full = (
            df.set_index("time")
            .resample("5min", label="left", closed="left")
            .agg(agg_dict)
            .dropna(subset=["close"])
            .reset_index()
        )
        if not df_target.empty:
            t_start = df_target["time"].iloc[0] - pd.Timedelta(days=5)
            t_end = df_target["time"].iloc[-1] + pd.Timedelta(minutes=15)
            df_m5 = df_m5_full[
                (df_m5_full["time"] >= t_start) & (df_m5_full["time"] <= t_end)
            ].reset_index(drop=True)
        else:
            df_m5 = df_m5_full
    elif median_sec <= 360.0:
        df_m5 = df.copy()
    return df_target, df_m5


def compute_dynamic_rollover_spread(timestamps: pd.Series, base_spread: float = 240.0) -> np.ndarray:
    """Computes realistic intraday spread with Asian rollover widening (21:45-23:15 UTC)."""
    ts = pd.to_datetime(timestamps, utc=True)
    hours = ts.dt.hour.to_numpy()
    minutes = ts.dt.minute.to_numpy()
    spreads = np.full(len(timestamps), base_spread, dtype="float64")
    # Rollover widening 21:45 - 23:15 UTC: 3.5x (~840 pts)
    mask_rollover = ((hours == 21) & (minutes >= 45)) | (hours == 22) | ((hours == 23) & (minutes <= 15))
    spreads[mask_rollover] = base_spread * 3.5
    # Thin Asian morning liquidity 23:16 - 02:00 UTC: 1.75x (~420 pts)
    mask_asia = ((hours == 23) & (minutes > 15)) | (hours == 0) | (hours == 1)
    spreads[mask_asia] = base_spread * 1.75
    return spreads


def _closed_higher_frame(
    df: pd.DataFrame,
    rule: str,
    ready_after: pd.Timedelta,
    value: np.ndarray,
) -> np.ndarray:
    """Map a higher-timeframe value onto M15 bars only after that bar has closed."""
    indexed = df.set_index("time")
    sampled = (
        indexed.resample(rule, label="left", closed="left")
        .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
        .dropna(subset=["close"])
    )
    ready = pd.DataFrame({"value": value}, index=sampled.index + ready_after).sort_index()
    lookup = pd.DataFrame({"time": pd.to_datetime(df["time"], utc=True)}).sort_values("time")
    merged = pd.merge_asof(
        lookup,
        ready.reset_index().rename(columns={"index": "time"}),
        on="time",
        direction="backward",
    )
    return merged["value"].to_numpy(dtype="float64")


def _regime8_on_m15(df: pd.DataFrame) -> np.ndarray:
    """Causal p80 of 40-hour swings, using the same 300-hour window the live snapshot fetches."""
    indexed = df.set_index(pd.to_datetime(df["time"], utc=True))
    hourly = (
        indexed.resample("1h", label="left", closed="left")
        .agg(high=("high", "max"), low=("low", "min"))
        .dropna()
    )
    swing = hourly["high"].rolling(40).max() - hourly["low"].rolling(40).min()
    regime = swing.rolling(261, min_periods=40).quantile(0.80)
    ready = regime.copy()
    ready.index = ready.index + pd.Timedelta(hours=1)
    lookup = pd.DataFrame({"time": pd.to_datetime(df["time"], utc=True)}).sort_values("time")
    merged = pd.merge_asof(
        lookup,
        ready.rename("value").reset_index().rename(columns={"index": "time"}),
        on="time",
        direction="backward",
    )
    return merged["value"].fillna(0.0).to_numpy(dtype="float64")


def classify_backtest_verdict(
    profit_factor: float,
    out_of_sample_pf: float,
    max_drawdown_pct: float,
    total_trades: int,
    out_of_sample_trades: int,
    net_profit: float,
) -> str:
    """A full-sample profit factor is not evidence. The later time slice has to survive too."""
    if (
        profit_factor >= 1.15
        and out_of_sample_pf >= 1.05
        and max_drawdown_pct <= 12.0
        and total_trades >= 12
        and out_of_sample_trades >= 4
    ):
        return "PASS_INSTITUTIONAL_GRADE"
    if net_profit >= 0 and out_of_sample_pf >= 1.0 and out_of_sample_trades >= 3:
        return "PASS_CAUTIOUS"
    return "NEEDS_TUNING"


@dataclass
class SimulatedTrade:
    """Single closed trade record with full friction accounting."""

    trade_id: int
    strategy_id: str
    direction: str
    lot: float
    entry_time: str
    exit_time: str
    entry_price: float
    exit_price: float
    stop_loss: float
    take_profit: float
    gross_pnl_usc: float
    spread_cost_usc: float
    slippage_cost_usc: float
    swap_cost_usc: float
    net_pnl_usc: float
    exit_reason: str  # "TP", "SL", "TIME_EXIT", "TRAIL_BE", "PARTIAL_TP"
    account_currency: str = "USC"
    net_pnl: float = 0.0


@dataclass
class BacktestReport:
    """Comprehensive backtest, walk-forward, and Monte Carlo stress report."""

    symbol: str
    strategy_id: str
    timeframe: str
    bars_tested: int
    period_start: str
    period_end: str
    initial_equity_usc: float
    final_equity_usc: float
    net_profit_usc: float
    net_return_pct: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate_pct: float
    profit_factor: float
    max_drawdown_usc: float
    max_drawdown_pct: float
    recovery_factor: float
    sharpe_ratio: float
    sortino_ratio: float
    quant_score: float
    total_spread_cost_usc: float
    total_slippage_cost_usc: float
    total_swap_cost_usc: float
    in_sample_pf: float
    out_of_sample_pf: float
    out_of_sample_trades: int
    wfo_stability_ratio: float
    monte_carlo_95_dd_pct: float
    monte_carlo_median_return_pct: float
    verdict: str
    trades_sample: List[Dict[str, Any]] = field(default_factory=list)
    trades: List[SimulatedTrade] = field(default_factory=list)
    account_currency: str = "USC"
    initial_equity: float = 0.0
    final_equity: float = 0.0
    net_profit: float = 0.0
    max_drawdown: float = 0.0
    total_spread_cost: float = 0.0
    total_slippage_cost: float = 0.0
    total_swap_cost: float = 0.0
    wfo_folds: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        if str(self.account_currency).upper() == "USD":
            d["initial_equity_usd"] = self.initial_equity or self.initial_equity_usc
            d["final_equity_usd"] = self.final_equity or self.final_equity_usc
            d["net_profit_usd"] = (
                self.net_profit
                if (self.net_profit != 0.0 or self.net_profit_usc == 0.0)
                else self.net_profit_usc
            )
            d["max_drawdown_usd"] = self.max_drawdown or self.max_drawdown_usc
        return d


class GoldRealisticBacktester:
    """Event-driven Gold backtester with real broker friction and WFO/Monte Carlo validation."""

    def __init__(
        self,
        config: Optional[SystemConfig] = None,
        use_risk_governor: bool = False,
        use_guardian_exit_parity: bool = False,
    ) -> None:
        self.config = config or SystemConfig()
        self.stage1_trigger_r = 0.85
        self.stage1_lock_r = 0.45
        self.stage2_trigger_r = 1.35
        self.stage2_lock_r = 0.95
        self.atr_trail = True
        self.regime8_dimmer = False
        self.time_exit_bars = 36
        self.permanent_loss_halt = False
        self.disabled_strategies: set[str] = set()
        self.vwap_friday_rule: str = "none"
        self.normalize_slope: bool = False
        self.bayesian_dimmer: bool = False
        self.vwap_atr_ceiling: float = 6.0
        self.breakout_trail_mode: str = "pure_tp_sl"
        self.use_risk_governor: bool = bool(use_risk_governor)
        self.use_guardian_exit_parity: bool = bool(use_guardian_exit_parity)
        # Optional historical macro-event blackout (news replay). Off by default so
        # existing baselines are unchanged; set via enable_news_blackout(events).
        self.news_events: list = []
        self.news_pre_minutes: int = 20
        self.news_post_minutes: int = 15
        self.news_blocked_entries: int = 0
        self.news_blocked_event_ids: list = []

    def enable_news_blackout(self, events, pre_minutes: int = 20, post_minutes: int = 15) -> None:
        """Enable macro-event replay blackout using MacroEvent rows or CSV path."""
        from gold_trading_system.intermarket_confluence import MacroEventArchive

        if isinstance(events, (str, Path)):
            events = MacroEventArchive(events).load()
        self.news_events = list(events or [])
        self.news_pre_minutes = int(pre_minutes)
        self.news_post_minutes = int(post_minutes)

    def _empty_report(
        self,
        df_m15: pd.DataFrame,
        strategy_mode: str,
        initial_equity_usc: float,
        verdict: str = "INSUFFICIENT_DATA",
        timeframe: str = "M15",
    ) -> BacktestReport:
        acct_currency = str(getattr(self.config.symbol_spec, "account_currency", "USC")).upper()
        return BacktestReport(
            symbol=self.config.symbol_spec.symbol,
            strategy_id=strategy_mode,
            timeframe=timeframe,
            bars_tested=len(df_m15),
            period_start=str(df_m15["time"].iloc[0]) if not df_m15.empty and "time" in df_m15.columns else "",
            period_end=str(df_m15["time"].iloc[-1]) if not df_m15.empty and "time" in df_m15.columns else "",
            initial_equity_usc=initial_equity_usc,
            final_equity_usc=initial_equity_usc,
            net_profit_usc=0.0,
            net_return_pct=0.0,
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            win_rate_pct=0.0,
            profit_factor=0.0,
            max_drawdown_usc=0.0,
            max_drawdown_pct=0.0,
            recovery_factor=0.0,
            sharpe_ratio=0.0,
            sortino_ratio=0.0,
            quant_score=0.0,
            total_spread_cost_usc=0.0,
            total_slippage_cost_usc=0.0,
            total_swap_cost_usc=0.0,
            in_sample_pf=0.0,
            out_of_sample_pf=0.0,
            out_of_sample_trades=0,
            wfo_stability_ratio=0.0,
            monte_carlo_95_dd_pct=0.0,
            monte_carlo_median_return_pct=0.0,
            verdict=verdict,
            account_currency=acct_currency,
            initial_equity=initial_equity_usc,
            final_equity=initial_equity_usc,
            net_profit=0.0,
            max_drawdown=0.0,
        )

    def run_candidate_backtest(
        self,
        df_m15: pd.DataFrame,
        candidate: Any,
        initial_equity_usc: float = 1000.0,
        slippage_usd: float = 0.05,
        **kwargs: Any,
    ) -> BacktestReport:
        """Convenience wrapper to backtest a StrategyCandidate or strategy object via GraduatedCandidateStrategyAdapter."""
        cid = str(getattr(candidate, "id", getattr(candidate, "strategy_id", "candidate")))
        return self.run_backtest(
            df_m15,
            strategy_mode=cid,
            initial_equity_usc=initial_equity_usc,
            slippage_usd=slippage_usd,
            candidate=candidate,
            **kwargs,
        )

    def run_rolling_wfo(
        self,
        df_m15: pd.DataFrame,
        strategy_mode: str = "unified_consensus",
        n_folds: int = 3,
        initial_equity_usc: float = 1000.0,
        slippage_usd: float = 0.05,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run multi-fold rolling walk-forward validation across independent time slices."""
        n = len(df_m15)
        k = max(2, int(n_folds))
        if df_m15.empty or n < 300:
            return {
                "n_folds": k,
                "folds": [],
                "mean_is_pf": 0.0,
                "mean_oos_pf": 0.0,
                "median_oos_pf": 0.0,
                "min_oos_pf": 0.0,
                "total_oos_trades": 0,
                "wfo_stability_ratio": 0.0,
                "pass_rate": 0.0,
            }

        df_sorted = df_m15.copy().reset_index(drop=True)
        df_sorted["time"] = pd.to_datetime(df_sorted["time"], utc=True)

        # Rolling folds: step across the dataset so each fold gets IS + OOS
        # while always retaining enough warmup bars (260 minimum).
        min_bars = 260
        max_total_oos = max(20, n - min_bars)
        raw_oos = max(15, int(n * 0.45 / k))
        oos_span = min(raw_oos, max(15, max_total_oos // k))
        is_span = max(min_bars - oos_span, min(int(n * 0.55), n - k * oos_span))
        folds: List[Dict[str, Any]] = []

        for fold_idx in range(k):
            oos_end = n - (k - 1 - fold_idx) * oos_span
            oos_start = max(is_span, oos_end - oos_span)
            fold_start = max(0, oos_start - is_span)
            if oos_end - fold_start < 260 or oos_end <= oos_start:
                continue

            sub_df = df_sorted.iloc[fold_start:oos_end].reset_index(drop=True)
            rep = self.run_backtest(
                sub_df,
                strategy_mode=strategy_mode,
                initial_equity_usc=initial_equity_usc,
                slippage_usd=slippage_usd,
                **kwargs,
            )
            split_ts = df_sorted["time"].iloc[oos_start - 1]
            is_pnls = [
                t.net_pnl_usc
                for t in rep.trades
                if pd.to_datetime(t.entry_time, utc=True) <= split_ts
            ]
            oos_pnls = [
                t.net_pnl_usc
                for t in rep.trades
                if pd.to_datetime(t.entry_time, utc=True) > split_ts
            ]
            is_gw = sum(p for p in is_pnls if p > 0)
            is_gl = abs(sum(p for p in is_pnls if p < 0))
            oos_gw = sum(p for p in oos_pnls if p > 0)
            oos_gl = abs(sum(p for p in oos_pnls if p < 0))
            is_pf = round(is_gw / max(is_gl, 0.5), 2) if is_gw > 0 else 0.0
            oos_pf = round(oos_gw / max(oos_gl, 0.5), 2) if oos_gw > 0 else 0.0
            folds.append(
                {
                    "fold": fold_idx + 1,
                    "fold_start": str(df_sorted["time"].iloc[fold_start]),
                    "split_time": str(split_ts),
                    "fold_end": str(df_sorted["time"].iloc[oos_end - 1]),
                    "bars": len(sub_df),
                    "is_trades": len(is_pnls),
                    "oos_trades": len(oos_pnls),
                    "is_pf": is_pf,
                    "oos_pf": oos_pf,
                    "oos_net_pnl": round(sum(oos_pnls), 2),
                    "passed": bool(oos_pf >= 1.0 and len(oos_pnls) >= 2),
                }
            )

        if not folds:
            return {
                "n_folds": k,
                "folds": [],
                "mean_is_pf": 0.0,
                "mean_oos_pf": 0.0,
                "median_oos_pf": 0.0,
                "min_oos_pf": 0.0,
                "total_oos_trades": 0,
                "wfo_stability_ratio": 0.0,
                "pass_rate": 0.0,
            }

        is_pfs = [f["is_pf"] for f in folds]
        oos_pfs = [f["oos_pf"] for f in folds]
        mean_is = round(float(np.mean(is_pfs)), 2)
        mean_oos = round(float(np.mean(oos_pfs)), 2)
        return {
            "n_folds": len(folds),
            "folds": folds,
            "mean_is_pf": mean_is,
            "mean_oos_pf": mean_oos,
            "median_oos_pf": round(float(np.median(oos_pfs)), 2),
            "min_oos_pf": round(float(np.min(oos_pfs)), 2),
            "total_oos_trades": int(sum(f["oos_trades"] for f in folds)),
            "wfo_stability_ratio": round(mean_oos / max(mean_is, 0.1), 2),
            "pass_rate": round(sum(1 for f in folds if f["passed"]) / len(folds), 2),
        }

    def run_backtest(
        self,
        df_m15: pd.DataFrame,
        strategy_mode: str = "unified_consensus",
        initial_equity_usc: float = 1000.0,
        slippage_usd: float = 0.05,
        df_m5: Optional[pd.DataFrame] = None,
        df_m1: Optional[pd.DataFrame] = None,
        use_risk_governor: Optional[bool] = None,
        use_guardian_exit_parity: Optional[bool] = None,
        candidate: Optional[Any] = None,
        initial_equity: Optional[float] = None,
    ) -> BacktestReport:
        """Run realistic bar-by-bar simulation with intrabar SL-first checks and Exness costs."""
        if initial_equity is not None:
            initial_equity_usc = float(initial_equity)

        mode_norm = (strategy_mode or "unified_consensus").strip().lower()
        mode_aliases = {
            "gold_session_breakout_v4_1": "session_breakout",
            "gold_trend_pullback_harvest_v44": "trend_pullback",
            "gold_vwap_volatility_fader": "vwap_fader",
            "gold_m30_vwap_pullback_v1": "m30_vwap_pullback",
            "gold_h4_breakout_pullback_v1": "h4_breakout_pullback",
            "gold_institutional_order_flow_v1": "institutional_order_flow",
            "institutional_order_flow": "institutional_order_flow",
            "gold_session_liquidity_sweep": "session_liquidity_sweep",
            "session_liquidity_sweep": "session_liquidity_sweep",
            "live_m30_vwap": "live_m30_vwap",
            "live_h4_breakout": "live_h4_breakout",
            "live_consensus": "live_consensus",
            "consensus": "unified_consensus",
        }
        canonical_mode = mode_aliases.get(mode_norm, mode_norm)

        if candidate is not None:
            cand_id = str(getattr(candidate, "id", getattr(candidate, "strategy_id", strategy_mode)))
            return self._run_snapshot_strategy_backtest(
                df_m15,
                strategy_key="candidate_adapter",
                strategy_id=cand_id,
                initial_equity_usc=initial_equity_usc,
                slippage_usd=slippage_usd,
                df_m5=df_m5,
                df_m1=df_m1,
                use_risk_governor=use_risk_governor,
                use_guardian_exit_parity=use_guardian_exit_parity,
                candidate=candidate,
            )

        if canonical_mode == "m30_vwap_pullback":
            rep = self.run_m30_vwap_pullback(
                df_m15,
                initial_equity_usc=initial_equity_usc,
                slippage_usd=slippage_usd,
            )
            if mode_norm == "gold_m30_vwap_pullback_v1":
                rep.strategy_id = "gold_m30_vwap_pullback_v1"
            return rep
        if canonical_mode == "h4_breakout_pullback":
            rep = self.run_h4_breakout_pullback(
                df_m15,
                initial_equity_usc=initial_equity_usc,
                slippage_usd=slippage_usd,
            )
            if mode_norm == "gold_h4_breakout_pullback_v1":
                rep.strategy_id = "gold_h4_breakout_pullback_v1"
            return rep
        if canonical_mode in ("institutional_order_flow", "session_liquidity_sweep", "live_m30_vwap", "live_h4_breakout", "live_consensus"):
            return self._run_snapshot_strategy_backtest(
                df_m15,
                strategy_key=canonical_mode,
                strategy_id=mode_norm if mode_norm.startswith("gold_") else canonical_mode,
                initial_equity_usc=initial_equity_usc,
                slippage_usd=slippage_usd,
                df_m5=df_m5,
                df_m1=df_m1,
                use_risk_governor=use_risk_governor,
                use_guardian_exit_parity=use_guardian_exit_parity,
            )

        builtin_modes = {"unified_consensus", "session_breakout", "trend_pullback", "vwap_fader"}
        if canonical_mode not in builtin_modes:
            matched_cand = None
            try:
                from gold_trading_system.research_hunter import ResearchHunter

                for cand_item in ResearchHunter().discover_built_in_alphas():
                    if cand_item.id.strip().lower() == mode_norm:
                        matched_cand = cand_item
                        break
            except Exception:
                matched_cand = None
            if matched_cand is not None:
                return self._run_snapshot_strategy_backtest(
                    df_m15,
                    strategy_key="candidate_adapter",
                    strategy_id=matched_cand.id,
                    initial_equity_usc=initial_equity_usc,
                    slippage_usd=slippage_usd,
                    df_m5=df_m5,
                    df_m1=df_m1,
                    use_risk_governor=use_risk_governor,
                    use_guardian_exit_parity=use_guardian_exit_parity,
                    candidate=matched_cand,
                )
            return self._empty_report(
                df_m15,
                strategy_mode=strategy_mode,
                initial_equity_usc=initial_equity_usc,
                verdict="NO_TRADES_FAIL_CLOSED",
            )

        strategy_mode = canonical_mode

        if df_m15.empty or len(df_m15) < 60:
            return self._empty_report(
                df_m15,
                strategy_mode=strategy_mode,
                initial_equity_usc=initial_equity_usc,
                verdict="INSUFFICIENT_DATA",
            )

        df = df_m15.copy().reset_index(drop=True)
        times = pd.to_datetime(df["time"], utc=True)
        opens = df["open"].to_numpy(dtype="float64")
        highs = df["high"].to_numpy(dtype="float64")
        lows = df["low"].to_numpy(dtype="float64")
        closes = df["close"].to_numpy(dtype="float64")
        sym_upper = str(getattr(self.config.symbol_spec, "symbol", "XAUUSDc")).upper()
        is_crypto = "BTC" in sym_upper or "ETH" in sym_upper
        acct_currency = str(getattr(self.config.symbol_spec, "account_currency", "USC")).upper()
        digits = int(getattr(self.config.symbol_spec, "digits", 2 if is_crypto else 3))
        if "spread" in df.columns and (df["spread"].max() - df["spread"].min() > 10.0):
            spreads_pts = df["spread"].to_numpy(dtype="float64")
        else:
            spreads_pts = compute_dynamic_rollover_spread(times, base_spread=640.0 if is_crypto else 240.0)
        point = self.config.symbol_spec.point
        effective_max_spread = (
            max(float(self.config.risk.max_spread_points), 1200.0)
            if is_crypto
            else float(self.config.risk.max_spread_points)
        )

        # Precompute causal indicators (no lookahead!)
        ema20 = calc_ema(closes, 20)
        ema50 = calc_ema(closes, 50)
        ema200 = calc_ema(closes, 200)
        rsi14 = calc_wilder_rsi(closes, 14)
        atr14 = calc_wilder_atr(highs, lows, closes, 14)
        h4 = (
            df.set_index("time")
            .resample("4h", label="left", closed="left")
            .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
            .dropna(subset=["close"])
        )
        d1 = (
            df.set_index("time")
            .resample("1D", label="left", closed="left")
            .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
            .dropna(subset=["close"])
        )
        h1 = (
            df.set_index("time")
            .resample("1h", label="left", closed="left")
            .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
            .dropna(subset=["close"])
        )
        h4_ema200 = _closed_higher_frame(df, "4h", pd.Timedelta(hours=4), calc_ema(h4["close"].to_numpy(), 200))
        d1_atr20 = _closed_higher_frame(
            df, "1D", pd.Timedelta(days=1), calc_wilder_atr(d1["high"].to_numpy(), d1["low"].to_numpy(), d1["close"].to_numpy(), 20)
        )
        h1_rsi14 = _closed_higher_frame(df, "1h", pd.Timedelta(hours=1), calc_wilder_rsi(h1["close"].to_numpy(), 14))

        # Rolling Asian box high/low per day (computed strictly on bars 00:00..08:59)
        n = len(df)
        regime8_mae = _regime8_on_m15(df) if self.regime8_dimmer else np.zeros(n, dtype="float64")
        equity = float(initial_equity_usc)
        peak_equity = equity
        max_dd_usc = 0.0
        max_dd_pct = 0.0

        trades: List[SimulatedTrade] = []
        open_pos: Optional[Dict[str, Any]] = None

        cur_day = None
        asian_high = -1e9
        asian_low = 1e9
        daily_pnl = 0.0
        daily_trades_count = 0
        breakout_traded_today = False
        session_armed = False
        pending_buy: Optional[float] = None
        pending_sell: Optional[float] = None
        pending_sl = 0.0
        pending_tp = 0.0
        last_exit_idx = -100
        consec_losses = 0
        cooldown_bars = 0
        loss_halt = False
        bayesian_tracker = None
        if self.bayesian_dimmer:
            from gold_trading_system.bayesian_ensemble import BayesianStrategyWeightTracker
            bayesian_tracker = BayesianStrategyWeightTracker(decay_factor=0.94)

        val_per_lot = self.config.symbol_spec.value_per_dollar_move_per_lot  # 100 USC / $1 / 1.0 lot

        for i in range(205, n):
            t_i = times.iloc[i]
            day_i = t_i.date()
            hour_i = t_i.hour

            # Day rollover check
            if cur_day is None or day_i != cur_day:
                # Apply overnight swap to open position if held across midnight
                if open_pos is not None and cur_day is not None:
                    mult = 3.0 if cur_day.weekday() == 2 else 1.0
                    if open_pos["direction"] == "BUY":
                        # swap_long = -516.5 points = -$0.5165 per day
                        swap_usd = abs(self.config.symbol_spec.swap_long_points) * point * mult
                        swap_usc = open_pos["lot"] * val_per_lot * swap_usd
                        open_pos["swap_cost_usc"] += swap_usc
                cur_day = day_i
                asian_high = -1e9
                asian_low = 1e9
                daily_pnl = 0.0
                daily_trades_count = 0
                breakout_traded_today = False
                session_armed = False
                pending_buy = None
                pending_sell = None

            if cooldown_bars > 0:
                cooldown_bars -= 1

            # Update Asian session box using completed bar [i-1] if inside 00:00..08:59
            t_prev = times.iloc[i - 1]
            if t_prev.date() == cur_day and 0 <= t_prev.hour < 9:
                asian_high = max(asian_high, float(highs[i - 1]))
                asian_low = min(asian_low, float(lows[i - 1]))

            spread_usd = max(float(spreads_pts[i]), 120.0) * point

            # 1. Manage existing open position (Intrabar SL-first pessimistic check)
            if open_pos is not None:
                d = open_pos["direction"]
                lot = open_pos["lot"]
                entry_px = open_pos["entry_price"]
                sl_px = open_pos["sl"]
                tp_px = open_pos["tp"]
                bars_held = i - open_pos["entry_idx"]

                exit_px: Optional[float] = None
                exit_reason = ""
                if open_pos.get("force_exit") is not None:
                    exit_px = float(open_pos["force_exit"])
                    exit_reason = str(open_pos.get("force_reason") or "SL")
                    open_pos["force_exit"] = None

                if exit_px is None and open_pos.get("trail_style") == "range" and hour_i >= 23:
                    exit_px = float(closes[i]) if d == "BUY" else float(closes[i]) + spread_usd
                    exit_reason = "EOD"

                if exit_px is None and d == "BUY" and open_pos.get("trail_style") == "range":
                    t_mode = getattr(self, "breakout_trail_mode", "legacy_choke")
                    initial_risk = max(entry_px - float(open_pos.get("initial_sl", open_pos["sl"])), 1.0)
                    r_gain = (float(highs[i - 1]) - entry_px) / initial_risk

                    if t_mode == "legacy_choke":
                        if float(highs[i - 1]) - entry_px >= 2.0:
                            open_pos["sl"] = max(open_pos["sl"], round(float(highs[i - 1]) - 0.50, 3))
                            sl_px = open_pos["sl"]
                            open_pos["be_moved"] = True
                    elif t_mode == "pure_tp_sl":
                        pass
                    elif t_mode == "r_multiple_trail":
                        if r_gain >= 1.5:
                            new_sl = round(entry_px + 0.5 * initial_risk, 3)
                            if new_sl > open_pos["sl"]:
                                open_pos["sl"] = new_sl
                                sl_px = open_pos["sl"]
                                open_pos["be_moved"] = True
                        elif r_gain >= 1.0:
                            new_sl = round(entry_px + 0.1 * initial_risk, 3)
                            if new_sl > open_pos["sl"]:
                                open_pos["sl"] = new_sl
                                sl_px = open_pos["sl"]
                                open_pos["be_moved"] = True
                    elif t_mode == "atr_trail":
                        atr_val = float(atr14[i - 1]) if atr14[i - 1] == atr14[i - 1] else 2.0
                        if float(highs[i - 1]) - entry_px >= atr_val:
                            new_sl = round(float(highs[i - 1]) - 1.5 * atr_val, 3)
                            if new_sl > open_pos["sl"]:
                                open_pos["sl"] = new_sl
                                sl_px = open_pos["sl"]
                                open_pos["be_moved"] = True
                elif exit_px is None and d == "SELL" and open_pos.get("trail_style") == "range":
                    t_mode = getattr(self, "breakout_trail_mode", "legacy_choke")
                    initial_risk = max(float(open_pos.get("initial_sl", open_pos["sl"])) - entry_px, 1.0)
                    r_gain = (entry_px - float(lows[i - 1])) / initial_risk

                    if t_mode == "legacy_choke":
                        if entry_px - float(lows[i - 1]) >= 2.0:
                            open_pos["sl"] = min(open_pos["sl"], round(float(lows[i - 1]) + 0.50, 3))
                            sl_px = open_pos["sl"]
                            open_pos["be_moved"] = True
                    elif t_mode == "pure_tp_sl":
                        pass
                    elif t_mode == "r_multiple_trail":
                        if r_gain >= 1.5:
                            new_sl = round(entry_px - 0.5 * initial_risk, 3)
                            if new_sl < open_pos["sl"]:
                                open_pos["sl"] = new_sl
                                sl_px = open_pos["sl"]
                                open_pos["be_moved"] = True
                        elif r_gain >= 1.0:
                            new_sl = round(entry_px - 0.1 * initial_risk, 3)
                            if new_sl < open_pos["sl"]:
                                open_pos["sl"] = new_sl
                                sl_px = open_pos["sl"]
                                open_pos["be_moved"] = True
                    elif t_mode == "atr_trail":
                        atr_val = float(atr14[i - 1]) if atr14[i - 1] == atr14[i - 1] else 2.0
                        if entry_px - float(lows[i - 1]) >= atr_val:
                            new_sl = round(float(lows[i - 1]) + 1.5 * atr_val, 3)
                            if new_sl < open_pos["sl"]:
                                open_pos["sl"] = new_sl
                                sl_px = open_pos["sl"]
                                open_pos["be_moved"] = True

                if exit_px is not None:
                    pass
                elif d == "BUY" and open_pos.get("trail_style") == "range":
                    if float(lows[i]) <= sl_px:
                        exit_px = min(sl_px, float(opens[i])) - slippage_usd
                        exit_reason = "TRAIL_BE" if open_pos["be_moved"] else "SL"
                    elif float(highs[i]) >= tp_px:
                        exit_px = tp_px
                        exit_reason = "TP"
                elif d == "SELL" and open_pos.get("trail_style") == "range":
                    if float(highs[i]) + spread_usd >= sl_px:
                        exit_px = max(sl_px, float(opens[i]) + spread_usd) + slippage_usd
                        exit_reason = "TRAIL_BE" if open_pos["be_moved"] else "SL"
                    elif float(lows[i]) + spread_usd <= tp_px:
                        exit_px = tp_px
                        exit_reason = "TP"
                elif d == "BUY":
                    # Partial profit + trailing stop lock: once price reaches +0.85R, lock +0.45R
                    # and if price reaches +1.35R, trail stop to +0.95R
                    if highs[i - 1] >= entry_px + self.stage2_trigger_r * open_pos["sl_dist"]:
                        locked = entry_px + self.stage2_lock_r * open_pos["sl_dist"]
                        if self.atr_trail:
                            locked = max(locked, float(highs[i - 1]) - 1.10 * float(atr14[i - 1]))
                        open_pos["sl"] = max(open_pos["sl"], round(locked, 3))
                        sl_px = open_pos["sl"]
                        open_pos["be_moved"] = True
                    elif not open_pos["be_moved"] and highs[i - 1] >= entry_px + self.stage1_trigger_r * open_pos["sl_dist"]:
                        open_pos["sl"] = round(entry_px + self.stage1_lock_r * open_pos["sl_dist"], 3)
                        sl_px = open_pos["sl"]
                        open_pos["be_moved"] = True

                    # Pessimistic SL-first check inside bar i (gap-aware execution)
                    if float(lows[i]) <= sl_px:
                        exit_px = min(sl_px, float(opens[i])) - slippage_usd
                        exit_reason = "TRAIL_BE" if open_pos["be_moved"] else "SL"
                    elif float(highs[i]) >= tp_px:
                        exit_px = tp_px
                        exit_reason = "TP"
                    elif self.time_exit_bars > 0 and bars_held >= self.time_exit_bars:
                        # Conditional time exit: do not exit if trade is in profit or already protected by SL lock
                        cur_gain = closes[i] - entry_px
                        if not (open_pos.get("be_moved") or cur_gain >= 0.25 * open_pos["sl_dist"]):
                            exit_px = closes[i]
                            exit_reason = "TIME_EXIT"
                else:
                    if lows[i - 1] <= entry_px - self.stage2_trigger_r * open_pos["sl_dist"]:
                        locked = entry_px - self.stage2_lock_r * open_pos["sl_dist"]
                        if self.atr_trail:
                            locked = min(locked, float(lows[i - 1]) + 1.10 * float(atr14[i - 1]))
                        open_pos["sl"] = min(open_pos["sl"], round(locked, 3))
                        sl_px = open_pos["sl"]
                        open_pos["be_moved"] = True
                    elif not open_pos["be_moved"] and lows[i - 1] <= entry_px - self.stage1_trigger_r * open_pos["sl_dist"]:
                        open_pos["sl"] = round(entry_px - self.stage1_lock_r * open_pos["sl_dist"], 3)
                        sl_px = open_pos["sl"]
                        open_pos["be_moved"] = True

                    # Pessimistic SL-first check inside bar i (gap-aware execution)
                    if float(highs[i]) + spread_usd >= sl_px:
                        exit_px = max(sl_px, float(opens[i]) + spread_usd) + slippage_usd
                        exit_reason = "TRAIL_BE" if open_pos["be_moved"] else "SL"
                    elif float(lows[i]) + spread_usd <= tp_px:
                        exit_px = tp_px
                        exit_reason = "TP"
                    elif self.time_exit_bars > 0 and bars_held >= self.time_exit_bars:
                        # Conditional time exit: do not exit if trade is in profit or already protected by SL lock
                        cur_gain = entry_px - closes[i]
                        if not (open_pos.get("be_moved") or cur_gain >= 0.25 * open_pos["sl_dist"]):
                            exit_px = closes[i] + spread_usd
                            exit_reason = "TIME_EXIT"

                if exit_px is not None:
                    raw_move = (exit_px - entry_px) if d == "BUY" else (entry_px - exit_px)
                    gross_usc = lot * val_per_lot * (raw_move + spread_usd + slippage_usd)
                    sp_cost = lot * val_per_lot * spread_usd
                    sl_cost = lot * val_per_lot * slippage_usd
                    sw_cost = open_pos["swap_cost_usc"]
                    net_usc = round(lot * val_per_lot * raw_move - sw_cost, 2)

                    equity = round(equity + net_usc, 2)
                    daily_pnl += net_usc
                    last_exit_idx = i
                    if net_usc < 0:
                        consec_losses += 1
                        if consec_losses >= self.config.risk.max_consecutive_losses:
                            if self.permanent_loss_halt:
                                loss_halt = True
                            else:
                                cooldown_bars = 16
                                consec_losses = 0
                    else:
                        consec_losses = 0

                    if bayesian_tracker is not None:
                        bayesian_tracker.record_trade_outcome(
                            strategy_id=open_pos["strategy_id"],
                            regime=open_pos.get("regime", "GENERAL"),
                            pnl_usd=(net_usc / 100.0) if acct_currency == "USC" else net_usc,
                            won=(net_usc > 0),
                        )

                    peak_equity = max(peak_equity, equity)
                    dd_u = peak_equity - equity
                    dd_p = (dd_u / peak_equity) * 100.0 if peak_equity > 0 else 0.0
                    max_dd_usc = max(max_dd_usc, dd_u)
                    max_dd_pct = max(max_dd_pct, dd_p)

                    trades.append(
                        SimulatedTrade(
                            trade_id=len(trades) + 1,
                            strategy_id=open_pos["strategy_id"],
                            direction=d,
                            lot=lot,
                            entry_time=open_pos["entry_time"],
                            exit_time=t_i.isoformat(),
                            entry_price=round(entry_px, digits),
                            exit_price=round(exit_px, digits),
                            stop_loss=round(sl_px, digits),
                            take_profit=round(tp_px, digits),
                            gross_pnl_usc=round(gross_usc, 2),
                            spread_cost_usc=round(sp_cost, 2),
                            slippage_cost_usc=round(sl_cost, 2),
                            swap_cost_usc=round(sw_cost, 2),
                            net_pnl_usc=net_usc,
                            exit_reason=exit_reason,
                            account_currency=acct_currency,
                            net_pnl=net_usc,
                        )
                    )
                    open_pos = None
                continue

            # 2. Check daily risk circuit breakers & anti-overtrading spacing
            if loss_halt or cooldown_bars > 0 or (i - last_exit_idx) < 8 or daily_trades_count >= 2:
                continue
            if equity <= 50.0:
                break
            if daily_pnl <= -(equity * (self.config.risk.max_daily_loss_pct / 100.0)):
                continue
            if daily_pnl >= (equity * (self.config.risk.daily_profit_target_pct / 100.0)):
                continue
            if spread_usd > (effective_max_spread * point):
                continue

            # Evaluate signals strictly on closed bar [i-1] -> execute at bar [i] open
            c_prev = float(closes[i - 1])
            c_prev2 = float(closes[i - 2])
            atr_floor = max(2.5, c_prev * 0.001)
            atr_val = max(float(atr14[i - 1]), atr_floor)
            rsi_val = float(rsi14[i - 1])
            e20 = float(ema20[i - 1])
            e50 = float(ema50[i - 1])
            e200 = float(ema200[i - 1])
            if self.normalize_slope:
                e200_slope = (e200 - float(ema200[i - 9])) * (2350.0 / c_prev)
            else:
                e200_slope = e200 - float(ema200[i - 9])

            signal_dir: Optional[str] = None
            strat_tag = ""
            sl_floor = 3.0 if c_prev < 3000.0 else max(3.0, c_prev * 0.0013)
            sl_dist = round(max(1.30 * atr_val, sl_floor), 3)
            tp_dist = round(max(2.35 * atr_val, sl_dist * 1.80), 3)

            # Strategy 1: Asian range pending breakout (v4.1 vol-adapt). Verified profitable across 2024-2026.
            # Fully integrated into unified_consensus.
            fill_override: Optional[float] = None
            if (
                strategy_mode in ("unified_consensus", "session_breakout")
                and "gold_session_breakout_v4_1" not in self.disabled_strategies
                and not breakout_traded_today
                and hour_i >= 9
            ):
                if not session_armed and asian_high > asian_low:
                    session_armed = True
                    rng = asian_high - asian_low
                    d1_atr = float(d1_atr20[i])
                    h4_ema = float(h4_ema200[i])
                    h1_rsi = float(h1_rsi14[i])
                    frac = rng / d1_atr if d1_atr > 0 else float("nan")
                    ref_scale = max(c_prev, 1000.0) / 2350.0
                    min_box = 1.5 * ref_scale
                    max_box = 50.0 * ref_scale
                    if min_box <= rng <= max_box and 0.10 <= frac <= 0.75 and h4_ema == h4_ema and h1_rsi == h1_rsi:
                        pending_sl = max(rng * 1.5, 1.0 * ref_scale)
                        pending_tp = max(rng * 2.0, 1.0 * ref_scale)
                        buffer_pts = 0.20 * ref_scale
                        if c_prev > h4_ema and h1_rsi > 45.0:
                            pending_buy = asian_high + buffer_pts
                        if c_prev < h4_ema and h1_rsi < 55.0:
                            pending_sell = asian_low - buffer_pts
                hit_buy = pending_buy is not None and float(highs[i]) >= pending_buy
                hit_sell = pending_sell is not None and float(lows[i]) <= pending_sell
                if hit_buy and not hit_sell:
                    signal_dir = "BUY"
                    strat_tag = "gold_session_breakout_v4_1"
                    sl_dist = round(pending_sl, 3)
                    tp_dist = round(pending_tp, 3)
                    fill_override = max(pending_buy, float(opens[i]))
                    breakout_traded_today = True
                    pending_buy = None
                    pending_sell = None
                elif hit_sell and not hit_buy:
                    signal_dir = "SELL"
                    strat_tag = "gold_session_breakout_v4_1"
                    sl_dist = round(pending_sl, 3)
                    tp_dist = round(pending_tp, 3)
                    fill_override = min(pending_sell, float(opens[i]))
                    breakout_traded_today = True
                    pending_buy = None
                    pending_sell = None

            # Strategy 2: Trend Pullback Continuation (Strict H1/M15 slope confirmation)
            if (
                signal_dir is None
                and strategy_mode in ("unified_consensus", "trend_pullback")
                and "gold_trend_pullback_harvest_v44" not in self.disabled_strategies
                and 8 <= hour_i < 18
                and float(atr14[i - 1]) <= round(TREND_ATR_CEILING_USD * (c_prev / 2350.0), 3)
            ):
                if (
                    c_prev > e200
                    and e20 > e50 > e200
                    and e200_slope > 1.2
                    and lows[i - 2] <= e20
                    and c_prev > float(highs[i - 2])
                    and 48.0 <= rsi_val <= 62.0
                ):
                    signal_dir = "BUY"
                    strat_tag = "gold_trend_pullback_harvest_v44"
                elif (
                    c_prev < e200
                    and e20 < e50 < e200
                    and e200_slope < -1.2
                    and highs[i - 2] >= e20
                    and c_prev < float(lows[i - 2])
                    and 38.0 <= rsi_val <= 52.0
                ):
                    signal_dir = "SELL"
                    strat_tag = "gold_trend_pullback_harvest_v44"

            # Strategy 3: Mean-Reversion Exhaustion Fader (Only when EMA200 is flat/ranging)
            vwap_day_ok = True
            if self.vwap_friday_rule == "no_friday" and t_i.weekday() == 4:
                vwap_day_ok = False
            elif self.vwap_friday_rule == "no_friday_pm" and t_i.weekday() == 4 and hour_i >= 12:
                vwap_day_ok = False

            vwap_vol_ok = True
            if self.vwap_atr_ceiling > 0:
                vwap_vol_ceiling = round(self.vwap_atr_ceiling * (c_prev / 2350.0), 3)
                if float(atr14[i - 1]) > vwap_vol_ceiling:
                    vwap_vol_ok = False

            if (
                signal_dir is None
                and strategy_mode in ("unified_consensus", "vwap_fader")
                and "gold_vwap_volatility_fader" not in self.disabled_strategies
                and vwap_day_ok
                and vwap_vol_ok
                and 7 <= hour_i < 20
                and abs(e200_slope) <= 2.5
            ):
                vwap_sl_floor = 2.8 if c_prev < 3000.0 else max(2.8, c_prev * 0.0012)
                if float(rsi14[i - 2]) < 26.0 <= rsi_val and c_prev > float(highs[i - 2]):
                    signal_dir = "BUY"
                    strat_tag = "gold_vwap_volatility_fader"
                    sl_dist = round(max(1.20 * atr_val, vwap_sl_floor), 3)
                    tp_dist = round(max(2.00 * atr_val, sl_dist * 1.65), 3)
                elif float(rsi14[i - 2]) > 74.0 >= rsi_val and c_prev < float(lows[i - 2]):
                    signal_dir = "SELL"
                    strat_tag = "gold_vwap_volatility_fader"
                    sl_dist = round(max(1.20 * atr_val, vwap_sl_floor), 3)
                    tp_dist = round(max(2.00 * atr_val, sl_dist * 1.65), 3)

            if signal_dir is None:
                continue

            # Optional news-replay blackout: skip entries inside +-window of archived events.
            if self.news_events:
                from gold_trading_system.intermarket_confluence import is_news_blackout

                if is_news_blackout(
                    t_i.to_pydatetime(),
                    self.news_events,
                    pre_minutes=self.news_pre_minutes,
                    post_minutes=self.news_post_minutes,
                ):
                    self.news_blocked_entries += 1
                    continue

            # Wednesday late BUY swap guard
            if signal_dir == "BUY" and t_i.weekday() == 2 and hour_i >= 20:
                continue

            # Bayesian Dynamic Dimmer
            if bayesian_tracker is not None:
                reg_name = "TRENDING_BULL" if e200_slope > 0.05 else ("TRENDING_BEAR" if e200_slope < -0.05 else "RANGING")
                if "fader" in strat_tag:
                    reg_name = "EXTREME_VWAP_OVERBOUGHT" if signal_dir == "SELL" else "EXTREME_VWAP_OVERSOLD"
                st = bayesian_tracker.get_state(strat_tag, reg_name)
                b_mult = st.edge_multiplier()
                if b_mult <= 0.0:
                    continue
            else:
                reg_name = "GENERAL"
                b_mult = 1.0

            # Same lot rule as live: floor the risk budget, then allow 0.01 only inside the 2.5% cap.
            risk_usc = equity * (self.config.risk.risk_per_trade_pct / 100.0) * b_mult
            if self.regime8_dimmer and float(regime8_mae[i]) >= self.config.risk.regime8_mae_danger_threshold_usd:
                risk_usc *= 0.5
            loss_per_001 = 0.01 * val_per_lot * sl_dist
            raw_units = risk_usc / max(loss_per_001, 1e-6)
            lot_cap = math.floor(equity / self.config.risk.equity_per_min_lot) * 0.01
            lot_from_risk = math.floor(raw_units) * 0.01
            lot = min(lot_from_risk, lot_cap, self.config.risk.hard_max_lot)
            max_min_lot_risk = min(equity * 0.025, self.config.risk.hard_max_risk_currency)
            if lot < 0.01 and lot_cap >= 0.01 and loss_per_001 <= max_min_lot_risk:
                lot = 0.01
            lot = round(lot, 2)
            if lot < 0.01:
                continue

            if signal_dir == "BUY":
                raw_fill = fill_override if fill_override is not None else float(opens[i])
                fill_px = raw_fill + spread_usd + slippage_usd
                sl_px = fill_px - sl_dist
                tp_px = fill_px + tp_dist
            else:
                raw_fill = fill_override if fill_override is not None else float(opens[i])
                fill_px = raw_fill - slippage_usd
                sl_px = fill_px + sl_dist
                tp_px = fill_px - tp_dist

            daily_trades_count += 1
            open_pos = {
                "strategy_id": strat_tag,
                "direction": signal_dir,
                "lot": lot,
                "entry_idx": i,
                "entry_time": t_i.isoformat(),
                "entry_price": fill_px,
                "sl": sl_px,
                "tp": tp_px,
                "sl_dist": sl_dist,
                "be_moved": False,
                "swap_cost_usc": 0.0,
                "trail_style": "range" if strat_tag == "gold_session_breakout_v4_1" else "r_multiple",
                "initial_sl": sl_px,
                "regime": reg_name,
            }
            # Universal same-bar stop-out check (pessimistic gap-aware execution)
            if signal_dir == "BUY" and float(lows[i]) <= sl_px:
                open_pos["sl"] = sl_px
                open_pos["force_exit"] = min(sl_px, float(opens[i])) - slippage_usd
                open_pos["force_reason"] = "SL"
            elif signal_dir == "SELL" and float(highs[i]) + spread_usd >= sl_px:
                open_pos["sl"] = sl_px
                open_pos["force_exit"] = max(sl_px, float(opens[i]) + spread_usd) + slippage_usd
                open_pos["force_reason"] = "SL"

        return self._compile_report(
            df=df,
            strategy_mode=strategy_mode,
            initial_equity_usc=initial_equity_usc,
            final_equity_usc=equity,
            max_dd_usc=max_dd_usc,
            max_dd_pct=max_dd_pct,
            trades=trades,
        )

    def run_h4_breakout_pullback(
        self,
        df_m15: pd.DataFrame,
        initial_equity_usc: float = 1000.0,
        slippage_usd: float = 0.05,
    ) -> BacktestReport:
        """Causal port of Gold_H4_Breakout_Pullback_EA_v1 default inputs.

        The rules are taken from the EA source, not from a year of results.
        Channel is bars shifted 3..22. The signal uses only closed H4 bars and
        fills on the next bar. Same-bar stop is assumed before the target.
        """
        if df_m15.empty or len(df_m15) < 200:
            return self.run_backtest(df_m15.iloc[0:0], strategy_mode="h4_breakout_pullback")

        indexed = df_m15.set_index("time")
        agg = {
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
        }
        if "spread" in indexed.columns:
            agg["spread"] = "mean"
        h4 = indexed.resample("4h", label="left", closed="left").agg(agg).dropna(subset=["close"])
        h4 = h4.reset_index()
        sym_upper = str(getattr(self.config.symbol_spec, "symbol", "XAUUSDc")).upper()
        is_crypto = "BTC" in sym_upper or "ETH" in sym_upper
        acct_currency = str(getattr(self.config.symbol_spec, "account_currency", "USC")).upper()
        digits = int(getattr(self.config.symbol_spec, "digits", 2 if is_crypto else 3))
        if "spread" not in h4.columns:
            h4["spread"] = 640.0 if is_crypto else 240.0
        if len(h4) < 80:
            return self.run_backtest(df_m15.iloc[0:0], strategy_mode="h4_breakout_pullback")

        times = pd.to_datetime(h4["time"], utc=True)
        opens = h4["open"].to_numpy(dtype="float64")
        highs = h4["high"].to_numpy(dtype="float64")
        lows = h4["low"].to_numpy(dtype="float64")
        closes = h4["close"].to_numpy(dtype="float64")
        spreads = h4["spread"].to_numpy(dtype="float64")
        ema50 = calc_ema(closes, 50)
        atr14 = calc_wilder_atr(highs, lows, closes, 14)
        rsi14 = calc_wilder_rsi(closes, 14)
        point = self.config.symbol_spec.point
        value = self.config.symbol_spec.value_per_dollar_move_per_lot
        be_lock = 150.0 * point

        equity = float(initial_equity_usc)
        peak = equity
        max_dd_usc = 0.0
        max_dd_pct = 0.0
        trades: List[SimulatedTrade] = []
        open_pos: Optional[Dict[str, Any]] = None
        day_count: Dict[Any, int] = {}

        def mark(net: float) -> None:
            nonlocal equity, peak, max_dd_usc, max_dd_pct
            equity = round(equity + net, 2)
            peak = max(peak, equity)
            dd_u = peak - equity
            dd_p = (dd_u / peak) * 100.0 if peak > 0 else 0.0
            max_dd_usc = max(max_dd_usc, dd_u)
            max_dd_pct = max(max_dd_pct, dd_p)

        def close_trade(exit_px: float, reason: str, when: pd.Timestamp, spread_usd: float) -> None:
            nonlocal open_pos
            assert open_pos is not None
            direction = open_pos["direction"]
            entry_px = open_pos["entry_price"]
            lot = open_pos["lot"]
            raw_move = (exit_px - entry_px) if direction == "BUY" else (entry_px - exit_px)
            net = round(lot * value * raw_move - open_pos["swap_cost_usc"], 2)
            mark(net)
            trades.append(
                SimulatedTrade(
                    trade_id=len(trades) + 1,
                    strategy_id="gold_h4_breakout_pullback_v1",
                    direction=direction,
                    lot=lot,
                    entry_time=open_pos["entry_time"],
                    exit_time=when.isoformat(),
                    entry_price=round(entry_px, digits),
                    exit_price=round(exit_px, digits),
                    stop_loss=round(open_pos["sl"], digits),
                    take_profit=round(open_pos["tp"], digits),
                    gross_pnl_usc=round(lot * value * (raw_move + spread_usd + slippage_usd), 2),
                    spread_cost_usc=round(lot * value * spread_usd, 2),
                    slippage_cost_usc=round(lot * value * slippage_usd, 2),
                    swap_cost_usc=round(open_pos["swap_cost_usc"], 2),
                    net_pnl_usc=net,
                    exit_reason=reason,
                    account_currency=acct_currency,
                    net_pnl=net,
                )
            )
            open_pos = None

        for i in range(80, len(h4)):
            t_i = times.iloc[i]
            spread_usd = max(float(spreads[i]), 120.0) * point
            day = t_i.date()
            if open_pos is not None and open_pos["last_swap_day"] != day:
                held = open_pos["last_swap_day"]
                if open_pos["direction"] == "BUY":
                    mult = 3.0 if held.weekday() == 2 else 1.0
                    swap_usd = abs(self.config.symbol_spec.swap_long_points) * point * mult
                    open_pos["swap_cost_usc"] += open_pos["lot"] * value * swap_usd
                open_pos["last_swap_day"] = day

            if open_pos is not None and t_i.weekday() == 4 and t_i.hour >= 20:
                exit_px = float(opens[i]) if open_pos["direction"] == "BUY" else float(opens[i]) + spread_usd
                close_trade(exit_px, "EOD", t_i, spread_usd)

            if open_pos is not None:
                atr_prev = max(float(atr14[i - 1]), 0.5)
                if open_pos["direction"] == "BUY":
                    if float(highs[i - 1]) >= open_pos["entry_price"] + atr_prev:
                        open_pos["sl"] = max(open_pos["sl"], round(open_pos["entry_price"] + be_lock, digits))
                        open_pos["be_moved"] = True
                    trail = round(float(highs[i - 1]) - 2.5 * atr_prev, digits)
                    if trail > open_pos["sl"] and trail > open_pos["entry_price"]:
                        open_pos["sl"] = trail
                        open_pos["be_moved"] = True
                    if float(lows[i]) <= open_pos["sl"]:
                        close_trade(open_pos["sl"] - slippage_usd, "TRAIL_BE" if open_pos["be_moved"] else "SL", t_i, spread_usd)
                    elif float(highs[i]) >= open_pos["tp"]:
                        close_trade(open_pos["tp"], "TP", t_i, spread_usd)
                else:
                    if float(lows[i - 1]) <= open_pos["entry_price"] - atr_prev:
                        open_pos["sl"] = min(open_pos["sl"], round(open_pos["entry_price"] - be_lock, digits))
                        open_pos["be_moved"] = True
                    trail = round(float(lows[i - 1]) + 2.5 * atr_prev, digits)
                    if trail < open_pos["sl"] and trail < open_pos["entry_price"]:
                        open_pos["sl"] = trail
                        open_pos["be_moved"] = True
                    if float(highs[i]) + spread_usd >= open_pos["sl"]:
                        close_trade(open_pos["sl"] + slippage_usd, "TRAIL_BE" if open_pos["be_moved"] else "SL", t_i, spread_usd)
                    elif float(lows[i]) + spread_usd <= open_pos["tp"]:
                        close_trade(open_pos["tp"], "TP", t_i, spread_usd)

            if open_pos is not None or day_count.get(day, 0) >= 1:
                continue
            if t_i.weekday() == 4 and t_i.hour >= 20:
                continue
            max_sp = max(1200.0 if is_crypto else 400.0, float(getattr(self.config.risk, "max_spread_points", 400.0)))
            if spread_usd > max_sp * point or equity <= 50.0:
                continue

            atr = float(atr14[i - 1])
            rsi = float(rsi14[i - 1])
            ema = float(ema50[i - 1])
            if not (atr > 0 and rsi == rsi and ema == ema):
                continue
            window_high = float(np.max(highs[i - 25 : i - 5]))
            window_low = float(np.min(lows[i - 25 : i - 5]))
            breakout_up = any(float(closes[i - k]) > window_high + 0.25 * atr for k in (2, 3, 4, 5))
            breakout_down = any(float(closes[i - k]) < window_low - 0.25 * atr for k in (2, 3, 4, 5))
            close1 = float(closes[i - 1])
            signal = ""
            if breakout_up and close1 >= window_high - 0.5 * atr and 35.0 <= rsi <= 55.0 and close1 > ema:
                signal = "BUY"
            elif breakout_down and close1 <= window_low + 0.5 * atr and 45.0 <= rsi <= 65.0 and close1 < ema:
                signal = "SELL"
            if not signal:
                continue

            sl_dist = 2.0 * atr
            tp_dist = 4.0 * atr
            risk_usc = equity * (self.config.risk.risk_per_trade_pct / 100.0)
            loss_per_001 = 0.01 * value * sl_dist
            raw_units = risk_usc / max(loss_per_001, 1e-6)
            lot_risk = max(0.01, math.floor(raw_units) * 0.01)
            lot_cap = math.floor(equity / self.config.risk.equity_per_min_lot) * 0.01
            lot = round(min(lot_risk, lot_cap, self.config.risk.hard_max_lot), 2)
            if lot < 0.01:
                continue
            if signal == "BUY":
                fill = float(opens[i]) + spread_usd + slippage_usd
                sl_px = fill - sl_dist
                tp_px = fill + tp_dist
            else:
                fill = float(opens[i]) - slippage_usd
                sl_px = fill + sl_dist
                tp_px = fill - tp_dist
            open_pos = {
                "direction": signal,
                "lot": lot,
                "entry_time": t_i.isoformat(),
                "entry_price": fill,
                "sl": sl_px,
                "tp": tp_px,
                "be_moved": False,
                "swap_cost_usc": 0.0,
                "last_swap_day": day,
            }
            day_count[day] = day_count.get(day, 0) + 1
            if signal == "BUY" and float(lows[i]) <= sl_px:
                close_trade(sl_px - slippage_usd, "SL", t_i, spread_usd)
            elif signal == "SELL" and float(highs[i]) + spread_usd >= sl_px:
                close_trade(sl_px + slippage_usd, "SL", t_i, spread_usd)

        if open_pos is not None:
            last = times.iloc[-1]
            last_spread = max(float(spreads[-1]), 120.0) * point
            exit_px = float(closes[-1]) if open_pos["direction"] == "BUY" else float(closes[-1]) + last_spread
            close_trade(exit_px, "TIME_EXIT", last, last_spread)

        return self._compile_report(
            df=h4,
            strategy_mode="h4_breakout_pullback",
            initial_equity_usc=initial_equity_usc,
            final_equity_usc=equity,
            max_dd_usc=max_dd_usc,
            max_dd_pct=max_dd_pct,
            trades=trades,
            timeframe="H4",
        )

    def run_m30_vwap_pullback(
        self,
        df_m15: pd.DataFrame,
        initial_equity_usc: float = 1000.0,
        slippage_usd: float = 0.05,
    ) -> BacktestReport:
        """Causal port of Gold_VWAP_Pullback_EA_v1 defaults on M30 bars.

        Daily VWAP uses only bars closed before the entry bar. H4 EMA50/EMA200
        and the M30 ATR use the last closed bar. Stops are checked before targets.
        """
        if df_m15.empty or len(df_m15) < 400:
            return self.run_backtest(df_m15.iloc[0:0], strategy_mode="m30_vwap_pullback")

        indexed = df_m15.set_index("time")
        agg = {"open": "first", "high": "max", "low": "min", "close": "last", "tick_volume": "sum"}
        if "spread" in indexed.columns:
            agg["spread"] = "mean"
        m30 = indexed.resample("30min", label="left", closed="left").agg(agg).dropna(subset=["close"]).reset_index()
        sym_upper = str(getattr(self.config.symbol_spec, "symbol", "XAUUSDc")).upper()
        is_crypto = "BTC" in sym_upper or "ETH" in sym_upper
        acct_currency = str(getattr(self.config.symbol_spec, "account_currency", "USC")).upper()
        digits = int(getattr(self.config.symbol_spec, "digits", 2 if is_crypto else 3))
        if "spread" not in m30.columns:
            m30["spread"] = 640.0 if is_crypto else 240.0
        if "tick_volume" not in m30.columns:
            m30["tick_volume"] = 1.0
        if len(m30) < 120:
            return self.run_backtest(df_m15.iloc[0:0], strategy_mode="m30_vwap_pullback")

        h4 = (
            indexed.resample("4h", label="left", closed="left")
            .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
            .dropna(subset=["close"])
        )
        h4_fast = _closed_higher_frame(m30, "4h", pd.Timedelta(hours=4), calc_ema(h4["close"].to_numpy(), 50))
        h4_slow = _closed_higher_frame(m30, "4h", pd.Timedelta(hours=4), calc_ema(h4["close"].to_numpy(), 200))
        h4_close = _closed_higher_frame(m30, "4h", pd.Timedelta(hours=4), h4["close"].to_numpy())

        times = pd.to_datetime(m30["time"], utc=True)
        opens = m30["open"].to_numpy(dtype="float64")
        highs = m30["high"].to_numpy(dtype="float64")
        lows = m30["low"].to_numpy(dtype="float64")
        closes = m30["close"].to_numpy(dtype="float64")
        volumes = np.maximum(m30["tick_volume"].to_numpy(dtype="float64"), 1.0)
        spreads = m30["spread"].to_numpy(dtype="float64")
        typical = (highs + lows + closes) / 3.0
        atr14 = calc_wilder_atr(highs, lows, closes, 14)
        point = self.config.symbol_spec.point
        value = self.config.symbol_spec.value_per_dollar_move_per_lot

        equity = float(initial_equity_usc)
        peak = equity
        max_dd_usc = 0.0
        max_dd_pct = 0.0
        trades: List[SimulatedTrade] = []
        open_pos: Optional[Dict[str, Any]] = None

        def mark(net: float) -> None:
            nonlocal equity, peak, max_dd_usc, max_dd_pct
            equity = round(equity + net, 2)
            peak = max(peak, equity)
            dd_u = peak - equity
            max_dd_usc = max(max_dd_usc, dd_u)
            max_dd_pct = max(max_dd_pct, (dd_u / peak) * 100.0 if peak > 0 else 0.0)

        def close_trade(exit_px: float, reason: str, when: pd.Timestamp, spread_usd: float) -> None:
            nonlocal open_pos
            assert open_pos is not None
            direction = open_pos["direction"]
            entry_px = open_pos["entry_price"]
            lot = open_pos["lot"]
            raw_move = (exit_px - entry_px) if direction == "BUY" else (entry_px - exit_px)
            net = round(lot * value * raw_move - open_pos["swap_cost_usc"], 2)
            mark(net)
            trades.append(
                SimulatedTrade(
                    trade_id=len(trades) + 1,
                    strategy_id="gold_m30_vwap_pullback_v1",
                    direction=direction,
                    lot=lot,
                    entry_time=open_pos["entry_time"],
                    exit_time=when.isoformat(),
                    entry_price=round(entry_px, digits),
                    exit_price=round(exit_px, digits),
                    stop_loss=round(open_pos["sl"], digits),
                    take_profit=round(open_pos["tp"], digits),
                    gross_pnl_usc=round(lot * value * raw_move, 2),
                    spread_cost_usc=round(lot * value * spread_usd, 2),
                    slippage_cost_usc=round(lot * value * slippage_usd, 2),
                    swap_cost_usc=round(open_pos["swap_cost_usc"], 2),
                    net_pnl_usc=net,
                    exit_reason=reason,
                    account_currency=acct_currency,
                    net_pnl=net,
                )
            )
            open_pos = None

        day_start = 0
        for i in range(80, len(m30)):
            t_i = times.iloc[i]
            if times.iloc[i - 1].date() != t_i.date():
                day_start = i
            spread_usd = max(float(spreads[i]), 120.0) * point
            if open_pos is not None and open_pos["last_swap_day"] != t_i.date():
                held = open_pos["last_swap_day"]
                if open_pos["direction"] == "BUY":
                    mult = 3.0 if held.weekday() == 2 else 1.0
                    swap_usd = abs(self.config.symbol_spec.swap_long_points) * point * mult
                    open_pos["swap_cost_usc"] += open_pos["lot"] * value * swap_usd
                open_pos["last_swap_day"] = t_i.date()

            if open_pos is not None:
                atr_prev = max(float(atr14[i - 1]), 0.5)
                if open_pos["direction"] == "BUY":
                    if float(highs[i - 1]) >= open_pos["entry_price"] + 1.5 * atr_prev:
                        open_pos["sl"] = max(open_pos["sl"], open_pos["entry_price"])
                        open_pos["be_moved"] = True
                    trail = float(highs[i - 1]) - 2.2 * atr_prev
                    if trail > open_pos["sl"] and trail > open_pos["entry_price"]:
                        open_pos["sl"] = trail
                        open_pos["be_moved"] = True
                    if float(lows[i]) <= open_pos["sl"]:
                        close_trade(open_pos["sl"] - slippage_usd, "TRAIL_BE" if open_pos["be_moved"] else "SL", t_i, spread_usd)
                    elif float(highs[i]) >= open_pos["tp"]:
                        close_trade(open_pos["tp"], "TP", t_i, spread_usd)
                else:
                    if float(lows[i - 1]) <= open_pos["entry_price"] - 1.5 * atr_prev:
                        open_pos["sl"] = min(open_pos["sl"], open_pos["entry_price"])
                        open_pos["be_moved"] = True
                    trail = float(lows[i - 1]) + 2.2 * atr_prev
                    if trail < open_pos["sl"] and trail < open_pos["entry_price"]:
                        open_pos["sl"] = trail
                        open_pos["be_moved"] = True
                    if float(highs[i]) + spread_usd >= open_pos["sl"]:
                        close_trade(open_pos["sl"] + slippage_usd, "TRAIL_BE" if open_pos["be_moved"] else "SL", t_i, spread_usd)
                    elif float(lows[i]) + spread_usd <= open_pos["tp"]:
                        close_trade(open_pos["tp"], "TP", t_i, spread_usd)

            max_sp = max(1200.0 if is_crypto else 400.0, float(getattr(self.config.risk, "max_spread_points", 400.0)))
            if open_pos is not None or spread_usd > max_sp * point or equity <= 50.0:
                continue
            start = day_start
            if times.iloc[start].date() != t_i.date():
                start = i
            if i - start < 2:
                continue
            vol = volumes[start:i]
            typ = typical[start:i]
            weight = float(np.sum(vol))
            if weight <= 0:
                continue
            vwap = float(np.sum(typ * vol) / weight)
            std = float(np.sqrt(np.sum(vol * (typ - vwap) ** 2) / weight))
            lower = vwap - 0.5 * std
            upper = vwap + 0.5 * std
            atr_now = float(atr14[i - 1])
            if not atr_now > 0:
                continue
            atr_base = atr14[max(0, i - 31) : i - 1]
            if len(atr_base) >= 10 and atr_now < float(np.mean(atr_base)):
                continue
            h4_dir = 0
            fast = float(h4_fast[i])
            slow = float(h4_slow[i])
            closed_h4 = float(h4_close[i])
            if fast == fast and slow == slow and closed_h4 == closed_h4:
                if closed_h4 > fast > slow:
                    h4_dir = 1
                elif closed_h4 < fast < slow:
                    h4_dir = -1
            if h4_dir == 0:
                continue
            buy = h4_dir == 1 and (float(lows[i - 1]) <= lower or float(lows[i - 2]) <= lower) and float(closes[i - 1]) > vwap and float(closes[i - 1]) > float(opens[i - 1])
            sell = h4_dir == -1 and (float(highs[i - 1]) >= upper or float(highs[i - 2]) >= upper) and float(closes[i - 1]) < vwap and float(closes[i - 1]) < float(opens[i - 1])
            if not buy and not sell:
                continue
            signal = "BUY" if buy else "SELL"
            sl_dist = max(2.5 * atr_now, 0.05)
            tp_dist = max(6.0 * atr_now, 0.05)
            risk_usc = equity * (self.config.risk.risk_per_trade_pct / 100.0)
            loss_per_001 = 0.01 * value * sl_dist
            lot = round(min(max(0.01, math.floor(risk_usc / max(loss_per_001, 1e-6)) * 0.01), math.floor(equity / self.config.risk.equity_per_min_lot) * 0.01, self.config.risk.hard_max_lot), 2)
            if lot < 0.01:
                continue
            if signal == "BUY":
                fill = float(opens[i]) + spread_usd + slippage_usd
                sl_px, tp_px = fill - sl_dist, fill + tp_dist
            else:
                fill = float(opens[i]) - slippage_usd
                sl_px, tp_px = fill + sl_dist, fill - tp_dist
            open_pos = {
                "direction": signal,
                "lot": lot,
                "entry_time": t_i.isoformat(),
                "entry_price": fill,
                "sl": sl_px,
                "tp": tp_px,
                "be_moved": False,
                "swap_cost_usc": 0.0,
                "last_swap_day": t_i.date(),
            }
            if signal == "BUY" and float(lows[i]) <= sl_px:
                close_trade(sl_px - slippage_usd, "SL", t_i, spread_usd)
            elif signal == "SELL" and float(highs[i]) + spread_usd >= sl_px:
                close_trade(sl_px + slippage_usd, "SL", t_i, spread_usd)

        if open_pos is not None:
            last = times.iloc[-1]
            last_spread = max(float(spreads[-1]), 120.0) * point
            exit_px = float(closes[-1]) if open_pos["direction"] == "BUY" else float(closes[-1]) + last_spread
            close_trade(exit_px, "TIME_EXIT", last, last_spread)

        return self._compile_report(
            df=m30,
            strategy_mode="m30_vwap_pullback",
            initial_equity_usc=initial_equity_usc,
            final_equity_usc=equity,
            max_dd_usc=max_dd_usc,
            max_dd_pct=max_dd_pct,
            trades=trades,
            timeframe="M30",
        )

    def _run_snapshot_strategy_backtest(
        self,
        df_m15: pd.DataFrame,
        strategy_key: str,
        strategy_id: str,
        initial_equity_usc: float = 1000.0,
        slippage_usd: float = 0.05,
        df_m5: Optional[pd.DataFrame] = None,
        df_m1: Optional[pd.DataFrame] = None,
        use_risk_governor: Optional[bool] = None,
        use_guardian_exit_parity: Optional[bool] = None,
        candidate: Optional[Any] = None,
    ) -> BacktestReport:
        """Causal bar-by-bar walk-forward backtest for snapshot-driven strategies."""
        from gold_trading_system.data_engine import GoldDataEngine, MultiTimeframeGoldSnapshot
        from gold_trading_system.strategies import (
            GoldConsensusCoordinator,
            GoldH4BreakoutPullbackStrategy,
            GoldInstitutionalOrderFlowStrategy,
            GoldM30VWAPPullbackStrategy,
            GoldSessionLiquiditySweepStrategy,
            GraduatedCandidateStrategyAdapter,
        )

        if df_m15.empty or len(df_m15) < 260:
            return self._empty_report(
                df_m15,
                strategy_mode=strategy_id,
                initial_equity_usc=initial_equity_usc,
                verdict="INSUFFICIENT_DATA",
            )

        risk_gov_enabled = (
            self.use_risk_governor
            if use_risk_governor is None
            else bool(use_risk_governor)
        )
        guardian_enabled = (
            self.use_guardian_exit_parity
            if use_guardian_exit_parity is None
            else bool(use_guardian_exit_parity)
        )

        df = df_m15.copy().reset_index(drop=True)
        df["time"] = pd.to_datetime(df["time"], utc=True)
        times = df["time"]
        opens = df["open"].to_numpy(dtype="float64")
        highs = df["high"].to_numpy(dtype="float64")
        lows = df["low"].to_numpy(dtype="float64")
        closes = df["close"].to_numpy(dtype="float64")
        spec = self.config.symbol_spec
        sym = str(getattr(spec, "symbol", "XAUUSDc") or "XAUUSDc")
        is_crypto = "BTC" in sym.upper() or "ETH" in sym.upper()
        acct_currency = str(getattr(spec, "account_currency", "USC")).upper()
        if "spread" in df.columns and (df["spread"].max() - df["spread"].min() > 10.0):
            spreads_pts = df["spread"].to_numpy(dtype="float64")
        else:
            spreads_pts = compute_dynamic_rollover_spread(times, base_spread=640.0 if is_crypto else 240.0)

        point = spec.point
        val_per_lot = spec.value_per_dollar_move_per_lot
        digits = int(getattr(spec, "digits", 2 if is_crypto else 3))
        effective_max_spread = (
            max(float(self.config.risk.max_spread_points), 1200.0)
            if is_crypto
            else float(self.config.risk.max_spread_points)
        )

        bridge = _OfflineBacktestBridge(self.config, symbol_spec=spec)
        data_engine = GoldDataEngine(bridge)

        # Prepare M5 frame causally (supplied M5 -> resampled M1 -> synthesized 3-bar M5 fallback)
        m5_full: Optional[pd.DataFrame] = None
        if df_m5 is not None and not df_m5.empty:
            m5_full = _normalize_bars_dataframe(df_m5)
        elif df_m1 is not None and not df_m1.empty:
            m1_norm = _normalize_bars_dataframe(df_m1)
            m1_agg = {"open": "first", "high": "max", "low": "min", "close": "last", "tick_volume": "sum"}
            if "spread" in m1_norm.columns:
                m1_agg["spread"] = "mean"
            m5_full = (
                m1_norm.set_index("time")
                .resample("5min", label="left", closed="left")
                .agg(m1_agg)
                .dropna(subset=["close"])
                .reset_index()
            )
        else:
            # Synthesize deterministic causal 3-bar M5 path inside each closed M15 bar (vectorized)
            if len(df) >= 10:
                t_idx = pd.DatetimeIndex(times)
                vols = (
                    df["tick_volume"].to_numpy(dtype="float64")
                    if "tick_volume" in df.columns
                    else np.full(len(df), 90.0, dtype="float64")
                )
                v3 = np.maximum(vols / 3.0, 1.0)
                bull = closes >= opens
                mid1 = np.where(bull, (opens + lows) * 0.5, (opens + highs) * 0.5)
                mid2 = np.where(bull, (lows + highs) * 0.5, (highs + lows) * 0.5)

                t_all = np.empty(len(df) * 3, dtype="datetime64[ns]")
                t_base = t_idx.tz_convert("UTC").tz_localize(None).to_numpy(dtype="datetime64[ns]")
                t_all[0::3] = t_base
                t_all[1::3] = t_base + np.timedelta64(5, "m")
                t_all[2::3] = t_base + np.timedelta64(10, "m")

                o_all = np.empty(len(df) * 3, dtype="float64")
                h_all = np.empty(len(df) * 3, dtype="float64")
                l_all = np.empty(len(df) * 3, dtype="float64")
                c_all = np.empty(len(df) * 3, dtype="float64")
                v_all = np.repeat(v3, 3)

                o_all[0::3], o_all[1::3], o_all[2::3] = opens, mid1, mid2
                c_all[0::3], c_all[1::3], c_all[2::3] = mid1, mid2, closes
                h_all[0::3] = np.where(bull, np.maximum(opens, mid1), highs)
                h_all[1::3] = np.where(bull, highs, np.maximum(mid1, mid2))
                h_all[2::3] = np.maximum(mid2, closes)
                l_all[0::3] = np.where(bull, lows, np.minimum(opens, mid1))
                l_all[1::3] = np.where(bull, np.minimum(mid1, mid2), lows)
                l_all[2::3] = np.minimum(mid2, closes)

                m5_full = pd.DataFrame(
                    {
                        "time": pd.to_datetime(t_all, utc=True),
                        "open": o_all,
                        "high": h_all,
                        "low": l_all,
                        "close": c_all,
                        "tick_volume": v_all,
                    }
                )
        m5_times_list = m5_full["time"].tolist() if m5_full is not None and not m5_full.empty else []

        # Precompute higher timeframes once cleanly to keep causal multi-TF backtest fast
        indexed = df.set_index("time")
        agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
        if "tick_volume" in indexed.columns:
            agg["tick_volume"] = "sum"
        if "spread" in indexed.columns:
            agg["spread"] = "mean"
        h1_full = indexed.resample("1h", label="left", closed="left").agg(agg).dropna(subset=["close"]).reset_index()
        h4_full = indexed.resample("4h", label="left", closed="left").agg(agg).dropna(subset=["close"]).reset_index()
        d1_full = indexed.resample("1D", label="left", closed="left").agg(agg).dropna(subset=["close"]).reset_index()
        for hf in (h1_full, h4_full, d1_full):
            if "tick_volume" not in hf.columns:
                hf["tick_volume"] = 1.0

        h1_times_list = h1_full["time"].tolist()
        h4_times_list = h4_full["time"].tolist()
        d1_times_list = d1_full["time"].tolist()
        m15_atr_arr = calc_wilder_atr(highs, lows, closes, 14)

        strat_map = {
            "institutional_order_flow": GoldInstitutionalOrderFlowStrategy(),
            "session_liquidity_sweep": GoldSessionLiquiditySweepStrategy(),
            "live_m30_vwap": GoldM30VWAPPullbackStrategy(),
            "live_h4_breakout": GoldH4BreakoutPullbackStrategy(),
            "live_consensus": GoldConsensusCoordinator(
                disabled_strategies=getattr(self.config, "disabled_strategies", None),
                strategy_weights=getattr(self.config, "strategy_weights", None),
            ),
        }
        if candidate is not None:
            strat_obj: Any = (
                candidate
                if (hasattr(candidate, "evaluate") or hasattr(candidate, "evaluate_all"))
                else GraduatedCandidateStrategyAdapter(candidate)
            )
        else:
            strat_obj = strat_map.get(strategy_key, GoldSessionLiquiditySweepStrategy())

        use_fast_adapter_snap = (
            isinstance(strat_obj, GraduatedCandidateStrategyAdapter)
            and not risk_gov_enabled
            and getattr(GoldDataEngine.build_snapshot_from_frames, "__module__", "") == "gold_trading_system.data_engine"
        )
        if use_fast_adapter_snap:
            m15_ema50_arr = calc_ema(closes, 50)
            m15_ema200_arr = calc_ema(closes, 200)
            m15_rsi_arr = calc_wilder_rsi(closes, 14)
            h1_atr_arr = (
                calc_wilder_atr(
                    h1_full["high"].to_numpy(dtype="float64"),
                    h1_full["low"].to_numpy(dtype="float64"),
                    h1_full["close"].to_numpy(dtype="float64"),
                    14,
                )
                if len(h1_full) >= 15
                else np.array([], dtype="float64")
            )
            h4_ema200_arr = (
                calc_ema(h4_full["close"].to_numpy(dtype="float64"), 200)
                if len(h4_full) >= 30
                else np.array([], dtype="float64")
            )
            typ_arr = (highs + lows + closes) / 3.0
            vol_arr = (
                df["tick_volume"].to_numpy(dtype="float64")
                if "tick_volume" in df.columns
                else np.ones(len(df), dtype="float64")
            )
            vol_arr = np.maximum(vol_arr, 1.0)
            bar_dates = times.dt.date.to_numpy()
            day_start_idx = 0
            vwap_arr = closes.copy()
            vwap_std_arr = np.maximum(m15_atr_arr * 0.5, 1.0)
            for idx_v in range(len(df)):
                if idx_v > 0 and bar_dates[idx_v] != bar_dates[idx_v - 1]:
                    day_start_idx = idx_v
                w_v = vol_arr[day_start_idx : idx_v + 1]
                t_v = typ_arr[day_start_idx : idx_v + 1]
                w_sum = float(np.sum(w_v))
                if w_sum > 0:
                    v_mean = float(np.sum(t_v * w_v) / w_sum)
                    vwap_arr[idx_v] = v_mean
                    vwap_std_arr[idx_v] = max(
                        float(np.sqrt(np.sum(w_v * (t_v - v_mean) ** 2) / w_sum)),
                        point * 100.0,
                    )

        risk_governor = None
        portfolio_state = None
        loss_times: List[Any] = []
        if risk_gov_enabled:
            from gold_trading_system.risk_governor import (
                GoldRiskGovernor,
                PortfolioRiskState,
                loss_streak_pause_end,
            )

            risk_governor = GoldRiskGovernor(self.config.risk, bridge)
            portfolio_state = PortfolioRiskState(
                daily_realized_pnl_currency=0.0,
                peak_equity_currency=float(initial_equity_usc),
                current_equity_currency=float(initial_equity_usc),
            )

        equity = float(initial_equity_usc)
        peak = equity
        max_dd_usc = 0.0
        max_dd_pct = 0.0
        trades: List[SimulatedTrade] = []
        open_pos: Optional[Dict[str, Any]] = None
        pending: Optional[Dict[str, Any]] = None
        max_daily = max(2, int(getattr(self.config.risk, "max_daily_entries", 4)))
        cur_day = None
        daily_trades = 0

        def record_trade_fill(
            lot_qty: float,
            exit_px: float,
            reason: str,
            when: pd.Timestamp,
            spread_usd: float,
            swap_cost_val: float,
        ) -> None:
            nonlocal equity, peak, max_dd_usc, max_dd_pct
            assert open_pos is not None
            d = open_pos["direction"]
            entry_px = open_pos["entry_price"]
            raw_move = (exit_px - entry_px) if d == "BUY" else (entry_px - exit_px)
            gross_usc = lot_qty * val_per_lot * (raw_move + spread_usd + slippage_usd)
            net_usc = round(lot_qty * val_per_lot * raw_move - swap_cost_val, 2)
            equity = round(equity + net_usc, 2)
            peak = max(peak, equity)
            dd_u = peak - equity
            max_dd_usc = max(max_dd_usc, dd_u)
            max_dd_pct = max(max_dd_pct, (dd_u / peak) * 100.0 if peak > 0 else 0.0)
            if portfolio_state is not None:
                portfolio_state.daily_realized_pnl_currency += net_usc
                portfolio_state.current_equity_currency = equity
                portfolio_state.peak_equity_currency = peak
                if net_usc < 0:
                    loss_times.append(when.to_pydatetime())
                    portfolio_state.consecutive_losses += 1
                    from gold_trading_system.risk_governor import loss_streak_pause_end

                    pause_end = loss_streak_pause_end(
                        loss_times,
                        limit=max(1, int(getattr(self.config.risk, "max_consecutive_losses", 4))),
                        pause_seconds=max(
                            60, int(getattr(self.config.risk, "loss_streak_cooldown_minutes", 180)) * 60
                        ),
                    )
                    if pause_end is not None:
                        portfolio_state.cooldown_until_ts = max(
                            portfolio_state.cooldown_until_ts, pause_end.timestamp()
                        )
                    single_loss_cd = int(getattr(self.config.risk, "post_loss_cooldown_minutes", 0) or 0)
                    if single_loss_cd > 0:
                        portfolio_state.cooldown_until_ts = max(
                            portfolio_state.cooldown_until_ts,
                            when.to_pydatetime().timestamp() + single_loss_cd * 60.0,
                        )
                elif net_usc > 0:
                    loss_times.clear()
                    portfolio_state.consecutive_losses = 0
            trades.append(
                SimulatedTrade(
                    trade_id=len(trades) + 1,
                    strategy_id=open_pos.get("strategy_id", strategy_id),
                    direction=d,
                    lot=lot_qty,
                    entry_time=open_pos["entry_time"],
                    exit_time=when.isoformat(),
                    entry_price=round(entry_px, digits),
                    exit_price=round(exit_px, digits),
                    stop_loss=round(open_pos["sl"], digits),
                    take_profit=round(open_pos["tp"], digits),
                    gross_pnl_usc=round(gross_usc, 2),
                    spread_cost_usc=round(lot_qty * val_per_lot * spread_usd, 2),
                    slippage_cost_usc=round(lot_qty * val_per_lot * slippage_usd, 2),
                    swap_cost_usc=round(swap_cost_val, 2),
                    net_pnl_usc=net_usc,
                    exit_reason=reason,
                    account_currency=acct_currency,
                    net_pnl=net_usc,
                )
            )

        def close_pos(exit_px: float, reason: str, when: pd.Timestamp, spread_usd: float) -> None:
            nonlocal open_pos
            assert open_pos is not None
            record_trade_fill(
                lot_qty=float(open_pos["lot"]),
                exit_px=exit_px,
                reason=reason,
                when=when,
                spread_usd=spread_usd,
                swap_cost_val=float(open_pos["swap_cost_usc"]),
            )
            open_pos = None

        start_idx = max(250, min(800, len(df) // 5))
        for i in range(start_idx, len(df)):
            t_i = times.iloc[i]
            day_i = t_i.date()
            spread_usd = max(float(spreads_pts[i]), 80.0) * point
            if cur_day is None or day_i != cur_day:
                if open_pos is not None and cur_day is not None and open_pos["direction"] == "BUY":
                    mult = 3.0 if cur_day.weekday() == 2 else 1.0
                    swap_usd = abs(spec.swap_long_points) * point * mult
                    open_pos["swap_cost_usc"] += open_pos["lot"] * val_per_lot * swap_usd
                cur_day = day_i
                daily_trades = 0
                if portfolio_state is not None:
                    portfolio_state.daily_realized_pnl_currency = 0.0

            if open_pos is not None:
                d = open_pos["direction"]
                if guardian_enabled:
                    strat_pos = str(open_pos.get("strategy_id", ""))
                    skip_trail = (
                        strat_pos == "gold_session_breakout_v4_1"
                        and self.breakout_trail_mode == "pure_tp_sl"
                    )
                    entry_px = float(open_pos["entry_price"])
                    sl_dist = max(float(open_pos.get("sl_dist") or abs(entry_px - float(open_pos["sl"]))), point)
                    if not skip_trail:
                        prev_high = float(highs[i - 1])
                        prev_low = float(lows[i - 1])
                        favorable_move = (prev_high - entry_px) if d == "BUY" else (entry_px - prev_low)
                        if (
                            getattr(self.config.risk, "enable_partial_tp", True)
                            and not open_pos.get("partial_tp_done", False)
                        ):
                            ptp_trig = float(getattr(self.config.risk, "partial_tp_trigger_r", 1.5)) * sl_dist
                            if favorable_move >= ptp_trig:
                                ptp_ratio = float(getattr(self.config.risk, "partial_tp_ratio", 0.50))
                                step = max(float(getattr(spec, "volume_step", 0.01) or 0.01), 0.01)
                                min_vol = max(float(getattr(spec, "volume_min", 0.01) or 0.01), 0.01)
                                partial_vol = round(math.floor((float(open_pos["lot"]) * ptp_ratio) / step) * step, 2)
                                rem_vol = round(float(open_pos["lot"]) - partial_vol, 2)
                                if partial_vol >= min_vol and rem_vol >= min_vol:
                                    ptp_px = (entry_px + ptp_trig) if d == "BUY" else (entry_px - ptp_trig)
                                    record_trade_fill(
                                        lot_qty=partial_vol,
                                        exit_px=ptp_px,
                                        reason="PARTIAL_TP",
                                        when=t_i,
                                        spread_usd=spread_usd,
                                        swap_cost_val=0.0,
                                    )
                                    open_pos["lot"] = rem_vol
                                    open_pos["partial_tp_done"] = True

                        atr_prev = max(float(m15_atr_arr[i - 1]), point * 50.0)
                        s1_trig = float(getattr(self.config.risk, "stage1_trigger_r", self.stage1_trigger_r)) * sl_dist
                        s1_lock = float(getattr(self.config.risk, "stage1_lock_r", self.stage1_lock_r)) * sl_dist
                        s2_trig = float(getattr(self.config.risk, "stage2_trigger_r", self.stage2_trigger_r)) * sl_dist
                        s2_lock = float(getattr(self.config.risk, "stage2_lock_r", self.stage2_lock_r)) * sl_dist
                        be_trig = float(getattr(self.config.risk, "breakeven_trigger_r", 1.0)) * sl_dist
                        be_off = max(float(getattr(self.config.risk, "breakeven_offset_r", 0.05)) * sl_dist, point * 20.0)
                        trail_mult = float(getattr(self.config.risk, "trailing_atr_mult", 1.10))

                        sl_candidates: List[float] = []
                        if favorable_move >= s2_trig:
                            if d == "BUY":
                                c2 = entry_px + s2_lock
                                if self.atr_trail:
                                    c2 = max(c2, prev_high - trail_mult * atr_prev)
                                sl_candidates.append(c2)
                            else:
                                c2 = entry_px - s2_lock
                                if self.atr_trail:
                                    c2 = min(c2, prev_low + trail_mult * atr_prev)
                                sl_candidates.append(c2)
                        if favorable_move >= s1_trig:
                            sl_candidates.append((entry_px + s1_lock) if d == "BUY" else (entry_px - s1_lock))
                        if getattr(self.config.risk, "enable_dynamic_breakeven", True) and favorable_move >= be_trig:
                            sl_candidates.append((entry_px + be_off) if d == "BUY" else (entry_px - be_off))

                        candidate_sl: Optional[float] = (
                            (max(sl_candidates) if d == "BUY" else min(sl_candidates))
                            if sl_candidates
                            else None
                        )

                        if candidate_sl is not None:
                            candidate_sl = round(candidate_sl, digits)
                            if d == "BUY" and candidate_sl > float(open_pos["sl"]):
                                open_pos["sl"] = candidate_sl
                                open_pos["be_moved"] = True
                            elif d == "SELL" and candidate_sl < float(open_pos["sl"]):
                                open_pos["sl"] = candidate_sl
                                open_pos["be_moved"] = True

                    bars_held = i - int(open_pos.get("entry_idx", i))
                    if d == "BUY":
                        if float(lows[i]) <= float(open_pos["sl"]):
                            exit_px = min(float(open_pos["sl"]), float(opens[i])) - slippage_usd
                            close_pos(exit_px, "TRAIL_BE" if open_pos.get("be_moved") else "SL", t_i, spread_usd)
                        elif float(highs[i]) >= float(open_pos["tp"]):
                            close_pos(float(open_pos["tp"]), "TP", t_i, spread_usd)
                        elif self.time_exit_bars > 0 and bars_held >= self.time_exit_bars:
                            cur_gain = float(closes[i]) - entry_px
                            if not (open_pos.get("be_moved") or cur_gain >= 0.25 * sl_dist):
                                close_pos(float(closes[i]), "TIME_EXIT", t_i, spread_usd)
                    else:
                        if float(highs[i]) + spread_usd >= float(open_pos["sl"]):
                            exit_px = max(float(open_pos["sl"]), float(opens[i]) + spread_usd) + slippage_usd
                            close_pos(exit_px, "TRAIL_BE" if open_pos.get("be_moved") else "SL", t_i, spread_usd)
                        elif float(lows[i]) + spread_usd <= float(open_pos["tp"]):
                            close_pos(float(open_pos["tp"]), "TP", t_i, spread_usd)
                        elif self.time_exit_bars > 0 and bars_held >= self.time_exit_bars:
                            cur_gain = entry_px - float(closes[i])
                            if not (open_pos.get("be_moved") or cur_gain >= 0.25 * sl_dist):
                                close_pos(float(closes[i]) + spread_usd, "TIME_EXIT", t_i, spread_usd)
                else:
                    if d == "BUY":
                        if float(lows[i]) <= open_pos["sl"]:
                            close_pos(open_pos["sl"] - slippage_usd, "SL", t_i, spread_usd)
                        elif float(highs[i]) >= open_pos["tp"]:
                            close_pos(open_pos["tp"], "TP", t_i, spread_usd)
                    else:
                        if float(highs[i]) + spread_usd >= open_pos["sl"]:
                            close_pos(open_pos["sl"] + slippage_usd, "SL", t_i, spread_usd)
                        elif float(lows[i]) + spread_usd <= open_pos["tp"]:
                            close_pos(open_pos["tp"], "TP", t_i, spread_usd)
                continue

            if pending is not None:
                ttl_hours = float(getattr(self.config.risk, "pending_order_ttl_hours", 8.0) or 8.0)
                created_time = pending.get("created_time")
                expired = (
                    (t_i - created_time).total_seconds() >= ttl_hours * 3600.0
                    if created_time is not None
                    else (i - pending["created_idx"] > 8)
                )
                if expired:
                    pending = None
                else:
                    p_act = pending["action"]
                    p_px = float(pending["price"])
                    filled_dir = ""
                    fill_px = p_px
                    if p_act == "BUY_LIMIT" and float(lows[i]) + spread_usd <= p_px:
                        filled_dir = "BUY"
                        fill_px = min(p_px, float(opens[i]) + spread_usd)
                    elif p_act == "SELL_LIMIT" and float(highs[i]) >= p_px:
                        filled_dir = "SELL"
                        fill_px = max(p_px, float(opens[i]))
                    elif p_act == "BUY_STOP" and float(highs[i]) + spread_usd >= p_px:
                        filled_dir = "BUY"
                        fill_px = max(p_px, float(opens[i]) + spread_usd) + slippage_usd
                    elif p_act == "SELL_STOP" and float(lows[i]) <= p_px:
                        filled_dir = "SELL"
                        fill_px = min(p_px, float(opens[i])) - slippage_usd
                    if filled_dir:
                        open_pos = {
                            "strategy_id": pending.get("strategy_id", strategy_id),
                            "direction": filled_dir,
                            "lot": pending["lot"],
                            "entry_idx": i,
                            "entry_time": t_i.isoformat(),
                            "entry_price": fill_px,
                            "sl": pending["sl"],
                            "tp": pending["tp"],
                            "sl_dist": float(pending.get("sl_dist") or abs(p_px - float(pending["sl"]))),
                            "initial_sl": pending["sl"],
                            "be_moved": False,
                            "partial_tp_done": False,
                            "regime": pending.get("regime", "GENERAL"),
                            "swap_cost_usc": 0.0,
                        }
                        daily_trades += 1
                        pending = None
                        if filled_dir == "BUY" and float(lows[i]) <= open_pos["sl"]:
                            close_pos(open_pos["sl"] - slippage_usd, "SL", t_i, spread_usd)
                        elif filled_dir == "SELL" and float(highs[i]) + spread_usd >= open_pos["sl"]:
                            close_pos(open_pos["sl"] + slippage_usd, "SL", t_i, spread_usd)
                if pending is not None or open_pos is not None:
                    continue

            if equity <= 50.0 or daily_trades >= max_daily or spread_usd > effective_max_spread * point:
                continue

            bid_px = float(opens[i])
            h1_end = bisect_right(h1_times_list, t_i - pd.Timedelta(hours=1))
            h4_end = bisect_right(h4_times_list, t_i - pd.Timedelta(hours=4))
            if use_fast_adapter_snap:
                c_p = float(closes[i - 1])
                e200_v = float(m15_ema200_arr[i - 1])
                h4_e200_v = float(h4_ema200_arr[h4_end - 1]) if h4_end > 0 and len(h4_ema200_arr) >= h4_end else c_p
                h1_atr_v = float(h1_atr_arr[h1_end - 1]) if h1_end > 0 and len(h1_atr_arr) >= h1_end else float(m15_atr_arr[i - 1]) * 2.0
                trend_dist = abs(c_p - h4_e200_v) / max(h1_atr_v, 1e-6)
                if c_p > h4_e200_v and c_p > e200_v and trend_dist >= 0.35:
                    det_reg = "TRENDING_BULL"
                elif c_p < h4_e200_v and c_p < e200_v and trend_dist >= 0.35:
                    det_reg = "TRENDING_BEAR"
                else:
                    det_reg = "RANGING_MEAN_REVERT"
                vwap_v = float(vwap_arr[i - 1])
                vstd_v = float(vwap_std_arr[i - 1])
                atr_v_fast = float(m15_atr_arr[i - 1])
                macro_dir_fast = 1 if c_p > h4_e200_v else (-1 if c_p < h4_e200_v else 0)
                b_fvg_act, b_fvg_t, b_fvg_b = False, 0.0, 0.0
                s_fvg_act, s_fvg_t, s_fvg_b = False, 0.0, 0.0
                start_k = max(2, i - 28)
                for k_idx in range(i - 1, start_k - 1, -1):
                    # Bullish FVG: low[k_idx] > high[k_idx - 2]
                    if not b_fvg_act and lows[k_idx] > highs[k_idx - 2]:
                        gap_b, gap_t = float(highs[k_idx - 2]), float(lows[k_idx])
                        if (gap_t - gap_b) >= atr_v_fast * 0.12:
                            if k_idx + 1 >= i or float(np.min(lows[k_idx + 1 : i])) > gap_b:
                                b_fvg_act, b_fvg_t, b_fvg_b = True, gap_t, gap_b
                    # Bearish FVG: high[k_idx] < low[k_idx - 2]
                    if not s_fvg_act and highs[k_idx] < lows[k_idx - 2]:
                        gap_b, gap_t = float(highs[k_idx]), float(lows[k_idx - 2])
                        if (gap_t - gap_b) >= atr_v_fast * 0.12:
                            if k_idx + 1 >= i or float(np.max(highs[k_idx + 1 : i])) < gap_t:
                                s_fvg_act, s_fvg_t, s_fvg_b = True, gap_t, gap_b
                    if b_fvg_act and s_fvg_act:
                        break
                snap = MultiTimeframeGoldSnapshot(
                    symbol=sym,
                    timestamp=t_i.to_pydatetime(),
                    bid=round(bid_px, digits),
                    ask=round(bid_px + spread_usd, digits),
                    spread_points=int(round(spreads_pts[i])),
                    spread_usd=round(spread_usd, digits),
                    swap_long_points=spec.swap_long_points,
                    swap_short_points=spec.swap_short_points,
                    m5_ema10=c_p,
                    m5_ema30=c_p,
                    m5_rsi14=float(m15_rsi_arr[i - 1]),
                    m5_atr14=atr_v_fast * 0.6,
                    m15_close=round(c_p, digits),
                    m15_ema50=round(float(m15_ema50_arr[i - 1]), digits),
                    m15_ema200=round(e200_v, digits),
                    m15_rsi14=round(float(m15_rsi_arr[i - 1]), 2),
                    m15_atr14=round(atr_v_fast, digits),
                    h1_ema30=c_p,
                    h1_rsi14=float(m15_rsi_arr[i - 1]),
                    h1_atr14=round(h1_atr_v, digits),
                    h4_ema200=round(h4_e200_v, digits),
                    d1_atr20=round(h1_atr_v * 3.0, digits),
                    d1_today_range_usd=round(h1_atr_v * 2.0, digits),
                    asian_box_valid=False,
                    asian_box_high=c_p,
                    asian_box_low=c_p,
                    asian_box_range_usd=0.0,
                    asian_box_range_points=0.0,
                    vwap=round(vwap_v, digits),
                    vwap_std=round(vstd_v, digits),
                    vwap_upper_1_5=round(vwap_v + 1.5 * vstd_v, digits),
                    vwap_lower_1_5=round(vwap_v - 1.5 * vstd_v, digits),
                    vwap_upper_2_0=round(vwap_v + 2.0 * vstd_v, digits),
                    vwap_lower_2_0=round(vwap_v - 2.0 * vstd_v, digits),
                    regime8_mae_usd=0.0,
                    detected_regime=det_reg,
                    data_quality_ok=True,
                    m15_closed_bars=min(i, M15_HISTORY_BARS),
                    bullish_fvg_active=b_fvg_act,
                    bullish_fvg_top=round(b_fvg_t, digits),
                    bullish_fvg_bottom=round(b_fvg_b, digits),
                    bullish_fvg_size_usd=round(max(0.0, b_fvg_t - b_fvg_b), digits),
                    bearish_fvg_active=s_fvg_act,
                    bearish_fvg_top=round(s_fvg_t, digits),
                    bearish_fvg_bottom=round(s_fvg_b, digits),
                    bearish_fvg_size_usd=round(max(0.0, s_fvg_t - s_fvg_b), digits),
                    h4_macro_trend_dir=macro_dir_fast,
                )
            else:
                win_m15 = df.iloc[max(0, i - M15_HISTORY_BARS) : i]
                if m5_times_list and m5_full is not None:
                    m5_end = bisect_right(m5_times_list, t_i - pd.Timedelta(minutes=5))
                    win_m5 = m5_full.iloc[max(0, m5_end - 260) : m5_end]
                    if win_m5.empty:
                        win_m5 = win_m15.tail(260)
                else:
                    win_m5 = win_m15.tail(260)

                d1_end = bisect_right(d1_times_list, t_i - pd.Timedelta(days=1))
                win_h1 = h1_full.iloc[max(0, h1_end - 220) : h1_end]
                win_h4 = h4_full.iloc[max(0, h4_end - 240) : h4_end]
                win_d1 = d1_full.iloc[max(0, d1_end - 60) : d1_end]
                quote = SymbolLiveQuote(
                    symbol=sym,
                    bid=bid_px,
                    ask=round(bid_px + spread_usd, digits),
                    spread_points=int(round(spreads_pts[i])),
                    spread_usd=spread_usd,
                    digits=digits,
                    point=point,
                    contract_size=spec.contract_size,
                    trade_tick_value_raw=spec.value_per_dollar_move_per_lot * point,
                    profit_per_dollar_per_001_lot=0.01 * spec.value_per_dollar_move_per_lot,
                    swap_long=spec.swap_long_points,
                    swap_short=spec.swap_short_points,
                    swap_rollover3days=3,
                    volume_min=spec.volume_min,
                    volume_max=spec.volume_max,
                    volume_step=spec.volume_step,
                    timestamp=t_i.to_pydatetime(),
                )
                snap = data_engine.build_snapshot_from_frames(
                    df_m5=win_m5,
                    df_m15=win_m15,
                    df_h1=win_h1,
                    df_h4=win_h4,
                    df_d1=win_d1,
                    quote=quote,
                    symbol=sym,
                )
            if isinstance(strat_obj, GoldConsensusCoordinator):
                cand, _ = strat_obj.evaluate_all(snap)
            else:
                cand = strat_obj.evaluate(snap)
            act = cand.action.strip().upper()
            if act == "HOLD" or cand.stop_distance_usd <= 0:
                continue

            if risk_governor is not None and portfolio_state is not None:
                bt_open_pos_list = (
                    [
                        {
                            "symbol": snap.symbol,
                            "direction": open_pos["direction"],
                            "volume": open_pos["lot"],
                            "price_open": open_pos["entry_price"],
                            "sl": open_pos["sl"],
                        }
                    ]
                    if open_pos is not None
                    else []
                )
                bt_pend_list = (
                    [
                        {
                            "symbol": snap.symbol,
                            "direction": pending["action"],
                            "volume": pending["lot"],
                            "price_open": pending["price"],
                            "sl": pending["sl"],
                        }
                    ]
                    if pending is not None
                    else []
                )
                acc_snap = AccountSnapshot(
                    connected=False,
                    login=int(getattr(self.config, "expected_account_login", 0) or 0),
                    server=str(getattr(self.config, "expected_server", "OfflineBacktest")),
                    currency=acct_currency,
                    is_real_account=False,
                    broker_balance=equity,
                    broker_equity=equity,
                    broker_margin_free=equity,
                    leverage=200,
                    trade_allowed_by_terminal=True,
                    effective_equity=equity,
                    effective_balance=equity,
                    using_shadow_equity=True,
                    open_positions_count=len(bt_open_pos_list),
                    pending_orders_count=len(bt_pend_list),
                    broker_check_state=BrokerCheckState.FOUND if (bt_open_pos_list or bt_pend_list) else BrokerCheckState.ABSENT,
                    total_open_volume=round(sum(x["volume"] for x in bt_open_pos_list), 2),
                    open_positions=bt_open_pos_list,
                    pending_orders=bt_pend_list,
                    account_open_positions_count=len(bt_open_pos_list),
                    account_pending_orders_count=len(bt_pend_list),
                    account_total_open_volume=round(sum(x["volume"] for x in bt_open_pos_list), 2),
                    account_open_positions=bt_open_pos_list,
                    account_pending_orders=bt_pend_list,
                )
                portfolio_state.current_equity_currency = equity
                portfolio_state.peak_equity_currency = peak
                rd = risk_governor.evaluate(
                    cand,
                    snap,
                    acc_snap,
                    portfolio_state,
                    now_ts=t_i.timestamp(),
                )
                if not rd.approved or rd.approved_lot < spec.volume_min:
                    continue
                lot = round(float(rd.approved_lot), 2)
            else:
                risk_curr = equity * (self.config.risk.risk_per_trade_pct / 100.0)
                loss_per_001 = 0.01 * val_per_lot * cand.stop_distance_usd
                lot_risk = math.floor(risk_curr / max(loss_per_001, 1e-6)) * 0.01
                lot_cap = math.floor(equity / self.config.risk.equity_per_min_lot) * 0.01
                lot = round(min(lot_risk, lot_cap, self.config.risk.hard_max_lot), 2)
                max_min_lot_risk = min(equity * 0.025, self.config.risk.hard_max_risk_currency)
                if lot < 0.01 and lot_cap >= 0.01 and loss_per_001 <= max_min_lot_risk:
                    lot = 0.01
                if lot < 0.01:
                    continue

            if act in ("BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"):
                pending = {
                    "strategy_id": cand.strategy_id,
                    "action": act,
                    "price": cand.entry_price,
                    "sl": cand.stop_loss,
                    "tp": cand.take_profit_1,
                    "lot": lot,
                    "created_idx": i,
                    "created_time": t_i,
                    "sl_dist": float(cand.stop_distance_usd or abs(cand.entry_price - cand.stop_loss)),
                    "regime": cand.regime,
                }
            elif act in ("BUY", "SELL"):
                fill_px = (float(opens[i]) + spread_usd + slippage_usd) if act == "BUY" else (float(opens[i]) - slippage_usd)
                sl_dist = abs(cand.entry_price - cand.stop_loss)
                tp_dist = abs(cand.take_profit_1 - cand.entry_price)
                sl_px = (fill_px - sl_dist) if act == "BUY" else (fill_px + sl_dist)
                tp_px = (fill_px + tp_dist) if act == "BUY" else (fill_px - tp_dist)
                open_pos = {
                    "strategy_id": cand.strategy_id,
                    "direction": act,
                    "lot": lot,
                    "entry_idx": i,
                    "entry_time": t_i.isoformat(),
                    "entry_price": fill_px,
                    "sl": sl_px,
                    "tp": tp_px,
                    "sl_dist": sl_dist,
                    "initial_sl": sl_px,
                    "be_moved": False,
                    "partial_tp_done": False,
                    "regime": cand.regime,
                    "swap_cost_usc": 0.0,
                }
                daily_trades += 1
                if act == "BUY" and float(lows[i]) <= open_pos["sl"]:
                    close_pos(open_pos["sl"] - slippage_usd, "SL", t_i, spread_usd)
                elif act == "SELL" and float(highs[i]) + spread_usd >= open_pos["sl"]:
                    close_pos(open_pos["sl"] + slippage_usd, "SL", t_i, spread_usd)

        return self._compile_report(
            df=df,
            strategy_mode=strategy_id,
            initial_equity_usc=initial_equity_usc,
            final_equity_usc=equity,
            max_dd_usc=max_dd_usc,
            max_dd_pct=max_dd_pct,
            trades=trades,
        )

    def _compile_report(
        self,
        df: pd.DataFrame,
        strategy_mode: str,
        initial_equity_usc: float,
        final_equity_usc: float,
        max_dd_usc: float,
        max_dd_pct: float,
        trades: List[SimulatedTrade],
        timeframe: str = "M15",
    ) -> BacktestReport:
        acct_currency = str(getattr(self.config.symbol_spec, "account_currency", "USC")).upper()
        for t in trades:
            t.account_currency = acct_currency
            t.net_pnl = t.net_pnl_usc

        total = len(trades)
        net_profit = round(final_equity_usc - initial_equity_usc, 2)
        net_ret_pct = round((net_profit / initial_equity_usc) * 100.0, 2) if initial_equity_usc > 0 else 0.0

        pnls = np.array([t.net_pnl_usc for t in trades], dtype="float64") if total > 0 else np.array([], dtype="float64")
        wins = int(np.sum(pnls > 0)) if total > 0 else 0
        losses = int(np.sum(pnls <= 0)) if total > 0 else 0
        win_rate = round((wins / total) * 100.0, 2) if total > 0 else 0.0

        gross_win = float(np.sum(pnls[pnls > 0])) if wins > 0 else 0.0
        gross_loss = abs(float(np.sum(pnls[pnls < 0]))) if losses > 0 else 0.0
        pf = round(gross_win / max(gross_loss, 1e-6), 2) if gross_win > 0 else 0.0
        if gross_loss == 0.0 and gross_win > 0:
            pf = 5.0

        rec_factor = round(net_profit / max(max_dd_usc, 1.0), 2) if net_profit > 0 else 0.0
        quant_score = round(rec_factor * math.sqrt(max(total, 0)) * pf, 2)

        # Sharpe & Sortino (full-sample downside deviation as in Vibe-Trading)
        if total >= 2 and np.std(pnls) > 1e-6:
            sharpe = round(float(np.mean(pnls) / np.std(pnls) * math.sqrt(total)), 2)
            downside = np.where(pnls < 0, pnls, 0.0)
            dd_std = float(np.sqrt(np.mean(downside ** 2)))
            sortino = round(float(np.mean(pnls) / max(dd_std, 1e-6) * math.sqrt(total)), 2)
        else:
            sharpe = 0.0
            sortino = 0.0

        # Time walk-forward: first 70% of bars are in-sample, the later 30% are untouched.
        times_utc = pd.to_datetime(df["time"], utc=True)
        split_time = times_utc.iloc[max(0, int(len(df) * 0.70) - 1)]
        is_list: List[float] = []
        oos_list: List[float] = []
        trade_entries: List[Tuple[pd.Timestamp, float]] = []
        for trade in trades:
            entered = pd.to_datetime(trade.entry_time, utc=True)
            trade_entries.append((entered, trade.net_pnl_usc))
            bucket = is_list if entered <= split_time else oos_list
            bucket.append(trade.net_pnl_usc)
        is_pnls = np.array(is_list, dtype="float64")
        oos_pnls = np.array(oos_list, dtype="float64")
        if len(is_pnls) >= 3 and len(oos_pnls) >= 3:
            is_gw = float(np.sum(is_pnls[is_pnls > 0]))
            is_gl = abs(float(np.sum(is_pnls[is_pnls < 0])))
            oos_gw = float(np.sum(oos_pnls[oos_pnls > 0]))
            oos_gl = abs(float(np.sum(oos_pnls[oos_pnls < 0])))
            is_pf = round(is_gw / max(is_gl, 0.5), 2)
            oos_pf = round(oos_gw / max(oos_gl, 0.5), 2)
            wfo_ratio = round(oos_pf / max(is_pf, 0.1), 2)
        else:
            is_pf, oos_pf, wfo_ratio = pf, 0.0, 0.0

        # Rolling multi-fold WFO summary across 3 windows: [0..55%|55..70%], [15..70%|70..85%], [30..85%|85..100%]
        wfo_folds: List[Dict[str, Any]] = []
        n_bars = len(times_utc)
        if n_bars >= 20:
            fold_specs = [
                (0.00, 0.55, 0.70),
                (0.15, 0.70, 0.85),
                (0.30, 0.85, 1.00),
            ]
            for fold_num, (f_start, f_split, f_end) in enumerate(fold_specs, start=1):
                i0 = max(0, int(n_bars * f_start))
                i_sp = max(i0, min(n_bars - 1, int(n_bars * f_split) - 1))
                i1 = max(i_sp, min(n_bars - 1, int(n_bars * f_end) - 1))
                t0 = times_utc.iloc[i0]
                t_sp = times_utc.iloc[i_sp]
                t1 = times_utc.iloc[i1]
                f_is = [p for ts_e, p in trade_entries if t0 <= ts_e <= t_sp]
                f_oos = [p for ts_e, p in trade_entries if t_sp < ts_e <= t1]
                f_is_gw = sum(p for p in f_is if p > 0)
                f_is_gl = abs(sum(p for p in f_is if p < 0))
                f_oos_gw = sum(p for p in f_oos if p > 0)
                f_oos_gl = abs(sum(p for p in f_oos if p < 0))
                wfo_folds.append(
                    {
                        "fold": fold_num,
                        "is_trades": len(f_is),
                        "oos_trades": len(f_oos),
                        "is_pf": round(f_is_gw / max(f_is_gl, 0.5), 2) if f_is_gw > 0 else 0.0,
                        "oos_pf": round(f_oos_gw / max(f_oos_gl, 0.5), 2) if f_oos_gw > 0 else 0.0,
                        "oos_net_pnl": round(sum(f_oos), 2),
                    }
                )

        # Monte Carlo 500-iteration trade order permutation stress test
        mc_95_dd_pct = round(max_dd_pct, 2)
        if total >= 4:
            rng = np.random.default_rng(42)
            mc_dds: List[float] = []
            for _ in range(500):
                perm = rng.permutation(pnls)
                eq_curve = initial_equity_usc + np.cumsum(perm)
                eq_full = np.insert(eq_curve, 0, initial_equity_usc)
                peaks = np.maximum.accumulate(eq_full)
                dds = ((peaks - eq_full) / np.maximum(peaks, 1.0)) * 100.0
                mc_dds.append(float(np.max(dds)))
            mc_95_dd_pct = round(float(np.percentile(mc_dds, 95)), 2)

        sp_tot = round(sum(t.spread_cost_usc for t in trades), 2)
        sl_tot = round(sum(t.slippage_cost_usc for t in trades), 2)
        sw_tot = round(sum(t.swap_cost_usc for t in trades), 2)

        verdict = classify_backtest_verdict(
            profit_factor=pf,
            out_of_sample_pf=oos_pf,
            max_drawdown_pct=max_dd_pct,
            total_trades=total,
            out_of_sample_trades=len(oos_pnls),
            net_profit=net_profit,
        )

        final_eq_r = round(final_equity_usc, 2)
        max_dd_r = round(max_dd_usc, 2)
        return BacktestReport(
            symbol=self.config.symbol_spec.symbol,
            strategy_id=strategy_mode,
            timeframe=timeframe,
            bars_tested=len(df),
            period_start=str(df["time"].iloc[0]),
            period_end=str(df["time"].iloc[-1]),
            initial_equity_usc=initial_equity_usc,
            final_equity_usc=final_eq_r,
            net_profit_usc=net_profit,
            net_return_pct=net_ret_pct,
            total_trades=total,
            winning_trades=wins,
            losing_trades=losses,
            win_rate_pct=win_rate,
            profit_factor=pf,
            max_drawdown_usc=max_dd_r,
            max_drawdown_pct=round(max_dd_pct, 2),
            recovery_factor=rec_factor,
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            quant_score=quant_score,
            total_spread_cost_usc=sp_tot,
            total_slippage_cost_usc=sl_tot,
            total_swap_cost_usc=sw_tot,
            in_sample_pf=is_pf,
            out_of_sample_pf=oos_pf,
            out_of_sample_trades=len(oos_pnls),
            wfo_stability_ratio=wfo_ratio,
            monte_carlo_95_dd_pct=mc_95_dd_pct,
            monte_carlo_median_return_pct=net_ret_pct,
            verdict=verdict,
            trades_sample=[asdict(t) for t in trades[-10:]],
            trades=trades,
            account_currency=acct_currency,
            initial_equity=initial_equity_usc,
            final_equity=final_eq_r,
            net_profit=net_profit,
            max_drawdown=max_dd_r,
            total_spread_cost=sp_tot,
            total_slippage_cost=sl_tot,
            total_swap_cost=sw_tot,
            wfo_folds=wfo_folds,
        )
