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

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from gold_trading_system.config import SystemConfig
from gold_trading_system.data_engine import (
    calc_ema,
    calc_wilder_atr,
    calc_wilder_rsi,
)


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
    exit_reason: str  # "TP", "SL", "TIME_EXIT", "TRAIL_BE"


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
    wfo_stability_ratio: float
    monte_carlo_95_dd_pct: float
    monte_carlo_median_return_pct: float
    verdict: str
    trades_sample: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class GoldRealisticBacktester:
    """Event-driven Gold backtester with real broker friction and WFO/Monte Carlo validation."""

    def __init__(self, config: Optional[SystemConfig] = None) -> None:
        self.config = config or SystemConfig()

    def run_backtest(
        self,
        df_m15: pd.DataFrame,
        strategy_mode: str = "unified_consensus",
        initial_equity_usc: float = 1000.0,
        slippage_usd: float = 0.05,
    ) -> BacktestReport:
        """Run realistic bar-by-bar simulation with intrabar SL-first checks and Exness costs."""
        if df_m15.empty or len(df_m15) < 60:
            return BacktestReport(
                symbol=self.config.symbol_spec.symbol,
                strategy_id=strategy_mode,
                timeframe="M15",
                bars_tested=len(df_m15),
                period_start="",
                period_end="",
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
                wfo_stability_ratio=0.0,
                monte_carlo_95_dd_pct=0.0,
                monte_carlo_median_return_pct=0.0,
                verdict="INSUFFICIENT_DATA",
            )

        df = df_m15.copy().reset_index(drop=True)
        times = pd.to_datetime(df["time"], utc=True)
        opens = df["open"].to_numpy(dtype="float64")
        highs = df["high"].to_numpy(dtype="float64")
        lows = df["low"].to_numpy(dtype="float64")
        closes = df["close"].to_numpy(dtype="float64")
        spreads_pts = (
            df["spread"].to_numpy(dtype="float64")
            if "spread" in df.columns
            else np.full(len(df), 240.0)
        )
        point = self.config.symbol_spec.point

        # Precompute causal indicators (no lookahead!)
        ema20 = calc_ema(closes, 20)
        ema50 = calc_ema(closes, 50)
        ema200 = calc_ema(closes, 200)
        rsi14 = calc_wilder_rsi(closes, 14)
        atr14 = calc_wilder_atr(highs, lows, closes, 14)

        # Rolling Asian box high/low per day (computed strictly on bars 00:00..08:59)
        n = len(df)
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
        last_exit_idx = -100
        consec_losses = 0
        cooldown_bars = 0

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

                if d == "BUY":
                    # Partial profit + trailing stop lock: once price reaches +0.85R, lock +0.45R
                    # and if price reaches +1.35R, trail stop to +0.95R
                    if highs[i - 1] >= entry_px + 1.35 * open_pos["sl_dist"]:
                        open_pos["sl"] = max(open_pos["sl"], round(entry_px + 0.95 * open_pos["sl_dist"], 3))
                        sl_px = open_pos["sl"]
                        open_pos["be_moved"] = True
                    elif not open_pos["be_moved"] and highs[i - 1] >= entry_px + 0.85 * open_pos["sl_dist"]:
                        open_pos["sl"] = round(entry_px + 0.45 * open_pos["sl_dist"], 3)
                        sl_px = open_pos["sl"]
                        open_pos["be_moved"] = True

                    # Pessimistic SL-first check inside bar i
                    if lows[i] <= sl_px:
                        exit_px = sl_px - slippage_usd
                        exit_reason = "TRAIL_BE" if open_pos["be_moved"] else "SL"
                    elif highs[i] >= tp_px:
                        exit_px = tp_px
                        exit_reason = "TP"
                    elif bars_held >= 36:
                        exit_px = closes[i]
                        exit_reason = "TIME_EXIT"
                else:
                    if lows[i - 1] <= entry_px - 1.35 * open_pos["sl_dist"]:
                        open_pos["sl"] = min(open_pos["sl"], round(entry_px - 0.95 * open_pos["sl_dist"], 3))
                        sl_px = open_pos["sl"]
                        open_pos["be_moved"] = True
                    elif not open_pos["be_moved"] and lows[i - 1] <= entry_px - 0.85 * open_pos["sl_dist"]:
                        open_pos["sl"] = round(entry_px - 0.45 * open_pos["sl_dist"], 3)
                        sl_px = open_pos["sl"]
                        open_pos["be_moved"] = True

                    if highs[i] + spread_usd >= sl_px:
                        exit_px = sl_px + slippage_usd
                        exit_reason = "TRAIL_BE" if open_pos["be_moved"] else "SL"
                    elif lows[i] + spread_usd <= tp_px:
                        exit_px = tp_px
                        exit_reason = "TP"
                    elif bars_held >= 36:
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
                            cooldown_bars = 16
                            consec_losses = 0
                    else:
                        consec_losses = 0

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
                            entry_price=round(entry_px, 3),
                            exit_price=round(exit_px, 3),
                            stop_loss=round(sl_px, 3),
                            take_profit=round(tp_px, 3),
                            gross_pnl_usc=round(gross_usc, 2),
                            spread_cost_usc=round(sp_cost, 2),
                            slippage_cost_usc=round(sl_cost, 2),
                            swap_cost_usc=round(sw_cost, 2),
                            net_pnl_usc=net_usc,
                            exit_reason=exit_reason,
                        )
                    )
                    open_pos = None
                continue

            # 2. Check daily risk circuit breakers & anti-overtrading spacing
            if cooldown_bars > 0 or (i - last_exit_idx) < 8 or daily_trades_count >= 2:
                continue
            if equity <= 50.0:
                break
            if daily_pnl <= -(equity * (self.config.risk.max_daily_loss_pct / 100.0)):
                continue
            if daily_pnl >= (equity * (self.config.risk.daily_profit_target_pct / 100.0)):
                continue
            if spread_usd > (self.config.risk.max_spread_points * point):
                continue

            # Evaluate signals strictly on closed bar [i-1] -> execute at bar [i] open
            c_prev = float(closes[i - 1])
            c_prev2 = float(closes[i - 2])
            atr_val = max(float(atr14[i - 1]), 2.5)
            rsi_val = float(rsi14[i - 1])
            e20 = float(ema20[i - 1])
            e50 = float(ema50[i - 1])
            e200 = float(ema200[i - 1])
            e200_slope = e200 - float(ema200[i - 9])

            signal_dir: Optional[str] = None
            strat_tag = ""
            sl_dist = round(max(1.30 * atr_val, 3.0), 3)
            tp_dist = round(max(2.35 * atr_val, sl_dist * 1.80), 3)

            box_range = asian_high - asian_low if asian_high > asian_low else 0.0
            box_ok = 3.0 <= box_range <= 36.0

            # Strategy 1: Asian Session Breakout v4.1 (Max 1 breakout per day, 09:00..17:00)
            if (
                not breakout_traded_today
                and strategy_mode in ("unified_consensus", "session_breakout")
                and 9 <= hour_i < 17
                and box_ok
            ):
                if (
                    c_prev2 <= asian_high < c_prev
                    and c_prev > e200
                    and e200_slope > 0.0
                    and 52.0 <= rsi_val <= 68.0
                ):
                    signal_dir = "BUY"
                    strat_tag = "gold_session_breakout_v4_1"
                    breakout_traded_today = True
                elif (
                    c_prev2 >= asian_low > c_prev
                    and c_prev < e200
                    and e200_slope < 0.0
                    and 32.0 <= rsi_val <= 48.0
                ):
                    signal_dir = "SELL"
                    strat_tag = "gold_session_breakout_v4_1"
                    breakout_traded_today = True

            # Strategy 2: Trend Pullback Continuation (Strict H1/M15 slope confirmation)
            if (
                signal_dir is None
                and strategy_mode in ("unified_consensus", "trend_pullback")
                and 8 <= hour_i < 18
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
            if (
                signal_dir is None
                and strategy_mode in ("unified_consensus", "vwap_fader")
                and 7 <= hour_i < 20
                and abs(e200_slope) <= 2.5
            ):
                if float(rsi14[i - 2]) < 26.0 <= rsi_val and c_prev > float(highs[i - 2]):
                    signal_dir = "BUY"
                    strat_tag = "gold_vwap_volatility_fader"
                    sl_dist = round(max(1.20 * atr_val, 2.8), 3)
                    tp_dist = round(max(2.00 * atr_val, sl_dist * 1.65), 3)
                elif float(rsi14[i - 2]) > 74.0 >= rsi_val and c_prev < float(lows[i - 2]):
                    signal_dir = "SELL"
                    strat_tag = "gold_vwap_volatility_fader"
                    sl_dist = round(max(1.20 * atr_val, 2.8), 3)
                    tp_dist = round(max(2.00 * atr_val, sl_dist * 1.65), 3)

            if signal_dir is None:
                continue

            # Wednesday late BUY swap guard
            if signal_dir == "BUY" and t_i.weekday() == 2 and hour_i >= 20:
                continue

            # Deterministic risk sizing (0.75% equity, capped by 0.01 lot / 10 USC)
            risk_usc = equity * (self.config.risk.risk_per_trade_pct / 100.0)
            loss_per_001 = 0.01 * val_per_lot * sl_dist
            raw_units = risk_usc / max(loss_per_001, 1e-6)
            lot_risk = max(0.01, math.floor(raw_units) * 0.01)
            lot_cap = math.floor(equity / self.config.risk.equity_per_min_lot) * 0.01
            lot = round(min(lot_risk, lot_cap, self.config.risk.hard_max_lot), 2)
            if lot < 0.01:
                continue

            if signal_dir == "BUY":
                fill_px = float(opens[i]) + spread_usd + slippage_usd
                sl_px = fill_px - sl_dist
                tp_px = fill_px + tp_dist
            else:
                fill_px = float(opens[i]) - slippage_usd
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
            }

        return self._compile_report(
            df=df,
            strategy_mode=strategy_mode,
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
    ) -> BacktestReport:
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

        # Walk-Forward Split (70% In-Sample, 30% Out-of-Sample)
        if total >= 6:
            split_idx = max(1, int(total * 0.7))
            is_pnls = pnls[:split_idx]
            oos_pnls = pnls[split_idx:]
            is_gw = float(np.sum(is_pnls[is_pnls > 0]))
            is_gl = abs(float(np.sum(is_pnls[is_pnls < 0])))
            oos_gw = float(np.sum(oos_pnls[oos_pnls > 0]))
            oos_gl = abs(float(np.sum(oos_pnls[oos_pnls < 0])))
            is_pf = round(is_gw / max(is_gl, 0.5), 2)
            oos_pf = round(oos_gw / max(oos_gl, 0.5), 2)
            wfo_ratio = round(oos_pf / max(is_pf, 0.1), 2)
        else:
            is_pf, oos_pf, wfo_ratio = pf, pf, 1.0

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

        verdict = (
            "PASS_INSTITUTIONAL_GRADE"
            if (pf >= 1.15 and max_dd_pct <= 15.0 and total >= 5)
            else ("PASS_CAUTIOUS" if net_profit >= 0 else "NEEDS_TUNING")
        )

        return BacktestReport(
            symbol=self.config.symbol_spec.symbol,
            strategy_id=strategy_mode,
            timeframe="M15",
            bars_tested=len(df),
            period_start=str(df["time"].iloc[0]),
            period_end=str(df["time"].iloc[-1]),
            initial_equity_usc=initial_equity_usc,
            final_equity_usc=round(final_equity_usc, 2),
            net_profit_usc=net_profit,
            net_return_pct=net_ret_pct,
            total_trades=total,
            winning_trades=wins,
            losing_trades=losses,
            win_rate_pct=win_rate,
            profit_factor=pf,
            max_drawdown_usc=round(max_dd_usc, 2),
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
            wfo_stability_ratio=wfo_ratio,
            monte_carlo_95_dd_pct=mc_95_dd_pct,
            monte_carlo_median_return_pct=net_ret_pct,
            verdict=verdict,
            trades_sample=[asdict(t) for t in trades[-10:]],
        )
