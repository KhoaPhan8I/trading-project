"""Council prompts, cocoloop-style ``skills/<role>/SKILL.md`` loading and
strict JSON response parsing/validation.

The three council roles map 1:1 to skill folders at the repository root::

    skills/structure-analyst/SKILL.md   -> market structure / regime analyst
    skills/risk-manager/SKILL.md        -> risk manager (veto authority)
    skills/execution-trader/SKILL.md    -> execution trader (entry/SL/TP plan)

The bridge loads those markdown files at runtime and injects their content
into the FCC prompt, so editing a skill changes agent behaviour without code
changes (the cocoloop pattern).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from gold_trading_system.onchart.schema import (
    ENTRY_ACTIONS,
    ONCHART_SCHEMA_VERSION,
    STANCES,
    STATE_ACTIONS,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SKILLS_DIR = REPO_ROOT / "skills"
COUNCIL_ROLES: Tuple[str, ...] = ("structure-analyst", "risk-manager", "execution-trader")
VALID_REGIMES = ("TREND_UP", "TREND_DOWN", "RANGE", "HIGH_VOL", "UNCERTAIN")

CONTEXT_BEGIN = "<<<AGI_ONCHART_CONTEXT_JSON_BEGIN>>>"
CONTEXT_END = "<<<AGI_ONCHART_CONTEXT_JSON_END>>>"

_JSON_CONTRACT = """{
  "regime": "TREND_UP|TREND_DOWN|RANGE|HIGH_VOL|UNCERTAIN",
  "roles": [
    {"role": "structure-analyst", "stance": "BULL|BEAR|NEUTRAL", "confidence": 0.0,
     "summary": "<= 160 chars evidence-based"},
    {"role": "risk-manager", "stance": "BULL|BEAR|NEUTRAL", "confidence": 0.0,
     "summary": "<= 160 chars risk verdict"},
    {"role": "execution-trader", "stance": "BULL|BEAR|NEUTRAL", "confidence": 0.0,
     "summary": "<= 160 chars"}
  ],
  "confidence": 0.0,
  "uncertainty": 0.0,
  "action": "BUY|SELL|WAIT|HOLD|CLOSE",
  "entry": 0.0,
  "sl": 0.0,
  "tp": 0.0,
  "rationale": "<= 220 chars",
  "lessons_used": ["optional lesson text you actually used"],
  "memory_note": "<= 120 chars lesson to remember after outcome"
}"""


def _parse_frontmatter(markdown: str) -> Tuple[Dict[str, str], str]:
    """Split a minimal YAML-ish frontmatter block from markdown."""
    meta: Dict[str, str] = {}
    text = markdown.lstrip("\ufeff")
    if not text.startswith("---"):
        return meta, text
    lines = text.splitlines()
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            end = i
            break
    if end is None:
        return meta, text
    for line in lines[1:end]:
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, "\n".join(lines[end + 1:]).lstrip("\n")


def load_skill_definitions(skills_dir: Optional[Path | str] = None) -> Dict[str, Dict[str, str]]:
    """Load ``SKILL.md`` for each council role.

    Raises ``FileNotFoundError`` listing missing roles when any skill is absent.
    """
    root = Path(skills_dir) if skills_dir else DEFAULT_SKILLS_DIR
    out: Dict[str, Dict[str, str]] = {}
    missing: List[str] = []
    for role in COUNCIL_ROLES:
        path = root / role / "SKILL.md"
        if not path.exists():
            missing.append(str(path))
            continue
        raw = path.read_text(encoding="utf-8")
        meta, body = _parse_frontmatter(raw)
        out[role] = {
            "role": role,
            "name": meta.get("name", role),
            "description": meta.get("description", ""),
            "path": str(path),
            "body": body.strip(),
            "raw": raw,
        }
    if missing:
        raise FileNotFoundError("missing council skills: " + ", ".join(missing))
    return out


def load_role_skills(skills_dir: Optional[Path | str] = None) -> Dict[str, str]:
    """Return ``{role: skill_body_markdown}`` for the three council roles."""
    defs = load_skill_definitions(skills_dir)
    return {role: d["body"] for role, d in defs.items()}


def build_council_prompt(
    context: Dict[str, Any],
    skills: Dict[str, str],
    *,
    lessons: Optional[List[str]] = None,
) -> str:
    """Build the single prompt sent to the FCC ``/v1/messages`` endpoint."""
    lessons = lessons or []
    parts: List[str] = [
        "Bạn là HỘI ĐỒNG AGI GIAO DỊCH VÀNG (XAUUSD) hiển thị trực tiếp trên biểu đồ MT5.",
        "Bạn chỉ được phân tích dữ liệu được cung cấp; không bịa giá, không biết tương lai (no lookahead).",
        "Ba vai trò dưới đây được nạp từ skills cocoloop tương ứng. Hãy tranh luận ngắn gọn, bỏ phiếu và chốt một hành động.",
        "",
    ]
    for role in COUNCIL_ROLES:
        body = str(skills.get(role, "")).strip()
        parts.append(f"===== VAI TRÒ: {role} =====")
        parts.append(body if body else "(skill không có nội dung)")
        parts.append("")
    if lessons:
        parts.append("BÀI HỌC TỪ GIAO DỊCH ĐÃ ĐÓNG (memory có giới hạn, chỉ dùng nếu còn phù hợp):")
        for lesson in lessons[:5]:
            parts.append(f"- {str(lesson)[:200]}")
        parts.append("")
    parts.append("NGỮ CẢNH THỊ TRƯỜNG / TÀI KHOẢN / VỊ THẾ (JSON):")
    parts.append(CONTEXT_BEGIN)
    parts.append(json.dumps(context, ensure_ascii=False, sort_keys=True, allow_nan=False))
    parts.append(CONTEXT_END)
    parts.append("")
    parts.append("YÊU CẦU ĐẦU RA (BẮT BUỘC):")
    parts.append("- Trả về DUY NHẤT một đối tượng JSON hợp lệ, không markdown, không giải thích ngoài JSON.")
    parts.append("- `roles` phải có đúng 3 vai trò: structure-analyst, risk-manager, execution-trader.")
    parts.append("- `votes` được suy ra từ `stance` của 3 vai trò (BULL/BEAR/NEUTRAL).")
    parts.append("- Nếu thiếu dữ liệu hoặc chưa chắc chắn (uncertainty > 0.55) hãy trả `action` = \"WAIT\".")
    parts.append("- BUY/SELL bắt buộc có entry/sl/tp hợp lệ: BUY cần sl < entry < tp; SELL cần tp < entry < sl.")
    parts.append("- entry phải nằm gần giá thị trường hiện tại; rủi ro do Risk Manager cứng quyết định lot.")
    parts.append("- schema_version: " + str(ONCHART_SCHEMA_VERSION))
    parts.append(_JSON_CONTRACT)
    return "\n".join(parts)


def extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    """Extract the first valid JSON object from an LLM reply.

    Handles markdown fences, prose before/after the object and balanced-brace
    scanning that respects braces inside strings.
    """
    if not isinstance(text, str):
        return None
    cleaned = text.strip().lstrip("\ufeff")
    if not cleaned:
        return None
    candidates: List[str] = [cleaned]
    for m in re.finditer(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.S | re.I):
        inner = m.group(1).strip()
        if inner:
            candidates.append(inner)
    # Balanced-brace scan for each candidate.
    for chunk in candidates:
        start = chunk.find("{")
        while start != -1:
            depth = 0
            in_str = False
            esc = False
            end = -1
            for idx in range(start, len(chunk)):
                ch = chunk[idx]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end = idx
                        break
            if end != -1:
                try:
                    obj = json.loads(chunk[start:end + 1])
                except (ValueError, TypeError):
                    obj = None
                if isinstance(obj, dict):
                    return obj
            start = chunk.find("{", start + 1)
    return None


def _clamp01(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num or num in (float("inf"), float("-inf")):
        return default
    return max(0.0, min(1.0, num))


def _num(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num or num in (float("inf"), float("-inf")):
        return default
    return num


def _role_objects(raw_roles: Any, raw_votes: Any, confidence: float) -> List[Dict[str, Any]]:
    """Normalise the three role entries and derive votes from stances."""
    by_role: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw_roles, list):
        for item in raw_roles:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "")).strip().lower()
            if role not in COUNCIL_ROLES:
                continue
            stance = str(item.get("stance", "NEUTRAL")).strip().upper()
            if stance not in STANCES:
                stance = "NEUTRAL"
            by_role[role] = {
                "role": role,
                "stance": stance,
                "confidence": round(_clamp01(item.get("confidence"), confidence), 4),
                "summary": str(item.get("summary", ""))[:200],
            }
    elif isinstance(raw_votes, dict):
        # Fallback: derive stances from aggregated votes when roles are missing.
        bull = int(_num(raw_votes.get("bull")))
        bear = int(_num(raw_votes.get("bear")))
        stances = ["BULL"] * max(0, bull) + ["BEAR"] * max(0, bear)
        while len(stances) < len(COUNCIL_ROLES):
            stances.append("NEUTRAL")
        for role, stance in zip(COUNCIL_ROLES, stances[:len(COUNCIL_ROLES)]):
            by_role[role] = {
                "role": role,
                "stance": stance,
                "confidence": round(confidence, 4),
                "summary": "",
            }
    roles: List[Dict[str, Any]] = []
    for role in COUNCIL_ROLES:
        entry = by_role.get(role)
        if entry is None:
            entry = {"role": role, "stance": "NEUTRAL", "confidence": round(confidence, 4), "summary": ""}
        roles.append(entry)
    return roles


def validate_council_json(obj: Any) -> Tuple[bool, List[str], Dict[str, Any]]:
    """Validate + normalise a council decision object.

    Returns ``(ok, errors, normalized)``.  ``ok`` is False when required fields
    are missing or an entry action lacks valid numeric levels.
    """
    errors: List[str] = []
    if not isinstance(obj, dict):
        return False, ["response is not a JSON object"], {}

    action = str(obj.get("action", "WAIT") or "WAIT").strip().upper()
    if action not in STATE_ACTIONS:
        errors.append(f"invalid action: {action[:20]!r}")

    confidence = _clamp01(obj.get("confidence"), 0.0)
    uncertainty = _clamp01(obj.get("uncertainty"), 1.0 - confidence)

    regime = str(obj.get("regime", "UNCERTAIN") or "UNCERTAIN").strip().upper()
    if regime not in VALID_REGIMES:
        regime = "UNCERTAIN"

    roles = _role_objects(obj.get("roles"), obj.get("votes"), confidence)
    votes = {
        "bull": sum(1 for r in roles if r["stance"] == "BULL"),
        "bear": sum(1 for r in roles if r["stance"] == "BEAR"),
        "neutral": sum(1 for r in roles if r["stance"] == "NEUTRAL"),
    }

    entry = _num(obj.get("entry"))
    sl = _num(obj.get("sl"))
    tp = _num(obj.get("tp"))
    if action in ENTRY_ACTIONS:
        if not (entry > 0 and sl > 0 and tp > 0):
            errors.append(f"{action} requires positive numeric entry/sl/tp")
        elif action == "BUY" and not (sl < entry < tp):
            errors.append("BUY requires sl < entry < tp")
        elif action == "SELL" and not (tp < entry < sl):
            errors.append("SELL requires tp < entry < sl")

    rationale = str(obj.get("rationale", "") or "")[:280]
    lessons_used_raw = obj.get("lessons_used")
    lessons_used = []
    if isinstance(lessons_used_raw, list):
        lessons_used = [str(x)[:160] for x in lessons_used_raw if str(x).strip()][:4]
    memory_note = str(obj.get("memory_note", "") or "")[:160]

    normalized: Dict[str, Any] = {
        "regime": regime,
        "votes": votes,
        "roles": roles,
        "confidence": round(confidence, 4),
        "uncertainty": round(uncertainty, 4),
        "action": action if action in STATE_ACTIONS else "WAIT",
        "entry": round(entry, 4) if entry > 0 else 0.0,
        "sl": round(sl, 4) if sl > 0 else 0.0,
        "tp": round(tp, 4) if tp > 0 else 0.0,
        "rationale": rationale,
        "lessons_used": lessons_used,
        "memory_note": memory_note,
    }
    return (len(errors) == 0), errors, normalized
