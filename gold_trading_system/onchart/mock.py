"""Deterministic mock FCC client for the on-chart demo mode (no live model).

``--mock`` wires this client so ``AGI_OnChart.mq5`` can render a complete
chart demo (council votes, regime, confidence, proposal, paper position,
event log) without MT5 ticks or the FCC gateway.  The mock reads the same
context block the real prompt embeds and produces a schema-valid JSON reply.
"""
from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, List, Optional

from gold_trading_system.onchart.fcc import FCCCompletion, FCCHealth
from gold_trading_system.onchart.prompts import CONTEXT_BEGIN, CONTEXT_END

MOCK_MODEL = "mock/demo-council-v1"


class MockFCCClient:
    """Offline stand-in for :class:`gold_trading_system.onchart.fcc.FCCClient`."""

    def __init__(
        self,
        *,
        fail_health: bool = False,
        fail_complete: bool = False,
        bad_json: bool = False,
        latency_ms: float = 9.5,
        model: str = MOCK_MODEL,
        bias: Optional[str] = None,
    ) -> None:
        self.fail_health = bool(fail_health)
        self.fail_complete = bool(fail_complete)
        self.bad_json = bool(bad_json)
        self.latency_ms = float(latency_ms)
        self.model = model
        self.primary_model = model
        self.base_url = "mock://fcc"
        self.bias = bias  # optional "BULL" / "BEAR" override for tests
        self.calls = 0

    def health(self) -> FCCHealth:
        if self.fail_health:
            return FCCHealth(False, self.latency_ms, self.base_url, self.model, "mock health failure")
        return FCCHealth(True, self.latency_ms, self.base_url, self.model, "")

    def _extract_context(self, prompt: str) -> Dict[str, Any]:
        try:
            start = prompt.index(CONTEXT_BEGIN) + len(CONTEXT_BEGIN)
            end = prompt.index(CONTEXT_END, start)
            data = json.loads(prompt[start:end].strip())
            return data if isinstance(data, dict) else {}
        except (ValueError, TypeError):
            return {}

    def complete(self, prompt: str, *, max_tokens: Optional[int] = None, lane: str = "fast") -> FCCCompletion:
        self.calls += 1
        if self.fail_complete:
            return FCCCompletion(False, error="mock completion failure", latency_ms=self.latency_ms,
                                 model=self.model, attempts=[self.model])
        if self.bad_json:
            return FCCCompletion(True, text="Xin lỗi, tôi chưa thể đưa ra quyết định lúc này.",
                                 model=self.model, latency_ms=self.latency_ms, attempts=[self.model])
        ctx = self._extract_context(prompt)
        ind = (ctx.get("market") or {}).get("indicators") or {}
        price = ctx.get("price") or {}
        bids = float(price.get("bid") or ind.get("close") or 2650.0)
        asks = float(price.get("ask") or bids)
        mid = round((bids + asks) / 2.0, 2) if asks else round(bids, 2)
        close = round(float(ind.get("close") or mid), 2)
        ema20 = float(ind.get("ema20", close))
        ema50 = float(ind.get("ema50", close))
        atr = max(0.5, float(ind.get("atr14", 1.2)))
        rsi = float(ind.get("rsi14", 50.0))

        if self.bias == "BEAR":
            bullish = False
        elif self.bias == "BULL":
            bullish = True
        else:
            bullish = ema20 >= ema50

        action = "BUY" if bullish else "SELL"
        entry = close
        sl_dist = round(max(1.2 * atr, 1.0), 2)
        tp_dist = round(max(2.4 * atr, 2.5), 2)
        if action == "BUY":
            sl = round(entry - sl_dist, 2)
            tp = round(entry + tp_dist, 2)
        else:
            sl = round(entry + sl_dist, 2)
            tp = round(entry - tp_dist, 2)

        stance = "BULL" if action == "BUY" else "BEAR"
        conf = 0.74 if abs(ema20 - ema50) > 0.05 else 0.58
        payload: Dict[str, Any] = {
            "regime": "TREND_UP" if action == "BUY" else "TREND_DOWN",
            "roles": [
                {
                    "role": "structure-analyst",
                    "stance": stance,
                    "confidence": round(conf, 2),
                    "summary": f"EMA20 {ema20:.2f} vs EMA50 {ema50:.2f}, RSI {rsi:.1f} -> {stance}",
                },
                {
                    "role": "risk-manager",
                    "stance": "NEUTRAL",
                    "confidence": 0.66,
                    "summary": "Trong hạn mức rủi ro; đề xuất lot do Risk Manager cứng quyết định",
                },
                {
                    "role": "execution-trader",
                    "stance": stance,
                    "confidence": round(conf - 0.04, 2),
                    "summary": f"{action} @ {entry:.2f} SL {sl:.2f} TP {tp:.2f} (ATR {atr:.2f})",
                },
            ],
            "confidence": round(conf, 2),
            "uncertainty": round(1.0 - conf, 2),
            "action": action,
            "entry": entry,
            "sl": sl,
            "tp": tp,
            "rationale": f"Mock demo: EMA20 {'>' if bullish else '<'} EMA50, RSI {rsi:.1f}, ATR {atr:.2f}.",
            "lessons_used": [],
            "memory_note": "Demo: theo xu hướng khi confidence > 0.6; chờ khi bất định cao.",
        }
        return FCCCompletion(
            True,
            text=json.dumps(payload, ensure_ascii=False),
            model=self.model,
            latency_ms=self.latency_ms,
            attempts=[self.model],
        )
