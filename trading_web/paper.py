"""PAPER account facade over the Phase 5 execution stack.

Every order goes ``IndependentRiskPolicy.evaluate`` (11 gates) -> ``ExecutionEngine`` ->
``PaperSimulatedBrokerAdapter`` -> ``TradeLedger``. This class keeps the legacy
``PaperBroker`` surface (``mark`` / ``open_position`` / ``close_position`` / ``close_symbol`` /
``view``) and projects ledger records into the legacy shapes; it holds no trade state of its own.

No network, no MT5, no real orders. Files in the state dir: ``paper.engine.json`` (simulated
broker), ``trade_ledger.jsonl`` (hash-chained ledger), ``paper.json`` v2 (display equity curve,
day stats, legacy history).
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from trading_web.execution_engine import ExecutionEngine, ExecutionOutcome, PaperSimulatedBrokerAdapter
from trading_web.risk_policy import IndependentRiskPolicy, RiskPolicyConfig, SymbolSpecResolver
from trading_web.trade_ledger import DEFAULT_MAGIC, TradeLedger, TradeRecord, TradeStatus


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


STATE_VERSION = 2
LEDGER_FILENAME = "trade_ledger.jsonl"
ENGINE_FILENAME = "paper.engine.json"
LEGACY_IMPORT_TAG = "LEGACY_IMPORT"
OPEN_STATES = (TradeStatus.POSITION_OPEN, TradeStatus.POSITION_MODIFIED, TradeStatus.PARTIALLY_FILLED)
FEATURE_KEYS = ("confidence", "uncertainty", "rr", "vote_alignment", "regime", "sl_atr", "symbol")
EXIT_REASON_VI = {
    "SL_HIT": "Chạm Stop Loss", "TP_HIT": "Chạm Take Profit", "MANUAL_CLOSE": "Đóng thủ công",
    "COUNCIL_CLOSE": "Hội đồng ra lệnh CLOSE", "COUNCIL_FLIP": "Hội đồng đảo chiều có xác nhận",
    "COUNCIL_HOLD": "Hội đồng khuyến nghị HOLD — đóng an toàn",
    "STRUCTURE_INVALIDATION": "Cấu trúc đảo chiều — giả thuyết vô hiệu",
    "RISK_DAILY_LOSS_STOP": "Risk gate — chạm giới hạn lỗ trong ngày",
    "RISK_MAX_DRAWDOWN": "Risk gate — chạm giới hạn drawdown",
    "AGENT_CLOSE": "Agent đóng lệnh", "RESET": "Đặt lại tài khoản", "BROKER_CLOSED": "Broker đóng lệnh",
    "BROKER_RECONCILED_CLOSE": "Broker xác nhận lệnh đã đóng (đối soát)",
    "BROKER_SL_TP_CLOSE": "Chạm Stop/Take Profit (đối soát)",
}


def _opened_ts(rec: TradeRecord) -> float:
    for entry in rec.transition_log or []:
        if entry.get("to_state") in (TradeStatus.POSITION_OPEN, TradeStatus.FILLED, TradeStatus.ORDER_ACCEPTED):
            ts = _f(entry.get("ts_epoch"), 0.0)
            if ts > 0:
                return ts
    return _f(rec.created_ts, 0.0)


def _feature_block(feats: Dict[str, Any]) -> Dict[str, Any]:
    return {k: feats.get(k) for k in FEATURE_KEYS if feats.get(k) is not None}


class PaperBroker:
    def __init__(self, state_path: str, cfg: Dict[str, Any], clock=time.time):
        self.state_path = state_path
        self.cfg = cfg
        self.clock = clock
        self.symbols = {s["symbol"]: s for s in cfg.get("symbols", [])}
        pcfg = cfg.get("paper") or {}
        self._cfg_initial_balance = float(pcfg.get("initial_balance", 10000.0))
        self.currency = str(pcfg.get("currency", "USD"))
        self._lock = threading.RLock()
        self.state_dir = os.path.dirname(os.path.abspath(state_path))
        self.ledger_path = os.path.join(self.state_dir, LEDGER_FILENAME)
        self._bars: Dict[str, List[Dict[str, Any]]] = {}
        self.last_outcome: Optional[ExecutionOutcome] = None
        legacy = self._read_legacy()
        # A legacy account keeps its realized balance as the baseline; its floating PnL is realised
        # through the ledger when the adopted positions close (no invented trades).
        self._build(_f(legacy.get("balance"), self._cfg_initial_balance) if legacy else self._cfg_initial_balance)
        if legacy is not None:
            self.extra = self._import_legacy(legacy)
        else:
            self.extra = self._load_extra()

    @property
    def initial_balance(self) -> float:
        return self.ledger.initial_balance

    def set_currency(self, currency: Optional[str]) -> None:
        """Update the display currency only (never touches balances/pnl/pnl_r)."""
        cur = str(currency or "").strip().upper()
        if cur:
            self.currency = cur

    # ------------------------------------------------------------- persistence
    def _build(self, initial_balance: float) -> None:
        self.adapter = PaperSimulatedBrokerAdapter(
            self.cfg, source_mode="PAPER", initial_balance=initial_balance, currency=self.currency,
            magic=DEFAULT_MAGIC, clock=self.clock, state_path=os.path.join(self.state_dir, ENGINE_FILENAME),
        )
        self.ledger = TradeLedger(self.ledger_path, initial_balance=initial_balance, clock=self.clock)
        self.policy = IndependentRiskPolicy(
            RiskPolicyConfig.from_app_config(self.cfg), spec_resolver=SymbolSpecResolver(self.cfg), clock=self.clock,
        )
        self.engine = ExecutionEngine(
            ledger=self.ledger, risk_policy=self.policy, adapter=self.adapter, magic=DEFAULT_MAGIC, clock=self.clock,
        )

    def _day_str(self, ts: float) -> str:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")

    def _fresh_extra(self) -> Dict[str, Any]:
        now = self.clock()
        balance = round(self.adapter.balance, 4)
        return {
            "version": STATE_VERSION, "source_mode": "PAPER", "currency": self.currency,
            "equity_curve": [{"t": int(now), "equity": round(balance, 2)}],
            "day": {"date": self._day_str(now), "start_equity": balance, "realized": 0.0, "trades": 0},
            "delivered": [], "legacy": None, "created_at": _iso(now),
        }

    def _read_legacy(self) -> Optional[Dict[str, Any]]:
        """Return the v1 paper.json content when this account has not been migrated yet."""
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
        except (OSError, ValueError):
            return None
        if not isinstance(obj, dict) or obj.get("version") == STATE_VERSION:
            return None
        if not isinstance(obj.get("positions"), list) or "balance" not in obj:
            return None
        return obj

    def _load_extra(self) -> Dict[str, Any]:
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
            if isinstance(obj, dict) and obj.get("version") == STATE_VERSION:
                obj.setdefault("delivered", [])
                obj.setdefault("day", self._fresh_extra()["day"])
                obj.setdefault("equity_curve", [])
                obj.setdefault("legacy", None)
                return obj
        except (OSError, ValueError):
            pass
        return self._fresh_extra()

    def _import_legacy(self, legacy: Dict[str, Any]) -> Dict[str, Any]:
        """Adopt legacy open paper positions into the engine + ledger (idempotent per position)."""
        extra = self._fresh_extra()
        curve = [dict(p) for p in (legacy.get("equity_curve") or []) if isinstance(p, dict)]
        if curve:
            extra["equity_curve"] = curve[-600:]
        if isinstance(legacy.get("day"), dict):
            extra["day"] = dict(legacy["day"])
        already = {p.get("comment") for p in self.adapter.list_open_positions(magic=DEFAULT_MAGIC)}
        imported: List[int] = []
        for pos in legacy.get("positions") or []:
            if not isinstance(pos, dict):
                continue
            tag = f"{LEGACY_IMPORT_TAG}:{pos.get('id')}"[:31]
            if tag in already:
                continue
            symbol, side = str(pos.get("symbol")), str(pos.get("side"))
            lot, entry = _f(pos.get("lot")), _f(pos.get("entry"))
            sl, tp = _f(pos.get("sl")), _f(pos.get("tp"))
            opened_ts = _f(pos.get("opened_ts"), self.clock())
            ticket = self.adapter.adopt_position(
                symbol=symbol, side=side, volume=lot, price_open=entry, sl=sl, tp=tp, time=opened_ts, comment=tag,
            )
            self.ledger.adopt_broker_position(
                broker_ticket=ticket, symbol=symbol, side=side, volume=lot, fill_price=entry, sl=sl, tp=tp,
                magic=DEFAULT_MAGIC, source_mode="PAPER", broker_venue="PAPER", strategy_id="legacy_paper_import",
                agent_id="legacy_paper", comment=tag, ts_epoch=opened_ts, decision_id=pos.get("decision_id"),
                features={"source": pos.get("source") or "MANUAL", "confidence": pos.get("confidence"),
                          "risk_pct": pos.get("risk_pct"), "regime": pos.get("regime"),
                          "legacy_position_id": pos.get("id"), **(pos.get("features") or {})},
                initial_risk_amount=abs(entry - sl) * lot * self._vpp(symbol) if sl > 0 else 0.0,
            )
            imported.append(ticket)
        shutil.copyfile(self.state_path, self.state_path + ".legacy-backup.json")
        extra["legacy"] = {
            "closed": [{**dict(t), "source_mode": "PAPER", "is_simulated": True, "imported_legacy": True}
                       for t in (legacy.get("closed") or []) if isinstance(t, dict)],
            "imported_at": _iso(self.clock()), "imported_positions": imported,
            "balance": _f(legacy.get("balance")), "equity_curve": len(curve),
        }
        self.extra = extra
        self._save()
        return extra

    def _save(self) -> None:
        try:
            os.makedirs(self.state_dir or ".", exist_ok=True)
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.extra, fh, ensure_ascii=False, indent=1)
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
        day = self.extra.setdefault("day", {})
        if day.get("date") != today:
            self.extra["day"] = {"date": today, "start_equity": round(equity, 4), "realized": 0.0, "trades": 0}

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
            mark = _f(pos.get("mark"), _f(pos.get("entry")))
        direction = 1.0 if side == "BUY" else -1.0
        pnl = direction * (mark - _f(pos["entry"])) * _f(pos["lot"]) * self._vpp(pos["symbol"])
        return round(pnl, 4), round(mark, 6)

    def _push_quotes(self, quotes: Dict[str, Dict[str, Any]]) -> None:
        """Feed the simulated broker; SL/TP are enforced there and booked by ``reconcile``."""
        for sym, q in (quotes or {}).items():
            if not isinstance(q, dict):
                continue
            bars = q.get("bars")
            if isinstance(bars, list) and bars:
                self._bars[sym] = bars[-60:]
            bid, ask = _f(q.get("bid")), _f(q.get("ask"))
            if bid <= 0 or ask <= 0:
                continue
            self.adapter.update_quote(
                sym, bid=bid, ask=ask, ts=self.clock(), bars=self._bars.get(sym),
                stale=bool(q.get("stale")), trading_session_open=bool(q.get("trading_session_open", True)),
            )

    def _open_records_locked(self) -> List[TradeRecord]:
        return self.ledger.open_positions(magic=DEFAULT_MAGIC)

    def _equity_locked(self, quotes: Dict[str, Dict[str, Any]]) -> float:
        floating = sum(self._position_view(rec, quotes)["pnl"] for rec in self._open_records_locked())
        return round(self.adapter.balance + floating, 4)

    def _sync_curve_locked(self, quotes: Dict[str, Dict[str, Any]]) -> float:
        eq = self._equity_locked(quotes)
        curve = self.extra.setdefault("equity_curve", [])
        now = int(self.clock())
        if not curve or now - int(curve[-1].get("t", 0)) >= 15 or abs(eq - _f(curve[-1].get("equity"))) > 0.01:
            if not curve or (now != int(curve[-1].get("t", 0)) and (now - int(curve[-1].get("t", 0)) >= 5 or abs(eq - _f(curve[-1].get("equity"))) > self._cfg_initial_balance * 0.0005)):
                curve.append({"t": now, "equity": round(eq, 2)})
                if len(curve) > 600:
                    self.extra["equity_curve"] = curve[-600:]
        return eq

    def _after_fill_locked(self, quotes: Dict[str, Dict[str, Any]]) -> None:
        self._roll_day(self._equity_locked(quotes))
        day = self.extra.setdefault("day", {})
        day["trades"] = int(day.get("trades") or 0) + 1
        self._sync_curve_locked(quotes)
        self._save()

    def _after_close_locked(self, quotes: Dict[str, Dict[str, Any]], pnl: float) -> None:
        eq = self._equity_locked(quotes)
        self._roll_day(eq)
        day = self.extra.setdefault("day", {})
        day["realized"] = round(_f(day.get("realized")) + pnl, 4)
        self._sync_curve_locked(quotes)
        self._save()

    @staticmethod
    def _outcome_error(outcome: ExecutionOutcome) -> str:
        """``<STATUS>: <gate> (<detail>)`` — codes stay machine-readable in ``last_outcome``."""
        ev = outcome.risk_evaluation
        if ev is not None:
            reasons = [f"{g.gate_name} ({g.detail})" for g in ev.gates if not g.passed]
        else:
            reasons = [str(outcome.error)] if outcome.error else []
        return f"{outcome.status}: {'; '.join(reasons) or 'not_executed'}"

    # ------------------------------------------------------------------ public
    def mark(self, quotes: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Mark-to-market, let the broker enforce SL/TP, reconcile the ledger, return new closes."""
        with self._lock:
            self._push_quotes(quotes)
            self.engine.reconcile_with_broker()
            self._roll_day(self._equity_locked(quotes))
            self._sync_curve_locked(quotes)
            closed = self._take_undelivered_locked()
            if closed:
                pnl = round(sum(_f(t.get("pnl")) for t in closed), 4)
                self._after_close_locked(quotes, pnl)
            else:
                self._save()
            return closed

    def open_position(self, payload: Dict[str, Any], quotes: Dict[str, Dict[str, Any]],
                      decision: Optional[Dict[str, Any]] = None) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        self.last_outcome = None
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
        with self._lock:
            self._push_quotes(quotes)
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
            did = payload.get("decision_id") or (decision or {}).get("id")
            risk = (decision or {}).get("risk") or {}
            votes = (decision or {}).get("votes") if isinstance((decision or {}).get("votes"), dict) else {}
            rr_val = risk.get("rr")
            if decision and (rr_val is None or _f(rr_val, 0.0) <= 0) and entry > 0 and sl > 0 and tp > 0 and abs(entry - sl) > 0:
                rr_val = round(abs(tp - entry) / abs(entry - sl), 4)
            align_val = votes.get("agent_alignment")
            if align_val is None and votes:
                bull = _f(votes.get("bull"), 0.0)
                bear = _f(votes.get("bear"), 0.0)
                align_val = round((bull - bear) if side == "BUY" else (bear - bull), 4)
            sl_atr_val = risk.get("sl_atr")
            if sl_atr_val is None:
                atr_v = _f(risk.get("atr"), 0.0)
                sl_dist_v = _f(risk.get("sl_distance"), 0.0)
                if atr_v > 0 and sl_dist_v > 0:
                    sl_atr_val = round(sl_dist_v / atr_v, 4)
            feats = {
                "confidence": (decision or {}).get("confidence"), "uncertainty": (decision or {}).get("uncertainty"),
                "rr": rr_val, "vote_alignment": align_val, "sl_atr": sl_atr_val,
                "risk_pct": risk.get("risk_pct", (decision or {}).get("risk_pct")),
                "regime": (decision or {}).get("regime"), "symbol": symbol,
                "source": str(payload.get("source") or "MANUAL"), "decision_id": did,
                "note": str(payload.get("note") or "")[:160],
                **{k: v for k, v in (payload.get("features") or {}).items() if v is not None},
            }
            bars = self._bars.get(symbol)
            bar_ts = int(bars[-1]["t"]) if bars and isinstance(bars[-1], dict) and bars[-1].get("t") else None
            outcome = self.engine.submit_market_order(
                symbol=symbol, side=side, sl=sl, tp=tp, volume=lot, entry=entry, expected_price=entry,
                idempotency_key=f"decision:{did}" if did else f"manual:{uuid.uuid4().hex}",
                strategy_id=str(payload.get("strategy_id") or "council"), agent_id="superchart_agi",
                decision_id=did, timeframe=str(payload.get("timeframe") or "M5"), bar_timestamp=bar_ts, features=feats,
            )
            self.last_outcome = outcome
            rec = outcome.trade
            if not outcome.ok or rec is None or rec.execution_status not in OPEN_STATES:
                return None, self._outcome_error(outcome)
            if not outcome.idempotent_replay:
                self._after_fill_locked(quotes)
            res = {"order": self._order_view(rec), "position": self._position_view(rec, quotes),
                   "status": rec.execution_status, "source_mode": rec.source_mode,
                   "idempotent_replay": bool(outcome.idempotent_replay)}
            return res, None

    def precheck(self, payload: Dict[str, Any], quotes: Dict[str, Dict[str, Any]],
                 decision: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Side-effect-free preview of the 11 gates for RISK_CHECK: no ledger row, no broker write."""
        symbol = str(payload.get("symbol") or "").strip()
        side = str(payload.get("side") or "").strip().upper()
        did = payload.get("decision_id") or (decision or {}).get("id")
        entry = _f(payload.get("entry"), 0.0)
        bars = self._bars.get(symbol)
        bar_ts = int(bars[-1]["t"]) if bars and isinstance(bars[-1], dict) and bars[-1].get("t") else None
        res = self.engine.preview_risk(
            symbol=symbol, side=side, sl=_f(payload.get("sl"), 0.0), tp=_f(payload.get("tp"), 0.0),
            volume=_f(payload.get("lot"), 0.0) or None, entry=entry, expected_price=entry or None,
            idempotency_key=f"decision:{did}" if did else "", decision_id=did,
            strategy_id=str(payload.get("strategy_id") or "council"), agent_id="superchart_agi",
            timeframe=str(payload.get("timeframe") or "M5"), bar_timestamp=bar_ts,
            market_by_symbol={k: v for k, v in (quotes or {}).items() if isinstance(v, dict)},
        )
        return {
            "approved": bool(res.approved), "block_reasons": list(res.block_reasons),
            "gates": [{"gate": g.gate_number, "name": g.gate_name, "passed": bool(g.passed),
                       "codes": list(g.block_codes), "detail": g.detail} for g in res.gates],
            "risk_pct": res.risk_pct, "rr": res.rr, "approved_volume": res.approved_volume,
            "risk_amount": res.risk_amount,
        }

    def close_position(self, position_id: str, quotes: Dict[str, Dict[str, Any]],
                       reason: str = "MANUAL_CLOSE", exit_price: float = 0.0) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Close through the engine at the broker's market price (``exit_price`` is ignored)."""
        with self._lock:
            self._push_quotes(quotes)
            pid = str(position_id)
            rec = self.ledger.get_trade(pid)
            if rec is None or (rec.execution_status == TradeStatus.POSITION_CLOSED and pid in set(self.extra["delivered"])):
                return None, f"position not found: {pid}"
            outcome = self.engine.close_position(pid, reason=reason)
            self.last_outcome = outcome
            rec = outcome.trade
            if not outcome.ok or rec is None or rec.execution_status != TradeStatus.POSITION_CLOSED:
                return None, self._outcome_error(outcome)
            closed = self._take_undelivered_locked()
            self._after_close_locked(quotes, rec.realized_pnl)
            return self._closed_view(rec), None

    def close_symbol(self, symbol: Optional[str], quotes: Dict[str, Dict[str, Any]],
                     reason: str = "COUNCIL_CLOSE") -> List[Dict[str, Any]]:
        """Close every open PAPER position for ``symbol`` (every symbol when None) through the engine."""
        with self._lock:
            self._push_quotes(quotes)
            trades: List[Dict[str, Any]] = []
            for rec in self.engine.list_open_positions(symbol=symbol):
                trade, err = self.close_position(rec.order_id, {}, reason=reason)
                if trade is not None:
                    trades.append(trade)
            return trades

    def reset(self) -> Dict[str, Any]:
        """Close open PAPER positions, archive the ledger chain and start a fresh paper account."""
        with self._lock:
            for rec in self.engine.list_open_positions():
                self.engine.close_position(rec.order_id, reason="RESET")
            stamp = int(self.clock())
            if os.path.exists(self.ledger_path):
                os.replace(self.ledger_path, f"{self.ledger_path}.{stamp}.reset.jsonl")
            if os.path.exists(self.ledger_path + ".head"):
                os.replace(self.ledger_path + ".head", f"{self.ledger_path}.{stamp}.reset.head")
            if os.path.exists(os.path.join(self.state_dir, ENGINE_FILENAME)):
                os.remove(os.path.join(self.state_dir, ENGINE_FILENAME))
            self._build(self._cfg_initial_balance)
            self.extra = self._fresh_extra()
            self._save()
            return {"ok": True, "balance": round(self.adapter.balance, 4)}

    def all_closed(self) -> List[Dict[str, Any]]:
        """Full closed-trade history (oldest -> newest): legacy history first, then ledger closes."""
        with self._lock:
            legacy = (self.extra.get("legacy") or {}).get("closed") or []
            return [dict(t) for t in legacy] + [self._closed_view(rec) for rec in self.ledger.closed_trades()]

    def all_equity_curve(self) -> List[Dict[str, Any]]:
        """Full bounded display equity curve (oldest -> newest)."""
        with self._lock:
            return [dict(p) for p in self.extra.get("equity_curve", [])]

    def _take_undelivered_locked(self) -> List[Dict[str, Any]]:
        """Return each ledger close exactly once to the app (also across restarts)."""
        delivered: Set[str] = set(self.extra.setdefault("delivered", []))
        out: List[Dict[str, Any]] = []
        for rec in self.ledger.closed_trades():
            if rec.order_id in delivered:
                continue
            delivered.add(rec.order_id)
            out.append(self._closed_view(rec))
        self.extra["delivered"] = sorted(delivered)[-2000:]
        return out

    # -------------------------------------------------------------- projections
    def _position_view(self, rec: TradeRecord, quotes: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        feats = rec.features or {}
        opened_ts = _opened_ts(rec)
        entry = rec.actual_fill_price if rec.actual_fill_price is not None else rec.entry
        d: Dict[str, Any] = {
            "id": rec.order_id, "ticket": rec.broker_ticket, "symbol": rec.symbol, "side": rec.side,
            "lot": rec.open_volume or rec.volume, "entry": round(entry, 6),
            "sl": rec.confirmed_sl if rec.confirmed_sl is not None else rec.sl,
            "tp": rec.confirmed_tp if rec.confirmed_tp is not None else rec.tp,
            "opened_at": _iso(opened_ts), "opened_ts": opened_ts,
            "source": feats.get("source") or "PAPER", "decision_id": rec.decision_id,
            "confidence": feats.get("confidence"), "risk_pct": feats.get("risk_pct"), "regime": feats.get("regime"),
            "features": _feature_block(feats), "risk_amount": rec.initial_risk_amount,
            "source_mode": rec.source_mode, "strategy_id": rec.strategy_id, "agent_id": rec.agent_id,
            "mark": rec.mark_price, "is_simulated": rec.is_simulated,
        }
        pnl, mark = self._floating(d, quotes)
        if mark <= 0:
            mark, pnl = _f(rec.mark_price), rec.unrealized_pnl
        d["mark"] = round(mark, 6)
        d["pnl"] = pnl
        d["age_sec"] = int(max(0, self.clock() - opened_ts))
        return d

    def _order_view(self, rec: TradeRecord) -> Dict[str, Any]:
        feats = rec.features or {}
        entry = rec.actual_fill_price if rec.actual_fill_price is not None else rec.entry
        return {
            "id": rec.order_id, "ts": rec.created_at, "ts_epoch": rec.created_ts, "symbol": rec.symbol,
            "side": rec.side, "lot": rec.filled_volume or rec.volume, "entry": round(entry, 6),
            "sl": rec.sl, "tp": rec.tp,
            "status": "FILLED" if rec.filled_volume >= rec.volume - 1e-9 else TradeStatus.PARTIALLY_FILLED,
            "mode": "PAPER", "source": feats.get("source") or "MANUAL", "position_id": rec.order_id,
            "decision_id": rec.decision_id, "note": str(feats.get("note") or ""), "ticket": rec.broker_ticket,
            "source_mode": rec.source_mode, "is_simulated": rec.is_simulated,
        }

    def _closed_view(self, rec: TradeRecord) -> Dict[str, Any]:
        feats = rec.features or {}
        opened_ts = _opened_ts(rec)
        entry = rec.actual_fill_price if rec.actual_fill_price is not None else rec.entry
        exit_px = rec.exit_price if rec.exit_price is not None else entry
        pnl = round(rec.realized_pnl, 4)
        risk = _f(rec.initial_risk_amount)
        pnl_r = rec.realized_pnl_r if rec.realized_pnl_r else (round(pnl / risk, 4) if risk > 0 else 0.0)
        outcome = "WIN" if pnl > 0.01 else ("LOSS" if pnl < -0.01 else "BE")
        reason = str(rec.exit_reason or "")
        return {
            "id": rec.order_id, "position_id": rec.order_id, "ticket": rec.broker_ticket,
            "symbol": rec.symbol, "side": rec.side, "lot": rec.filled_volume or rec.volume,
            "entry": round(entry, 6), "exit": round(exit_px, 6),
            "sl": rec.sl, "tp": rec.tp, "pnl": pnl, "pnl_r": pnl_r, "outcome": outcome,
            "exit_reason": reason, "exit_reason_vi": EXIT_REASON_VI.get(reason, reason),
            "opened_at": _iso(opened_ts), "opened_ts": opened_ts,
            "closed_at": _iso(rec.updated_ts), "closed_ts": rec.updated_ts,
            "decision_id": rec.decision_id, "source": feats.get("source") or "PAPER",
            "confidence": feats.get("confidence"), "uncertainty": feats.get("uncertainty"),
            "rr": feats.get("rr"), "vote_alignment": feats.get("vote_alignment"),
            "regime": feats.get("regime"), "sl_atr": feats.get("sl_atr"),
            "features": _feature_block(feats), "risk_amount": risk,
            "source_mode": rec.source_mode, "is_simulated": rec.is_simulated,
        }

    def _stats_locked(self, closed: List[Dict[str, Any]]) -> Dict[str, Any]:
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
            "wins": wins, "losses": losses,
            "winrate": round(wins / (wins + losses), 3) if (wins + losses) else 0.0,
            "total_closed": len(closed), "total_pnl": total_pnl, "total_pnl_r": total_r,
            "streak": streak, "avg_r": round(total_r / len(closed), 4) if closed else 0.0,
        }

    def _view_locked(self, quotes: Dict[str, Dict[str, Any]], bounded: bool) -> Dict[str, Any]:
        positions = [self._position_view(rec, quotes) for rec in self._open_records_locked()]
        floating = round(sum(p["pnl"] for p in positions), 4)
        balance = round(self.adapter.balance, 4)
        equity = round(balance + floating, 4)
        day = self.extra.get("day") or {}
        start_eq = _f(day.get("start_equity"), self.initial_balance) or self.initial_balance
        daily_loss_pct = max(0.0, (start_eq - equity) / start_eq * 100.0) if start_eq > 0 else 0.0
        closed = self.all_closed()
        orders = [self._order_view(rec) for rec in self.ledger.all_trades()
                  if rec.execution_status in OPEN_STATES + (TradeStatus.FILLED, TradeStatus.POSITION_CLOSED)]
        return {
            "initial_balance": self.initial_balance,
            "currency": self.currency,
            "balance": balance,
            "equity": equity,
            "floating_pnl": floating,
            "positions": positions,
            "orders": list(reversed(orders[-40:])) if bounded else orders,
            "closed": list(reversed(closed[-40:])) if bounded else closed,
            "equity_curve": list(self.extra.get("equity_curve", [])[-300:]) if bounded else list(self.extra.get("equity_curve", [])),
            "day": {
                "date": day.get("date"), "start_equity": round(start_eq, 4),
                "realized": round(_f(day.get("realized")), 4),
                "trades": int(day.get("trades") or 0),
                "daily_loss_pct": round(daily_loss_pct, 4),
            },
            "stats": {
                **self._stats_locked(closed),
                "open_positions": len(positions),
                "trades_today": int(day.get("trades") or 0),
                "realized_today": round(_f(day.get("realized")), 4),
            },
            "source_mode": "PAPER",
            "is_simulated": True,
            "engine": {
                "connection_state": self.engine.connection_state,
                "safe_locked": self.engine.is_safe_locked,
                "ledger_seq": self.ledger.last_seq,
            },
        }

    @property
    def state(self) -> Dict[str, Any]:
        """Legacy-shaped read-only projection of the ledger/engine view (unbounded lists)."""
        with self._lock:
            return self._view_locked({}, bounded=False)

    # ------------------------------------------------------------------ views
    def view(self, quotes: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        with self._lock:
            return self._view_locked(quotes, bounded=True)
