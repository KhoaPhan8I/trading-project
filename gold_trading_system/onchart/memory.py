"""Bounded persistent memory + journal for the on-chart AGI council.

Trend: "Persistent memory/journal + outcome feedback (bounded, no lookahead)".
- Only *closed* paper outcomes create lessons; open marks never enter prompts.
- Entries are trimmed to fixed caps so the prompt context stays bounded.
- Reading past lessons uses a timestamp guard (`as_of_ts`) so nothing recorded
  after the current decision time can leak into the prompt (no lookahead).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from gold_trading_system.onchart.schema import utc_now_iso

MEMORY_VERSION = 1


class OnChartMemory:
    """JSON-backed bounded journal and lessons store."""

    def __init__(
        self,
        path: Optional[os.PathLike | str] = None,
        *,
        max_journal: int = 200,
        max_lessons: int = 50,
    ) -> None:
        self.path: Optional[Path] = Path(path) if path else None
        self.max_journal = max(1, int(max_journal))
        self.max_lessons = max(1, int(max_lessons))
        self.journal: List[Dict[str, Any]] = []
        self.lessons: List[Dict[str, Any]] = []
        self._load()

    # ------------------------------------------------------------------ IO
    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        journal = raw.get("journal") if isinstance(raw, dict) else None
        lessons = raw.get("lessons") if isinstance(raw, dict) else None
        if isinstance(journal, list):
            self.journal = [e for e in journal if isinstance(e, dict)][-self.max_journal:]
        if isinstance(lessons, list):
            self.lessons = [e for e in lessons if isinstance(e, dict)][-self.max_lessons:]

    def _trim(self) -> None:
        if len(self.journal) > self.max_journal:
            self.journal = self.journal[-self.max_journal:]
        if len(self.lessons) > self.max_lessons:
            self.lessons = self.lessons[-self.max_lessons:]

    def save(self) -> None:
        if not self.path:
            return
        self._trim()
        payload = {
            "version": MEMORY_VERSION,
            "updated_at": utc_now_iso(),
            "journal": self.journal,
            "lessons": self.lessons,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    # ------------------------------------------------------------- writing
    def record_decision(
        self,
        *,
        ts: Optional[float] = None,
        symbol: str,
        regime: str,
        action: str,
        confidence: float,
        entry: float,
        sl: float,
        tp: float,
        lot: float,
        ticket: int = 0,
        note: str = "",
        lessons_used: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        entry_rec = {
            "kind": "decision",
            "ts": round(float(ts if ts is not None else time.time()), 3),
            "iso": utc_now_iso(ts),
            "symbol": symbol,
            "regime": regime,
            "action": action,
            "confidence": round(float(confidence), 4),
            "entry": round(float(entry), 4),
            "sl": round(float(sl), 4),
            "tp": round(float(tp), 4),
            "lot": round(float(lot), 4),
            "ticket": int(ticket),
            "note": str(note or "")[:200],
            "lessons_used": [str(x)[:120] for x in (lessons_used or [])][:5],
            "outcome": None,
        }
        self.journal.append(entry_rec)
        self._trim()
        self.save()
        return entry_rec

    def record_outcome(
        self,
        *,
        ts: Optional[float] = None,
        ticket: int,
        symbol: str,
        regime: str,
        action: str,
        entry: float,
        exit_price: float,
        pnl: float,
        reason: str,
        lesson: str = "",
    ) -> Dict[str, Any]:
        """Record a *closed* trade outcome and append its lesson (feedback loop)."""
        ts_f = float(ts if ts is not None else time.time())
        outcome = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "FLAT")
        lesson_text = str(lesson or "").strip()
        if not lesson_text:
            lesson_text = (
                f"{action} closed via {reason}: {outcome} {pnl:+.2f} ({regime})"
            )
        rec = {
            "kind": "outcome",
            "ts": round(ts_f, 3),
            "iso": utc_now_iso(ts_f),
            "ticket": int(ticket),
            "symbol": symbol,
            "regime": regime,
            "action": action,
            "entry": round(float(entry), 4),
            "exit": round(float(exit_price), 4),
            "pnl": round(float(pnl), 2),
            "reason": str(reason)[:40],
            "outcome": outcome,
        }
        # Mark the originating decision as closed, when present.
        for item in reversed(self.journal):
            if item.get("kind") == "decision" and int(item.get("ticket", 0)) == int(ticket):
                item["outcome"] = outcome
                item["pnl"] = rec["pnl"]
                item["exit"] = rec["exit"]
                item["closed_ts"] = rec["ts"]
                break
        self.journal.append(rec)
        self.lessons.append({
            "ts": rec["ts"],
            "iso": rec["iso"],
            "ticket": rec["ticket"],
            "symbol": symbol,
            "regime": str(regime or "UNCERTAIN"),
            "outcome": outcome,
            "pnl": rec["pnl"],
            "text": lesson_text[:220],
        })
        self._trim()
        self.save()
        return rec

    # ------------------------------------------------------------- reading
    def _visible(self, items: List[Dict[str, Any]], as_of_ts: Optional[float]) -> List[Dict[str, Any]]:
        if as_of_ts is None:
            return list(items)
        cutoff = float(as_of_ts) + 1e-6
        return [e for e in items if float(e.get("ts", 0.0)) <= cutoff]

    def recent_lessons(
        self,
        regime: Optional[str] = None,
        *,
        limit: int = 4,
        as_of_ts: Optional[float] = None,
    ) -> List[str]:
        """Return bounded lesson texts; current-regime lessons rank first."""
        items = self._visible(self.lessons, as_of_ts)
        if regime:
            preferred = [e for e in items if str(e.get("regime", "")).upper() == regime.upper()]
            other = [e for e in items if str(e.get("regime", "")).upper() != regime.upper()]
            items = list(reversed(preferred)) + list(reversed(other))
        else:
            items = list(reversed(items))
        texts: List[str] = []
        for item in items:
            text = str(item.get("text", "")).strip()
            if text and text not in texts:
                texts.append(text[:200])
            if len(texts) >= max(1, int(limit)):
                break
        return texts

    def recent_journal(self, *, limit: int = 6, as_of_ts: Optional[float] = None) -> List[Dict[str, Any]]:
        items = self._visible(self.journal, as_of_ts)[-max(1, int(limit)):]
        return [
            {k: e.get(k) for k in ("kind", "ts", "regime", "action", "ticket", "pnl", "outcome")}
            for e in items
        ]

    def stats(self) -> Dict[str, int]:
        return {"journal": len(self.journal), "lessons": len(self.lessons)}
