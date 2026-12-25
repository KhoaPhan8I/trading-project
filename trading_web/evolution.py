"""Self-evolution engine: bounded strategy genome, evaluator, mutation,
promotion guard and FCC reflection lessons.

State (under the app state dir):
  * ``evolution.json``        active genome, generation, lessons, last cycles
  * ``evolution_history.jsonl`` append-only log (generations + reflections)

Safety:
  * Genome fields are strictly bounded (validated/clamped on load and on any
    LLM suggestion).  ``risk_pct`` can never exceed ``hard_max_risk_pct`` (≤ 1%).
  * Promotions require at least ``evolution.min_samples`` closed outcomes and a
    candidate score strictly better than the active genome by
    ``evolution.promotion_margin``.  LLM suggestions are just another bounded
    candidate; the evaluator decides.
  * Reflection failures (FCC offline/invalid JSON) are fail-closed and never
    raise into the AUTO loop.
"""
from __future__ import annotations

import copy
import json
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

GENOME_BOUNDS: Dict[str, Tuple[float, float]] = {
    "min_confidence": (0.50, 0.80),
    "max_uncertainty": (0.40, 0.75),
    "min_rr": (1.2, 3.0),
    "default_sl_atr": (1.0, 3.0),
    "risk_pct": (0.25, 1.0),
    "vote_min_alignment": (0.5, 1.0),
}
GENOME_KEYS = tuple(GENOME_BOUNDS.keys())
_MUTATION_STEP = {
    "min_confidence": 0.05,
    "max_uncertainty": 0.05,
    "min_rr": 0.25,
    "default_sl_atr": 0.25,
    "risk_pct": 0.10,
    "vote_min_alignment": 0.10,
}


def _iso(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, tz=timezone.utc).isoformat(timespec="seconds")


def _f(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _atomic_write_json(path: str, obj: Any) -> None:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1, default=str)
        os.replace(tmp, path)
    except OSError:
        pass


def _clamp(v: float, lo: float, hi: float) -> float:
    if hi < lo:
        lo, hi = hi, lo
    return max(lo, min(hi, v))


def _upper_bound(key: str, hard_max_risk_pct: float = 1.0) -> float:
    lo, hi = GENOME_BOUNDS[key]
    if key == "risk_pct":
        hi = min(hi, max(0.01, min(1.0, _f(hard_max_risk_pct, 1.0) or 1.0)))
    return hi


def _raw_default_genome(cfg: Optional[Dict[str, Any]] = None,
                        hard_max_risk_pct: Optional[float] = None) -> Dict[str, float]:
    cfg = cfg or {}
    rcfg = cfg.get("risk") or {}
    if hard_max_risk_pct is None:
        hard_max_risk_pct = min(1.0, _f(rcfg.get("hard_max_risk_pct"), 1.0) or 1.0)
    return {
        "min_confidence": _f(rcfg.get("min_confidence"), 0.55),
        "max_uncertainty": _f(rcfg.get("max_uncertainty"), 0.60),
        "min_rr": _f(rcfg.get("min_rr"), 1.5),
        "default_sl_atr": _f(rcfg.get("default_sl_atr"), 1.5),
        "risk_pct": _f(rcfg.get("max_risk_pct"), 0.5),
        "vote_min_alignment": _f(rcfg.get("vote_min_alignment"), 0.5),
    }


def default_genome(cfg: Optional[Dict[str, Any]] = None, hard_max_risk_pct: Optional[float] = None) -> Dict[str, float]:
    """Initial genome derived from the app risk config, clamped into bounds."""
    if hard_max_risk_pct is None:
        hard_max_risk_pct = min(1.0, _f((cfg or {}).get("risk", {}).get("hard_max_risk_pct"), 1.0) or 1.0)
    raw = _raw_default_genome(cfg, hard_max_risk_pct)
    return bound_genome(raw, base=None, hard_max_risk_pct=hard_max_risk_pct)


def validate_genome(raw: Any, hard_max_risk_pct: float = 1.0) -> Dict[str, Any]:
    """Check a candidate genome against bounds.  Returns {valid, errors, genome}."""
    errors: List[str] = []
    if not isinstance(raw, dict):
        return {"valid": False, "errors": ["genome must be an object"], "genome": None}
    out: Dict[str, float] = {}
    for key in GENOME_KEYS:
        if key not in raw:
            errors.append(f"missing {key}")
            continue
        val = raw.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            errors.append(f"{key} must be numeric")
            continue
        f = float(val)
        if f != f:
            errors.append(f"{key} is NaN")
            continue
        lo, hi = GENOME_BOUNDS[key]
        hi = _upper_bound(key, hard_max_risk_pct)
        if f < lo - 1e-12 or f > hi + 1e-12:
            errors.append(f"{key}={f} out of bounds [{lo}, {hi}]")
        out[key] = round(f, 6)
    return {"valid": not errors, "errors": errors, "genome": out if not errors else None}


def bound_genome(raw: Any, base: Optional[Dict[str, Any]] = None,
                 hard_max_risk_pct: float = 1.0) -> Dict[str, float]:
    """Clamp any subset of genome fields into bounds (never raises)."""
    out = dict(base) if base else _raw_default_genome({"risk": {}}, hard_max_risk_pct)
    # make sure base itself is bounded
    for key in GENOME_KEYS:
        out[key] = _f(out.get(key), _raw_default_genome({"risk": {}}, hard_max_risk_pct)[key])
    if not isinstance(raw, dict):
        raw = {}
    for key in GENOME_KEYS:
        if key not in raw:
            continue
        val = raw.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            continue
        f = float(val)
        if f != f:
            continue
        lo, hi = GENOME_BOUNDS[key]
        hi = _upper_bound(key, hard_max_risk_pct)
        out[key] = round(_clamp(f, lo, hi), 6)
    # ensure every field valid even if base was polluted
    for key in GENOME_KEYS:
        lo, hi = GENOME_BOUNDS[key]
        hi = _upper_bound(key, hard_max_risk_pct)
        out[key] = round(_clamp(_f(out.get(key), lo), lo, hi), 6)
    return {k: float(out[k]) for k in GENOME_KEYS}


def genome_to_risk_overrides(genome: Dict[str, Any], hard_max_risk_pct: float = 1.0) -> Dict[str, float]:
    """Map genome fields onto existing risk/council config keys.

    ``risk_pct`` maps to ``max_risk_pct`` (used as default risk % and clamp in
    ``risk.evaluate_risk``), always bounded by ``hard_max_risk_pct`` (≤ 1%).
    """
    g = bound_genome(genome, base=default_genome({"risk": {}}, hard_max_risk_pct),
                     hard_max_risk_pct=hard_max_risk_pct)
    cap = min(1.0, max(0.01, _f(hard_max_risk_pct, 1.0) or 1.0))
    return {
        "min_confidence": g["min_confidence"],
        "max_uncertainty": g["max_uncertainty"],
        "min_rr": g["min_rr"],
        "default_sl_atr": g["default_sl_atr"],
        "max_risk_pct": min(g["risk_pct"], cap),
        "risk_pct": min(g["risk_pct"], cap),
        "vote_min_alignment": g["vote_min_alignment"],
    }


def mutate_genome(genome: Dict[str, Any], rng: random.Random,
                  hard_max_risk_pct: float = 1.0, scale: float = 1.0) -> Dict[str, float]:
    """Bounded Gaussian mutation; deterministic for a given rng."""
    base = bound_genome(genome, hard_max_risk_pct=hard_max_risk_pct)
    scale = max(0.1, min(3.0, _f(scale, 1.0) or 1.0))
    candidate = dict(base)
    for _ in range(6):
        cand = {}
        changed = False
        for key in GENOME_KEYS:
            step = _MUTATION_STEP[key] * scale
            # ~65% chance to perturb each gene
            if rng.random() < 0.65:
                v = base[key] + rng.gauss(0.0, step)
                cand[key] = v
            else:
                cand[key] = base[key]
        cand = bound_genome(cand, base=base, hard_max_risk_pct=hard_max_risk_pct)
        if any(abs(cand[k] - base[k]) > 1e-9 for k in GENOME_KEYS):
            candidate = cand
            changed = True
        if changed:
            break
    return candidate


# --------------------------------------------------------------- samples/eval
def _extract_sample(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Normalize a decision/outcome row into a replay sample."""
    if not isinstance(row, dict):
        return None
    feat = row.get("features") if isinstance(row.get("features"), dict) else {}
    outcome = row.get("outcome") if isinstance(row.get("outcome"), dict) else {}
    pnl_r: Optional[float] = None
    win: Optional[bool] = None
    if outcome:
        pnl_r = _f(outcome.get("pnl_r"), _f(outcome.get("pnl"), None))  # type: ignore[arg-type]
        oc = str(outcome.get("outcome") or "").upper()
        if oc == "WIN":
            win = True
        elif oc == "LOSS":
            win = False
        elif oc == "BE":
            win = False
        if pnl_r is None:
            return None
    elif row.get("pnl_r") is not None:
        pnl_r = _f(row.get("pnl_r"), 0.0)
    else:
        return None
    if win is None:
        win = pnl_r > 0
    confidence = _f(feat.get("confidence", row.get("confidence")), 0.0)
    uncertainty = _f(feat.get("uncertainty", row.get("uncertainty")), 1.0)
    rr = _f(feat.get("rr", row.get("rr")), 0.0)
    if rr <= 0:
        risk_obj = row.get("risk") if isinstance(row.get("risk"), dict) else {}
        rr = _f(risk_obj.get("rr"), 0.0)
    if rr <= 0:
        entry = _f(row.get("entry"), 0.0)
        sl = _f(row.get("sl"), 0.0)
        tp = _f(row.get("tp"), 0.0)
        if entry > 0 and sl > 0 and tp > 0 and abs(entry - sl) > 0:
            rr = abs(tp - entry) / abs(entry - sl)
    if rr <= 0:
        rr = _f(feat.get("rr"), 0.0)
    align = feat.get("vote_alignment")
    if align is None:
        align = row.get("vote_alignment")
    if align is None:
        votes = row.get("votes") if isinstance(row.get("votes"), dict) else {}
        bull = _f(votes.get("bull"), 0.0)
        bear = _f(votes.get("bear"), 0.0)
        action = str(row.get("action") or row.get("side") or "").upper()
        if votes:
            align = (bull - bear) if action == "BUY" else ((bear - bull) if action == "SELL" else 0.0)
    sample = {
        "confidence": confidence,
        "uncertainty": uncertainty,
        "rr": rr,
        "vote_alignment": align if align is not None else 0.0,
        "regime": str(feat.get("regime", row.get("regime")) or "UNCERTAIN"),
        "symbol": str(row.get("symbol") or ""),
        "pnl_r": float(pnl_r),
        "win": bool(win),
        "outcome": "WIN" if win else ("LOSS" if (not win and pnl_r < 0) else "BE"),
        "ts": row.get("ts") or row.get("created_at"),
    }
    return sample


def collect_samples(memory: Any) -> List[Dict[str, Any]]:
    """Collect closed decision/outcome feature samples from MemoryStore (oldest → newest)."""
    if memory is None:
        return []
    samples: List[Dict[str, Any]] = []
    seen_ids: set = set()
    try:
        decisions = memory.recent_decisions(200) or []
    except Exception:  # noqa: BLE001
        decisions = []
    for d in decisions:
        if not isinstance(d, dict):
            continue
        if not isinstance(d.get("outcome"), dict):
            continue
        s = _extract_sample(d)
        if s is not None:
            samples.append(s)
            if d.get("id"):
                seen_ids.add(str(d.get("id")))
    try:
        outcomes = memory.recent_outcomes(500) or []
    except Exception:  # noqa: BLE001
        outcomes = []
    for o in outcomes:
        if not isinstance(o, dict):
            continue
        did = str(o.get("decision_id") or "")
        if did and did in seen_ids:
            continue
        row = o
        if did and hasattr(memory, "decision_by_id"):
            try:
                dec = memory.decision_by_id(did)
                if isinstance(dec, dict):
                    merged = dict(dec)
                    # outcome row may carry newer values
                    merged["outcome"] = {
                        "outcome": o.get("outcome"), "pnl": o.get("pnl"),
                        "pnl_r": o.get("pnl_r", o.get("pnl")),
                        "exit_reason": o.get("exit_reason"),
                    }
                    if isinstance(o.get("features"), dict):
                        merged["features"] = o["features"]
                    for k in ("confidence", "uncertainty", "rr", "vote_alignment", "regime", "symbol"):
                        if o.get(k) is not None:
                            merged[k] = o.get(k)
                    row = merged
            except Exception:  # noqa: BLE001
                row = o
        s = _extract_sample(row)
        if s is not None:
            samples.append(s)
    return samples


def replay_genome(genome: Dict[str, Any], samples: List[Dict[str, Any]],
                  recency_decay: float = 0.97) -> Dict[str, Any]:
    """Replay closed samples through the genome gates and score the filtered subset.

    Gates (deterministic, mirroring the Risk Manager):
      confidence >= min_confidence, uncertainty <= max_uncertainty,
      rr >= min_rr, vote_alignment >= vote_min_alignment.
    Recent outcomes receive exponentially higher weight.
    Score = 0.6 * expectancy_r + 0.3 * winrate + 0.1 * min(profit_factor, 3).
    """
    g = bound_genome(genome, hard_max_risk_pct=1.0)
    all_samples = [s for s in (samples or []) if isinstance(s, dict)]
    taken: List[Dict[str, Any]] = []
    for s in all_samples:
        if _f(s.get("confidence"), 0.0) < g["min_confidence"] - 1e-9:
            continue
        if _f(s.get("uncertainty"), 1.0) > g["max_uncertainty"] + 1e-9:
            continue
        if _f(s.get("rr"), 0.0) < g["min_rr"] - 1e-9:
            continue
        align = s.get("vote_alignment")
        if align is not None and _f(align, 0.0) < g["vote_min_alignment"] - 1e-9:
            continue
        taken.append(s)
    n_total = len(all_samples)
    n = len(taken)
    if n == 0:
        return {
            "n": 0, "n_total": n_total, "expectancy_r": 0.0, "winrate": 0.0,
            "profit_factor": 0.0, "score": -999.0, "total_r": 0.0,
            "max_drawdown_r": 0.0, "skipped": n_total,
        }
    decay = max(0.5, min(1.0, _f(recency_decay, 0.97) or 0.97))
    weights = [decay ** (n - 1 - i) for i in range(n)]
    total_w = sum(weights) or 1.0
    pnls = [_f(s.get("pnl_r"), 0.0) for s in taken]
    wins = [1.0 if (s.get("win") if s.get("win") is not None else p > 0) else 0.0 for s, p in zip(taken, pnls)]
    exp_r = sum(w * p for w, p in zip(weights, pnls)) / total_w
    winrate = sum(w * x for w, x in zip(weights, wins)) / total_w
    gross_win = sum(w * max(0.0, p) for w, p in zip(weights, pnls))
    gross_loss = sum(w * max(0.0, -p) for w, p in zip(weights, pnls))
    if gross_loss > 0:
        pf = gross_win / gross_loss
    elif gross_win > 0:
        pf = 999.0
    else:
        pf = 0.0
    pf_for_score = min(pf, 3.0)
    score = 0.6 * exp_r + 0.3 * winrate + 0.1 * pf_for_score
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
    return {
        "n": n, "n_total": n_total,
        "expectancy_r": round(exp_r, 5),
        "winrate": round(winrate, 5),
        "profit_factor": round(pf, 4),
        "score": round(score, 6),
        "total_r": round(sum(pnls), 4),
        "max_drawdown_r": round(max_dd, 4),
        "skipped": n_total - n,
    }


_PERMISSIVE_GENOME = {
    "min_confidence": 0.50, "max_uncertainty": 0.75, "min_rr": 1.2,
    "default_sl_atr": 1.0, "risk_pct": 1.0, "vote_min_alignment": 0.5,
}


def evaluate_genome(genome: Dict[str, Any], samples: List[Dict[str, Any]],
                    recency_decay: float = 0.97) -> Dict[str, Any]:
    """Alias for :func:`replay_genome` (public evaluator entry point)."""
    return replay_genome(genome, samples, recency_decay=recency_decay)


def summary_stats(samples: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Overall winrate/expectancy/drawdown + per-symbol/per-regime stats."""
    rows = [s for s in (samples or []) if isinstance(s, dict)]
    res = replay_genome(_PERMISSIVE_GENOME, rows) if rows else {
        "n": 0, "n_total": 0, "expectancy_r": 0.0, "winrate": 0.0,
        "profit_factor": 0.0, "score": -999.0, "total_r": 0.0, "max_drawdown_r": 0.0,
    }

    def bucket(key: str) -> Dict[str, Any]:
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for s in rows:
            k = str(s.get(key) or "—")
            groups.setdefault(k, []).append(s)
        out: Dict[str, Any] = {}
        for k, items in sorted(groups.items()):
            r = replay_genome(_PERMISSIVE_GENOME, items)
            out[k] = {"n": r["n_total"], "winrate": r["winrate"], "expectancy_r": r["expectancy_r"],
                      "total_r": r["total_r"], "max_drawdown_r": r["max_drawdown_r"]}
        return out

    wins = sum(1 for s in rows if s.get("win"))
    losses = sum(1 for s in rows if not s.get("win") and _f(s.get("pnl_r"), 0.0) < 0)
    return {
        "total": len(rows), "wins": wins, "losses": losses,
        "be": len(rows) - wins - losses,
        "winrate": round(wins / (wins + losses), 4) if (wins + losses) else 0.0,
        "expectancy_r": round(sum(_f(s.get("pnl_r"), 0.0) for s in rows) / len(rows), 4) if rows else 0.0,
        "total_r": round(sum(_f(s.get("pnl_r"), 0.0) for s in rows), 4),
        "max_drawdown_r": res.get("max_drawdown_r", 0.0),
        "per_symbol": bucket("symbol"),
        "per_regime": bucket("regime"),
    }


class EvolutionEngine:
    """Persistent evolutionary search + periodic LLM reflection."""

    def __init__(self, cfg: Dict[str, Any], state_dir: str, memory: Any = None,
                 client: Any = None, clock: Callable[[], float] = time.time,
                 rng_seed: Optional[int] = None) -> None:
        self.cfg = cfg or {}
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)
        self.memory = memory
        self.client = client
        self.clock = clock
        ecfg = dict(self.cfg.get("evolution") or {})
        self.enabled = bool(ecfg.get("enabled", True))
        self.min_samples = max(1, int(_f(ecfg.get("min_samples"), 20) or 20))
        self.population_size = max(1, min(8, int(_f(ecfg.get("population_size"), 4) or 4)))
        self.mutation_scale = _f(ecfg.get("mutation_scale"), 1.0) or 1.0
        self.promotion_margin = _f(ecfg.get("promotion_margin"), 0.05)
        self.reflection_every_outcomes = max(1, int(_f(ecfg.get("reflection_every_outcomes"), 10) or 10))
        self.reflection_interval_sec = max(60.0, _f(ecfg.get("reflection_interval_sec"), 14400.0) or 14400.0)
        self.cycle_interval_sec = max(10.0, _f(ecfg.get("cycle_interval_sec"), 1800.0) or 1800.0)
        self.cycle_every_outcomes = max(1, int(_f(ecfg.get("cycle_every_outcomes"), 20) or 20))
        self.history_limit = max(20, int(_f(ecfg.get("history_limit"), 500) or 500))
        self.lessons_limit = max(1, int(_f(ecfg.get("lessons_limit"), 20) or 20))
        self.recency_decay = _f(ecfg.get("recency_decay"), 0.97) or 0.97
        self.max_tokens = int(_f(ecfg.get("max_tokens"), 700) or 700)
        self.timeout_sec = _f(ecfg.get("timeout_sec"), 30.0) or 30.0
        self.hard_max_risk_pct = min(1.0, max(0.01, _f((self.cfg.get("risk") or {}).get("hard_max_risk_pct"), 1.0) or 1.0))
        self._seed = int(rng_seed if rng_seed is not None else _f(ecfg.get("seed"), 20261224))
        self._lock = threading.RLock()
        self._reflection_running = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tw-evolution")
        self.state_path = os.path.join(state_dir, "evolution.json")
        self.history_path = os.path.join(state_dir, "evolution_history.jsonl")
        self._history_tail: List[Dict[str, Any]] = []
        self.state: Dict[str, Any] = self._load_state()
        self._load_history_tail()

    # ------------------------------------------------------------ persistence
    def _load_state(self) -> Dict[str, Any]:
        now = self.clock()
        base = default_genome(self.cfg, self.hard_max_risk_pct)
        st: Dict[str, Any] = {
            "active_genome": base,
            "generation": 0,
            "created_at": _iso(now),
            "updated_at": _iso(now),
            "lessons": [],
            "pending_suggestions": {},
            "last_cycle": None,
            "last_reflection": None,
            "last_outcomes_seen": 0,
            "last_cycle_outcomes_count": 0,
            "last_reflection_outcomes_count": 0,
            "last_cycle_ts": now,
            "last_reflection_ts": now,
        }
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
            if isinstance(obj, dict):
                genome = obj.get("active_genome")
                st.update({k: v for k, v in obj.items() if k != "active_genome"})
                st["active_genome"] = bound_genome(genome, base=base, hard_max_risk_pct=self.hard_max_risk_pct)
                st["generation"] = max(0, int(_f(obj.get("generation"), 0)))
                if not isinstance(st.get("lessons"), list):
                    st["lessons"] = []
                if not isinstance(st.get("pending_suggestions"), dict):
                    st["pending_suggestions"] = {}
                st["lessons"] = st["lessons"][-self.lessons_limit:]
                if not st.get("last_cycle_ts"):
                    st["last_cycle_ts"] = now
                if not st.get("last_reflection_ts"):
                    st["last_reflection_ts"] = now
        except (OSError, ValueError):
            pass
        return st

    def _save(self) -> None:
        with self._lock:
            self.state["updated_at"] = _iso(self.clock())
            _atomic_write_json(self.state_path, self.state)

    def _load_history_tail(self) -> None:
        rows: List[Dict[str, Any]] = []
        try:
            with open(self.history_path, "r", encoding="utf-8") as fh:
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
            rows = []
        self._history_tail = rows[-self.history_limit:]

    def _append_history(self, row: Dict[str, Any]) -> None:
        row = dict(row)
        row.setdefault("ts", _iso(self.clock()))
        with self._lock:
            self._history_tail.append(row)
            self._history_tail = self._history_tail[-self.history_limit:]
            try:
                os.makedirs(os.path.dirname(self.history_path) or ".", exist_ok=True)
                lines = [json.dumps(r, ensure_ascii=False, default=str) for r in self._history_tail]
                tmp = self.history_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(lines) + ("\n" if lines else ""))
                os.replace(tmp, self.history_path)
            except OSError:
                pass

    # --------------------------------------------------------------- accessors
    def active_genome(self) -> Dict[str, float]:
        with self._lock:
            return bound_genome(self.state.get("active_genome"),
                                hard_max_risk_pct=self.hard_max_risk_pct)

    def risk_overrides(self) -> Dict[str, float]:
        return genome_to_risk_overrides(self.active_genome(), self.hard_max_risk_pct)

    def lessons(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self.state.get("lessons") or [])
        limit = limit or self.lessons_limit
        return rows[-limit:]

    def recent_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            return list(reversed(self._history_tail[-max(1, limit):]))

    def status(self) -> Dict[str, Any]:
        with self._lock:
            st = copy.deepcopy(self.state)
        return {
            "enabled": bool(self.enabled),
            "generation": int(st.get("generation") or 0),
            "active_genome": bound_genome(st.get("active_genome"), hard_max_risk_pct=self.hard_max_risk_pct),
            "lessons": list(st.get("lessons") or [])[-self.lessons_limit:],
            "pending_suggestions": dict(st.get("pending_suggestions") or {}),
            "last_cycle": st.get("last_cycle"),
            "last_reflection": st.get("last_reflection"),
            "recent_changes": self.recent_history(12),
            "history_count": len(self._history_tail),
            "bounds": {k: [v[0], _upper_bound(k, self.hard_max_risk_pct)] for k, v in GENOME_BOUNDS.items()},
            "min_samples": self.min_samples,
            "population_size": self.population_size,
            "promotion_margin": self.promotion_margin,
            "reflection_every_outcomes": self.reflection_every_outcomes,
            "reflection_interval_sec": self.reflection_interval_sec,
            "cycle_interval_sec": self.cycle_interval_sec,
            "hard_max_risk_pct": self.hard_max_risk_pct,
            "updated_at": st.get("updated_at"),
        }

    # --------------------------------------------------------------- evolution
    def _generate_mutants(self, base: Dict[str, float], generation: int) -> List[Dict[str, float]]:
        rng = random.Random(self._seed + generation * 9973 + 17)
        out: List[Dict[str, float]] = []
        seen = {tuple(round(base[k], 6) for k in GENOME_KEYS)}
        attempts = 0
        while len(out) < self.population_size and attempts < self.population_size * 8:
            attempts += 1
            cand = mutate_genome(base, rng, hard_max_risk_pct=self.hard_max_risk_pct, scale=self.mutation_scale)
            key = tuple(round(cand[k], 6) for k in GENOME_KEYS)
            if key in seen:
                continue
            seen.add(key)
            out.append(cand)
        return out

    def run_cycle(self, now: Optional[float] = None, samples: Optional[List[Dict[str, Any]]] = None,
                  candidates: Optional[List[Dict[str, Any]]] = None, persist: bool = True) -> Dict[str, Any]:
        """One evaluator generation: mutate → evaluate → promote if clearly better."""
        now = self.clock() if now is None else float(now)
        if samples is None:
            samples = collect_samples(self.memory)
        samples = [s for s in (samples or []) if isinstance(s, dict)]
        active = self.active_genome()
        gen = int(self.state.get("generation") or 0)
        active_metrics = replay_genome(active, samples, self.recency_decay)
        if len(samples) < self.min_samples:
            row = {
                "kind": "generation", "generation": gen, "promoted": False,
                "reason": "min_samples_not_met", "n": len(samples), "min_samples": self.min_samples,
                "params_before": active, "params_after": active,
                "score_before": active_metrics.get("score"), "score_after": active_metrics.get("score"),
                "metrics_before": active_metrics, "metrics_after": active_metrics,
            }
            with self._lock:
                self.state["last_cycle"] = {k: row[k] for k in (
                    "generation", "promoted", "reason", "n", "min_samples", "score_before", "score_after")}
                self.state["last_cycle"]["ts"] = _iso(now)
                self.state["last_outcomes_seen"] = len(samples)
            self._append_history(row)
            if persist:
                self._save()
            return {**row, "ok": True}

        if candidates is not None:
            raw_mutants = list(candidates)
        else:
            raw_mutants = list(self._generate_mutants(active, gen))
            pending = self.state.get("pending_suggestions") or {}
            if pending:
                raw_mutants.insert(0, dict(pending))
        evaluated: List[Dict[str, Any]] = []
        seen = {tuple(round(active[k], 6) for k in GENOME_KEYS)}
        for raw in raw_mutants:
            cand = bound_genome(raw, base=active, hard_max_risk_pct=self.hard_max_risk_pct)
            key = tuple(round(cand[k], 6) for k in GENOME_KEYS)
            if key in seen:
                continue
            seen.add(key)
            metrics = replay_genome(cand, samples, self.recency_decay)
            evaluated.append({"genome": cand, "metrics": metrics})
        evaluated.sort(key=lambda x: _f(x["metrics"].get("score"), -999.0), reverse=True)
        best = evaluated[0] if evaluated else None
        new_gen = gen + 1
        promoted = False
        reason = "kept_active"
        if best is not None:
            best_score = _f(best["metrics"].get("score"), -999.0)
            active_score = _f(active_metrics.get("score"), -999.0)
            if int(best["metrics"].get("n") or 0) <= 0:
                reason = "candidate_no_trades"
            elif best_score > active_score + self.promotion_margin:
                promoted = True
                reason = "promoted"
            else:
                reason = f"no_improvement (best {best_score:.4f} <= active {active_score:.4f} + margin {self.promotion_margin:.4f})"
        after_genome = best["genome"] if (promoted and best) else active
        after_metrics = best["metrics"] if (promoted and best) else active_metrics
        row = {
            "kind": "generation", "generation": new_gen, "promoted": promoted, "reason": reason,
            "n": int(best["metrics"].get("n") if best else active_metrics.get("n") or 0),
            "n_total": len(samples), "min_samples": self.min_samples,
            "params_before": active, "params_after": after_genome,
            "score_before": active_metrics.get("score"), "score_after": after_metrics.get("score"),
            "metrics_before": active_metrics, "metrics_after": after_metrics,
            "candidates": [{"genome": e["genome"], "score": e["metrics"].get("score"),
                            "n": e["metrics"].get("n"), "expectancy_r": e["metrics"].get("expectancy_r"),
                            "winrate": e["metrics"].get("winrate"), "profit_factor": e["metrics"].get("profit_factor")}
                           for e in evaluated],
        }
        with self._lock:
            self.state["generation"] = new_gen
            self.state["active_genome"] = after_genome
            self.state["last_cycle"] = {
                "ts": _iso(now), "generation": new_gen, "promoted": promoted, "reason": reason,
                "n": row["n"], "n_total": row["n_total"], "score_before": row["score_before"],
                "score_after": row["score_after"], "params_before": active, "params_after": after_genome,
            }
            self.state["last_outcomes_seen"] = len(samples)
            self.state["last_cycle_ts"] = now
            self.state["last_cycle_outcomes_count"] = len(samples)
            if promoted and best is not None:
                self.state["pending_suggestions"] = {}
        self._append_history(row)
        if persist:
            self._save()
        return {"ok": True, **row}

    # --------------------------------------------------------------- reflection
    def _reflection_prompt(self, recent: List[Dict[str, Any]], samples: List[Dict[str, Any]]) -> Tuple[str, str]:
        active = self.active_genome()
        bounds = {k: [v[0], _upper_bound(k, self.hard_max_risk_pct)] for k, v in GENOME_BOUNDS.items()}
        system = (
            "Bạn là bộ phận tự tiến hóa của hệ thống trading AGI. Hãy rút ra bài học NGẮN GỌN bằng tiếng Việt "
            "từ các quyết định/kết quả gần đây và đề xuất tinh chỉnh tham số trong giới hạn cho phép.\n"
            "Trả lời DUY NHẤT một JSON hợp lệ: "
            '{"lessons": ["bài học 1", "..."], "suggestions": {"min_confidence": 0.6, "max_uncertainty": 0.55, '
            '"min_rr": 1.6, "default_sl_atr": 1.3, "risk_pct": 0.5, "vote_min_alignment": 0.6}, "summary_vi": "..."}\n'
            "QUY TẮC: chỉ đề xuất các tham số trong bounds sau; KHÔNG chắc chắn thì bỏ trống suggestions. "
            f"BOUNDS={json.dumps(bounds, ensure_ascii=False)}. "
            "Suggestions chỉ là ứng viên, KHÔNG tự động được áp dụng nếu evaluator không chứng minh tốt hơn."
        )
        lines = [
            f"GENOME_HIỆN_TẠI: {json.dumps(active, ensure_ascii=False)}",
            f"TỔNG_KẾT: {json.dumps(summary_stats(samples), ensure_ascii=False)[:1200]}",
            "BÀI_HỌC_GẦN_ĐÂY:",
        ]
        for l in self.lessons(8):
            lines.append(f"  - {l.get('lesson', '')[:240]}")
        lines.append("KẾT_QUẢ_GẦN_ĐÂY (mới nhất trước):")
        for r in recent[:15]:
            lines.append(
                f"  - {r.get('symbol')} {r.get('action') or r.get('side')} regime={r.get('regime')} "
                f"conf={r.get('confidence')} unc={r.get('uncertainty')} "
                f"rr={r.get('rr')} out={r.get('outcome')} pnl_r={r.get('pnl_r')} "
                f"reason={str(r.get('exit_reason') or '')[:60]}"
            )
        return system, "\n".join(lines)

    def _recent_decisions_for_prompt(self, limit: int = 15) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        if self.memory is None:
            return rows
        try:
            decisions = self.memory.recent_decisions(60) or []
        except Exception:  # noqa: BLE001
            decisions = []
        for d in reversed(decisions):
            if not isinstance(d, dict):
                continue
            oc = d.get("outcome") if isinstance(d.get("outcome"), dict) else {}
            if not oc:
                continue
            feat = d.get("features") if isinstance(d.get("features"), dict) else {}
            risk_obj = d.get("risk") if isinstance(d.get("risk"), dict) else {}
            rows.append({
                "symbol": d.get("symbol"), "action": d.get("action"), "side": d.get("side"),
                "regime": d.get("regime") or feat.get("regime"),
                "confidence": d.get("confidence", feat.get("confidence")),
                "uncertainty": d.get("uncertainty", feat.get("uncertainty")),
                "rr": risk_obj.get("rr", feat.get("rr")),
                "outcome": oc.get("outcome"), "pnl_r": oc.get("pnl_r"),
                "exit_reason": oc.get("exit_reason"),
            })
            if len(rows) >= limit:
                break
        if len(rows) < limit:
            try:
                outcomes = self.memory.recent_outcomes(30) or []
            except Exception:  # noqa: BLE001
                outcomes = []
            for o in reversed(outcomes):
                if not isinstance(o, dict):
                    continue
                rows.append({
                    "symbol": o.get("symbol"), "action": o.get("action") or "PAPER", "side": o.get("side"),
                    "regime": o.get("regime"), "confidence": o.get("confidence"),
                    "uncertainty": o.get("uncertainty"), "rr": o.get("rr"),
                    "outcome": o.get("outcome"), "pnl_r": o.get("pnl_r"),
                    "exit_reason": o.get("exit_reason"),
                })
                if len(rows) >= limit:
                    break
        return rows

    def _models(self) -> List[str]:
        models_cfg = self.cfg.get("models") or {}
        out: List[str] = []
        for bucket in ("judge", "analyst", "risk"):
            for m in models_cfg.get(bucket) or []:
                if m and str(m) not in out:
                    out.append(str(m))
        return out or ["anthropic/opencode_zen/deepseek-v4.1-flash-free"]

    def reflect_once(self, now: Optional[float] = None, force: bool = False) -> Dict[str, Any]:
        """Synchronous reflection; fail-closed (never raises, never sends orders)."""
        now = self.clock() if now is None else float(now)
        if not self.enabled and not force:
            return {"ok": False, "skipped": True, "reason": "evolution_disabled"}
        if self.client is None:
            return {"ok": False, "skipped": True, "reason": "no_fcc_client"}
        samples = collect_samples(self.memory)
        recent = self._recent_decisions_for_prompt(15)
        active = self.active_genome()
        result: Dict[str, Any] = {"ok": False}
        try:
            health = self.client.health() if hasattr(self.client, "health") else {"healthy": True}
            if not isinstance(health, dict) or not health.get("healthy"):
                result = {"ok": False, "skipped": True, "reason": "fcc_offline",
                          "error": str((health or {}).get("error") or "offline")}
            else:
                system, user = self._reflection_prompt(recent, samples)
                res = self.client.complete_json(self._models(), system, user, max_tokens=self.max_tokens,
                                                timeout=self.timeout_sec)
                if not isinstance(res, dict) or not res.get("ok") or not isinstance(res.get("data"), dict):
                    err = str((res or {}).get("error") or "invalid reflection response")
                    result = {"ok": False, "skipped": True, "reason": "fcc_error", "error": err[:240]}
                else:
                    data = res.get("data") or {}
                    raw_lessons = data.get("lessons")
                    lessons: List[str] = []
                    if isinstance(raw_lessons, list):
                        for item in raw_lessons[:5]:
                            if isinstance(item, dict):
                                txt = str(item.get("lesson") or item.get("text") or "")
                            else:
                                txt = str(item)
                            txt = txt.strip()[:300]
                            if txt and txt not in lessons:
                                lessons.append(txt)
                    raw_sugg = data.get("suggestions")
                    bounded_sugg: Dict[str, float] = {}
                    clamped: List[Dict[str, Any]] = []
                    if isinstance(raw_sugg, dict):
                        for key in GENOME_KEYS:
                            if key not in raw_sugg:
                                continue
                            val = raw_sugg.get(key)
                            if isinstance(val, bool) or not isinstance(val, (int, float)):
                                continue
                            f = float(val)
                            if f != f:
                                continue
                            lo, hi = GENOME_BOUNDS[key]
                            hi2 = _upper_bound(key, self.hard_max_risk_pct)
                            b = bound_genome({key: f}, base=active, hard_max_risk_pct=self.hard_max_risk_pct)
                            bounded_sugg[key] = b[key]
                            if abs(b[key] - f) > 1e-9:
                                clamped.append({"key": key, "requested": f, "bounded": b[key], "bounds": [lo, hi2]})
                    ts = _iso(now)
                    lesson_rows = [{"lesson": l, "ts": ts, "source": "evolution", "generation": int(self.state.get("generation") or 0)}
                                   for l in lessons]
                    if self.memory is not None and hasattr(self.memory, "add_evolution_lessons") and lesson_rows:
                        try:
                            self.memory.add_evolution_lessons(lesson_rows)
                        except Exception:  # noqa: BLE001
                            pass
                    with self._lock:
                        if lesson_rows:
                            existing = list(self.state.get("lessons") or [])
                            existing.extend(lesson_rows)
                            self.state["lessons"] = existing[-self.lessons_limit:]
                        if bounded_sugg:
                            # Suggestions are only candidates; evaluator decides promotion.
                            self.state["pending_suggestions"] = {**bounded_sugg}
                        self.state["last_reflection"] = {
                            "ts": ts, "ok": True, "model": res.get("model_used") or "",
                            "lessons": lessons, "suggestions_requested": raw_sugg if isinstance(raw_sugg, dict) else {},
                            "suggestions_bounded": bounded_sugg, "clamped": clamped,
                            "summary_vi": str(data.get("summary_vi") or "")[:400],
                        }
                        self.state["last_reflection_ts"] = now
                        self.state["last_reflection_outcomes_count"] = len(samples)
                    row = {
                        "kind": "reflection", "generation": int(self.state.get("generation") or 0),
                        "ok": True, "reason": "lessons_saved" if (lessons or bounded_sugg) else "empty_reflection",
                        "lessons": lessons, "suggestions_requested": raw_sugg if isinstance(raw_sugg, dict) else {},
                        "suggestions_bounded": bounded_sugg, "clamped": clamped,
                        "model": res.get("model_used") or "", "params_before": active, "params_after": active,
                        "n": len(samples), "score_before": None, "score_after": None,
                        "summary_vi": str(data.get("summary_vi") or "")[:400],
                    }
                    self._append_history(row)
                    self._save()
                    result = {"ok": True, "lessons": lessons, "suggestions_bounded": bounded_sugg,
                              "clamped": clamped, "model": res.get("model_used") or "",
                              "generation": int(self.state.get("generation") or 0),
                              "note": "suggestions are candidates only; promotion governed by evaluator + min samples"}
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "skipped": True, "reason": "exception",
                      "error": f"{type(exc).__name__}: {exc}"[:240]}
        if not result.get("ok"):
            # record failed reflection lightly without spamming lessons
            with self._lock:
                self.state["last_reflection"] = {
                    "ts": _iso(now), "ok": False, "reason": result.get("reason"),
                    "error": result.get("error"), "model": "",
                }
                self.state["last_reflection_ts"] = now
                self.state["last_reflection_outcomes_count"] = len(samples)
            self._append_history({
                "kind": "reflection", "generation": int(self.state.get("generation") or 0),
                "ok": False, "reason": result.get("reason") or "failed",
                "error": result.get("error"), "lessons": [], "suggestions_bounded": {},
                "n": len(samples), "params_before": active, "params_after": active,
                "score_before": None, "score_after": None,
            })
            self._save()
        return result

    def reflect_async(self, now: Optional[float] = None, force: bool = False) -> bool:
        """Schedule reflection in a background thread (no-op if one is already running)."""
        with self._lock:
            if self._reflection_running:
                return False
            self._reflection_running = True
        def _job() -> None:
            try:
                self.reflect_once(now=now, force=force)
            except Exception:  # noqa: BLE001
                pass
            finally:
                with self._lock:
                    self._reflection_running = False
        try:
            self._executor.submit(_job)
            return True
        except RuntimeError:
            with self._lock:
                self._reflection_running = False
            return False

    # --------------------------------------------------------------- scheduler
    def tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        """Autonomous server-side scheduling (timer + outcome counter)."""
        now = self.clock() if now is None else float(now)
        out: Dict[str, Any] = {"enabled": bool(self.enabled), "cycle_ran": False,
                               "reflection_scheduled": False}
        if not self.enabled:
            return out
        try:
            samples = collect_samples(self.memory)
        except Exception:  # noqa: BLE001
            samples = []
        n_out = len(samples)
        last_cycle_ts = _f(self.state.get("last_cycle_ts"), now)
        last_cycle_n = int(_f(self.state.get("last_cycle_outcomes_count"), 0))
        last_refl_ts = _f(self.state.get("last_reflection_ts"), now)
        last_refl_n = int(_f(self.state.get("last_reflection_outcomes_count"), 0))
        want_cycle = ((now - last_cycle_ts) >= self.cycle_interval_sec
                      or (n_out - last_cycle_n) >= self.cycle_every_outcomes and n_out > 0)
        if want_cycle and n_out >= self.min_samples:
            try:
                res = self.run_cycle(now=now, samples=samples)
                out["cycle_ran"] = True
                out["cycle"] = {k: res.get(k) for k in ("generation", "promoted", "reason", "n", "score_before", "score_after")}
            except Exception as exc:  # noqa: BLE001
                out["cycle_error"] = f"{type(exc).__name__}: {exc}"[:200]
        want_refl = ((n_out - last_refl_n) >= self.reflection_every_outcomes and n_out > 0) or (
            (now - last_refl_ts) >= self.reflection_interval_sec)
        if want_refl and not self._reflection_running:
            out["reflection_scheduled"] = self.reflect_async(now=now)
        return out

    def shutdown(self) -> None:
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass
