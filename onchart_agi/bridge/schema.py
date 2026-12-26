"""Strict JSON schema validation / normalization for council verdicts (stdlib only)."""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List

SCHEMA_VERSION = "1.0"
ACTIONS = ("BUY", "SELL", "WAIT", "HOLD", "CLOSE")
SIDES = ("BUY", "SELL", "NONE")
STANCES = ("BULL", "BEAR", "NEUTRAL")
REGIMES = ("TREND_UP", "TREND_DOWN", "RANGE", "VOLATILE", "UNCERTAIN")


class SchemaError(ValueError):
    pass


def _clamp(v: Any, lo: float, hi: float, default: float = 0.0) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f:  # NaN
        return default
    return max(lo, min(hi, f))


def _num(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _txt(v: Any, limit: int) -> str:
    # one line: the chart canvas renders raw line breaks as glyph boxes
    return " ".join(str(v or "").split())[:limit]


def new_decision_id() -> str:
    return f"dec_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"


def normalize_stance(v: Any) -> str:
    s = str(v or "").strip().upper()
    if s in ("BULL", "BULLISH", "LONG", "BUY", "UP"):
        return "BULL"
    if s in ("BEAR", "BEARISH", "SHORT", "SELL", "DOWN"):
        return "BEAR"
    return "NEUTRAL"


def validate_analyst(obj: Any) -> Dict[str, Any]:
    """Validate a single analyst reply. Never raises: invalid fields default to abstain."""
    if not isinstance(obj, dict):
        raise SchemaError("analyst reply is not an object")
    stance = normalize_stance(obj.get("stance"))
    confidence = _clamp(obj.get("confidence"), 0.0, 1.0, 0.0)
    uncertainty = _clamp(obj.get("uncertainty"), 0.0, 1.0, 1.0 - confidence)
    factors = obj.get("key_factors")
    if not isinstance(factors, list):
        factors = []
    factors = [_txt(x, 160) for x in factors[:5]]
    rationale = _txt(obj.get("rationale"), 400)
    return {
        "stance": stance,
        "confidence": round(confidence, 4),
        "uncertainty": round(uncertainty, 4),
        "rationale": rationale,
        "key_factors": factors,
    }


def validate_judge(obj: Any) -> Dict[str, Any]:
    """Validate the Execution Trader (judge) proposal."""
    if not isinstance(obj, dict):
        raise SchemaError("judge reply is not an object")
    if "action" not in obj:
        raise SchemaError("judge reply missing 'action'")
    action = str(obj.get("action", "WAIT")).strip().upper()
    if action not in ACTIONS:
        raise SchemaError(f"invalid action {action!r}")
    regime = str(obj.get("regime", "UNCERTAIN")).strip().upper()
    if regime not in REGIMES:
        regime = "UNCERTAIN"
    side = "NONE"
    if action == "BUY":
        side = "BUY"
    elif action == "SELL":
        side = "SELL"
    elif action in ("CLOSE", "HOLD"):
        side = str(obj.get("side", "NONE")).strip().upper()
        if side not in SIDES:
            side = "NONE"
    out = {
        "action": action,
        "side": side,
        "regime": regime,
        "confidence": round(_clamp(obj.get("confidence"), 0.0, 1.0, 0.0), 4),
        "uncertainty": round(_clamp(obj.get("uncertainty"), 0.0, 1.0, 1.0), 4),
        "abstain": bool(obj.get("abstain", False)),
        "entry": _num(obj.get("entry"), 0.0),
        "sl": _num(obj.get("sl"), 0.0),
        "tp": _num(obj.get("tp"), 0.0),
        "risk_pct": _clamp(obj.get("risk_pct"), 0.0, 100.0, 0.0),
        "rationale": _txt(obj.get("rationale"), 500),
    }
    return out


def validate_risk_llm(obj: Any) -> Dict[str, Any]:
    if not isinstance(obj, dict):
        raise SchemaError("risk reply is not an object")
    reasons = obj.get("reasons")
    if not isinstance(reasons, list):
        reasons = []
    return {
        "veto": bool(obj.get("veto", False)),
        "reasons": [_txt(r, 200) for r in reasons[:5]],
        "notes": _txt(obj.get("notes"), 300),
    }


REQUIRED_VERDICT_KEYS = (
    "schema_version", "id", "symbol", "timeframe", "created_at", "action", "side",
    "entry", "sl", "tp", "lot", "risk_pct", "confidence", "uncertainty", "abstain",
    "regime", "votes", "council", "risk", "rationale", "latency_ms", "fcc",
)


def validate_verdict(v: Any) -> Dict[str, Any]:
    """Strict structural validation of a full verdict. Raises SchemaError if malformed."""
    if not isinstance(v, dict):
        raise SchemaError("verdict is not an object")
    missing = [k for k in REQUIRED_VERDICT_KEYS if k not in v]
    if missing:
        raise SchemaError(f"verdict missing keys: {missing}")
    if v["action"] not in ACTIONS:
        raise SchemaError(f"invalid action: {v['action']!r}")
    if v["side"] not in SIDES:
        raise SchemaError(f"invalid side: {v['side']!r}")
    if v["regime"] not in REGIMES:
        raise SchemaError(f"invalid regime: {v['regime']!r}")
    for k in ("entry", "sl", "tp", "lot", "risk_pct", "confidence", "uncertainty", "latency_ms"):
        if not isinstance(v[k], (int, float)) or isinstance(v[k], bool):
            raise SchemaError(f"verdict field {k} must be numeric")
    if not isinstance(v["abstain"], bool):
        raise SchemaError("verdict field abstain must be bool")
    votes = v["votes"]
    if not isinstance(votes, dict):
        raise SchemaError("votes must be object")
    for k in ("bull", "bear", "neutral"):
        if not isinstance(votes.get(k), (int, float)):
            raise SchemaError(f"votes.{k} must be numeric")
    if not isinstance(v["council"], list):
        raise SchemaError("council must be a list")
    risk = v["risk"]
    if not isinstance(risk, dict) or "veto" not in risk or "approved" not in risk:
        raise SchemaError("risk block invalid")
    if not isinstance(risk.get("veto_reasons", []), list):
        raise SchemaError("risk.veto_reasons must be a list")
    fcc = v["fcc"]
    if not isinstance(fcc, dict) or "healthy" not in fcc:
        raise SchemaError("fcc block invalid")
    if not isinstance(v["rationale"], str):
        raise SchemaError("rationale must be string")
    return v
