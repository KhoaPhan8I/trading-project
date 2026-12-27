"""Performance analytics for PAPER trades (stdlib only, deterministic)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional


def _f(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _streaks(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    current = 0
    best_win = 0
    worst_loss = 0
    for t in trades:
        outcome = str(t.get("outcome") or "").upper()
        if outcome == "WIN":
            current = current + 1 if current > 0 else 1
            best_win = max(best_win, current)
        elif outcome == "LOSS":
            current = current - 1 if current < 0 else -1
            worst_loss = min(worst_loss, current)
        else:
            current = 0
    return {"streak": current, "best_win_streak": best_win, "worst_loss_streak": worst_loss}


def compute_drawdown(equity_curve: List[Dict[str, Any]], initial_balance: float = 0.0) -> Dict[str, Any]:
    pts = []
    for p in equity_curve or []:
        if isinstance(p, dict) and p.get("equity") is not None:
            pts.append((_f(p.get("t")), _f(p.get("equity"))))
    if not pts:
        return {"max_drawdown_abs": 0.0, "max_drawdown_pct": 0.0, "peak_equity": round(_f(initial_balance), 4),
                "trough_equity": round(_f(initial_balance), 4), "points": 0}
    peak = pts[0][1]
    max_abs = 0.0
    max_pct = 0.0
    peak_val = peak
    trough_val = peak
    for _t, eq in pts:
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > max_abs:
            max_abs = dd
            peak_val = peak
            trough_val = eq
        if peak > 0:
            pct = dd / peak * 100.0
            if pct > max_pct:
                max_pct = pct
    return {
        "max_drawdown_abs": round(max_abs, 4),
        "max_drawdown_pct": round(max_pct, 4),
        "peak_equity": round(peak_val, 4),
        "trough_equity": round(trough_val, 4),
        "points": len(pts),
    }


def is_scored(trade: Dict[str, Any]) -> bool:
    """A closed row is scorable only when its decision features carry confidence, uncertainty and R:R."""
    feats = trade.get("features") if isinstance(trade.get("features"), dict) else {}
    return all((feats.get(k) if feats.get(k) is not None else trade.get(k)) is not None
               for k in ("confidence", "uncertainty", "rr"))


def _regime_of(trade: Dict[str, Any]) -> str:
    feats = trade.get("features") if isinstance(trade.get("features"), dict) else {}
    return str(trade.get("regime") or feats.get("regime") or "—")


def _buckets(trades: List[Dict[str, Any]], field: str, key_of) -> List[Dict[str, Any]]:
    """Breakdown per symbol / regime: the totals' counters plus scored / unscored (``is_scored``)."""
    per: Dict[str, Dict[str, Any]] = {}
    for t in trades:
        row = per.setdefault(key_of(t), {"trades": 0, "wins": 0, "losses": 0, "be": 0, "scored": 0,
                                         "total_pnl": 0.0, "total_pnl_r": 0.0, "gross_profit": 0.0, "gross_loss": 0.0})
        row["trades"] += 1
        row["scored"] += int(is_scored(t))
        outcome = str(t.get("outcome") or "").upper()
        if outcome == "WIN":
            row["wins"] += 1
        elif outcome == "LOSS":
            row["losses"] += 1
        else:
            row["be"] += 1
        p = _f(t.get("pnl"))
        r = _f(t.get("pnl_r"))
        row["total_pnl"] += p
        row["total_pnl_r"] += r
        if p > 0:
            row["gross_profit"] += p
        elif p < 0:
            row["gross_loss"] += abs(p)
    rows = []
    for k, row in per.items():
        decided = row["wins"] + row["losses"]
        pf = (row["gross_profit"] / row["gross_loss"]) if row["gross_loss"] > 0 else (None if row["gross_profit"] > 0 else 0.0)
        rows.append({
            field: k, "trades": row["trades"], "wins": row["wins"], "losses": row["losses"], "be": row["be"],
            "winrate": round(row["wins"] / decided, 3) if decided else 0.0,
            "total_pnl": round(row["total_pnl"], 4),
            "total_pnl_r": round(row["total_pnl_r"], 4),
            "avg_r": round(row["total_pnl_r"] / row["trades"], 4) if row["trades"] else 0.0,
            "profit_factor": round(pf, 3) if isinstance(pf, (int, float)) and pf not in (None,) else pf,
            "profit_factor_label": f"{pf:.2f}" if isinstance(pf, (int, float)) and pf else ("∞" if pf is None else "—"),
            "scored": row["scored"], "unscored": row["trades"] - row["scored"],
        })
    rows.sort(key=lambda r: str(r[field]))
    return rows


def compute_performance(closed_trades: Optional[List[Dict[str, Any]]] = None,
                        equity_curve: Optional[List[Dict[str, Any]]] = None,
                        initial_balance: float = 0.0,
                        decisions_count: int = 0) -> Dict[str, Any]:
    """Aggregate winrate / PnL / R / profit factor / drawdown / per-symbol stats."""
    trades = [t for t in (closed_trades or []) if isinstance(t, dict)]
    wins = [t for t in trades if str(t.get("outcome") or "").upper() == "WIN"]
    losses = [t for t in trades if str(t.get("outcome") or "").upper() == "LOSS"]
    be = [t for t in trades if str(t.get("outcome") or "").upper() == "BE"]
    pnls = [_f(t.get("pnl")) for t in trades]
    rs = [_f(t.get("pnl_r")) for t in trades]
    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = abs(sum(p for p in pnls if p < 0))
    total_pnl = sum(pnls)
    total_r = sum(rs)
    closed_n = len(trades)
    decided = len(wins) + len(losses)
    if gross_loss > 0:
        profit_factor: Optional[float] = round(gross_profit / gross_loss, 3)
        profit_factor_label = f"{profit_factor:.2f}"
    elif gross_profit > 0:
        profit_factor = None
        profit_factor_label = "∞"
    else:
        profit_factor = 0.0
        profit_factor_label = "—"
    largest_win = max(pnls) if pnls else 0.0
    largest_loss = min(pnls) if pnls else 0.0
    dd = compute_drawdown(equity_curve or [], initial_balance)
    streaks = _streaks(trades)
    return {
        "decisions": int(decisions_count or 0),
        "paper_trades": closed_n,
        "wins": len(wins),
        "losses": len(losses),
        "be": len(be),
        "winrate": round(len(wins) / decided, 3) if decided else 0.0,
        "total_pnl": round(total_pnl, 4),
        "total_pnl_r": round(total_r, 4),
        "avg_r": round(total_r / closed_n, 4) if closed_n else 0.0,
        "avg_pnl": round(total_pnl / closed_n, 4) if closed_n else 0.0,
        "gross_profit": round(gross_profit, 4),
        "gross_loss": round(gross_loss, 4),
        "profit_factor": profit_factor,
        "profit_factor_label": profit_factor_label,
        "largest_win": round(largest_win, 4),
        "largest_loss": round(largest_loss, 4),
        "max_drawdown_abs": dd["max_drawdown_abs"],
        "max_drawdown_pct": dd["max_drawdown_pct"],
        "peak_equity": dd["peak_equity"],
        "trough_equity": dd["trough_equity"],
        "equity_points": dd["points"],
        **streaks,
        "per_symbol": _buckets(trades, "symbol", lambda t: str(t.get("symbol") or "?")),
        "per_regime": _buckets(trades, "regime", _regime_of),
        "initial_balance": round(_f(initial_balance), 4),
    }
