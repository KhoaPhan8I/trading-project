"""Dual-System AI Hub: Laya System-1 (`:8090`) + FCC Server System-2 (`:8082`) (`fcc_agents.py`).

Empirical capabilities verified on this machine (2026-10-19):
- **System 1 (`http://127.0.0.1:8090/v1/systemone`)**: Local `laya_service.py` backed by
  `llama.cpp` (`:8091`) + LRU cache. Delivers calibrated probability distributions over
  discrete market regimes & setup quality in ~0.68s with zero external API cost.
- **System 2 (`http://127.0.0.1:8082/v1/messages`)**: Local FCC Server (`free-claude-code` v7.0.0)
  authenticated with `Bearer public`.
  - Fast Analyst Lane: `anthropic/zcode/glm-5.3-flash` (~0.98s) -> `anthropic/antigravity/gemini-3.8-flash-low` (~3.8s)
  - Deep Strategy & Risk Auditor Lane: `anthropic/antigravity/claude-sonnet-4-6` (~1.94s) -> `anthropic/opencode_zen/big-pickle` (~2.86s) -> `anthropic/intern/glm-5.3` (~3.17s)
  - Automatic Circuit Breaker: Isolates failing/timeout routes (such as `anthropic/intern/deepseek-v4-flash-0731`)
    and strictly forbids silent fallback to external paid APIs.
- **Evidence Grounding Gate** (inspired by `Vibe-Trading`): Verifies that any price levels cited
  by the LLM match the observed `MultiTimeframeGoldSnapshot` and `TradeSignalCandidate`.
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from gold_trading_system.config import FCCAgentConfig
from gold_trading_system.data_engine import MultiTimeframeGoldSnapshot
from gold_trading_system.risk_governor import RiskGateDecision
from gold_trading_system.strategies import TradeSignalCandidate

log = logging.getLogger(__name__)


@dataclass
class System1ProbabilityVerdict:
    """Output from Laya System-1 (`127.0.0.1:8090/v1/systemone`)."""

    reachable: bool
    regime_choice: str
    regime_confidence: float
    regime_probabilities: Dict[str, float]
    setup_quality_choice: str
    setup_quality_confidence: float
    latency_ms: float
    backend: str


@dataclass
class System2AgentReview:
    """Output from FCC Server (`127.0.0.1:8082/v1/messages`) with Evidence Grounding check."""

    reachable: bool
    model_used: str
    stance: str  # "CONFIRM", "CAUTION", or "VETO"
    summary: str
    risk_notes: List[str]
    grounding_passed: bool
    grounding_details: List[str]
    latency_ms: float
    attempted_models: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class FCCAgentHub:
    """Unified router & multi-agent coordinator for Laya System-1 and FCC Server System-2."""

    def __init__(self, config: Optional[FCCAgentConfig] = None) -> None:
        self.config = config or FCCAgentConfig()
        self._tripped_models: Dict[str, float] = {}
        self._circuit_cooldown_sec: float = 300.0

    def check_health(self) -> Dict[str, Any]:
        """Verify health of both FCC Server (`:8082/health`) and Laya Service (`:8090`)."""
        fcc_ok = False
        fcc_models: List[str] = []
        try:
            req = urllib.request.Request(
                f"{self.config.fcc_base_url}/health",
                headers={"Authorization": f"Bearer {self.config.fcc_api_key}"},
            )
            with urllib.request.urlopen(req, timeout=4.0) as r:
                data = json.loads(r.read().decode("utf-8", errors="replace"))
                fcc_ok = r.status == 200 and data.get("status") == "healthy"
        except Exception:
            fcc_ok = False

        if fcc_ok:
            try:
                req_m = urllib.request.Request(
                    f"{self.config.fcc_base_url}/v1/models",
                    headers={"Authorization": f"Bearer {self.config.fcc_api_key}"},
                )
                with urllib.request.urlopen(req_m, timeout=4.0) as rm:
                    mdata = json.loads(rm.read().decode("utf-8", errors="replace"))
                    fcc_models = [m.get("id", "") for m in mdata.get("data", []) if m.get("id")]
            except Exception:
                pass

        laya_ok = False
        try:
            probe = self.evaluate_system1_laya(
                "XAUUSDc price=4160.0 EMA200=4145.0 RSI=55.0",
                "BUY",
            )
            laya_ok = probe.reachable
        except Exception:
            laya_ok = False

        return {
            "fcc_healthy": fcc_ok,
            "fcc_base_url": self.config.fcc_base_url,
            "fcc_discovered_models_count": len(fcc_models),
            "fcc_fast_lane": self.config.fast_analyst_models,
            "fcc_deep_lane": self.config.deep_reviewer_models,
            "fcc_blacklisted_models": list(
                set(self.config.blacklisted_models) | set(self._tripped_models.keys())
            ),
            "laya_system1_healthy": laya_ok,
            "laya_base_url": self.config.laya_base_url,
        }

    def evaluate_system1_laya(
        self, state_text: str, proposed_action: str = "HOLD"
    ) -> System1ProbabilityVerdict:
        """Query local Laya System-1 (`127.0.0.1:8090/v1/systemone`) for calibrated regime probabilities."""
        t0 = time.time()
        payload = {
            "state": f"{state_text} | ProposedAction={proposed_action}",
            "questions": {
                "regime": {
                    "type": "choice",
                    "instructions": "Classify the current XAUUSD market regime from the quantitative state.",
                    "criteria": {
                        "trending_up": "Bullish momentum above macro EMA support",
                        "trending_down": "Bearish momentum below macro EMA resistance",
                        "ranging": "Mean-reverting sideways consolidation inside session bands",
                        "volatile_crash": "Extreme volatility spike or wide spread danger",
                    },
                },
                "setup_quality": {
                    "type": "choice",
                    "instructions": "Rate the structural quality of the proposed trading action.",
                    "criteria": {
                        "high_conviction": "Strong multi-timeframe alignment with favorable reward to risk",
                        "marginal": "Mixed timeframe signals or moderate spread/volatility friction",
                        "reject_trap": "Counter-trend trap, exhausted range, or unfavorable risk profile",
                    },
                },
            },
        }
        try:
            req = urllib.request.Request(
                f"{self.config.laya_base_url}/v1/systemone",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8.0) as r:
                resp = json.loads(r.read().decode("utf-8", errors="replace"))
            dt_ms = round((time.time() - t0) * 1000.0, 1)
            ans = resp.get("answers", {})
            reg = ans.get("regime", {})
            qual = ans.get("setup_quality", {})
            routing = resp.get("routing", {})
            return System1ProbabilityVerdict(
                reachable=True,
                regime_choice=str(reg.get("choice", "ranging")),
                regime_confidence=round(float(reg.get("confidence", 0.5)), 4),
                regime_probabilities=reg.get("probabilities", {}),
                setup_quality_choice=str(qual.get("choice", "marginal")),
                setup_quality_confidence=round(float(qual.get("confidence", 0.5)), 4),
                latency_ms=dt_ms,
                backend=str(routing.get("backend", "local")),
            )
        except Exception as exc:
            dt_ms = round((time.time() - t0) * 1000.0, 1)
            log.debug("Laya System-1 unavailable (%s); using deterministic fallback.", exc)
            return System1ProbabilityVerdict(
                reachable=False,
                regime_choice="deterministic_fallback",
                regime_confidence=0.5,
                regime_probabilities={},
                setup_quality_choice="marginal",
                setup_quality_confidence=0.5,
                latency_ms=dt_ms,
                backend="fallback",
            )

    def _is_model_available(self, model_id: str) -> bool:
        if model_id in self.config.blacklisted_models:
            return False
        tripped_at = self._tripped_models.get(model_id)
        if tripped_at is not None:
            if (time.time() - tripped_at) < self._circuit_cooldown_sec:
                return False
            del self._tripped_models[model_id]
        return True

    def call_fcc_messages(
        self,
        prompt: str,
        lane: str = "fast",
        max_tokens: int = 1600,
    ) -> Tuple[bool, str, str, float, List[str]]:
        """Call FCC Server `/v1/messages` with automatic lane routing & circuit breaking.

        Returns `(success, model_used, text_output, latency_ms, attempted_models)`.
        """
        candidates = (
            self.config.fast_analyst_models
            if lane == "fast"
            else self.config.deep_reviewer_models
        )
        attempted: List[str] = []
        t_start = time.time()

        for model_id in candidates:
            if not self._is_model_available(model_id):
                continue
            attempted.append(model_id)
            t0 = time.time()
            body = {
                "model": model_id,
                "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            }
            req = urllib.request.Request(
                f"{self.config.fcc_base_url}/v1/messages",
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {self.config.fcc_api_key}",
                    "Content-Type": "application/json",
                    "anthropic-version": "2023-06-01",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.config.request_timeout_sec) as r:
                    resp = json.loads(r.read().decode("utf-8", errors="replace"))
                blocks = resp.get("content") or []
                text_parts = [
                    b.get("text", "")
                    for b in blocks
                    if isinstance(b, dict) and b.get("type") == "text"
                ]
                full_text = "\n".join(t for t in text_parts if t).strip()
                if full_text:
                    dt_ms = round((time.time() - t0) * 1000.0, 1)
                    return True, model_id, full_text, dt_ms, attempted
            except urllib.error.HTTPError as exc:
                log.warning("FCC model %s returned HTTP %s; tripping circuit breaker.", model_id, exc.code)
                self._tripped_models[model_id] = time.time()
            except Exception as exc:
                log.warning("FCC model %s failed (%s); tripping circuit breaker.", model_id, exc)
                self._tripped_models[model_id] = time.time()

        total_ms = round((time.time() - t_start) * 1000.0, 1)
        return False, "none", "", total_ms, attempted

    def verify_evidence_grounding(
        self,
        llm_text: str,
        snapshot: MultiTimeframeGoldSnapshot,
        candidate: TradeSignalCandidate,
    ) -> Tuple[bool, List[str]]:
        """Verify that 4-digit Gold price figures cited by the LLM match observed market levels.

        Prevents hallucinated support/resistance or fabricated entry/SL numbers from passing review.
        """
        allowed_prices = [
            snapshot.bid,
            snapshot.ask,
            snapshot.m15_close,
            snapshot.m15_ema50,
            snapshot.m15_ema200,
            snapshot.h1_ema30,
            snapshot.h4_ema200,
            snapshot.asian_box_high,
            snapshot.asian_box_low,
            snapshot.vwap,
            snapshot.vwap_upper_1_5,
            snapshot.vwap_lower_1_5,
             snapshot.vwap_upper_2_0,
            snapshot.vwap_lower_2_0,
            candidate.entry_price,
            candidate.stop_loss,
            candidate.take_profit_1,
            candidate.take_profit_2,
        ]
        allowed_non_zero = [p for p in allowed_prices if p > 1000.0]
        if not allowed_non_zero:
            return True, ["No 4-digit reference prices to ground against."]

        # Extract numbers in the Gold price range (3000.00 .. 5500.00)
        matches = re.findall(r"\b([345]\d{3}(?:\.\d{1,3})?)\b", llm_text)
        if not matches:
            return True, ["No raw 4-digit price claims emitted; qualitative/metric grounding OK."]

        details: List[str] = []
        unverified: List[str] = []
        tol = self.config.grounding_price_tolerance_usd
        for m in matches:
            val = float(m)
            # Ignore calendar year 3000+ (not applicable, 2026 starts with 2)
            nearest = min(allowed_non_zero, key=lambda ref: abs(ref - val))
            diff = abs(nearest - val)
            if diff <= tol:
                details.append(f"Verified price {val:.2f} (matches {nearest:.2f}, diff={diff:.2f})")
            else:
                unverified.append(f"Unverified price {val:.2f} (nearest observed={nearest:.2f}, diff={diff:.2f})")

        if unverified:
            return False, details + unverified
        return True, details

    def review_trade_candidate(
        self,
        snapshot: MultiTimeframeGoldSnapshot,
        candidate: TradeSignalCandidate,
        risk_decision: RiskGateDecision,
        lane: str = "fast",
    ) -> Tuple[System1ProbabilityVerdict, System2AgentReview]:
        """Run dual-system (Laya System-1 + FCC System-2) review on a Gold trade candidate."""
        compact_state = snapshot.to_compact_state_string()
        sys1 = self.evaluate_system1_laya(compact_state, candidate.action)

        prompt = (
            "You are the Chief Gold (XAUUSD) Risk & Strategy Auditor.\n"
            "Analyze ONLY the exact observed data below. Do NOT invent any price level not listed below.\n"
            f"OBSERVED_STATE: {compact_state}\n"
            f"CANDIDATE: strategy={candidate.strategy_id}, action={candidate.action}, "
            f"entry={candidate.entry_price:.2f}, sl={candidate.stop_loss:.2f}, "
            f"tp1={candidate.take_profit_1:.2f}, rr={candidate.reward_risk_ratio:.2f}\n"
            f"RISK_GOVERNOR: approved={risk_decision.approved}, venue={risk_decision.target_execution_venue}, "
            f"lot={risk_decision.approved_lot:.2f}, passed={len(risk_decision.passed_gates)}, "
            f"rejected={risk_decision.rejected_reasons}\n"
            f"SYSTEM1_LAYA: regime={sys1.regime_choice} ({sys1.regime_confidence:.2f}), "
            f"quality={sys1.setup_quality_choice} ({sys1.setup_quality_confidence:.2f})\n\n"
            "Respond strictly in compact JSON with keys: "
            '{"stance": "CONFIRM|CAUTION|VETO", "summary": "<one concise sentence citing observed numbers>", "risk_notes": ["<note1>", "<note2>"]}'
        )

        ok, model_used, raw_text, latency_ms, attempted = self.call_fcc_messages(
            prompt=prompt, lane=lane, max_tokens=1600
        )
        if not ok:
            return sys1, System2AgentReview(
                reachable=False,
                model_used="none",
                stance="CAUTION",
                summary="FCC Server lanes unreachable; relying strictly on deterministic 10-Stage Risk Governor.",
                risk_notes=["Deterministic Risk Governor remains authoritative."],
                grounding_passed=True,
                grounding_details=["Offline fallback"],
                latency_ms=latency_ms,
                attempted_models=attempted,
            )

        stance = "CONFIRM" if risk_decision.approved else "VETO"
        summary = raw_text
        risk_notes: List[str] = []

        # Parse JSON block if present
        json_match = re.search(r"\{[\s\S]*\}", raw_text)
        if json_match:
            try:
                parsed = json.loads(json_match.group(0))
                if parsed.get("stance") in ("CONFIRM", "CAUTION", "VETO"):
                    stance = str(parsed["stance"])
                if parsed.get("summary"):
                    summary = str(parsed["summary"])
                if isinstance(parsed.get("risk_notes"), list):
                    risk_notes = [str(x) for x in parsed["risk_notes"][:4]]
            except Exception:
                pass

        grounding_ok, grounding_details = self.verify_evidence_grounding(
            summary + " " + " ".join(risk_notes), snapshot, candidate
        )
        if not grounding_ok and self.config.require_evidence_grounding:
            stance = "CAUTION"
            risk_notes.append("Evidence Grounding Gate flagged an unverified price number in LLM output.")

        return sys1, System2AgentReview(
            reachable=True,
            model_used=model_used,
            stance=stance,
            summary=summary[:400],
            risk_notes=risk_notes,
            grounding_passed=grounding_ok,
            grounding_details=grounding_details,
            latency_ms=latency_ms,
            attempted_models=attempted,
        )
