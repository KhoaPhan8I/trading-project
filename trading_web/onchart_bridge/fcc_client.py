"""FCC gateway client (http://127.0.0.1:8082) — Anthropic /v1/messages + /health.

Stdlib only.  Keeps a per-model circuit breaker so a rate-limited / dead model is
skipped for a cooldown window, then automatically retried.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple


class FCCError(RuntimeError):
    def __init__(self, message: str = "", error_type: Optional[str] = None,
                 http_status: Optional[int] = None, raw_reply: Optional[str] = None) -> None:
        super().__init__(message)
        self.error_type = error_type or "FCCError"
        self.http_status = http_status
        self.raw_reply = raw_reply


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


_THINK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_FENCE_RE = re.compile(r"```(?:json)?", re.IGNORECASE)
_DEFAULT_EXPECTED_KEYS = ("action", "stance", "veto", "lessons", "suggestions")


def extract_json(text: str, expected_keys: Optional[Sequence[str]] = None) -> Optional[Dict[str, Any]]:
    """Robustly extract a JSON object from an LLM reply (handles reasoning preambles).

    Strips ``<think>...</think>`` blocks and markdown code fences, scans all balanced
    ``{...}`` substrings respecting JSON string literals/escapes, and prefers the
    last valid dict matching ``expected_keys`` (else the last valid dict).
    """
    if not text:
        return None
    t = _THINK_RE.sub(" ", str(text))
    t = _FENCE_RE.sub(" ", t).strip()
    if not t:
        return None

    valid_dicts: List[Dict[str, Any]] = []
    idx = 0
    n = len(t)
    while idx < n:
        if t[idx] != "{":
            idx += 1
            continue
        depth = 0
        in_str = False
        escape = False
        end_idx = -1
        for j in range(idx, n):
            ch = t[j]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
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
                    end_idx = j
                    break
        if end_idx < 0:
            idx += 1
            continue
        candidate = t[idx:end_idx + 1]
        try:
            obj = json.loads(candidate)
        except ValueError:
            idx += 1
            continue
        if isinstance(obj, dict):
            valid_dicts.append(obj)
            idx = end_idx + 1
        else:
            idx += 1

    if not valid_dicts:
        return None
    preferred = set(expected_keys) if expected_keys else set(_DEFAULT_EXPECTED_KEYS)
    for obj in reversed(valid_dicts):
        if any(k in obj for k in preferred):
            return obj
    return valid_dicts[-1]


_extract_json_object = extract_json


class FCCClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8082",
        api_key: str = "test",
        health_timeout: float = 3.0,
        request_timeout: float = 20.0,
        cooldown_sec: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or "test"
        self.health_timeout = health_timeout
        self.request_timeout = request_timeout
        self.cooldown_sec = cooldown_sec
        self._lock = threading.Lock()
        self._tripped: Dict[str, float] = {}  # model -> retry_after epoch
        self._last_model: str = ""

    # ------------------------- health -------------------------
    def health(self) -> Dict[str, Any]:
        t0 = time.time()
        info: Dict[str, Any] = {"healthy": False, "latency_ms": 0, "error": None, "model": self._last_model}
        try:
            req = urllib.request.Request(
                f"{self.base_url}/health",
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
            with _OPENER.open(req, timeout=self.health_timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                data = json.loads(raw) if raw.strip() else {}
                info["healthy"] = resp.status == 200 and str(data.get("status", "")).lower() == "healthy"
                if not info["healthy"]:
                    info["error"] = f"unexpected health payload: {raw[:120]}"
        except Exception as exc:  # noqa: BLE001
            info["error"] = f"{type(exc).__name__}: {exc}"[:200]
        info["latency_ms"] = int((time.time() - t0) * 1000)
        return info

    def list_models(self) -> List[str]:
        try:
            req = urllib.request.Request(
                f"{self.base_url}/v1/models",
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
            with _OPENER.open(req, timeout=self.health_timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return [str(m.get("id")) for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]
        except Exception:  # noqa: BLE001
            return []

    # ------------------------- circuit breaker -------------------------
    def _is_tripped(self, model: str) -> bool:
        with self._lock:
            until = self._tripped.get(model, 0.0)
            if until and until <= time.time():
                self._tripped.pop(model, None)
                return False
            return until > time.time()

    def _trip(self, model: str) -> None:
        with self._lock:
            self._tripped[model] = time.time() + self.cooldown_sec

    def reset_circuit(self) -> None:
        with self._lock:
            self._tripped.clear()

    # ------------------------- inference -------------------------
    def complete(
        self,
        model: str,
        system: str,
        user: str,
        max_tokens: int = 1600,
        temperature: float = 0.2,
        timeout: Optional[float] = None,
    ) -> Tuple[str, int]:
        """Call FCC /v1/messages once. Returns (text, latency_ms) or raises FCCError."""
        payload = {
            "model": model,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/v1/messages",
            data=data,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "anthropic-version": "2023-06-01",
            },
        )
        t0 = time.time()
        try:
            with _OPENER.open(req, timeout=timeout or self.request_timeout) as resp:
                raw = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:240]
            except Exception:  # noqa: BLE001
                pass
            raise FCCError(f"HTTP {exc.code}: {body}", error_type="HTTPError",
                           http_status=int(exc.code), raw_reply=body[:500]) from exc
        except Exception as exc:  # noqa: BLE001
            cause = exc.reason if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException) else exc
            error_type = "TimeoutError" if isinstance(cause, TimeoutError) else type(cause).__name__
            raise FCCError(f"{type(exc).__name__}: {exc}", error_type=error_type) from exc
        latency_ms = int((time.time() - t0) * 1000)

        text = ""
        if isinstance(raw, dict):
            content = raw.get("content")
            if isinstance(content, list):
                for blk in content:
                    if isinstance(blk, dict) and blk.get("type") == "text":
                        text += str(blk.get("text", ""))
            elif isinstance(raw.get("choices"), list):  # OpenAI-compatible fallback
                try:
                    text = str(raw["choices"][0]["message"]["content"] or "")
                except (KeyError, IndexError, TypeError):
                    text = ""
        if not text.strip():
            raise FCCError("empty completion")
        return text, latency_ms

    def complete_json(
        self,
        models: List[str],
        system: str,
        user: str,
        max_tokens: int = 1600,
        timeout: Optional[float] = None,
        temperature: float = 0.2,
    ) -> Dict[str, Any]:
        """Try each model in order until one returns parseable JSON."""
        attempts: List[Dict[str, Any]] = []
        t_all = time.time()
        seen = set()
        ordered = [m for m in (models or []) if m and not (m in seen or seen.add(m))]
        for model in ordered:
            if self._is_tripped(model):
                attempts.append({"model": model, "ok": False, "error": "circuit_open"})
                continue
            try:
                text, latency_ms = self.complete(model, system, user, max_tokens=max_tokens,
                                                 temperature=temperature, timeout=timeout)
                obj = extract_json(text)
                if obj is None:
                    raise FCCError("reply is not valid JSON object", error_type="InvalidJSON",
                                   raw_reply=text[:500])
                self._last_model = model
                attempts.append({"model": model, "ok": True, "latency_ms": latency_ms})
                return {
                    "ok": True,
                    "data": obj,
                    "model_used": model,
                    "latency_ms": int((time.time() - t_all) * 1000),
                    "attempts": attempts,
                    "error": None,
                }
            except FCCError as exc:
                msg = str(exc)
                error_type = getattr(exc, "error_type", "FCCError")
                raw_reply = getattr(exc, "raw_reply", None)
                attempt = {"model": model, "ok": False, "error": msg[:200],
                           "error_type": error_type}
                if error_type == "InvalidJSON" and raw_reply is not None:
                    attempt["error_message"] = "reply is not valid JSON object"
                if raw_reply is None and "not valid json" in msg.lower():
                    # defensive: keep the InvalidJSON type even if the flag is absent
                    attempt["error_type"] = "InvalidJSON"
                    attempt["error_message"] = "reply is not valid JSON object"
                if getattr(exc, "http_status", None) is not None:
                    attempt["http_status"] = exc.http_status
                if raw_reply is not None and attempt.get("error_type") in ("InvalidJSON", "HTTPError"):
                    # ponytail: only model replies get the 500-char excerpt, never request data
                    attempt["raw_reply_excerpt"] = str(raw_reply)[:500]
                attempts.append(attempt)
                # protocol / model errors trip the breaker; parse errors don't necessarily mean dead model,
                # but repeated garbage should also cool down to try healthy routes.
                low = msg.lower()
                if ("http 4" in low or "http 5" in low or "timed out" in low or "timeout" in low
                        or "urlopen" in low or "empty completion" in low or "not valid json" in low):
                    self._trip(model)
                if len(attempts) >= 6:
                    break
        return {
            "ok": False,
            "data": None,
            "model_used": "",
            "latency_ms": int((time.time() - t_all) * 1000),
            "attempts": attempts,
            "error": attempts[-1]["error"] if attempts else "no models configured",
        }
