"""Bounded persistent memory: decisions journal, outcomes, lessons, event feed.

All files live under the bridge state directory as JSONL/JSON, are size-bounded
by rewriting with the newest N entries, and are guarded by a thread lock.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_jsonl(path: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not os.path.exists(path):
        return rows
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        rows.append(obj)
                except ValueError:
                    continue
    except OSError:
        pass
    return rows


def _write_jsonl_trimmed(path: str, rows: List[Dict[str, Any]], keep: int) -> None:
    rows = rows[-keep:] if keep > 0 else rows
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    os.replace(tmp, path)


def derive_lesson(outcome: Dict[str, Any]) -> str:
    """Turn a closed outcome into a short, bounded lesson for future councils."""
    action = str(outcome.get("action", "")).upper()
    side = str(outcome.get("side", "")).upper()
    res = str(outcome.get("outcome", "")).upper()
    pnl = outcome.get("pnl_r", outcome.get("pnl", 0))
    reason = str(outcome.get("exit_reason", "unknown"))[:80]
    note = str(outcome.get("note", "") or "")[:120]
    try:
        pnl_val = float(pnl)
    except (TypeError, ValueError):
        pnl_val = 0.0
    if res == "WIN":
        base = f"{side} thắng ({pnl_val:+.2f}R) khi thoát bởi {reason}; lặp lại bối cảnh tương tự nếu xác nhận xu hướng."
    elif res == "LOSS":
        base = f"{side} thua ({pnl_val:+.2f}R) khi thoát bởi {reason}; cần siết SL hoặc giảm độ tự tin ở bối cảnh tương tự."
    else:
        base = f"{side} hòa ({pnl_val:+.2f}R) khi thoát bởi {reason}; giữ kỷ luật chờ tín hiệu rõ hơn."
    if action and action not in side:
        base = f"[{action}] " + base
    if note:
        base += f" Ghi chú: {note}"
    return base[:300]


class MemoryStore:
    def __init__(self, state_dir: str, cfg: Optional[Dict[str, Any]] = None) -> None:
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)
        mcfg = (cfg or {}).get("memory", cfg or {})
        self.max_decisions = int(mcfg.get("max_decisions", 200))
        self.max_outcomes = int(mcfg.get("max_outcomes", 500))
        self.max_events = int(mcfg.get("max_events", 300))
        self.recall_k = int(mcfg.get("recall_k", 4))
        self.decisions_path = os.path.join(state_dir, "decisions.jsonl")
        self.outcomes_path = os.path.join(state_dir, "outcomes.jsonl")
        self.events_path = os.path.join(state_dir, "events.jsonl")
        self.day_state_path = os.path.join(state_dir, "day_state.json")
        self.evolution_lessons_path = os.path.join(state_dir, "evolution_lessons.jsonl")
        self._lock = threading.RLock()
        self._decisions: List[Dict[str, Any]] = _read_jsonl(self.decisions_path)
        self._outcomes: List[Dict[str, Any]] = _read_jsonl(self.outcomes_path)
        self._events: List[Dict[str, Any]] = _read_jsonl(self.events_path)
        self._evolution_lessons: List[Dict[str, Any]] = _read_jsonl(self.evolution_lessons_path)
        self._day_state: Dict[str, Any] = self._load_day_state()

    # ------------------------- decisions -------------------------
    @staticmethod
    def _fallback_diag(verdict: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Error-fallback diagnostics only; None on the normal decision path."""
        if not isinstance(verdict, dict):
            return None
        fcc = verdict.get("fcc") if isinstance(verdict.get("fcc"), dict) else {}
        diag = fcc.get("fallback_diag")
        if not isinstance(diag, dict):
            return None
        out: Dict[str, Any] = {
            "error_type": str(diag.get("error_type") or "FCCError")[:80],
            "message": str(diag.get("message") or "")[:300],
            "http_status": diag.get("http_status"),
        }
        try:
            out["http_status"] = int(diag["http_status"]) if diag.get("http_status") is not None else None
        except (TypeError, ValueError):
            out["http_status"] = None
        if diag.get("raw_reply") is not None:
            out["raw_reply"] = str(diag.get("raw_reply"))[:500]
        return out

    @staticmethod
    def _decision_row(verdict: Dict[str, Any]) -> Dict[str, Any]:
        risk = verdict.get("risk") or {}
        fcc = verdict.get("fcc") or {}
        council = verdict.get("council") or []
        agents = []
        for a in council if isinstance(council, list) else []:
            if not isinstance(a, dict):
                continue
            agents.append({
                "role": a.get("role"), "title": a.get("title"), "stance": a.get("stance"),
                "confidence": a.get("confidence"), "uncertainty": a.get("uncertainty"),
                "rationale": a.get("rationale"), "key_factors": a.get("key_factors", []),
                "model": a.get("model", ""), "latency_ms": a.get("latency_ms", 0),
                "ok": bool(a.get("ok", True)), "error": a.get("error"),
            })
        votes = verdict.get("votes") if isinstance(verdict.get("votes"), dict) else {}
        alignment = votes.get("agent_alignment")
        if alignment is None and votes:
            try:
                bull = float(votes.get("bull", 0.0) or 0.0)
                bear = float(votes.get("bear", 0.0) or 0.0)
                act = str(verdict.get("action") or verdict.get("side") or "").upper()
                alignment = (bull - bear) if act == "BUY" else ((bear - bull) if act == "SELL" else 0.0)
            except (TypeError, ValueError):
                alignment = None
        return {
            "ts": _now_iso(),
            "id": verdict.get("id"),
            "symbol": verdict.get("symbol"),
            "timeframe": verdict.get("timeframe"),
            "created_at": verdict.get("created_at"),
            "action": verdict.get("action"),
            "side": verdict.get("side"),
            "entry": verdict.get("entry"),
            "sl": verdict.get("sl"),
            "tp": verdict.get("tp"),
            "lot": verdict.get("lot"),
            "risk_pct": verdict.get("risk_pct"),
            "confidence": verdict.get("confidence"),
            "uncertainty": verdict.get("uncertainty"),
            "regime": verdict.get("regime"),
            "abstain": verdict.get("abstain"),
            "veto": risk.get("veto"),
            "veto_reasons": risk.get("veto_reasons", []),
            "rationale": verdict.get("rationale"),
            "summary_vi": verdict.get("summary_vi"),
            "latency_ms": verdict.get("latency_ms"),
            "model_used": fcc.get("model_used"),
            "bar_time": verdict.get("bar_time"),
            "features": {
                "confidence": verdict.get("confidence"),
                "uncertainty": verdict.get("uncertainty"),
                "rr": risk.get("rr"),
                "regime": verdict.get("regime"),
                "vote_alignment": alignment,
                "sl_atr": risk.get("sl_atr"),
                "symbol": verdict.get("symbol"),
            },
            "stale_data": bool(verdict.get("stale_data", False)),
            "stale_sec": verdict.get("stale_sec"),
            "last_bar_time": verdict.get("last_bar_time"),
            # Phase 2 transparency fields (full per-agent / risk / execution details)
            "proposed": verdict.get("proposed"),
            "votes": verdict.get("votes"),
            "agents": agents,
            "risk": {
                "approved": risk.get("approved"), "veto": risk.get("veto"),
                "veto_reasons": risk.get("veto_reasons", []), "checks": risk.get("checks", []),
                "caps_applied": risk.get("caps_applied", []), "rr": risk.get("rr"),
                "risk_amount": risk.get("risk_amount"), "effective_risk_pct": risk.get("effective_risk_pct"),
                "llm_veto": risk.get("llm_veto"), "llm_reasons": risk.get("llm_reasons", []),
                "llm_notes": risk.get("llm_notes"),
            },
            "fcc": {
                "healthy": fcc.get("healthy"), "model_used": fcc.get("model_used"),
                "latency_ms": fcc.get("latency_ms"), "degraded": fcc.get("degraded"),
                "error": fcc.get("error"),
            },
            "fallback_diag": MemoryStore._fallback_diag(verdict),
            "auto_cycle": bool(verdict.get("auto_cycle", False)),
            "market_source": verdict.get("market_source"),
            "is_demo_data": verdict.get("is_demo_data"),
            "execution": verdict.get("execution"),
            "outcome": verdict.get("outcome"),
        }

    def record_decision(self, verdict: Dict[str, Any]) -> None:
        row = self._decision_row(verdict)
        with self._lock:
            # Avoid duplicate rows if the same decision id is recorded twice.
            if row.get("id") and any(d.get("id") == row["id"] for d in self._decisions[-5:]):
                self.update_decision(str(row["id"]), row)
                return
            self._decisions.append(row)
            _write_jsonl_trimmed(self.decisions_path, self._decisions, self.max_decisions)
            self._decisions = self._decisions[-self.max_decisions:]

    def update_decision(self, decision_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Merge ``patch`` into the stored decision row with that id (atomic rewrite)."""
        if not decision_id:
            return None
        with self._lock:
            out = None
            for i in range(len(self._decisions) - 1, -1, -1):
                if self._decisions[i].get("id") == decision_id:
                    self._decisions[i].update(patch or {})
                    out = dict(self._decisions[i])
                    break
            if out is not None:
                _write_jsonl_trimmed(self.decisions_path, self._decisions, self.max_decisions)
            return out

    def update_decision_outcome(self, decision_id: str, trade: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Attach the closed PAPER outcome (PnL / R / reason) to a decision row."""
        if not decision_id or not isinstance(trade, dict):
            return None
        outcome = {
            "trade_id": trade.get("id"), "position_id": trade.get("position_id"),
            "outcome": trade.get("outcome"), "pnl": trade.get("pnl"), "pnl_r": trade.get("pnl_r"),
            "exit": trade.get("exit"), "exit_reason": trade.get("exit_reason"),
            "closed_at": trade.get("closed_at"), "symbol": trade.get("symbol"), "side": trade.get("side"),
            "lot": trade.get("lot"),
        }
        return self.update_decision(str(decision_id), {"outcome": outcome})

    def decision_by_id(self, decision_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            for d in reversed(self._decisions):
                if d.get("id") == decision_id:
                    return dict(d)
        return None

    def recent_decisions(self, limit: int = 10) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._decisions[-limit:])

    def decision_count(self) -> int:
        with self._lock:
            return len(self._decisions)

    # ------------------------- outcomes -------------------------
    def record_outcome(self, outcome: Dict[str, Any]) -> Dict[str, Any]:
        row = dict(outcome or {})
        row.setdefault("ts", _now_iso())
        row["outcome"] = str(row.get("outcome", "BE")).upper()
        if row["outcome"] not in ("WIN", "LOSS", "BE"):
            row["outcome"] = "BE"
        try:
            row["pnl_r"] = round(float(row.get("pnl_r", row.get("pnl", 0.0)) or 0.0), 4)
        except (TypeError, ValueError):
            row["pnl_r"] = 0.0
        if not row.get("lesson"):
            row["lesson"] = derive_lesson(row)
        with self._lock:
            self._outcomes.append(row)
            _write_jsonl_trimmed(self.outcomes_path, self._outcomes, self.max_outcomes)
            self._outcomes = self._outcomes[-self.max_outcomes:]
        self.record_event("outcome", f"KẾT QUẢ {row.get('symbol', '')} {row.get('side', '')} "
                                     f"{row['outcome']} {row['pnl_r']:+.2f}R ({row.get('exit_reason', '')})",
                          symbol=str(row.get("symbol", "")))
        return row

    def recent_outcomes(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._outcomes[-limit:])

    def lessons(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Recent outcome rows carrying a derived lesson (newest first)."""
        with self._lock:
            rows = [dict(o) for o in self._outcomes[-limit:] if o.get("lesson")]
        return list(reversed(rows))

    # ------------------------- evolution lessons (LLM reflection) -------------------------
    def add_evolution_lessons(self, rows: List[Dict[str, Any]], keep: int = 100) -> None:
        if not rows:
            return
        with self._lock:
            for r in rows:
                if isinstance(r, dict) and r.get("lesson"):
                    row = dict(r)
                    row.setdefault("ts", _now_iso())
                    self._evolution_lessons.append(row)
            self._evolution_lessons = self._evolution_lessons[-keep:]
            try:
                _write_jsonl_trimmed(self.evolution_lessons_path, self._evolution_lessons, keep)
            except OSError:
                pass

    def evolution_lessons(self, limit: int = 8) -> List[Dict[str, Any]]:
        """Latest evolution lessons (newest first) — fed into analyst prompts."""
        with self._lock:
            rows = [dict(r) for r in self._evolution_lessons[-max(1, limit):]]
        return list(reversed(rows))

    def recall(self, symbol: str = "", side: str = "", regime: str = "", k: Optional[int] = None) -> List[Dict[str, Any]]:
        """Return up to k similar past outcomes (bounded memory, closed trades only)."""
        k = k or self.recall_k
        with self._lock:
            scored = []
            for i, row in enumerate(self._outcomes):
                score = 0.0
                if symbol and row.get("symbol") == symbol:
                    score += 2.0
                rs = str(row.get("side", "")).upper()
                if side and rs == side.upper():
                    score += 1.5
                if regime and row.get("regime") == regime:
                    score += 1.0
                # recency tie-breaker
                score += i / max(len(self._outcomes), 1) * 0.1
                scored.append((score, row))
            scored.sort(key=lambda x: x[0], reverse=True)
            out = []
            for score, row in scored[:k]:
                out.append({
                    "similarity": round(min(score, 5.0), 2),
                    "symbol": row.get("symbol"),
                    "side": row.get("side"),
                    "action": row.get("action"),
                    "regime": row.get("regime"),
                    "outcome": row.get("outcome"),
                    "pnl_r": row.get("pnl_r"),
                    "exit_reason": row.get("exit_reason"),
                    "lesson": row.get("lesson"),
                    "ts": row.get("ts"),
                })
            return out

    # ------------------------- events / feed -------------------------
    def record_event(self, level: str, text: str, symbol: str = "") -> Dict[str, Any]:
        row = {
            "ts": _now_iso(),
            "time": datetime.now().strftime("%H:%M:%S"),
            "level": str(level or "info").lower(),
            "text": str(text or "")[:400],
            "symbol": symbol,
        }
        with self._lock:
            self._events.append(row)
            _write_jsonl_trimmed(self.events_path, self._events, self.max_events)
            self._events = self._events[-self.max_events:]
        return row

    def recent_feed(self, limit: int = 10, symbol: str = "") -> List[Dict[str, Any]]:
        with self._lock:
            rows = [e for e in self._events if not symbol or not e.get("symbol") or e.get("symbol") == symbol]
            return list(rows[-limit:])

    # ------------------------- stats -------------------------
    def stats(self) -> Dict[str, Any]:
        with self._lock:
            wins = sum(1 for o in self._outcomes if o.get("outcome") == "WIN")
            losses = sum(1 for o in self._outcomes if o.get("outcome") == "LOSS")
            total_r = round(sum(float(o.get("pnl_r", 0.0) or 0.0) for o in self._outcomes), 4)
            streak = 0
            for o in reversed(self._outcomes):
                if o.get("outcome") == "WIN":
                    if streak < 0:
                        break
                    streak += 1
                elif o.get("outcome") == "LOSS":
                    if streak > 0:
                        break
                    streak -= 1
                else:
                    break
            closed = wins + losses
            return {
                "decisions": len(self._decisions),
                "outcomes": len(self._outcomes),
                "wins": wins,
                "losses": losses,
                "winrate": round(wins / closed, 3) if closed else 0.0,
                "total_pnl_r": total_r,
                "streak": streak,
            }

    # ------------------------- day state (persisted) -------------------------
    def _load_day_state(self) -> Dict[str, Any]:
        try:
            with open(self.day_state_path, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
                return obj if isinstance(obj, dict) else {}
        except (OSError, ValueError):
            return {}

    def update_day_state(self, symbol: str, equity: float, now: Optional[float] = None) -> Dict[str, Any]:
        """Persist day-start equity / peak equity per symbol and return daily loss pct."""
        day = datetime.fromtimestamp(now or time.time()).strftime("%Y-%m-%d")
        with self._lock:
            if self._day_state.get("date") != day:
                self._day_state = {"date": day, "symbols": {}}
            syms = self._day_state.setdefault("symbols", {})
            st = syms.setdefault(symbol or "_", {})
            if equity > 0:
                if not st.get("day_start_equity"):
                    st["day_start_equity"] = equity
                st["last_equity"] = equity
                st["peak_equity"] = max(float(st.get("peak_equity") or 0.0), equity)
            start = float(st.get("day_start_equity") or equity or 0.0)
            peak = float(st.get("peak_equity") or equity or 0.0)
            daily_loss_pct = max(0.0, (start - equity) / start * 100.0) if start > 0 else 0.0
            drawdown_pct = max(0.0, (peak - equity) / peak * 100.0) if peak > 0 else 0.0
            try:
                tmp = self.day_state_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(self._day_state, fh, ensure_ascii=False)
                os.replace(tmp, self.day_state_path)
            except OSError:
                pass
            return {
                "date": day,
                "day_start_equity": start,
                "peak_equity": peak,
                "daily_loss_pct": round(daily_loss_pct, 4),
                "drawdown_pct": round(drawdown_pct, 4),
            }
