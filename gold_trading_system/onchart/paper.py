"""Simulated PAPER broker for the on-chart AGI layer.

Nothing in this module can place a real order.  It tracks a paper account,
mark-to-market PnL, SL/TP exits and manual close-all so the chart can show
positions, equity curve and closed-trade lessons without touching MT5.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from gold_trading_system.onchart.schema import utc_now_iso


@dataclass
class PaperPosition:
    ticket: int
    symbol: str
    side: str            # BUY | SELL
    lot: float
    entry: float
    sl: float
    tp: float
    opened_ts: float
    pnl: float = 0.0
    regime: str = "UNCERTAIN"
    memory_note: str = ""
    confidence: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["opened_at"] = utc_now_iso(self.opened_ts)
        d["pnl"] = round(float(self.pnl), 2)
        return d


class PaperBroker:
    """Simple single-symbol paper ledger with mark-to-market SL/TP handling."""

    def __init__(
        self,
        initial_balance: float = 10000.0,
        *,
        currency: str = "USD",
        contract_size: float = 100.0,
        symbol: str = "XAUUSDc",
        max_closed_history: int = 60,
    ) -> None:
        self.initial_balance = float(initial_balance)
        self.balance = float(initial_balance)
        self.currency = currency
        self.contract_size = float(contract_size)
        self.symbol = symbol
        self.day_start_equity = float(initial_balance)
        self.day_key = ""
        self.daily_realized = 0.0
        self.entries_today = 0
        self.positions: List[PaperPosition] = []
        self.closed_trades: List[Dict[str, Any]] = []
        self._next_ticket = 1001
        self._max_closed = max(10, int(max_closed_history))
        self._last_mark: Dict[str, float] = {"bid": 0.0, "ask": 0.0}

    # ------------------------------------------------------------- helpers
    def roll_day(self, now_ts: float) -> None:
        """Reset daily counters when the UTC date changes."""
        key = time.strftime("%Y-%m-%d", time.gmtime(float(now_ts)))
        if key != self.day_key:
            self.day_key = key
            self.day_start_equity = max(self.equity(), 1.0)
            self.daily_realized = 0.0
            self.entries_today = 0

    def _position_pnl(self, pos: PaperPosition, bid: float, ask: float) -> float:
        if pos.side == "BUY":
            return (float(bid) - pos.entry) * pos.lot * self.contract_size
        return (pos.entry - float(ask)) * pos.lot * self.contract_size

    def _close_at(self, pos: PaperPosition, price: float, reason: str, now_ts: float) -> Dict[str, Any]:
        pnl = (price - pos.entry) * pos.lot * self.contract_size if pos.side == "BUY" else \
              (pos.entry - price) * pos.lot * self.contract_size
        pnl = round(pnl, 2)
        self.balance = round(self.balance + pnl, 2)
        self.daily_realized = round(self.daily_realized + pnl, 2)
        record = {
            "ticket": pos.ticket,
            "symbol": pos.symbol,
            "side": pos.side,
            "lot": pos.lot,
            "entry": pos.entry,
            "exit": round(price, 4),
            "sl": pos.sl,
            "tp": pos.tp,
            "pnl": pnl,
            "reason": reason,
            "opened_ts": pos.opened_ts,
            "closed_ts": round(float(now_ts), 3),
            "closed_at": utc_now_iso(now_ts),
            "regime": pos.regime,
        }
        self.closed_trades.append(record)
        if len(self.closed_trades) > self._max_closed:
            self.closed_trades = self.closed_trades[-self._max_closed:]
        self.positions = [p for p in self.positions if p.ticket != pos.ticket]
        return record

    # ------------------------------------------------------------ interface
    def equity(self) -> float:
        return round(self.balance + sum(float(p.pnl) for p in self.positions), 2)

    def open(self, side: str, lot: float, price: float, sl: float, tp: float,
             now_ts: float, *, regime: str = "UNCERTAIN", memory_note: str = "",
             confidence: float = 0.0) -> PaperPosition:
        pos = PaperPosition(
            ticket=self._next_ticket,
            symbol=self.symbol,
            side=side,
            lot=round(float(lot), 4),
            entry=round(float(price), 4),
            sl=round(float(sl), 4),
            tp=round(float(tp), 4),
            opened_ts=round(float(now_ts), 3),
            pnl=0.0,
            regime=regime,
            memory_note=memory_note,
            confidence=round(float(confidence), 4),
        )
        self._next_ticket += 1
        self.positions.append(pos)
        self.entries_today += 1
        return pos

    def mark_to_market(self, bid: float, ask: float, now_ts: float) -> List[Dict[str, Any]]:
        """Update floating PnL and auto-close positions hitting SL/TP.

        Returns closed trade records (SL/TP hits).  Fill convention: BUY exits
        at bid, SELL exits at ask; SL/TP triggers are conservative and use the
        stop price itself.
        """
        self._last_mark = {"bid": float(bid), "ask": float(ask)}
        closed: List[Dict[str, Any]] = []
        for pos in list(self.positions):
            if pos.side == "BUY":
                if float(bid) <= pos.sl:
                    closed.append(self._close_at(pos, pos.sl, "SL", now_ts))
                    continue
                if float(bid) >= pos.tp:
                    closed.append(self._close_at(pos, pos.tp, "TP", now_ts))
                    continue
            else:
                if float(ask) >= pos.sl:
                    closed.append(self._close_at(pos, pos.sl, "SL", now_ts))
                    continue
                if float(ask) <= pos.tp:
                    closed.append(self._close_at(pos, pos.tp, "TP", now_ts))
                    continue
            pos.pnl = round(self._position_pnl(pos, bid, ask), 2)
        return closed

    def close_all(self, bid: float, ask: float, now_ts: float, reason: str = "MANUAL") -> List[Dict[str, Any]]:
        closed: List[Dict[str, Any]] = []
        for pos in list(self.positions):
            price = float(bid) if pos.side == "BUY" else float(ask)
            closed.append(self._close_at(pos, price, reason, now_ts))
        return closed

    def snapshot(self, daily_loss_limit_pct: float = 3.0) -> Dict[str, Any]:
        floating = round(sum(float(p.pnl) for p in self.positions), 2)
        equity = round(self.balance + floating, 2)
        # Daily PnL includes floating equity so the daily-loss stop is conservative.
        daily_pnl = round(equity - self.day_start_equity, 2)
        day_base = max(self.day_start_equity, 1.0)
        daily_pnl_pct = round(daily_pnl / day_base * 100.0, 4)
        loss_limit_amount = day_base * max(float(daily_loss_limit_pct), 1e-9) / 100.0
        used = 0.0
        if daily_pnl < 0:
            used = min(100.0, (-daily_pnl) / loss_limit_amount * 100.0)
        return {
            "equity": equity,
            "balance": round(self.balance, 2),
            "floating_pnl": floating,
            "daily_pnl": daily_pnl,
            "daily_pnl_pct": daily_pnl_pct,
            "daily_risk_used_pct": round(used, 2),
            "daily_loss_limit_pct": round(float(daily_loss_limit_pct), 3),
            "currency": self.currency,
            "day_start_equity": round(day_base, 2),
        }

    def positions_dict(self) -> List[Dict[str, Any]]:
        return [p.to_dict() for p in self.positions]
