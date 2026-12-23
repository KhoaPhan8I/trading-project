"""Deterministic on-chart Risk Manager (hard caps + uncertainty abstain).

Independent of any LLM output: even if the FCC council returns an aggressive
``BUY``/``SELL`` with arbitrary levels and confidence, these hard rules decide
whether a paper order may be opened.  The limits are intentionally tighter
than the legacy autonomous system (see ``RiskLimits.from_system_config``) and
can only be tightened by config, never loosened beyond the on-chart defaults.

Veto codes (stable, shown in the on-chart event log):
    KILL_SWITCH              - emergency stop engaged
    DAILY_LOSS_STOP          - daily loss budget exhausted
    DAILY_ENTRY_CAP          - max paper entries for the day reached
    MAX_POSITIONS            - max simultaneous on-chart positions reached
    SPREAD_FILTER            - spread wider than allowed
    LOW_CONFIDENCE           - council confidence below threshold (abstain)
    HIGH_UNCERTAINTY         - council uncertainty above threshold (abstain)
    INVALID_LEVELS           - missing/inconsistent entry/SL/TP
    ENTRY_TOO_FAR_FROM_MARKET- entry deviates too far from bid/ask
    SL_DISTANCE_OUT_OF_BOUNDS- SL distance outside [min, max]
    RR_TOO_LOW               - reward/risk ratio below minimum
    LOT_BELOW_MIN            - risk-budget lot size below broker minimum
    RISK_PCT_EXCEEDS_CAP     - computed risk % exceeds hard max
    NO_POSITION              - CLOSE requested while flat
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

ENTRY_ACTIONS = ("BUY", "SELL")
NO_TRADE_ACTIONS = ("WAIT", "HOLD")


@dataclass
class RiskLimits:
    """Hard caps for the on-chart AGI loop.  Safe defaults are deliberate."""

    risk_per_trade_pct: float = 0.5          # target risk per trade (% of equity)
    max_risk_per_trade_pct: float = 1.0      # absolute ceiling (% of equity)
    max_risk_amount_currency: float = 50.0   # absolute ceiling per trade
    max_daily_loss_pct: float = 3.0          # daily loss stop (% of day-start equity)
    max_positions: int = 1                   # simultaneous today positions
    max_daily_entries: int = 3               # paper entries per day
    max_spread_usd: float = 0.60             # spread filter (USD price units)
    min_confidence: float = 0.55             # abstain below this confidence
    max_uncertainty: float = 0.55            # abstain above this uncertainty
    min_rr: float = 1.2                      # minimum reward:risk
    min_sl_distance_usd: float = 0.50
    max_sl_distance_usd: float = 50.0
    max_entry_deviation_usd: float = 5.0     # max |entry - market| sanity bound
    min_lot: float = 0.01
    max_lot: float = 1.0
    lot_step: float = 0.01
    contract_size: float = 100.0             # XAUUSD: 100 oz per lot

    @classmethod
    def from_system_config(cls, cfg: Any) -> "RiskLimits":
        """Derive on-chart caps from ``SystemConfig`` (tighten-only).

        ``cfg.risk`` is a ``RiskGovernorConfig``.  Values from config can only
        reduce the on-chart defaults; the aggressive legacy settings (5% risk,
        18% daily loss, 3 positions) therefore never leak onto the chart.
        """
        base = cls()
        r = getattr(cfg, "risk", None)
        if r is None:
            return base
        try:
            max_risk = min(base.max_risk_per_trade_pct, float(getattr(r, "max_risk_per_trade_pct", base.max_risk_per_trade_pct)))
            max_daily = min(base.max_daily_loss_pct, float(getattr(r, "max_daily_loss_pct", base.max_daily_loss_pct)))
            max_positions = min(base.max_positions, max(1, int(getattr(r, "max_open_positions", base.max_positions))))
            max_entries = min(base.max_daily_entries, max(1, int(getattr(r, "max_daily_entries", base.max_daily_entries))))
            max_lot = min(base.max_lot, max(base.min_lot, float(getattr(r, "hard_max_lot", base.max_lot))))
            min_lot = max(base.min_lot, min(base.max_lot, float(getattr(r, "min_lot", base.min_lot))))
            risk_pct = min(base.risk_per_trade_pct, max_risk)
            return cls(
                risk_per_trade_pct=risk_pct,
                max_risk_per_trade_pct=max_risk,
                max_risk_amount_currency=base.max_risk_amount_currency,
                max_daily_loss_pct=max_daily,
                max_positions=max_positions,
                max_daily_entries=max_entries,
                max_spread_usd=base.max_spread_usd,
                min_confidence=base.min_confidence,
                max_uncertainty=base.max_uncertainty,
                min_rr=base.min_rr,
                min_sl_distance_usd=base.min_sl_distance_usd,
                max_sl_distance_usd=base.max_sl_distance_usd,
                max_entry_deviation_usd=base.max_entry_deviation_usd,
                min_lot=min_lot,
                max_lot=max_lot,
                lot_step=base.lot_step,
                contract_size=base.contract_size,
            )
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return base

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RiskDecision:
    """Risk manager verdict for a council decision."""

    approved: bool
    action: str
    proposed_action: str
    lot: float = 0.0
    risk_amount: float = 0.0
    risk_pct: float = 0.0
    rr: float = 0.0
    sl_distance: float = 0.0
    tp_distance: float = 0.0
    effective_risk_pct: float = 0.0
    veto_reasons: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _r(value: float, digits: int = 4) -> float:
    return float(round(float(value), digits))


def _num(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def effective_risk_pct(limits: RiskLimits, requested: Optional[float] = None) -> float:
    """Clamp a requested risk % into ``[0, max_risk_per_trade_pct]``."""
    req = limits.risk_per_trade_pct if requested is None else _num(requested, limits.risk_per_trade_pct)
    return max(0.0, min(req, limits.max_risk_per_trade_pct))


def daily_loss_breached(daily_pnl: float, day_start_equity: float, max_daily_loss_pct: float) -> bool:
    """True when the daily loss stop is hit (daily PnL <= -max% of start equity)."""
    base = max(float(day_start_equity), 1e-9)
    loss_pct = -min(0.0, float(daily_pnl)) / base * 100.0
    return loss_pct >= float(max_daily_loss_pct) - 1e-12


def spread_ok(spread_usd: float, max_spread_usd: float) -> bool:
    return float(spread_usd) <= float(max_spread_usd) + 1e-12


def size_lot(limits: RiskLimits, equity: float, risk_pct: float, sl_distance: float) -> Dict[str, float]:
    """Deterministic lot sizing from equity, risk % and SL distance.

    Returns ``{"lot", "risk_amount", "risk_pct", "budget"}``.  ``lot`` can be
    0.0 when the risk budget is too small for ``min_lot``.
    """
    equity = max(float(equity), 1e-9)
    sl_distance = float(sl_distance)
    if sl_distance <= 0:
        return {"lot": 0.0, "risk_amount": 0.0, "risk_pct": 0.0, "budget": 0.0}
    rp = effective_risk_pct(limits, risk_pct)
    budget = min(equity * rp / 100.0, limits.max_risk_amount_currency)
    raw_lot = budget / (sl_distance * limits.contract_size)
    step = limits.lot_step if limits.lot_step > 0 else 0.01
    # Floor to lot step (never round risk up).
    steps = math.floor(raw_lot / step + 1e-9)
    lot = round(steps * step, 8)
    lot = min(lot, limits.max_lot)
    if lot + 1e-12 < limits.min_lot:
        return {"lot": 0.0, "risk_amount": 0.0, "risk_pct": 0.0, "budget": budget}
    risk_amount = lot * sl_distance * limits.contract_size
    risk_pct_actual = risk_amount / equity * 100.0
    return {
        "lot": round(lot, 4),
        "risk_amount": _r(risk_amount, 2),
        "risk_pct": _r(risk_pct_actual, 4),
        "budget": _r(budget, 2),
    }


class RiskManager:
    """Deterministic gatekeeper for on-chart paper execution."""

    def __init__(self, limits: Optional[RiskLimits] = None) -> None:
        self.limits = limits or RiskLimits()

    def evaluate(
        self,
        *,
        decision: Dict[str, Any],
        account: Dict[str, Any],
        positions: Optional[List[Dict[str, Any]]] = None,
        quote: Optional[Dict[str, Any]] = None,
        confidence: Optional[float] = None,
        uncertainty: Optional[float] = None,
        atr: Optional[float] = None,
        kill_switch: bool = False,
        daily_entries: int = 0,
        requested_risk_pct: Optional[float] = None,
    ) -> RiskDecision:
        L = self.limits
        positions = positions or []
        quote = quote or {}
        action = str(decision.get("action", "WAIT") or "WAIT").strip().upper()
        proposed = action
        entry = _num(decision.get("entry"))
        sl = _num(decision.get("sl"))
        tp = _num(decision.get("tp"))
        equity = max(_num(account.get("equity")), 0.0)
        day_start = _num(account.get("day_start_equity"), equity - _num(account.get("daily_pnl")))
        day_start = max(day_start, 1.0)
        daily_pnl = _num(account.get("daily_pnl"))
        bid = _num(quote.get("bid"))
        ask = _num(quote.get("ask"))
        spread = _num(quote.get("spread"), max(0.0, ask - bid))

        veto: List[str] = []
        warnings: List[str] = []

        # Pass-through non-entry actions.
        if action in NO_TRADE_ACTIONS:
            return RiskDecision(approved=False, action=action, proposed_action=proposed,
                                warnings=["NO_TRADE_ACTION"])
        if action == "CLOSE":
            if not positions:
                return RiskDecision(approved=False, action="WAIT", proposed_action=proposed,
                                    veto_reasons=["NO_POSITION"])
            return RiskDecision(approved=True, action="CLOSE", proposed_action=proposed)
        if action not in ENTRY_ACTIONS:
            return RiskDecision(approved=False, action="WAIT", proposed_action=proposed,
                                veto_reasons=["INVALID_ACTION"])

        # --- Hard deterministic gates --------------------------------------
        if kill_switch:
            veto.append("KILL_SWITCH")
        if daily_loss_breached(daily_pnl, day_start, L.max_daily_loss_pct):
            veto.append("DAILY_LOSS_STOP")
        if int(daily_entries) >= int(L.max_daily_entries):
            veto.append("DAILY_ENTRY_CAP")
        if len(positions) >= int(L.max_positions):
            veto.append("MAX_POSITIONS")
        if not spread_ok(spread, L.max_spread_usd):
            veto.append("SPREAD_FILTER")

        conf = _num(confidence, 0.0) if confidence is not None else _num(decision.get("confidence"), 0.0)
        unc = _num(uncertainty, 1.0 - conf) if uncertainty is not None else _num(decision.get("uncertainty"), 1.0 - conf)
        if conf < L.min_confidence:
            veto.append("LOW_CONFIDENCE")
        if unc > L.max_uncertainty:
            veto.append("HIGH_UNCERTAINTY")

        # --- Level sanity ---------------------------------------------------
        levels_ok = entry > 0.0 and sl > 0.0 and tp > 0.0
        if levels_ok:
            if action == "BUY":
                levels_ok = sl < entry < tp
            else:
                levels_ok = tp < entry < sl
        if not levels_ok:
            veto.append("INVALID_LEVELS")
            return RiskDecision(approved=False, action="WAIT", proposed_action=proposed,
                                veto_reasons=veto, warnings=warnings)

        sl_distance = abs(entry - sl)
        tp_distance = abs(tp - entry)
        if sl_distance < L.min_sl_distance_usd or sl_distance > L.max_sl_distance_usd:
            veto.append("SL_DISTANCE_OUT_OF_BOUNDS")

        ref = ask if (action == "BUY" and ask > 0) else (bid if (action == "SELL" and bid > 0) else (bid + ask) / 2.0 if bid + ask > 0 else 0.0)
        if ref > 0.0 and abs(entry - ref) > L.max_entry_deviation_usd + 1e-9:
            veto.append("ENTRY_TOO_FAR_FROM_MARKET")

        rr = tp_distance / sl_distance if sl_distance > 0 else 0.0
        if rr < L.min_rr - 1e-12:
            veto.append("RR_TOO_LOW")

        # Size from the executable fill price (ask for BUY, bid for SELL) so
        # the *actual* risk including the spread never exceeds the hard cap.
        fill = ask if (action == "BUY" and ask > 0) else (bid if (action == "SELL" and bid > 0) else ref)
        sizing_distance = abs(fill - sl) if (fill > 0 and abs(fill - sl) > 1e-9) else sl_distance
        rr_exec = abs(tp - fill) / sizing_distance if (fill > 0 and sizing_distance > 0) else rr
        if rr_exec < L.min_rr - 1e-12 and "RR_TOO_LOW" not in veto:
            veto.append("RR_TOO_LOW")

        # --- Sizing ---------------------------------------------------------
        sized = size_lot(L, equity, effective_risk_pct(L, requested_risk_pct), sizing_distance) if sizing_distance > 0 else {
            "lot": 0.0, "risk_amount": 0.0, "risk_pct": 0.0, "budget": 0.0}
        lot = sized["lot"]
        if lot <= 0.0 and sizing_distance > 0:
            veto.append("LOT_BELOW_MIN")
        if lot > 0.0 and sized["risk_pct"] > L.max_risk_per_trade_pct + 1e-6:
            veto.append("RISK_PCT_EXCEEDS_CAP")
        if lot > 0.0 and atr is not None and sl_distance > 3.0 * max(float(atr), 0.01):
            warnings.append("SL_WIDE_VS_ATR")

        if veto:
            return RiskDecision(
                approved=False,
                action="WAIT",
                proposed_action=proposed,
                lot=0.0,
                risk_amount=0.0,
                risk_pct=0.0,
                rr=_r(rr, 3),
                sl_distance=_r(sl_distance, 3),
                tp_distance=_r(tp_distance, 3),
                effective_risk_pct=effective_risk_pct(L, requested_risk_pct),
                veto_reasons=veto,
                warnings=warnings,
            )
        return RiskDecision(
            approved=True,
            action=action,
            proposed_action=proposed,
            lot=float(lot),
            risk_amount=float(sized["risk_amount"]),
            risk_pct=float(sized["risk_pct"]),
            rr=_r(rr, 3),
            sl_distance=_r(sl_distance, 3),
            tp_distance=_r(tp_distance, 3),
            effective_risk_pct=effective_risk_pct(L, requested_risk_pct),
            warnings=warnings,
        )
