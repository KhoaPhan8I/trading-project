"""FCC (Free Claude Code gateway, ``http://127.0.0.1:8082``) client for the
on-chart AGI bridge.

Reuses the existing ``FCCAgentConfig`` (``gold_trading_system.config``) for the
base URL, API key, default model, lane models and timeout.  Only loopback HTTP
calls are made - no external paid APIs.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, List, Optional

from gold_trading_system.config import FCCAgentConfig

log = logging.getLogger(__name__)


def ensure_loopback_no_proxy() -> None:
    """Keep HTTP_PROXY/HTTPS_PROXY from hijacking localhost gateway calls."""
    for env_key in ("NO_PROXY", "no_proxy"):
        cur = str(os.environ.get(env_key, "") or "").strip()
        parts = [p.strip() for p in cur.split(",") if p.strip()]
        changed = False
        for host in ("127.0.0.1", "localhost"):
            if host not in parts:
                parts.append(host)
                changed = True
        if changed:
            os.environ[env_key] = ",".join(parts)


ensure_loopback_no_proxy()


@dataclass
class FCCHealth:
    ok: bool
    latency_ms: float = 0.0
    base_url: str = ""
    model: str = ""
    error: str = ""


@dataclass
class FCCCompletion:
    ok: bool
    text: str = ""
    model: str = ""
    latency_ms: float = 0.0
    error: str = ""
    attempts: List[str] = field(default_factory=list)


class FCCClient:
    """Minimal stdlib client for FCC ``/health`` and ``/v1/messages``."""

    def __init__(
        self,
        config: Optional[FCCAgentConfig] = None,
        *,
        models: Optional[List[str]] = None,
        timeout_sec: Optional[float] = None,
        max_tokens: int = 1200,
    ) -> None:
        self.config = config or FCCAgentConfig()
        self.base_url = str(self.config.fcc_base_url).rstrip("/")
        self.api_key = str(self.config.fcc_api_key or "public")
        self.primary_model = str(self.config.default_model)
        ordered: List[str] = []
        for m in list(models or []) + [self.primary_model] + list(self.config.fast_analyst_models or []):
            if m and m not in ordered:
                ordered.append(str(m))
        self.models = ordered
        self.timeout_sec = float(timeout_sec if timeout_sec is not None else max(3.0, float(self.config.request_timeout_sec)))
        self.health_timeout_sec = min(3.0, self.timeout_sec)
        self.max_tokens = int(max_tokens)

    @classmethod
    def from_system_config(cls, cfg: Any, **kwargs: Any) -> "FCCClient":
        return cls(getattr(cfg, "fcc", None), **kwargs)

    # ---------------------------------------------------------------- health
    def health(self) -> FCCHealth:
        t0 = time.time()
        try:
            req = urllib.request.Request(
                f"{self.base_url}/health",
                headers={"Authorization": f"Bearer {self.api_key}"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=self.health_timeout_sec) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                latency_ms = round((time.time() - t0) * 1000.0, 1)
                try:
                    data = json.loads(raw)
                except ValueError:
                    return FCCHealth(False, latency_ms, self.base_url, self.primary_model, "health response is not JSON")
                ok = resp.status == 200 and isinstance(data, dict) and data.get("status") == "healthy"
                return FCCHealth(ok, latency_ms, self.base_url, self.primary_model,
                                 "" if ok else f"unhealthy response: {raw[:80]}")
        except Exception as exc:  # network errors, timeouts
            latency_ms = round((time.time() - t0) * 1000.0, 1)
            return FCCHealth(False, latency_ms, self.base_url, self.primary_model, f"{type(exc).__name__}: {exc}"[:160])

    # -------------------------------------------------------------- complete
    def complete(self, prompt: str, *, max_tokens: Optional[int] = None, lane: str = "fast") -> FCCCompletion:
        """Try configured models in order until one returns non-empty text."""
        candidates = list(self.models)
        if lane == "deep":
            extra = [m for m in (self.config.deep_reviewer_models or []) if m and m not in candidates]
            candidates += list(map(str, extra))
        attempts: List[str] = []
        last_error = ""
        tokens = int(max_tokens or self.max_tokens)
        for model_id in candidates[:8]:
            attempts.append(model_id)
            t0 = time.time()
            body = {
                "model": model_id,
                "max_tokens": tokens,
                "messages": [{"role": "user", "content": prompt}],
            }
            req = urllib.request.Request(
                f"{self.base_url}/v1/messages",
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                    "anthropic-version": "2023-06-01",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                blocks = data.get("content") or []
                text = "\n".join(
                    str(b.get("text", "")) for b in blocks
                    if isinstance(b, dict) and b.get("type") == "text"
                ).strip()
                latency_ms = round((time.time() - t0) * 1000.0, 1)
                if text:
                    return FCCCompletion(True, text=text, model=model_id, latency_ms=latency_ms, attempts=attempts)
                last_error = f"{model_id}: empty content"
                log.warning("FCC model %s returned empty content", model_id)
            except urllib.error.HTTPError as exc:
                last_error = f"{model_id}: HTTP {exc.code}"
                log.info("FCC model %s failed: HTTP %s", model_id, exc.code)
            except Exception as exc:
                last_error = f"{model_id}: {type(exc).__name__}: {exc}"
                log.info("FCC model %s failed: %s", model_id, exc)
        latency_ms = round((time.time() - t0) * 1000.0, 1) if attempts else 0.0
        return FCCCompletion(False, error=(last_error or "no models configured")[:200], latency_ms=latency_ms, attempts=attempts)
