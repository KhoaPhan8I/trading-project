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
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple


def _ensure_loopback_no_proxy() -> None:
    """Prevent HTTP_PROXY/HTTPS_PROXY environment variables from intercepting local AI services."""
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


_ensure_loopback_no_proxy()

from gold_trading_system.config import FCCAgentConfig
from gold_trading_system.data_engine import MultiTimeframeGoldSnapshot
from gold_trading_system.risk_governor import RiskGateDecision
from gold_trading_system.strategies import TradeSignalCandidate

log = logging.getLogger(__name__)


@dataclass
class System1ProbabilityVerdict:
    """Output from Laya System-1 (`127.0.0.1:8090/v1/systemone` or `api.laya.studio/v1/systemone`)."""

    reachable: bool
    regime_choice: str
    regime_confidence: float
    regime_probabilities: Dict[str, float]
    setup_quality_choice: str
    setup_quality_confidence: float
    latency_ms: float
    backend: str
    fakeout_risk_noul: float = 0.0
    conviction_tier_score: float = 2.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DebateRoundResult:
    """Multi-agent Bull vs Bear deliberation result based on TradingAgents & Vibe-Trading paradigms."""

    reachable: bool
    bull_thesis: str
    bear_critique: str
    arbitrator_stance: str  # "CONFIRM", "CAUTION", "VETO"
    conviction_score: float  # 0.0 to 1.0
    sizing_multiplier: float  # 0.5 to 1.0
    key_arguments: List[str]
    risk_warnings: List[str]
    models_used: List[str]
    latency_ms: float
    grounding_passed: bool
    grounding_details: List[str]
    suggested_lot: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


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
    debate_result: Optional[DebateRoundResult] = None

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
            req_laya = urllib.request.Request(
                f"{self.config.laya_base_url}/health",
                method="GET",
            )
            with urllib.request.urlopen(req_laya, timeout=3.0) as rl:
                laya_ok = rl.status == 200
        except urllib.error.HTTPError as exc:
            # Some minimal servers return 404 on /health but respond on /
            if exc.code == 404:
                try:
                    with urllib.request.urlopen(f"{self.config.laya_base_url}/", timeout=3.0) as rl2:
                        laya_ok = rl2.status == 200
                except Exception:
                    laya_ok = False
            else:
                laya_ok = False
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
        """Query Laya System-1 (`/v1/systemone`) for calibrated regime, quality, fakeout-noul & conviction-score.

        Primary: local `laya_base_url` (`127.0.0.1:8090`, ~260ms, $0 cost).
        Failover: cloud `laya_cloud_url` (`https://api.laya.studio`, `typed-decisions`) when `laya_api_key` is set.
        """
        t0 = time.time()
        payload: Dict[str, Any] = {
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
                "fakeout_risk": {
                    "type": "noul",
                    "instructions": "Is the proposed setup exposed to an imminent liquidity-sweep stop-hunt reversal?",
                },
                "conviction_tier": {
                    "type": "score",
                    "instructions": "Score institutional setup conviction from 0 (skip) to 4 (A+ sniper).",
                    "criteria": ["skip", "low", "moderate", "high", "A_plus_sniper"],
                },
            },
        }
        api_key = str(getattr(self.config, "laya_api_key", "") or "").strip()
        cloud_url = str(getattr(self.config, "laya_cloud_url", "https://api.laya.studio") or "").strip().rstrip("/")
        primary_url = str(self.config.laya_base_url or "").strip().rstrip("/")

        endpoints: List[Tuple[str, Dict[str, str], Optional[str]]] = []
        if primary_url:
            p_headers = {"Content-Type": "application/json", "User-Agent": "GoldTradingSystem/1.0"}
            if api_key and "laya.studio" in primary_url.lower():
                p_headers["Authorization"] = f"Bearer {api_key}"
            endpoints.append((f"{primary_url}/v1/systemone", p_headers, None))
        if api_key and cloud_url and cloud_url.lower() != primary_url.lower():
            c_headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "GoldTradingSystem/1.0",
            }
            endpoints.append((f"{cloud_url}/v1/systemone", c_headers, "typed-decisions"))

        last_exc: Optional[Exception] = None
        for ep_url, hdrs, pin_model in endpoints:
            req_body = dict(payload)
            if pin_model:
                req_body["model"] = pin_model
            try:
                req = urllib.request.Request(
                    ep_url,
                    data=json.dumps(req_body).encode("utf-8"),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=8.0) as r:
                    resp = json.loads(r.read().decode("utf-8", errors="replace"))
                dt_ms = round((time.time() - t0) * 1000.0, 1)
                ans = resp.get("answers", {})
                reg = ans.get("regime", {})
                qual = ans.get("setup_quality", {})
                fk = ans.get("fakeout_risk", {})
                ct = ans.get("conviction_tier", {})
                routing = resp.get("routing", {})
                backend_label = str(
                    routing.get("backend")
                    or routing.get("model")
                    or ("laya_studio_cloud" if "laya.studio" in ep_url.lower() else "local")
                )
                return System1ProbabilityVerdict(
                    reachable=True,
                    regime_choice=str(reg.get("choice", "ranging")),
                    regime_confidence=round(float(reg.get("confidence", 0.5)), 4),
                    regime_probabilities=reg.get("probabilities", {}),
                    setup_quality_choice=str(qual.get("choice", "marginal")),
                    setup_quality_confidence=round(float(qual.get("confidence", 0.5)), 4),
                    latency_ms=dt_ms,
                    backend=backend_label,
                    fakeout_risk_noul=round(float(fk.get("noul", 0.0) or 0.0), 4),
                    conviction_tier_score=round(float(ct.get("score", 2.0) if ct.get("score") is not None else 2.0), 4),
                )
            except Exception as exc:
                last_exc = exc
                continue

        dt_ms = round((time.time() - t0) * 1000.0, 1)
        log.debug("Laya System-1 unavailable (%s); using deterministic structural fallback.", last_exc)
        # Robust structural heuristic parsed from state_text
        regime = "ranging"
        quality = "marginal"
        conf = 0.65
        state_up = state_text.upper()
        if "REGIME=EXTREME_VOLATILITY" in state_up or "REGIME=VOLATILE" in state_up:
            regime = "volatile_crash"
            quality = "reject_trap"
        elif "REGIME=TRENDING_BULL" in state_up:
            regime = "trending_up"
            quality = "high_conviction" if "BUY" in proposed_action.upper() else "reject_trap"
        elif "REGIME=TRENDING_BEAR" in state_up:
            regime = "trending_down"
            quality = "high_conviction" if "SELL" in proposed_action.upper() else "reject_trap"
        elif (
            "REGIME=RANGING" in state_up
            or "REGIME=MEAN_REVERTING" in state_up
            or "REGIME=RANGE_BOUND" in state_up
        ):
            regime = "ranging"
            quality = "marginal"

        return System1ProbabilityVerdict(
            reachable=False,
            regime_choice=regime,
            regime_confidence=conf,
            regime_probabilities={regime: conf, "other": round(1.0 - conf, 2)},
            setup_quality_choice=quality,
            setup_quality_confidence=conf,
            latency_ms=dt_ms,
            backend="structural_fallback",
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
                compaction_artifacts = (
                    "[Context Compaction Summary",
                    "<summary>",
                    "No tool calls or assistant turns",
                )
                is_garbage = any(tok.lower() in full_text.lower() for tok in compaction_artifacts)
                if full_text and not is_garbage:
                    dt_ms = round((time.time() - t0) * 1000.0, 1)
                    return True, model_id, full_text, dt_ms, attempted
                if is_garbage:
                    log.warning(
                        "FCC model %s returned context compaction/placeholder artifact; tripping circuit breaker.",
                        model_id,
                    )
                else:
                    # HTTP 200 with no text blocks is not a review. Live probe 2026-10-21: beam-free
                    # and gemini-3.8-low do this on ~8k-char prompts. Cool the lane and try the next.
                    log.warning("FCC model %s returned empty content; tripping circuit breaker.", model_id)
                self._tripped_models[model_id] = time.time()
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
        """Verify that price figures cited by the LLM match observed market levels (Gold & Crypto).

        Prevents hallucinated support/resistance or fabricated entry/SL numbers from passing review.
        """
        allowed_prices = [
            snapshot.bid,
            snapshot.ask,
            snapshot.m15_close,
            snapshot.m15_ema20,
            snapshot.m15_ema50,
            snapshot.m15_ema200,
            snapshot.h1_ema30,
            snapshot.h4_ema50,
            snapshot.h4_ema200,
            snapshot.h4_donchian_high_20,
            snapshot.h4_donchian_low_20,
            snapshot.asian_box_high,
            snapshot.asian_box_low,
            snapshot.vwap,
            snapshot.vwap_upper_1_5,
            snapshot.vwap_lower_1_5,
            snapshot.vwap_upper_2_0,
            snapshot.vwap_lower_2_0,
            getattr(snapshot, "m30_vwap", 0.0),
            getattr(snapshot, "m30_vwap", 0.0) + 1.5 * getattr(snapshot, "m30_vwap_std", 0.0) if getattr(snapshot, "m30_vwap", 0.0) > 0 else 0.0,
            getattr(snapshot, "m30_vwap", 0.0) - 1.5 * getattr(snapshot, "m30_vwap_std", 0.0) if getattr(snapshot, "m30_vwap", 0.0) > 0 else 0.0,
            getattr(snapshot, "liquidity_sweep_level", 0.0),
            getattr(snapshot, "bullish_fvg_top", 0.0),
            getattr(snapshot, "bullish_fvg_bottom", 0.0),
            getattr(snapshot, "bearish_fvg_top", 0.0),
            getattr(snapshot, "bearish_fvg_bottom", 0.0),
            candidate.entry_price,
            candidate.stop_loss,
            candidate.take_profit_1,
            candidate.take_profit_2,
        ]
        allowed_non_zero = [float(p) for p in allowed_prices if p and float(p) > 1000.0]
        if not allowed_non_zero:
            return True, ["No high-figure reference prices to ground against."]

        sym_up = (getattr(snapshot, "symbol", "") or getattr(candidate, "symbol", "") or "").upper()
        ref_scale = max(allowed_non_zero)
        is_crypto = any(k in sym_up for k in ("BTC", "ETH", "SOL")) or ref_scale >= 10000.0

        if is_crypto:
            # Match 5- or 6-digit price claims (e.g., 85000.00, 99999.00, 120000.00)
            matches = re.findall(r"\b([1-9]\d{4,5}(?:\.\d{1,3})?)\b", llm_text)
            tol = max(self.config.grounding_price_tolerance_usd, ref_scale * 0.0025)
        else:
            # Match Gold price range (3000.00 .. 9999.99)
            matches = re.findall(r"\b([3-9]\d{3}(?:\.\d{1,3})?)\b", llm_text)
            tol = self.config.grounding_price_tolerance_usd

        if not matches:
            return True, ["No raw price claims emitted; qualitative/metric grounding OK."]

        details: List[str] = []
        unverified: List[str] = []
        for m in matches:
            val = float(m)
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
        lane: Any = "fast",
        system1_verdict: Optional[System1ProbabilityVerdict] = None,
        account_equity: Optional[float] = None,
        account_currency: Optional[str] = None,
    ) -> Tuple[System1ProbabilityVerdict, System2AgentReview]:
        """Run dual-system (Laya System-1 + FCC System-2) review on a trade candidate."""
        # Backwards-compatible handling if caller passed System1ProbabilityVerdict positionally as 4th arg
        if isinstance(lane, System1ProbabilityVerdict):
            system1_verdict = lane
            lane = "fast"

        compact_state = snapshot.to_compact_state_string()
        sys1 = (
            system1_verdict
            if system1_verdict is not None
            else self.evaluate_system1_laya(compact_state, candidate.action)
        )

        # Fast-Veto: If Laya System-1 has high-confidence rejection, veto early to avoid 15-30s FCC debate latency
        if sys1.setup_quality_choice == "reject_trap" and sys1.setup_quality_confidence >= 0.80:
            return sys1, System2AgentReview(
                reachable=True,
                model_used="laya_system1_fast_veto",
                stance="VETO",
                summary=f"Laya System-1 intuition vetoed trade: market structure is {sys1.regime_choice} with unfavorable setup quality (conf={sys1.setup_quality_confidence:.2f}).",
                risk_notes=[f"Fast intuition veto (conf={sys1.setup_quality_confidence:.2f})"],
                grounding_passed=True,
                grounding_details=["Laya System-1 fast heuristic veto"],
                latency_ms=sys1.latency_ms,
                attempted_models=["laya_system1"],
            )

        ref_p = candidate.entry_price if candidate.entry_price > 0 else (snapshot.bid if snapshot.bid > 0 else 2350.0)
        d = 5 if ref_p < 10.0 else (3 if ref_p < 1000.0 else 2)

        prompt = (
            f"You are the Chief Multi-Asset ({snapshot.symbol}) Risk & Strategy Auditor.\n"
            "Analyze ONLY the exact observed data below. Do NOT invent any price level not listed below.\n"
            f"OBSERVED_STATE: {compact_state}\n"
            f"CANDIDATE: strategy={candidate.strategy_id}, action={candidate.action}, "
            f"entry={candidate.entry_price:.{d}f}, sl={candidate.stop_loss:.{d}f}, "
            f"tp1={candidate.take_profit_1:.{d}f}, rr={candidate.reward_risk_ratio:.2f}\n"
            f"RISK_GOVERNOR: approved={risk_decision.approved}, venue={risk_decision.target_execution_venue}, "
            f"lot={risk_decision.approved_lot:.2f}, passed={len(risk_decision.passed_gates)}, "
            f"rejected={risk_decision.rejected_reasons}\n"
            f"SYSTEM1_LAYA: regime={sys1.regime_choice} ({sys1.regime_confidence:.2f}), "
            f"quality={sys1.setup_quality_choice} ({sys1.setup_quality_confidence:.2f}), "
            f"conviction_tier={sys1.conviction_tier_score:.2f}/4.0, fakeout_prob={sys1.fakeout_risk_noul:.2f}\n\n"
            "Respond strictly in compact JSON with keys: "
            '{"stance": "CONFIRM|CAUTION|VETO", "summary": "<one concise sentence citing observed numbers>", "risk_notes": ["<note1>", "<note2>"]}'
        )

        ok, model_used, raw_text, latency_ms, attempted = self.call_fcc_messages(
            prompt=prompt, lane=lane, max_tokens=384
        )
        if not ok:
            # Fail closed: with 300+ lane failures logged, a CAUTION stance let every
            # unreviewed candidate through on the governor alone. An unreachable reviewer
            # is an absent reviewer, not an approval.
            return sys1, System2AgentReview(
                reachable=False,
                model_used="none",
                stance="VETO",
                summary="FCC Server lanes unreachable; live entry vetoed until a reviewer answers.",
                risk_notes=[
                    "No AI review was obtained; the deterministic governor alone is not an approval.",
                    f"Attempted models: {', '.join(attempted) if attempted else 'none'}.",
                ],
                grounding_passed=False,
                grounding_details=["Offline fallback: review unavailable"],
                latency_ms=latency_ms,
                attempted_models=attempted,
            )

        stance = "VETO"
        summary = raw_text
        risk_notes: List[str] = []
        parsed_valid_stance = False

        # Parse JSON block strictly; malformed JSON must fail closed to VETO
        json_match = re.search(r"\{[\s\S]*\}", raw_text)
        if json_match:
            try:
                parsed = json.loads(json_match.group(0))
                raw_st = str(parsed.get("stance") or parsed.get("arbitrator_stance") or "").upper()
                if raw_st in ("CONFIRM", "CAUTION", "VETO"):
                    stance = raw_st
                    parsed_valid_stance = True
                if parsed.get("summary"):
                    summary = str(parsed["summary"])
                elif parsed.get("bull_thesis") or parsed.get("bear_critique"):
                    summary = f"{parsed.get('bull_thesis', '')} {parsed.get('bear_critique', '')}".strip()
                if isinstance(parsed.get("risk_notes"), list):
                    risk_notes = [str(x) for x in parsed["risk_notes"][:4]]
                elif isinstance(parsed.get("risk_warnings"), list):
                    risk_notes = [str(x) for x in parsed["risk_warnings"][:4]]
            except Exception:
                # Malformed JSON -> fail closed to VETO
                parsed_valid_stance = False
        elif "{" not in raw_text:
            # Plain prose fallback ONLY for explicit non-negated stances; fail closed on negation
            upper_raw = raw_text.upper()
            negated_confirm = bool(
                re.search(
                    r"\b(DO\s+NOT|DON'T|CANNOT|CAN'T|NEVER|NOT|NO|REFUSE\s+TO|UNABLE\s+TO|DECLINE\s+TO)\s+(CONFIRM|APPROVE|TRADE|ENTER)\b",
                    upper_raw,
                )
            )
            if negated_confirm or re.search(r"\bVETO\b", upper_raw):
                stance = "VETO"
                parsed_valid_stance = True
            elif re.search(r"\bCAUTION\b", upper_raw):
                stance = "CAUTION"
                parsed_valid_stance = True
            elif re.search(r"^\s*CONFIRM\b", upper_raw):
                stance = "CONFIRM"
                parsed_valid_stance = True

        if not parsed_valid_stance:
            stance = "VETO"
            risk_notes.append(
                "System-2 reviewer output lacked valid structured JSON stance; failing closed to VETO."
            )

        grounding_ok, grounding_details = self.verify_evidence_grounding(
            summary + " " + " ".join(risk_notes), snapshot, candidate
        )
        if not grounding_ok and self.config.require_evidence_grounding:
            stance = "VETO"
            risk_notes.append("Evidence Grounding Gate vetoed an unverified price number in LLM output.")

        if stance == "VETO" and not any("VETO" in n.upper() for n in risk_notes):
            risk_notes.append("System-2 reviewer issued VETO.")

        # Multi-Agent Debate Committee (skip Stage-2 debate HTTP call if Stage-1 already VETOed)
        debate_result: Optional[DebateRoundResult] = None
        if self.config.enable_multi_agent_debate and stance != "VETO":
            debate_result = self.conduct_multi_agent_debate(
                snapshot=snapshot,
                candidate=candidate,
                risk_decision=risk_decision,
                sys1=sys1,
                lane=lane,
                account_equity=account_equity,
                account_currency=account_currency,
            )
            if debate_result is not None:
                if debate_result.arbitrator_stance == "VETO":
                    stance = "VETO"
                    risk_notes.append("Multi-Agent Committee (Chief Arbitrator) issued VETO.")
                elif debate_result.arbitrator_stance == "CAUTION" and stance == "CONFIRM":
                    stance = "CAUTION"
                    risk_notes.append("Multi-Agent Committee issued CAUTION (hedged sizing).")
                if debate_result.risk_warnings:
                    risk_notes.extend([w for w in debate_result.risk_warnings if w not in risk_notes][:2])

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
            debate_result=debate_result,
        )

    def conduct_multi_agent_debate(
        self,
        snapshot: MultiTimeframeGoldSnapshot,
        candidate: TradeSignalCandidate,
        risk_decision: RiskGateDecision,
        sys1: System1ProbabilityVerdict,
        lane: str = "fast",
        account_equity: Optional[float] = None,
        account_currency: Optional[str] = None,
    ) -> Optional[DebateRoundResult]:
        """Conduct an institutional multi-agent debate (Bull Analyst vs Bear Skeptic vs Chief Arbitrator).

        Synthesizes core paradigms from TradingAgents & Vibe-Trading:
        1. Bull Researcher: Builds the argument for candidate trade execution based on trend,
           order block/FVG support, and favorable reward-to-risk geometry.
        2. Bear Skeptic (Red Team): Identifies failure modes, higher-timeframe resistance barriers,
           impending rollover swap costs, and liquidity sweep exhaustion traps.
        3. Chief Arbitrator: Synthesizes arguments, resolves conflicts, issues an authoritative stance
           (CONFIRM, CAUTION, VETO), assigns conviction scores (0.0 to 1.0), and calibrates a position
           sizing multiplier (0.5x to 1.0x).
        """
        if not self.config.enable_multi_agent_debate:
            return None

        compact_state = snapshot.to_compact_state_string()
        ref_p = candidate.entry_price if candidate.entry_price > 0 else (snapshot.bid if snapshot.bid > 0 else 2350.0)
        d = 5 if ref_p < 10.0 else (3 if ref_p < 1000.0 else 2)

        eff_equity = account_equity
        if eff_equity is None and risk_decision.risk_amount_currency > 0 and risk_decision.risk_pct_of_equity > 0:
            eff_equity = round(risk_decision.risk_amount_currency / (risk_decision.risk_pct_of_equity / 100.0), 2)
        eff_ccy = (account_currency or "USD").strip().upper()
        ccy_unit_note = (
            " (Exness Cent USC: 100 USC = $1.00 USD; on XAUUSDc 0.01 lot = 1.00 USC per $1.00 move)"
            if eff_ccy == "USC"
            else ""
        )
        capital_line = (
            f"ACCOUNT_CAPITAL: equity={eff_equity:.2f} {eff_ccy}{ccy_unit_note}, "
            f"risk_amount={risk_decision.risk_amount_currency:.2f} {eff_ccy} ({risk_decision.risk_pct_of_equity:.2f}%)\n"
            if eff_equity is not None
            else f"ACCOUNT_CAPITAL: currency={eff_ccy}{ccy_unit_note}, risk_amount={risk_decision.risk_amount_currency:.2f} ({risk_decision.risk_pct_of_equity:.2f}%)\n"
        )

        debate_prompt = (
            f"You are the Institutional Multi-Agent ({snapshot.symbol}) Trading Committee consisting of three distinct expert roles:\n"
            "1. BULL RESEARCHER: Advocates for executing the trade candidate. Focuses on trend momentum, order block/FVG confluence, and reward-to-risk geometry.\n"
            "2. BEAR SKEPTIC: Red Team risk analyst. Strictly scrutinizes weaknesses, liquidity sweep traps, HTF counter-trend pressure, swap/rollover drag, and spread expansion.\n"
            "3. CHIEF ARBITRATOR: Impartial judge. Weighs both arguments against observed reality, assigns a conviction score, sizing multiplier, and final stance.\n\n"
            f"OBSERVED_STATE: {compact_state}\n"
            f"{capital_line}"
            f"CANDIDATE: strategy={candidate.strategy_id}, action={candidate.action}, "
            f"entry={candidate.entry_price:.{d}f}, sl={candidate.stop_loss:.{d}f}, "
            f"tp1={candidate.take_profit_1:.{d}f}, rr={candidate.reward_risk_ratio:.2f}\n"
            f"RISK_GOVERNOR: approved={risk_decision.approved}, venue={risk_decision.target_execution_venue}, "
            f"lot={risk_decision.approved_lot:.2f} (already quantitatively sized from equity & active open positions)\n"
            f"SYSTEM1_LAYA: regime={sys1.regime_choice} ({sys1.regime_confidence:.2f}), "
            f"quality={sys1.setup_quality_choice} ({sys1.setup_quality_confidence:.2f}), "
            f"conviction_tier={sys1.conviction_tier_score:.2f}/4.0, fakeout_prob={sys1.fakeout_risk_noul:.2f}\n\n"
            "Analyze ONLY observed numbers above. Do NOT invent prices.\n"
            "Stance rubric: CONFIRM (sizing_multiplier 1.0) when structure/regime & R:R are sound; CAUTION (sizing_multiplier 0.85-0.95) only for minor headwinds; VETO when setup is structurally flawed. Leave suggested_lot as null so quantitative lot sizing is preserved.\n"
            "Output strictly valid JSON matching this schema:\n"
            "{\n"
            '  "bull_thesis": "<2 concise sentences defending the trade>",\n'
            '  "bear_critique": "<2 concise sentences attacking risks and failure modes>",\n'
            '  "arbitrator_stance": "CONFIRM|CAUTION|VETO",\n'
            '  "conviction_score": <float between 0.0 and 1.0>,\n'
            '  "sizing_multiplier": <float between 0.5 and 1.0>,\n'
            '  "suggested_lot": null,\n'
            '  "key_arguments": ["<arg1>", "<arg2>"],\n'
            '  "risk_warnings": ["<warning1>", "<warning2>"]\n'
            "}"
        )

        ok, model_used, raw_text, latency_ms, attempted = self.call_fcc_messages(
            prompt=debate_prompt, lane=lane, max_tokens=512
        )
        if not ok:
            return DebateRoundResult(
                reachable=False,
                bull_thesis="FCC unreachable for debate round",
                bear_critique="FCC unreachable for debate round",
                arbitrator_stance="VETO",
                conviction_score=0.0,
                sizing_multiplier=0.0,
                key_arguments=["Debate committee did not convene; no conviction was established."],
                risk_warnings=["Debate ran offline; an unheld committee cannot approve an entry."],
                models_used=[],
                latency_ms=latency_ms,
                grounding_passed=False,
                grounding_details=["Offline fallback"],
            )

        bull_thesis = ""
        bear_critique = ""
        arbitrator_stance = "VETO"
        conviction_score = 0.0
        sizing_multiplier = 0.0
        suggested_lot: Optional[float] = None
        key_arguments: List[str] = []
        risk_warnings: List[str] = []
        parsed_valid_debate = False

        json_match = re.search(r"\{[\s\S]*\}", raw_text)
        if json_match:
            try:
                data = json.loads(json_match.group(0))
                bull_thesis = str(data.get("bull_thesis", ""))
                bear_critique = str(data.get("bear_critique", ""))
                parsed_stance = str(data.get("arbitrator_stance") or data.get("stance") or "").upper()
                if parsed_stance in ("CONFIRM", "CAUTION", "VETO"):
                    arbitrator_stance = parsed_stance
                    parsed_valid_debate = True
                    conviction_score = 0.70 if risk_decision.approved else 0.30
                    sizing_multiplier = 1.0
                if "conviction_score" in data:
                    try:
                        conviction_score = float(data["conviction_score"])
                        conviction_score = max(0.0, min(1.0, conviction_score))
                    except (ValueError, TypeError):
                        pass
                if "sizing_multiplier" in data:
                    try:
                        sizing_multiplier = float(data["sizing_multiplier"])
                        sizing_multiplier = max(0.5, min(1.0, sizing_multiplier))
                    except (ValueError, TypeError):
                        pass
                if "suggested_lot" in data and data["suggested_lot"] is not None:
                    try:
                        suggested_lot_val = float(data["suggested_lot"])
                        if suggested_lot_val > 0.0:
                            suggested_lot = suggested_lot_val
                    except (ValueError, TypeError):
                        pass
                if isinstance(data.get("key_arguments"), list):
                    key_arguments = [str(x) for x in data["key_arguments"][:4]]
                if isinstance(data.get("risk_warnings"), list):
                    risk_warnings = [str(x) for x in data["risk_warnings"][:4]]
            except Exception:
                pass
        if not parsed_valid_debate:
            risk_warnings.append("Debate response lacked valid JSON with arbitrator_stance; defaulting to VETO.")

        if conviction_score < self.config.debate_min_conviction_threshold and arbitrator_stance == "CONFIRM":
            arbitrator_stance = "CAUTION"
            risk_warnings.append(
                f"Conviction ({conviction_score:.2f}) below threshold ({self.config.debate_min_conviction_threshold:.2f}); stance degraded to CAUTION."
            )

        combined_text = f"{bull_thesis} {bear_critique} {' '.join(key_arguments)} {' '.join(risk_warnings)}"
        grounding_ok, grounding_details = self.verify_evidence_grounding(
            combined_text, snapshot, candidate
        )
        if not grounding_ok and self.config.require_evidence_grounding:
            arbitrator_stance = "VETO"
            sizing_multiplier = 0.5
            risk_warnings.append("Evidence Grounding Gate vetoed unverified price numbers in debate.")

        return DebateRoundResult(
            reachable=True,
            bull_thesis=bull_thesis[:500],
            bear_critique=bear_critique[:500],
            arbitrator_stance=arbitrator_stance,
            conviction_score=conviction_score,
            sizing_multiplier=sizing_multiplier,
            key_arguments=key_arguments,
            risk_warnings=risk_warnings,
            models_used=[model_used],
            latency_ms=latency_ms,
            grounding_passed=grounding_ok,
            grounding_details=grounding_details,
            suggested_lot=suggested_lot,
        )
