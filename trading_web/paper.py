"""PAPER-only broker: virtual positions, orders, equity curve and SL/TP monitor.

No network, no MT5, no real orders. State is persisted atomically to
``<state_dir>/paper.json``.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _f(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


CENT_CURRENCY_USD_FACTOR = 0.01


def is_cent_currency(currency: Any) -> bool:
    """True for cent-style account currencies (USC, EUC, GBC, ...)."""
    cur = str(currency or "").strip().upper()
    return len(cur) == 3 and cur.endswith("C")


def usd_equivalent(amount: Any, currency: Any) -> Optional[float]:
    """USD equivalent for cent account units (1 USC = 0.01 USD), else None."""
    cur = str(currency or "").strip().upper()
    if not is_cent_currency(cur):
        return None
    val = _f(amount, 0.0)
    return round(val * CENT_CURRENCY_USD_FACTOR, 4)


class PaperBroker:
    def __init__(self, state_path: str, cfg: Dict[str, Any], clock=time.time):
        self.state_path = state_path
        self.cfg = cfg
        self.clock = clock
        self.symbols = {s["symbol"]: s for s in cfg.get("symbols", [])}
        pcfg = cfg.get("paper") or {}
        self.initial_balance = float(pcfg.get("initial_balance", 10000.0))
        self.currency = str(pcfg.get("currency", "USD"))
        self._lock = threading.RLock()
        self.state = self._load()

    def set_currency(self, currency: Optional[str]) -> None:
        """Update the display currency only (never touches balances/pnl/pnl_r)."""
        cur = str(currency or "").strip().upper()
        if cur:
            self.currency = cur

    # ------------------------------------------------------------- persistence
    def _fresh_state(self) -> Dict[str, Any]:
        now = self.clock()
        return {
            "initial_balance": self.initial_balance,
            "balance": self.initial_balance,
            "positions": [],
            "orders": [],
            "closed": [],
            "equity_curve": [{"t": int(now), "equity": round(self.initial_balance, 2)}],
            "day": {"date": self._day_str(now), "start_equity": self.initial_balance, "realized": 0.0, "trades": 0},
            "created_at": _iso(now),
        }

    def _day_str(self, ts: float) -> str:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")

    def _load(self) -> Dict[str, Any]:
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
            if isinstance(obj, dict) and isinstance(obj.get("positions"), list) and "balance" in obj:
                obj.setdefault("orders", [])
                obj.setdefault("closed", [])
                obj.setdefault("equity_curve", [])
                obj.setdefault("day", {"date": self._day_str(self.clock()), "start_equity": _f(obj.get("balance"), self.initial_balance), "realized": 0.0, "trades": 0})
                obj.setdefault("initial_balance", self.initial_balance)
                return obj
        except Exception:  # noqa: BLE001
            pass
        return self._fresh_state()

    def _save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.state, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    # ---------------------------------------------------------------- helpers
    def _vpp(self, symbol: str) -> float:
        """Account-currency value of a 1.0 price move for 1 lot (matches risk.calc_lot)."""
        s = self.symbols.get(symbol) or {}
        tick_size = _f(s.get("tick_size"))
        tick_value = _f(s.get("tick_value"))
        if tick_size > 0 and tick_value > 0:
            return tick_value / tick_size
        return _f(s.get("contract_size"), 1.0) or 1.0

    def _roll_day(self, equity: float) -> None:
        today = self._day_str(self.clock())
        day = self.state.get("day") or {}
        if day.get("date") != today:
            self.state["day"] = {"date": today, "start_equity": round(equity, 4), "realized": 0.0, "trades": 0}

    def _quote(self, quotes: Dict[str, Dict[str, Any]], symbol: str) -> Tuple[float, float]:
        q = quotes.get(symbol) if isinstance(quotes, dict) else None
        if not isinstance(q, dict):
            return 0.0, 0.0
        return _f(q.get("bid")), _f(q.get("ask"))

    def _floating(self, pos: Dict[str, Any], quotes: Dict[str, Dict[str, Any]]) -> Tuple[float, float]:
        bid, ask = self._quote(quotes, pos["symbol"])
        side = pos["side"]
        mark = bid if side == "BUY" else ask
        if mark <= 0:
            mark = _f(pos.get("entry"))
        direction = 1.0 if side == "BUY" else -1.0
        pnl = direction * (mark - _f(pos["entry"])) * _f(pos["lot"]) * self._vpp(pos["symbol"])
        return round(pnl, 4), round(mark, 6)

    # ------------------------------------------------------------------ public
    def mark(self, quotes: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Mark-to-market + auto-close positions whose SL/TP is touched."""
        closed_now: List[Dict[str, Any]] = []
        with self._lock:
            # roll day first using current equity
            eq = self._equity_locked(quotes)
            self._roll_day(eq)
            keep: List[Dict[str, Any]] = []
            for pos in self.state["positions"]:
                bid, ask = self._quote(quotes, pos["symbol"])
                if bid <= 0 or ask <= 0:
                    keep.append(pos)
                    continue
                side = pos["side"]
                sl = _f(pos.get("sl"))
                tp = _f(pos.get("tp"))
                hit_price = 0.0
                reason = ""
                if side == "BUY":
                    if sl > 0 and bid <= sl:
                        hit_price, reason = sl, "SL_HIT"
                    elif tp > 0 and bid >= tp:
                        hit_price, reason = tp, "TP_HIT"
                else:
                    if sl > 0 and ask >= sl:
                        hit_price, reason = sl, "SL_HIT"
                    elif tp > 0 and ask <= tp:
                        hit_price, reason = tp, "TP_HIT"
                if reason:
                    closed_now.append(self._close_locked(pos, hit_price, reason))
                else:
                    keep.append(pos)
            if closed_now:
                self.state["positions"] = keep
            self._sync_curve_locked(quotes)
            self._save()
        return closed_now

    def _equity_locked(self, quotes: Dict[str, Dict[str, Any]]) -> float:
        fl = sum(self._floating(p, quotes)[0] for p in self.state["positions"])
        return round(_f(self.state["balance"]) + fl, 4)

    def _sync_curve_locked(self, quotes: Dict[str, Dict[str, Any]]) -> float:
        eq = self._equity_locked(quotes)
        curve = self.state.setdefault("equity_curve", [])
        now = int(self.clock())
        if not curve or now - int(curve[-1].get("t", 0)) >= 15 or abs(eq - _f(curve[-1].get("equity"))) > 0.01:
            if not curve or (now != int(curve[-1].get("t", 0)) and (now - int(curve[-1].get("t", 0)) >= 5 or abs(eq - _f(curve[-1].get("equity"))) > self.initial_balance * 0.0005)):
                curve.append({"t": now, "equity": round(eq, 2)})
                if len(curve) > 600:
                    self.state["equity_curve"] = curve[-600:]
        return eq

    def open_position(self, payload: Dict[str, Any], quotes: Dict[str, Dict[str, Any]],
                      decision: Optional[Dict[str, Any]] = None) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        symbol = str(payload.get("symbol") or "").strip()
        side = str(payload.get("side") or "").strip().upper()
        if symbol not in self.symbols:
            return None, f"unknown symbol: {symbol}"
        if side not in ("BUY", "SELL"):
            return None, "side must be BUY or SELL"
        lot = _f(payload.get("lot"), 0.0)
        scfg = self.symbols[symbol]
        min_lot = _f(scfg.get("lot_min"), 0.01)
        max_lot = _f(scfg.get("lot_max"), 50.0)
        if lot <= 0:
            return None, "lot must be > 0"
        if lot < min_lot - 1e-12:
            return None, f"lot below minimum {min_lot}"
        if lot > max_lot + 1e-9:
            return None, f"lot above maximum {max_lot}"
        bid, ask = self._quote(quotes, symbol)
        entry = _f(payload.get("entry"), 0.0)
        if entry <= 0:
            entry = ask if side == "BUY" else bid
        if entry <= 0:
            return None, "no market price available for entry"
        sl = _f(payload.get("sl"), 0.0)
        tp = _f(payload.get("tp"), 0.0)
        if sl < 0 or tp < 0:
            return None, "sl/tp cannot be negative"
        if sl > 0:
            if side == "BUY" and sl >= entry:
                return None, "BUY requires sl < entry"
            if side == "SELL" and sl <= entry:
                return None, "SELL requires sl > entry"
        if tp > 0:
            if side == "BUY" and tp <= entry:
                return None, "BUY requires tp > entry"
            if side == "SELL" and tp >= entry:
                return None, "SELL requires tp < entry"
        now = self.clock()
        with self._lock:
            did = payload.get("decision_id") or (decision or {}).get("id")
            if did and any(p.get("decision_id") == did for p in self.state["positions"]):
                return None, f"decision already has an open paper position: {did}"
            if did and any(t.get("decision_id") == did for t in self.state.get("closed", [])):
                return None, f"decision already traded and closed: {did}"
            eq = self._equity_locked(quotes)
            self._roll_day(eq)
            pid = "pp_" + uuid.uuid4().hex[:10]
            pos = {
                "id": pid, "symbol": symbol, "side": side, "lot": round(lot, 6),
                "entry": round(entry, 6), "sl": round(sl, 6), "tp": round(tp, 6),
                "opened_at": _iso(now), "opened_ts": now,
                "source": str(payload.get("source") or "MANUAL"),
                "decision_id": payload.get("decision_id") or (decision or {}).get("id"),
                "confidence": (decision or {}).get("confidence"),
                "risk_pct": (decision or {}).get("risk_pct"),
                "regime": (decision or {}).get("regime"),
            }
            order = {
                "id": "po_" + uuid.uuid4().hex[:10], "ts": _iso(now), "ts_epoch": now,
                "symbol": symbol, "side": side, "lot": pos["lot"], "entry": pos["entry"],
                "sl": pos["sl"], "tp": pos["tp"], "status": "FILLED", "mode": "PAPER",
                "source": pos["source"], "position_id": pid,
                "decision_id": pos["decision_id"], "note": str(payload.get("note") or "")[:160],
            }
            self.state["positions"].append(pos)
            self.state["orders"].append(order)
            self.state["orders"] = self.state["orders"][-200:]
            day = self.state.setdefault("day", {})
            day["trades"] = int(day.get("trades") or 0) + 1
            self._sync_curve_locked(quotes)
            self._save()
            return {"order": order, "position": self._enrich(pos, quotes)}, None

    def close_position(self, position_id: str, quotes: Dict[str, Dict[str, Any]],
                       reason: str = "MANUAL_CLOSE", exit_price: float = 0.0) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        with self._lock:
            pos = next((p for p in self.state["positions"] if p.get("id") == position_id), None)
            if pos is None:
                return None, f"position not found: {position_id}"
            if exit_price <= 0:
                bid, ask = self._quote(quotes, pos["symbol"])
                exit_price = bid if pos["side"] == "BUY" else ask
                if exit_price <= 0:
                    return None, "no market price available to close"
            trade = self._close_locked(pos, exit_price, reason)
            self.state["positions"] = [p for p in self.state["positions"] if p.get("id") != position_id]
            self._sync_curve_locked(quotes)
            self._save()
            return trade, None

    def close_symbol(self, symbol: str, quotes: Dict[str, Dict[str, Any]], reason: str = "COUNCIL_CLOSE") -> List[Dict[str, Any]]:
        """Close every open PAPER position for ``symbol`` at the current market price."""
        trades: List[Dict[str, Any]] = []
        with self._lock:
            keep: List[Dict[str, Any]] = []
            for pos in self.state["positions"]:
                if pos.get("symbol") != symbol:
                    keep.append(pos)
                    continue
                bid, ask = self._quote(quotes, pos["symbol"])
                exit_price = bid if pos["side"] == "BUY" else ask
                if exit_price <= 0:
                    exit_price = _f(pos.get("entry"))
                trades.append(self._close_locked(pos, exit_price, reason))
            if trades:
                self.state["positions"] = keep
                self._sync_curve_locked(quotes)
                self._save()
        return trades

    def _close_locked(self, pos: Dict[str, Any], exit_price: float, reason: str) -> Dict[str, Any]:
        now = self.clock()
        direction = 1.0 if pos["side"] == "BUY" else -1.0
        vpp = self._vpp(pos["symbol"])
        pnl = round(direction * (_f(exit_price) - _f(pos["entry"])) * _f(pos["lot"]) * vpp, 4)
        risk_amount = abs(_f(pos["entry"]) - _f(pos.get("sl"))) * _f(pos["lot"]) * vpp if _f(pos.get("sl")) > 0 else 0.0
        pnl_r = round(pnl / risk_amount, 4) if risk_amount > 0 else 0.0
        outcome = "WIN" if pnl > 0.01 else ("LOSS" if pnl < -0.01 else "BE")
        self.state["balance"] = round(_f(self.state.get("balance")) + pnl, 4)
        day = self.state.setdefault("day", {})
        day["realized"] = round(_f(day.get("realized")) + pnl, 4)
        trade = {
            "id": "pt_" + uuid.uuid4().hex[:10], "position_id": pos.get("id"),
            "symbol": pos["symbol"], "side": pos["side"], "lot": pos["lot"],
            "entry": pos["entry"], "exit": round(_f(exit_price), 6),
            "sl": pos.get("sl"), "tp": pos.get("tp"),
            "pnl": pnl, "pnl_r": pnl_r, "outcome": outcome,
            "exit_reason": reason, "exit_reason_vi": {
                "SL_HIT": "Chạm Stop Loss", "TP_HIT": "Chạm Take Profit", "MANUAL_CLOSE": "Đóng thủ công",
                "COUNCIL_CLOSE": "Hội đồng ra lệnh CLOSE", "COUNCIL_HOLD": "Hội đồng khuyến nghị HOLD — đóng an toàn",
                "RESET": "Đặt lại tài khoản",
            }.get(reason, reason),
            "opened_at": pos.get("opened_at"), "opened_ts": pos.get("opened_ts"),
            "closed_at": _iso(now), "closed_ts": now,
            "decision_id": pos.get("decision_id"), "source": pos.get("source"),
            "confidence": pos.get("confidence"), "regime": pos.get("regime"),
        }
        self.state["closed"].append(trade)
        self.state["closed"] = self.state["closed"][-300:]
        return trade

    def reset(self) -> Dict[str, Any]:
        with self._lock:
            self.state = self._fresh_state()
            self._save()
            return {"ok": True, "balance": self.state["balance"]}

    def all_closed(self) -> List[Dict[str, Any]]:
        """Full bounded closed-trade history (oldest -> newest) for analytics."""
        with self._lock:
            return [dict(t) for t in self.state.get("closed", [])]

    def all_equity_curve(self) -> List[Dict[str, Any]]:
        """Full bounded equity curve (oldest -> newest)."""
        with self._lock:
            return [dict(p) for p in self.state.get("equity_curve", [])]

    def _enrich(self, pos: Dict[str, Any], quotes: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        pnl, mark = self._floating(pos, quotes)
        d = dict(pos)
        d["mark"] = mark
        d["pnl"] = pnl
        d["age_sec"] = int(max(0, self.clock() - _f(pos.get("opened_ts"), self.clock())))
        return d

    # ------------------------------------------------------------------ views
    def view(self, quotes: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        with self._lock:
            positions = [self._enrich(p, quotes) for p in self.state["positions"]]
            floating = round(sum(p["pnl"] for p in positions), 4)
            balance = round(_f(self.state.get("balance")), 4)
            equity = round(balance + floating, 4)
            day = self.state.get("day") or {}
            start_eq = _f(day.get("start_equity"), self.initial_balance) or self.initial_balance
            daily_loss_pct = max(0.0, (start_eq - equity) / start_eq * 100.0) if start_eq > 0 else 0.0
            closed = self.state.get("closed", [])
            wins = sum(1 for t in closed if t.get("outcome") == "WIN")
            losses = sum(1 for t in closed if t.get("outcome") == "LOSS")
            total_pnl = round(sum(_f(t.get("pnl")) for t in closed), 4)
            total_r = round(sum(_f(t.get("pnl_r")) for t in closed), 4)
            streak = 0
            for t in reversed(closed):
                if t.get("outcome") == "WIN":
                    if streak < 0:
                        break
                    streak += 1
                elif t.get("outcome") == "LOSS":
                    if streak > 0:
                        break
                    streak -= 1
                else:
                    break
            return {
                "initial_balance": self.initial_balance,
                "currency": self.currency,
                "balance": balance,
                "equity": equity,
                "floating_pnl": floating,
                "positions": positions,
                "orders": list(reversed(self.state.get("orders", [])[-40:])),
                "closed": list(reversed(closed[-40:])),
                "equity_curve": list(self.state.get("equity_curve", [])[-300:]),
                "day": {
                    "date": day.get("date"), "start_equity": round(start_eq, 4),
                    "realized": round(_f(day.get("realized")), 4),
                    "trades": int(day.get("trades") or 0),
                    "daily_loss_pct": round(daily_loss_pct, 4),
                },
                "stats": {
                    "wins": wins, "losses": losses,
                    "winrate": round(wins / (wins + losses), 3) if (wins + losses) else 0.0,
                    "total_closed": len(closed), "total_pnl": total_pnl,
                    "total_pnl_r": total_r, "streak": streak,
                    "avg_r": round(total_r / len(closed), 4) if closed else 0.0,
                    "open_positions": len(positions),
                    "trades_today": int(day.get("trades") or 0),
                    "realized_today": round(_f(day.get("realized")), 4),
                },
            }
