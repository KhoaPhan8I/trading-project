"""Trade Reflector & Memory System (`trade_reflector.py`).

Provides automated post-mortem reflection on settled trades:
1. Analyzes trade execution metrics (PnL, slippage, regime, holding time).
2. Synthesizes causal lessons and actionable constraints to prevent repeat errors.
3. Persists institutional memory atomically to `trade_memory.json` to inform future Bayesian weighting.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Union


@dataclass
class TradeLesson:
    """Actionable lesson extracted from post-mortem trade analysis."""

    trade_id: str
    strategy_id: str
    symbol: str
    direction: str
    outcome: str  # WIN, LOSS, BREAKEVEN
    pnl_usd: float
    regime: str
    holding_seconds: int
    slippage_points: float
    summary: str
    actionable_constraints: List[str] = field(default_factory=list)
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> TradeLesson:
        return cls(
            trade_id=str(data.get("trade_id", "")),
            strategy_id=str(data.get("strategy_id", "")),
            symbol=str(data.get("symbol", "XAUUSDc")),
            direction=str(data.get("direction", "")),
            outcome=str(data.get("outcome", "BREAKEVEN")),
            pnl_usd=float(data.get("pnl_usd", 0.0)),
            regime=str(data.get("regime", "ranging")),
            holding_seconds=int(data.get("holding_seconds", 0)),
            slippage_points=float(data.get("slippage_points", 0.0)),
            summary=str(data.get("summary", "")),
            actionable_constraints=list(data.get("actionable_constraints", [])),
            timestamp=str(
                data.get(
                    "timestamp",
                    datetime.now(timezone.utc).isoformat(),
                )
            ),
        )


class TradeReflector:
    """Extracts lessons from settled trades and persists them into trade memory."""

    def __init__(
        self,
        memory_path: Optional[Union[str, Path]] = None,
        max_memory_entries: int = 1000,
    ):
        self.memory_path = Path(
            memory_path or (Path.cwd() / "data" / "trade_memory.json")
        )
        self.max_memory_entries = max_memory_entries
        self.lessons: List[TradeLesson] = self._load_memory()

    def _load_memory(self) -> List[TradeLesson]:
        if not self.memory_path.is_file():
            return []
        try:
            raw = json.loads(self.memory_path.read_text(encoding="utf-8"))
            return [TradeLesson.from_dict(item) for item in raw]
        except (json.JSONDecodeError, OSError):
            return []

    def _save_memory(self) -> None:
        self.memory_path.parent.mkdir(parents=True, exist_ok=True)
        # Cap memory entries to prevent unbounded growth
        retained = self.lessons[-self.max_memory_entries :]
        payload = [l.to_dict() for l in retained]
        temp_file = self.memory_path.with_suffix(".tmp")
        with temp_file.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.flush()
            try:
                import os
                os.fsync(fh.fileno())
            except OSError:
                pass
        temp_file.replace(self.memory_path)

    def reflect(self, trade_data: Dict[str, Any]) -> TradeLesson:
        """Analyzes a trade record and produces a structured TradeLesson."""
        trade_id = str(trade_data.get("trade_id", "UNKNOWN"))
        strategy_id = str(trade_data.get("strategy_id", "UNKNOWN"))
        symbol = str(trade_data.get("symbol", "XAUUSDc"))
        direction = str(trade_data.get("direction", "BUY"))
        pnl_usd = float(trade_data.get("pnl_usd", 0.0))
        regime = str(trade_data.get("regime", "ranging")).lower()
        holding_seconds = int(trade_data.get("holding_seconds", 0))
        slippage_points = float(trade_data.get("slippage_points", 0.0))

        # 1. Determine outcome
        if pnl_usd > 0.0:
            outcome = "WIN"
        elif pnl_usd < 0.0:
            outcome = "LOSS"
        else:
            outcome = "BREAKEVEN"

        actionable_constraints: List[str] = []
        summary_parts: List[str] = []

        # 2. Analyze slippage
        if slippage_points >= 10.0:
            actionable_constraints.append(
                f"Slippage warning: High slippage ({slippage_points:.1f} pts) encountered. "
                "Require limit orders or wider slippage tolerance."
            )

        # 3. Analyze regime compatibility
        sid_lower = strategy_id.lower()
        is_pullback = "pullback" in sid_lower
        is_breakout = any(
            k in sid_lower
            for k in ("breakout", "momentum", "expansion", "trend")
        )
        is_mean_reversion = (not is_pullback) and any(
            k in sid_lower for k in ("fader", "mean_reversion", "vwap", "sweep")
        )

        if outcome == "LOSS":
            if is_breakout and ("ranging" in regime or "choppy" in regime):
                summary_parts.append(
                    f"Breakout strategy '{strategy_id}' failed in choppy/ranging regime with loss of ${abs(pnl_usd):.2f}."
                )
                actionable_constraints.append(
                    f"Disable breakout execution for '{strategy_id}' during '{regime}' regime."
                )
            elif is_mean_reversion and ("trend" in regime or "crash" in regime):
                summary_parts.append(
                    f"Mean reversion strategy '{strategy_id}' caught against strong trend/momentum with loss of ${abs(pnl_usd):.2f}."
                )
                actionable_constraints.append(
                    f"Disable mean-reversion counter-trend trades during '{regime}' conditions."
                )
            else:
                summary_parts.append(
                    f"Strategy '{strategy_id}' incurred normal risk-managed stop loss of ${abs(pnl_usd):.2f} in {regime} regime."
                )
                actionable_constraints.append(
                    f"Review stop loss distance and volatility scaling for {strategy_id}."
                )
        else:
            if is_mean_reversion:
                summary_parts.append(
                    f"Mean reversion strategy '{strategy_id}' successfully captured profit of ${pnl_usd:.2f} in {regime} regime."
                )
            else:
                summary_parts.append(
                    f"Strategy '{strategy_id}' achieved target win of ${pnl_usd:.2f} in {regime} regime."
                )

        if not summary_parts:
            summary = f"Trade {trade_id} by {strategy_id} concluded with {outcome} (${pnl_usd:.2f})."
        else:
            summary = " ".join(summary_parts)

        lesson = TradeLesson(
            trade_id=trade_id,
            strategy_id=strategy_id,
            symbol=symbol,
            direction=direction,
            outcome=outcome,
            pnl_usd=pnl_usd,
            regime=regime,
            holding_seconds=holding_seconds,
            slippage_points=slippage_points,
            summary=summary,
            actionable_constraints=actionable_constraints,
        )

        # Store in memory
        self.lessons.append(lesson)
        self._save_memory()

        return lesson

    def get_lessons_for_regime(self, regime: str) -> List[TradeLesson]:
        """Retrieves past lessons matching a specific market regime."""
        target = regime.lower()
        return [l for l in self.lessons if target in l.regime.lower()]

    def get_lessons_for_strategy(self, strategy_id: str) -> List[TradeLesson]:
        """Retrieves lessons associated with a specific strategy candidate."""
        return [l for l in self.lessons if l.strategy_id == strategy_id]

    def query_active_constraints(
        self, strategy_id: str, regime: str
    ) -> List[str]:
        """Finds all learned negative constraints that apply to a strategy in the current regime."""
        constraints: List[str] = []
        matching = [
            l
            for l in self.lessons
            if l.strategy_id == strategy_id and regime.lower() in l.regime.lower()
        ]
        for l in matching:
            constraints.extend(l.actionable_constraints)
        return list(set(constraints))

    def evaluate_strategy_regime_risk(
        self,
        strategy_id: str,
        regime: str,
        symbol: Optional[str] = None,
        streak_block_threshold: int = 3,
    ) -> Dict[str, Any]:
        """Analyzes historical lessons for a strategy in a given regime (and optional symbol)
        to determine if trading should be blocked, lot-attenuated, or allowed freely."""
        target_strat = str(strategy_id).strip()
        target_regime = str(regime).strip().lower()
        target_symbol = str(symbol).strip().upper() if symbol and str(symbol).strip() else None

        matching = [
            l
            for l in self.lessons
            if l.strategy_id.lower() == target_strat.lower()
            and target_regime in l.regime.lower()
            and (target_symbol is None or str(l.symbol or "").strip().upper() == target_symbol)
        ]

        total_trades = len(matching)
        if total_trades == 0:
            return {
                "blocked": False,
                "attenuation_factor": 1.0,
                "reason": "No negative lessons recorded for this strategy in this regime.",
                "total_trades": 0,
                "loss_count": 0,
                "win_count": 0,
                "constraints": [],
            }

        # Apply time-decay window: keep recent lessons within 30 days (falling back to all if timestamps invalid)
        now_utc = datetime.now(timezone.utc)
        fresh: List[TradeLesson] = []
        for l in matching:
            try:
                ts = datetime.fromisoformat(str(l.timestamp).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                if (now_utc - ts).total_seconds() <= 30 * 86400:
                    fresh.append(l)
            except Exception:
                fresh.append(l)

        recent = (fresh or matching)[-6:]
        loss_lessons = [l for l in recent if l.outcome == "LOSS"]
        win_lessons = [l for l in recent if l.outcome == "WIN"]
        loss_count = len(loss_lessons)
        win_count = len(win_lessons)
        recent_trades = len(recent)

        constraints: List[str] = []
        seen_c = set()
        for l in recent:
            for c in l.actionable_constraints:
                if c not in seen_c:
                    seen_c.add(c)
                    constraints.append(c)

        # Check for hard block:
        # 1. Explicit structural disable constraint ("Disable breakout execution..." / "Disable mean-reversion...")
        # 2. Sample floor >= streak_limit consecutive losses or >= streak_limit losses with 0 wins in the recent window
        streak_limit = max(1, int(streak_block_threshold or 3))
        has_disable_constraint = any(
            "disable" in c.lower() for c in constraints
        )
        is_consecutive_losses = (
            recent_trades >= streak_limit and all(l.outcome == "LOSS" for l in recent[-streak_limit:])
        )

        if has_disable_constraint or (loss_count >= streak_limit and win_count == 0) or is_consecutive_losses:
            reason = (
                f"Active disable constraint ({[c for c in constraints if 'disable' in c.lower()]})"
                if has_disable_constraint
                else f"Recurring loss pattern ({loss_count} losses / {recent_trades} recent trades, 0 wins) in {regime} regime."
            )
            return {
                "blocked": True,
                "attenuation_factor": 0.0,
                "reason": reason,
                "total_trades": total_trades,
                "loss_count": loss_count,
                "win_count": win_count,
                "constraints": constraints,
            }

        # Check for lot attenuation:
        # Attenuate by 50% when recent losses exceed wins, explicit slippage warning exists,
        # or generic review constraint accompanies non-positive recent net PnL.
        net_recent_pnl = sum(float(getattr(l, "pnl_usd", 0.0) or 0.0) for l in recent)
        has_slippage_caution = any("slippage" in c.lower() for c in constraints)
        has_review_caution = any("review" in c.lower() for c in constraints) and net_recent_pnl <= 0.0
        if loss_count > win_count or has_slippage_caution or has_review_caution:
            reason = f"Past losses ({loss_count}/{recent_trades}) or cautionary constraints in {regime} regime."
            return {
                "blocked": False,
                "attenuation_factor": 0.50,
                "reason": reason,
                "total_trades": total_trades,
                "loss_count": loss_count,
                "win_count": win_count,
                "constraints": constraints,
            }

        return {
            "blocked": False,
            "attenuation_factor": 1.0,
            "reason": f"Favorable or neutral historical performance ({win_count} wins / {total_trades} trades) in {regime} regime.",
            "total_trades": total_trades,
            "loss_count": loss_count,
            "win_count": win_count,
            "constraints": constraints,
        }

