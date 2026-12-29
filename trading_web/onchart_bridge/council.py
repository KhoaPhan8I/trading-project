"""AGI Council: multi-agent investment committee with debate/vote + risk veto.

Agents (all grounded on the EA snapshot, no lookahead):
  1. structure  — Trend / Structure Analyst       (skill: market-structure)
  2. momentum   — Momentum / Volatility Analyst   (skill: momentum-volatility)
  3. context    — Context / News-Sentiment Analyst (skill: context-sentiment)
  4. execution  — Execution Trader / Judge        (skill: execution-trader)
  5. risk       — Risk Manager with veto          (skill: risk-manager; deterministic + optional LLM)

If FCC is offline or every model fails the council abstains and returns WAIT.
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from . import indicators, risk, schema
try:
    from .. import quant_gold
except Exception:  # noqa: BLE001
    quant_gold = None  # type: ignore[assignment]

ANALYSTS = [
    {"role": "structure", "title": "Xu hướng / Cấu trúc", "skill": "market-structure"},
    {"role": "momentum", "title": "Động lượng / Biến động", "skill": "momentum-volatility"},
    {"role": "context", "title": "Bối cảnh / Tin tức", "skill": "context-sentiment"},
]


def _f(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        return x if x == x else default
    except (TypeError, ValueError):
        return default


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_context_text(snapshot: Dict[str, Any], features: Dict[str, Any],
                       lessons: List[Dict[str, Any]], rcfg: Dict[str, Any],
                       evolution_lessons: Optional[List[Dict[str, Any]]] = None,
                       quant: Optional[Dict[str, Any]] = None) -> str:
    """Grounded plain-text context shared by every council agent."""
    market = snapshot.get("market") or {}
    acct = snapshot.get("account") or {}
    risk_state = snapshot.get("risk") or {}
    positions = snapshot.get("positions") or []
    news = str(snapshot.get("news") or "").strip() or "(không có tin tức được cung cấp)"
    last_bar = features.get("last_bar") or {}
    lines = [
        f"SYMBOL={snapshot.get('symbol')} TIMEFRAME={snapshot.get('timeframe')} "
        f"MODE={snapshot.get('mode', 'PAPER')} NOW_UTC={_now_iso()}",
        f"MARKET: bid={_f(market.get('bid'))} ask={_f(market.get('ask'))} "
        f"spread_points={_f(market.get('spread_points'))} point={_f(market.get('point'), 0.01)}",
        f"LAST_CLOSED_BAR: o={last_bar.get('o')} h={last_bar.get('h')} l={last_bar.get('l')} c={last_bar.get('c')}",
        f"FEATURES: {indicators.features_for_prompt(features)}",
        f"ACCOUNT: equity={_f(acct.get('equity'))} balance={_f(acct.get('balance'))} "
        f"free_margin={_f(acct.get('margin_free'))} currency={acct.get('currency', '')} "
        f"leverage={acct.get('leverage', '')}",
        f"RISK_STATE: daily_loss_pct={_f(risk_state.get('daily_loss_pct')):.2f} "
        f"open_positions={int(_f(risk_state.get('open_positions')))} "
        f"trades_today={int(_f(risk_state.get('trades_today')))} "
        f"daily_loss_stop_pct={_f(rcfg.get('daily_loss_stop_pct'), 3.0)}",
        f"RISK_CAPS: max_risk_pct={_f(rcfg.get('max_risk_pct'), 0.5)} "
        f"hard_max_risk_pct={_f(rcfg.get('hard_max_risk_pct'), 1.0)} "
        f"max_positions={int(_f(rcfg.get('max_positions'), 2))} "
        f"max_spread_points={_f(rcfg.get('max_spread_points'), 60)} "
        f"min_confidence={_f(rcfg.get('min_confidence'), 0.55)} "
        f"max_uncertainty={_f(rcfg.get('max_uncertainty'), 0.6)} "
        f"min_rr={_f(rcfg.get('min_rr'), 1.5)} "
        f"sl_atr_range={_f(rcfg.get('min_sl_atr'), 1.0)}..{_f(rcfg.get('max_sl_atr'), 3.5)}",
        f"OPEN_POSITIONS: {json.dumps(positions[:5], ensure_ascii=False)}",
        f"NEWS: {news[:400]}",
    ]
    if quant and quant_gold is not None:
        qline = quant_gold.format_quant_context(quant)
        if qline:
            lines.append(qline)
        if quant.get("chop_blocked"):
            lines.append("CHOP_GUARD: ADX < 18 (RANGE nhiễu) — ưu tiên WAIT trừ khi đảo chiều cực đoan confidence >= 0.75.")
    if lessons:
        lines.append("MEMORY_LESSONS (bài học từ lệnh đã đóng, không nhìn trước):")
        for l in lessons:
            lines.append(
                f"  - sim={l.get('similarity')} {l.get('symbol')} {l.get('side')} "
                f"{l.get('outcome')} {_f(l.get('pnl_r')):+.2f}R cause={str(l.get('exit_reason'))[:40]} "
                f"lesson={str(l.get('lesson'))[:160]}"
            )
    else:
        lines.append("MEMORY_LESSONS: (chưa có bài học quá khứ)")
    if evolution_lessons:
        lines.append("EVOLUTION_LESSONS (bài học tự tiến hóa từ FCC reflection):")
        for l in evolution_lessons[:6]:
            txt = l.get("lesson") if isinstance(l, dict) else str(l)
            if txt:
                lines.append(f"  - {str(txt)[:300]}")
    return "\n".join(lines)


def _normalize_snapshot(snapshot: Dict[str, Any], memory: Any, rcfg: Dict[str, Any], now: float) -> Dict[str, Any]:
    """Return a shallow copy with canonical market/risk blocks filled in."""
    snap = dict(snapshot or {})
    market = dict(snap.get("market") or {})
    if "bid" not in market and "bid" in snap:
        market["bid"] = snap.get("bid")
    if "ask" not in market and "ask" in snap:
        market["ask"] = snap.get("ask")
    if "spread_points" not in market and "spread_points" in snap:
        market["spread_points"] = snap.get("spread_points")
    market.setdefault("point", snap.get("point", 0.01))
    market.setdefault("digits", snap.get("digits", 2))
    snap["market"] = market

    acct = dict(snap.get("account") or {})
    equity = _f(acct.get("equity"), _f(acct.get("balance")))
    risk_state = dict(snap.get("risk") or {})
    day = {}
    if memory is not None:
        day = memory.update_day_state(str(snap.get("symbol") or ""), equity, now)
    risk_state["daily_loss_pct"] = max(_f(risk_state.get("daily_loss_pct")), _f(day.get("daily_loss_pct")))
    positions = snap.get("positions") if isinstance(snap.get("positions"), list) else []
    if "open_positions" not in risk_state:
        risk_state["open_positions"] = len(positions)
    if "spread_points" not in risk_state:
        risk_state["spread_points"] = _f(market.get("spread_points"))
    snap["risk"] = risk_state
    snap["_day"] = day
    return snap


def _votes_from_results(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    bull = bear = neutral = 0.0
    bc = ec = nc = 0
    for r in results:
        if not r.get("ok"):
            continue
        w = max(0.0, min(1.0, _f(r.get("confidence"))))
        stance = r.get("stance")
        if stance == "BULL":
            bull += w
            bc += 1
        elif stance == "BEAR":
            bear += w
            ec += 1
        else:
            neutral += w
            nc += 1
    total = bull + bear + neutral
    if total > 0:
        bull, bear, neutral = bull / total, bear / total, neutral / total
    return {
        "bull": round(bull, 4), "bear": round(bear, 4), "neutral": round(neutral, 4),
        "bull_count": bc, "bear_count": ec, "neutral_count": nc,
    }


def _run_analyst(client: Any, skills: Any, analyst: Dict[str, Any], context_text: str,
                 models: List[str], timeout: float, max_tokens: int = 1600) -> Dict[str, Any]:
    role = analyst["role"]
    base = {
        "role": role, "title": analyst["title"], "stance": "NEUTRAL",
        "confidence": 0.0, "uncertainty": 1.0,
        "rationale": "Không có phản hồi từ agent.", "key_factors": [],
        "model": "", "latency_ms": 0, "ok": False, "error": None, "attempts": [],
    }
    try:
        system = skills.body(analyst["skill"]) + (
            "\n\nQUY TẮC HỆ THỐNG: Trả lời DUY NHẤT một đối tượng JSON hợp lệ "
            "(stance, confidence, uncertainty, rationale, key_factors). Không markdown, không văn bản ngoài JSON."
        )
        res = client.complete_json(models, system, context_text, max_tokens=max_tokens, timeout=max(3.0, timeout))
        base["latency_ms"] = res.get("latency_ms", 0)
        base["attempts"] = res.get("attempts", [])
        if not res.get("ok"):
            base["error"] = str(res.get("error"))[:200]
            base["rationale"] = "Agent không phản hồi (FCC/model lỗi)."
            return base
        parsed = schema.validate_analyst(res.get("data"))
        base.update(parsed)
        base["model"] = res.get("model_used", "")
        base["ok"] = True
        return base
    except Exception as exc:  # noqa: BLE001
        base["error"] = f"{type(exc).__name__}: {exc}"[:200]
        base["rationale"] = "Agent lỗi phân tích."
        return base


def _fallback_diag(error_type: Optional[str], message: Optional[str],
                   http_status: Optional[int] = None,
                   raw_reply: Optional[str] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "error_type": str(error_type or "FCCError")[:80],
        "message": str(message or "")[:300],
        "http_status": http_status,
    }
    if raw_reply:
        out["raw_reply"] = str(raw_reply)[:500]
    return out


def _diag_from_err(err: Optional[str]) -> Dict[str, Any]:
    """Derive bounded diagnostics from a mocked/legacy error string."""
    text = str(err or "")
    error_type = "FCCError"
    http_status = None
    msg = text
    m = re.search(r"\bHTTP\s+(\d{3})\b", text)
    if m:
        error_type = "HTTPError"
        http_status = int(m.group(1))
        after = text[m.end():].lstrip(" :")
        msg = after or f"HTTP {http_status}"
    else:
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception))", text)
        if m:
            error_type = m.group(1)
            if error_type == "URLError" and re.search(r"timed?\s*out", text, re.I):
                error_type = "TimeoutError"
    return _fallback_diag(error_type, msg, http_status=http_status)


def _attempt_diag(attempts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pick the most informative failed attempt, keeping only safe fields."""
    entries = [at for at in (attempts or [])
               if isinstance(at, dict) and not at.get("ok", False)
               and (at.get("error") or at.get("error_message"))]
    # circuit_open is a follower artifact; prefer real error attempts (first failure wins ties)
    real = [at for at in entries if str(at.get("error") or "") != "circuit_open"]
    chosen = (real or entries)[0] if (real or entries) else None
    if chosen is None:
        return _fallback_diag("FCCError", "")
    msg = chosen.get("error_message") if chosen.get("error_message") is not None else chosen.get("error")
    return _fallback_diag(
        chosen.get("error_type") or _diag_from_err(chosen.get("error")).get("error_type"),
        msg,
        http_status=chosen.get("http_status"),
        raw_reply=chosen.get("raw_reply_excerpt") or chosen.get("raw_reply"),
    )


def _fallback_wait(symbol: str, tf: str, reason: str, features: Dict[str, Any],
                   health: Dict[str, Any], t0: float, now_fn: Any,
                   council: Optional[List[Dict[str, Any]]] = None,
                   votes: Optional[Dict[str, Any]] = None,
                   fcc_degraded: bool = True, fcc_error: Optional[str] = None,
                   fallback_diag: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    votes = votes or {"bull": 0.0, "bear": 0.0, "neutral": 0.0, "bull_count": 0, "bear_count": 0, "neutral_count": 0}
    return {
        "schema_version": schema.SCHEMA_VERSION,
        "id": schema.new_decision_id(),
        "symbol": symbol,
        "timeframe": tf,
        "created_at": _now_iso(),
        "action": "WAIT",
        "side": "NONE",
        "entry": 0.0, "sl": 0.0, "tp": 0.0, "lot": 0.0, "risk_pct": 0.0,
        "confidence": 0.0, "uncertainty": 1.0, "abstain": True,
        # No model answer backs this verdict: the loop reports it as an agent error, not as a council WAIT.
        "fallback": True,
        "regime": features.get("trend", "UNCERTAIN") if features.get("ready") else "UNCERTAIN",
        "votes": votes,
        "council": council or [],
        "risk": {
            "approved": False, "veto": True, "veto_reasons": [reason],
            "checks": [], "caps_applied": [], "risk_pct": 0.0, "lot": 0.0, "rr": 0.0,
            "risk_amount": 0.0, "effective_risk_pct": 0.0,
            "llm_veto": False, "llm_reasons": [], "llm_notes": "",
        },
        "rationale": reason,
        "summary_vi": f"WAIT — {reason}",
        "latency_ms": int((now_fn() - t0) * 1000),
        "fcc": {
            "healthy": bool(health.get("healthy")),
            "model_used": "",
            "latency_ms": int(health.get("latency_ms", 0) or 0),
            "degraded": fcc_degraded,
            "error": fcc_error or health.get("error"),
            "attempts": [],
            "fallback_diag": fallback_diag,
        },
    }


def _quant_proposal(quant: Dict[str, Any], rcfg: Dict[str, Any]) -> Dict[str, Any]:
    return schema.validate_judge({
        "action": quant["action"],
        "side": quant["side"],
        "regime": quant["regime"],
        "confidence": quant["confidence"],
        "uncertainty": quant["uncertainty"],
        "abstain": False,
        "entry": quant["entry"],
        "sl": quant["sl"],
        "tp": quant["tp"],
        "risk_pct": _f(rcfg.get("max_risk_pct"), 0.5),
        "rationale": quant["rationale"],
    })


def _select_non_tripped_models(client: Any, models: List[str], limit: int = 2) -> List[str]:
    seen = set()
    out: List[str] = []
    is_tripped = getattr(client, "_is_tripped", None)
    for m in models or []:
        if not m or m in seen:
            continue
        seen.add(m)
        if callable(is_tripped):
            try:
                if is_tripped(m):
                    continue
            except Exception:  # noqa: BLE001
                pass
        out.append(m)
        if len(out) >= limit:
            break
    return out


def _non_fallback_quant_wait(
    symbol: str, tf: str, snapshot: Dict[str, Any], quant: Dict[str, Any],
    features: Dict[str, Any], health: Dict[str, Any], t0: float, now_fn: Any,
    source: str, memory: Any = None, model_used: str = "quant_gold_engine_v1",
    council: Optional[List[Dict[str, Any]]] = None,
    votes: Optional[Dict[str, Any]] = None,
    fcc_degraded: bool = False, fcc_error: Optional[str] = None,
    attempts: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    q_regime = quant.get("regime") if quant.get("regime") in schema.REGIMES else None
    regime = q_regime or (features.get("trend") if features.get("trend") in schema.REGIMES else "UNCERTAIN")
    v_votes = dict(votes) if votes else dict(quant.get("votes") or {
        "bull": 0.0, "bear": 0.0, "neutral": 1.0,
        "bull_count": 0, "bear_count": 0, "neutral_count": 3,
    })
    verdict: Dict[str, Any] = {
        "schema_version": schema.SCHEMA_VERSION,
        "id": schema.new_decision_id(),
        "symbol": symbol,
        "timeframe": tf,
        "created_at": _now_iso(),
        "bar_time": snapshot.get("bar_time", 0),
        "mode": str(snapshot.get("mode", "PAPER")),
        "source": source,
        "action": "WAIT",
        "side": "NONE",
        "entry": 0.0, "sl": 0.0, "tp": 0.0, "lot": 0.0, "risk_pct": 0.0,
        "confidence": round(_f(quant.get("confidence"), 0.0), 4),
        "uncertainty": round(_f(quant.get("uncertainty"), 1.0), 4),
        "abstain": True,
        "fallback": False,
        "regime": regime,
        "votes": v_votes,
        "council": council or [],
        "risk": {
            "approved": False, "veto": False, "veto_reasons": [],
            "checks": [], "caps_applied": [], "risk_pct": 0.0, "lot": 0.0, "rr": 0.0,
            "risk_amount": 0.0, "effective_risk_pct": 0.0,
            "llm_veto": False, "llm_reasons": [], "llm_notes": "",
        },
        "rationale": str(quant.get("rationale") or "Quant WAIT — chưa có setup đủ mạnh.")[:500],
        "latency_ms": int((now_fn() - t0) * 1000),
        "fcc": {
            "healthy": bool(health.get("healthy")),
            "model_used": model_used,
            "latency_ms": int((now_fn() - t0) * 1000),
            "degraded": bool(fcc_degraded),
            "error": fcc_error,
            "attempts": list(attempts or [])[-12:],
        },
    }
    verdict["summary_vi"] = build_summary_vi(verdict)
    schema.validate_verdict(verdict)
    if memory is not None:
        memory.record_decision(verdict)
        memory.record_event("info", f"QUANT {symbol} {tf}: {verdict['summary_vi']}", symbol)
    return verdict


def run_council(
    snapshot: Dict[str, Any],
    cfg: Dict[str, Any],
    client: Any,
    skills: Any,
    memory: Any,
    now_fn: Any = time.time,
) -> Dict[str, Any]:
    t0 = now_fn()
    budget = float(cfg.get("council_budget_sec", 60.0))
    req_timeout = float(cfg.get("fcc_request_timeout_sec", 20.0))
    council_max_tokens = max(1600, int(_f(cfg.get("fcc_max_tokens"), 1600) or 1600))
    council_cfg = cfg.get("council") or {}
    council_mode = str(council_cfg.get("mode") or "classic").strip().lower()
    quant_fallback_enabled = bool(council_cfg.get("quant_fallback_enabled", False))
    rcfg = cfg.get("risk", {})
    models_cfg = cfg.get("models", {})
    symbol = str(snapshot.get("symbol") or "UNKNOWN")
    tf = str(snapshot.get("timeframe") or "M5")
    point = _f(snapshot.get("point"), _f((snapshot.get("market") or {}).get("point"), 0.01)) or 0.01
    digits = int(_f(snapshot.get("digits"), _f((snapshot.get("market") or {}).get("digits"), 2)))

    features = indicators.compute_features(snapshot.get("bars"), point, digits)
    snap = _normalize_snapshot(snapshot, memory, rcfg, now_fn())
    quant: Dict[str, Any] = {}
    if quant_gold is not None:
        try:
            quant = quant_gold.evaluate_quant_gold(snap, features, rcfg)
        except Exception:  # noqa: BLE001
            quant = {}

    analyst_models = list(models_cfg.get("analyst", []))
    judge_models = list(models_cfg.get("judge", []))
    risk_models = list(models_cfg.get("risk", []))

    council: List[Dict[str, Any]] = []
    attempts_all: List[Dict[str, Any]] = []
    votes: Dict[str, Any] = {"bull": 0.0, "bear": 0.0, "neutral": 0.0,
                             "bull_count": 0, "bear_count": 0, "neutral_count": 0}
    used_quant_fallback = False
    proposal: Optional[Dict[str, Any]] = None
    judge_error: Optional[str] = None
    judge_diag: Optional[Dict[str, Any]] = None
    verdict_source = "council"

    # ---------------- Fast path: quant_hybrid ----------------
    if council_mode == "quant_hybrid":
        if not quant.get("qualified"):
            return _non_fallback_quant_wait(
                symbol, tf, snap, quant, features,
                {"healthy": True, "latency_ms": 0, "error": None},
                t0, now_fn, source="quant_hybrid", memory=memory,
                model_used="quant_gold_engine_v1", fcc_degraded=False,
            )

        health = client.health()
        fcc_meta = {
            "healthy": bool(health.get("healthy")),
            "model_used": "",
            "latency_ms": int(health.get("latency_ms", 0) or 0),
            "degraded": False,
            "error": health.get("error"),
            "attempts": [],
        }
        votes = dict(quant.get("votes") or votes)
        judge_candidates = _select_non_tripped_models(client, judge_models, limit=2)
        if health.get("healthy") and judge_candidates:
            lessons = memory.recall(symbol, "", features.get("trend", ""), k=cfg.get("memory", {}).get("recall_k", 4)) if memory else []
            evo_lessons: List[Dict[str, Any]] = []
            if memory is not None and hasattr(memory, "evolution_lessons"):
                try:
                    evo_lessons = memory.evolution_lessons(6)
                except Exception:  # noqa: BLE001
                    evo_lessons = []
            context_text = build_context_text(snap, features, lessons, rcfg, evolution_lessons=evo_lessons, quant=quant)
            judge_user = (
                context_text
                + "\nQUANT_PROPOSAL: " + json.dumps({
                    "action": quant.get("action"), "side": quant.get("side"),
                    "regime": quant.get("regime"), "entry": quant.get("entry"),
                    "sl": quant.get("sl"), "tp": quant.get("tp"), "rr": quant.get("rr"),
                    "confidence": quant.get("confidence"), "uncertainty": quant.get("uncertainty"),
                    "factors": quant.get("factors", []),
                }, ensure_ascii=False)
                + "\nHãy xác nhận hoặc từ chối (WAIT) đề xuất định lượng này và trả về DUY NHẤT JSON quyết định theo schema Execution Trader."
            )
            judge_system = skills.body("execution-trader") + "\n\n---\n" + skills.body("risk-manager") + (
                "\n\nQUY TẮC HỆ THỐNG: Trả lời DUY NHẤT một đối tượng JSON hợp lệ theo schema của Execution Trader. "
                "Không markdown, không văn bản ngoài JSON."
            )
            try:
                jres = client.complete_json(
                    judge_candidates, judge_system, judge_user,
                    max_tokens=council_max_tokens,
                    timeout=min(10.0, max(3.0, req_timeout)),
                )
                for at in jres.get("attempts", []):
                    attempts_all.append({"stage": "execution", **at})
                if jres.get("ok"):
                    proposal = schema.validate_judge(jres.get("data"))
                    fcc_meta["model_used"] = jres.get("model_used", "")
                    verdict_source = "quant_hybrid"
                else:
                    judge_error = str(jres.get("error"))[:200]
                    judge_diag = _attempt_diag(jres.get("attempts") or []) if jres.get("attempts") else _diag_from_err(judge_error)
            except Exception as exc:  # noqa: BLE001
                judge_error = f"{type(exc).__name__}: {exc}"[:200]
                judge_diag = _diag_from_err(judge_error)
        elif not health.get("healthy"):
            judge_error = str(health.get("error") or "FCC OFFLINE")[:200]
            judge_diag = _diag_from_err(judge_error)
        else:
            judge_error = "all_judge_models_in_cooldown"
            judge_diag = _fallback_diag("CircuitOpen", judge_error)

        if proposal is None:
            if quant_fallback_enabled:
                used_quant_fallback = True
                proposal = _quant_proposal(quant, rcfg)
                fcc_meta["model_used"] = "quant_gold_engine_v1"
                fcc_meta["degraded"] = True
                fcc_meta["error"] = judge_error or "judge_unavailable"
                verdict_source = "quant_fallback"
            else:
                if judge_diag is None:
                    judge_diag = _diag_from_err(judge_error or "Execution Trader không phản hồi hợp lệ")
                verdict = _fallback_wait(
                    symbol, tf, "Execution Trader không phản hồi hợp lệ — fallback WAIT",
                    features, health, t0, now_fn, council=council, votes=votes,
                    fcc_error=judge_error, fallback_diag=judge_diag,
                )
                verdict["fcc"]["attempts"] = attempts_all[-12:]
                if memory is not None:
                    memory.record_decision(verdict)
                    memory.record_event("warn", f"Execution Trader lỗi ({judge_error or 'unknown'}) — WAIT {symbol} {tf}", symbol)
                return verdict
        proposal["votes"] = votes
    else:
        # ---------------- Classic multi-agent council ----------------
        health = client.health()
        fcc_meta = {
            "healthy": bool(health.get("healthy")),
            "model_used": "",
            "latency_ms": int(health.get("latency_ms", 0) or 0),
            "degraded": False,
            "error": health.get("error"),
            "attempts": [],
        }

        if not health.get("healthy"):
            offline_err = str(health.get("error") or "FCC OFFLINE")
            if quant_fallback_enabled and quant.get("qualified"):
                used_quant_fallback = True
                votes = dict(quant.get("votes") or votes)
                proposal = _quant_proposal(quant, rcfg)
                fcc_meta["model_used"] = "quant_gold_engine_v1"
                fcc_meta["degraded"] = True
                fcc_meta["error"] = offline_err[:200]
                verdict_source = "quant_fallback"
            elif quant_fallback_enabled and quant.get("ready"):
                return _non_fallback_quant_wait(
                    symbol, tf, snap, quant, features, health, t0, now_fn,
                    source="quant_fallback", memory=memory,
                    model_used="quant_gold_engine_v1", fcc_degraded=True,
                    fcc_error=offline_err[:200],
                )
            else:
                offline_diag = _diag_from_err(offline_err)
                if offline_err.lower().startswith("urlerror:") and "timed out" in offline_err.lower():
                    offline_diag = _fallback_diag("TimeoutError", offline_err)
                verdict = _fallback_wait(symbol, tf, "FCC OFFLINE — fallback WAIT (không có não AGI)", features, health, t0, now_fn,
                                         fallback_diag=offline_diag)
                if memory is not None:
                    memory.record_decision(verdict)
                    memory.record_event("error", f"FCC OFFLINE — chu kỳ {symbol} {tf} fallback WAIT", symbol)
                return verdict

        if not used_quant_fallback:
            lessons = memory.recall(symbol, "", features.get("trend", ""), k=cfg.get("memory", {}).get("recall_k", 4)) if memory else []
            evo_lessons = []
            if memory is not None and hasattr(memory, "evolution_lessons"):
                try:
                    evo_lessons = memory.evolution_lessons(6)
                except Exception:  # noqa: BLE001
                    evo_lessons = []
            context_text = build_context_text(snap, features, lessons, rcfg, evolution_lessons=evo_lessons, quant=quant)

            remaining = max(4.0, budget - (now_fn() - t0) - 10.0)
            analyst_timeout = min(req_timeout, remaining)

            if analyst_models:
                with ThreadPoolExecutor(max_workers=len(ANALYSTS)) as pool:
                    futures = []
                    for _idx, _a in enumerate(ANALYSTS):
                        # trading_web patch: rotate the model preference per analyst so 3 parallel
                        # analysts do not hammer the same upstream model simultaneously.
                        _rot = analyst_models[_idx % len(analyst_models):] + analyst_models[: _idx % len(analyst_models)]
                        futures.append(pool.submit(_run_analyst, client, skills, _a, context_text, _rot, analyst_timeout,
                                                   council_max_tokens))
                    for fut in futures:
                        try:
                            council.append(fut.result())
                        except Exception as exc:  # noqa: BLE001
                            council.append({"role": "unknown", "title": "Agent", "stance": "NEUTRAL", "confidence": 0.0,
                                            "uncertainty": 1.0, "rationale": f"Agent lỗi: {exc}"[:180], "key_factors": [],
                                            "model": "", "latency_ms": 0, "ok": False, "error": str(exc)[:200], "attempts": []})
            else:
                for a in ANALYSTS:
                    council.append({"role": a["role"], "title": a["title"], "stance": "NEUTRAL", "confidence": 0.0,
                                    "uncertainty": 1.0, "rationale": "Chưa cấu hình model analyst.", "key_factors": [],
                                    "model": "", "latency_ms": 0, "ok": False, "error": "no analyst models", "attempts": []})

            votes = _votes_from_results(council)
            for c in council:
                for at in c.get("attempts", []):
                    attempts_all.append({"stage": c["role"], **at})

            if not any(c.get("ok") for c in council):
                all_err = "; ".join(str(c.get("error")) for c in council if c.get("error"))[:300]
                if quant_fallback_enabled and quant.get("qualified"):
                    used_quant_fallback = True
                    votes = dict(quant.get("votes") or votes)
                    proposal = _quant_proposal(quant, rcfg)
                    fcc_meta["model_used"] = "quant_gold_engine_v1"
                    fcc_meta["degraded"] = True
                    fcc_meta["error"] = all_err or "all_analysts_failed"
                    verdict_source = "quant_fallback"
                elif quant_fallback_enabled and quant.get("ready"):
                    return _non_fallback_quant_wait(
                        symbol, tf, snap, quant, features, health, t0, now_fn,
                        source="quant_fallback", memory=memory,
                        model_used="quant_gold_engine_v1", council=council, votes=votes,
                        fcc_degraded=True, fcc_error=all_err or "all_analysts_failed",
                        attempts=attempts_all,
                    )
                else:
                    all_attempts = list(attempts_all)
                    for c in council:
                        all_attempts.extend({"stage": c.get("role"), **(at if isinstance(at, dict) else {})}
                                            for at in c.get("attempts", []))
                    analyst_errors = [c for c in council if c.get("error")]
                    analyst_diag = (_attempt_diag(all_attempts) if all_attempts
                                    else _diag_from_err(all_err))
                    verdict = _fallback_wait(symbol, tf, "Toàn bộ analyst lỗi — fallback WAIT", features, health, t0, now_fn,
                                             council=council, votes=votes,
                                             fcc_error=all_err,
                                             fallback_diag=analyst_diag)
                    verdict["fcc"]["attempts"] = attempts_all[-12:]
                    if memory is not None:
                        memory.record_decision(verdict)
                        memory.record_event("error", f"Hội đồng lỗi toàn bộ — fallback WAIT {symbol} {tf}", symbol)
                    return verdict

            # ---------------- Execution Trader / Judge ----------------
            remaining = budget - (now_fn() - t0) - 6.0
            if not used_quant_fallback and judge_models and remaining > 3.0:
                try:
                    analyst_brief = [
                        {"role": c["role"], "stance": c.get("stance"), "confidence": c.get("confidence"),
                         "uncertainty": c.get("uncertainty"), "rationale": c.get("rationale")}
                        for c in council
                    ]
                    judge_user = (
                        context_text
                        + "\nCOUNCIL_VOTES: " + json.dumps(votes, ensure_ascii=False)
                        + "\nANALYST_OPINIONS: " + json.dumps(analyst_brief, ensure_ascii=False)
                        + "\nHãy tổng hợp và trả về JSON quyết định theo đúng schema."
                    )
                    judge_system = skills.body("execution-trader") + "\n\n---\n" + skills.body("risk-manager") + (
                        "\n\nQUY TẮC HỆ THỐNG: Trả lời DUY NHẤT một đối tượng JSON hợp lệ theo schema của Execution Trader. "
                        "Không markdown, không văn bản ngoài JSON."
                    )
                    jres = client.complete_json(judge_models, judge_system, judge_user, max_tokens=council_max_tokens,
                                                timeout=min(req_timeout, max(3.0, remaining)))
                    for at in jres.get("attempts", []):
                        attempts_all.append({"stage": "execution", **at})
                    if jres.get("ok"):
                        proposal = schema.validate_judge(jres.get("data"))
                        fcc_meta["model_used"] = jres.get("model_used", "")
                    else:
                        judge_error = str(jres.get("error"))[:200]
                        judge_diag = _attempt_diag(jres.get("attempts") or []) if jres.get("attempts") else _diag_from_err(judge_error)
                except Exception as exc:  # noqa: BLE001
                    judge_error = f"{type(exc).__name__}: {exc}"[:200]
                    judge_diag = _diag_from_err(judge_error)

            if proposal is None:
                if quant_fallback_enabled and quant.get("qualified"):
                    used_quant_fallback = True
                    if votes.get("bull", 0.0) == 0.0 and votes.get("bear", 0.0) == 0.0:
                        votes = dict(quant.get("votes") or votes)
                    proposal = _quant_proposal(quant, rcfg)
                    fcc_meta["model_used"] = "quant_gold_engine_v1"
                    fcc_meta["degraded"] = True
                    fcc_meta["error"] = judge_error or "judge_failed"
                    verdict_source = "quant_fallback"
                elif quant_fallback_enabled and quant.get("ready"):
                    return _non_fallback_quant_wait(
                        symbol, tf, snap, quant, features, health, t0, now_fn,
                        source="quant_fallback", memory=memory,
                        model_used="quant_gold_engine_v1", council=council, votes=votes,
                        fcc_degraded=True, fcc_error=judge_error or "judge_failed",
                        attempts=attempts_all,
                    )
                else:
                    if judge_diag is None:
                        judge_diag = _diag_from_err(judge_error or "Execution Trader không phản hồi hợp lệ")
                    verdict = _fallback_wait(symbol, tf, "Execution Trader không phản hồi hợp lệ — fallback WAIT",
                                             features, health, t0, now_fn, council=council, votes=votes,
                                             fcc_error=judge_error, fallback_diag=judge_diag)
                    verdict["fcc"]["attempts"] = attempts_all[-12:]
                    if memory is not None:
                        memory.record_decision(verdict)
                        memory.record_event("warn", f"Execution Trader lỗi ({judge_error or 'unknown'}) — WAIT {symbol} {tf}", symbol)
                    return verdict

        proposal["votes"] = votes
        if not fcc_meta["model_used"]:
            fcc_meta["model_used"] = council[0].get("model", "") if council else ""

    # ---------------- Risk Manager: deterministic hard caps ----------------
    risk_report = risk.evaluate_risk(proposal, snap, features, rcfg, votes=votes)

    # optional LLM risk review (can only ADD a veto) — skipped in quant_hybrid fast mode
    remaining = budget - (now_fn() - t0)
    if council_mode != "quant_hybrid" and not used_quant_fallback and risk_models and remaining > 8.0 and not risk_report.get("veto"):
        try:
            risk_user = (
                context_text
                + "\nEXECUTION_PROPOSAL: " + json.dumps({
                    "action": proposal.get("action"), "side": proposal.get("side"),
                    "entry": proposal.get("entry"), "sl": proposal.get("sl"), "tp": proposal.get("tp"),
                    "risk_pct": proposal.get("risk_pct"), "lot": proposal.get("lot"),
                    "confidence": proposal.get("confidence"), "uncertainty": proposal.get("uncertainty"),
                    "rationale": proposal.get("rationale"), "regime": proposal.get("regime"),
                }, ensure_ascii=False)
                + "\nDETERMINISTIC_RISK_CHECKS: " + json.dumps(risk_report.get("checks", []), ensure_ascii=False)
                + "\nCOUNCIL_VOTES: " + json.dumps(votes, ensure_ascii=False)
                + "\nHãy trả về JSON đánh giá rủi ro theo đúng schema Risk Manager (veto, reasons, notes)."
            )
            risk_system = skills.body("risk-manager") + (
                "\n\nQUY TẮC HỆ THỐNG: Trả lời DUY NHẤT JSON hợp lệ (veto, reasons, notes). Không markdown."
            )
            rres = client.complete_json(risk_models, risk_system, risk_user, max_tokens=council_max_tokens,
                                        timeout=min(req_timeout, max(3.0, remaining - 2.0)))
            for at in rres.get("attempts", []):
                attempts_all.append({"stage": "risk", **at})
            if rres.get("ok"):
                review = schema.validate_risk_llm(rres.get("data"))
                risk.apply_llm_risk_review(risk_report, proposal, review)
        except Exception as exc:  # noqa: BLE001
            attempts_all.append({"stage": "risk", "ok": False, "error": str(exc)[:160]})

    # ---------------- Assemble verdict ----------------
    action = proposal["action"]
    side = proposal["side"] if action in ("BUY", "SELL") else ("NONE" if action == "WAIT" else proposal.get("side", "NONE"))
    if action not in ("BUY", "SELL") and side not in schema.SIDES:
        side = "NONE"
    confidence = round(_f(proposal.get("confidence")), 4)
    uncertainty = round(_f(proposal.get("uncertainty")), 4)
    abstain = bool(proposal.get("abstain", False)) or action == "WAIT"
    rationale = str(proposal.get("rationale", "") or "").strip()
    if risk_report.get("veto"):
        veto_txt = "; ".join(risk_report.get("veto_reasons", [])[:3])
        rationale = (rationale + " | RISK VETO: " + veto_txt).strip(" |")[:500]
        abstain = True

    regime = proposal.get("regime") if proposal.get("regime") in schema.REGIMES else "UNCERTAIN"
    if regime == "UNCERTAIN" and features.get("trend") in ("TREND_UP", "TREND_DOWN", "RANGE", "VOLATILE"):
        regime = features["trend"]

    any_agent_failed = any(not c.get("ok") for c in council) or bool(judge_error) or used_quant_fallback
    fcc_meta["degraded"] = any_agent_failed
    fcc_meta["error"] = fcc_meta.get("error") or judge_error
    fcc_meta["attempts"] = attempts_all[-15:]
    fcc_meta["latency_ms"] = int((now_fn() - t0) * 1000)

    verdict: Dict[str, Any] = {
        "schema_version": schema.SCHEMA_VERSION,
        "id": schema.new_decision_id(),
        "symbol": symbol,
        "timeframe": tf,
        "created_at": _now_iso(),
        "bar_time": snapshot.get("bar_time", 0),
        "mode": str(snapshot.get("mode", "PAPER")),
        "source": verdict_source,
        "action": action,
        "side": side,
        "entry": float(proposal.get("entry", 0.0) or 0.0),
        "sl": float(proposal.get("sl", 0.0) or 0.0),
        "tp": float(proposal.get("tp", 0.0) or 0.0),
        "lot": float(proposal.get("lot", 0.0) or 0.0),
        "risk_pct": float(proposal.get("risk_pct", 0.0) or 0.0),
        "confidence": confidence,
        "uncertainty": uncertainty,
        "abstain": abstain,
        "fallback": False,
        "regime": regime,
        "votes": votes,
        "council": [
            {
                "role": c.get("role"), "title": c.get("title"), "stance": c.get("stance"),
                "confidence": c.get("confidence"), "uncertainty": c.get("uncertainty"),
                "rationale": c.get("rationale"), "key_factors": c.get("key_factors", []),
                "model": c.get("model", ""), "latency_ms": c.get("latency_ms", 0),
                "ok": bool(c.get("ok")), "error": c.get("error"),
            }
            for c in council
        ],
        "risk": risk_report,
        "proposed": {
            "action": proposal.get("original_action") or action,
            "entry": proposal.get("entry"),
            "sl": proposal.get("sl"),
            "tp": proposal.get("tp"),
        },
        "rationale": rationale,
        "latency_ms": int((now_fn() - t0) * 1000),
        "fcc": fcc_meta,
    }
    verdict["summary_vi"] = build_summary_vi(verdict)
    schema.validate_verdict(verdict)

    if memory is not None:
        memory.record_decision(verdict)
        if risk_report.get("veto"):
            memory.record_event("warn", f"VETO {symbol} {tf}: {verdict['summary_vi']}", symbol)
        else:
            memory.record_event("info", f"HỘI ĐỒNG {symbol} {tf}: {verdict['summary_vi']}", symbol)
    return verdict


def build_summary_vi(v: Dict[str, Any]) -> str:
    action = v.get("action", "WAIT")
    if action in ("BUY", "SELL"):
        return (f"{action} {v.get('lot', 0)} lot @ {v.get('entry', 0):.2f} | "
                f"SL {v.get('sl', 0):.2f} | TP {v.get('tp', 0):.2f} | "
                f"tin cậy {int(round(100 * float(v.get('confidence', 0))))}%")
    if action == "CLOSE":
        return f"CLOSE vị thế — {str(v.get('rationale', ''))[:80]}"
    if action == "HOLD":
        return f"HOLD vị thế — {str(v.get('rationale', ''))[:80]}"
    reason = str(v.get("rationale", ""))[:110]
    return f"WAIT — {reason}"


def censor_check(verdict: Dict[str, Any]) -> bool:
    """Utility used by tests: True when verdict is a safe no-trade fallback."""
    return verdict.get("action") == "WAIT" and verdict.get("lot", 0) == 0.0
