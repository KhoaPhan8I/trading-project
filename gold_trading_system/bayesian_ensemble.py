"""Bayesian Dynamic Multi-Alpha Allocation & Performance Tracking Engine (`bayesian_ensemble.py`).

Provides mathematical rigor to multi-strategy capital allocation and signal consensus:
1. Online Bayesian Beta-Bernoulli update with exponential decay (lambda = 0.94, half-life ~ 11 trades)
   tracking the win-rate distribution of each strategy conditioned on market regime.
2. Dimmer Mechanism: Automatically attenuates or silences strategies whose posterior win probability
   drops below threshold (< 38%) in adverse regimes.
3. Bayesian Consensus Weighting: Resolves directional conflicts and sizes confidence using posterior
   expected edge and uncertainty.
4. Atomic persistence to protect state across session restarts.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from gold_trading_system.strategies import TradeSignalCandidate

DEFAULT_DECAY_FACTOR = 0.94  # Exponential decay per trade
DEFAULT_PRIOR_ALPHA = 2.0     # Beta(2, 2) neutral prior (mean = 0.50)
DEFAULT_PRIOR_BETA = 2.0
MIN_ACTIVE_WIN_RATE = 0.38    # Below this, dimmer reduces weight drastically
BENCHMARK_WIN_RATE = 0.50     # Neutral threshold


@dataclass
class BayesianDistributionState:
    """Beta distribution parameters and historical summary for a strategy in a specific regime."""

    alpha: float = DEFAULT_PRIOR_ALPHA
    beta: float = DEFAULT_PRIOR_BETA
    trade_count: int = 0
    win_count: int = 0
    loss_count: int = 0
    total_pnl_usd: float = 0.0
    last_updated: str = ""
    ewma_r_multiple: float = 0.0
    r_observations: int = 0

    def expected_win_rate(self) -> float:
        """Posterior mean win probability E[theta] = alpha / (alpha + beta)."""
        total = self.alpha + self.beta
        if total <= 0.0:
            return 0.50
        return self.alpha / total

    def variance(self) -> float:
        """Posterior variance Var[theta] = alpha * beta / ((alpha + beta)^2 * (alpha + beta + 1))."""
        a, b = self.alpha, self.beta
        ab = a + b
        if ab <= 0.0:
            return 0.05
        return (a * b) / (ab * ab * (ab + 1.0))

    def standard_deviation(self) -> float:
        return math.sqrt(self.variance())

    def edge_multiplier(self) -> float:
        """Dynamic multiplier (0.0 .. 1.35) based on R-expectancy (when available) or posterior win rate."""
        mean = self.expected_win_rate()
        if self.trade_count < 2:
            return 1.0  # Uninformative prior, neutral sizing

        # When R-multiples are tracked, reward positive expectancy (e.g. 35% WR @ 3R = +0.40R)
        # and penalize negative expectancy (e.g. 60% WR @ 0.3R = -0.22R) rather than raw win rate.
        if self.r_observations >= 2:
            exp_r = float(self.ewma_r_multiple)
            if self.r_observations >= 5 and (exp_r <= -0.45 or (mean < 0.30 and exp_r <= 0.0)):
                return 0.0
            if exp_r < 0.0:
                if self.r_observations < 5:
                    return round(max(0.50, 0.75 + exp_r * 0.5), 3)
                return round(max(0.15, 0.70 + exp_r), 3)
            return round(min(1.35, max(0.80, 1.0 + exp_r * 0.55)), 3)

        # Dimmer mechanism: heavy attenuation for underperforming strategies in this regime
        if mean < MIN_ACTIVE_WIN_RATE:
            if self.trade_count < 5:
                return 0.50
            return 0.25 if mean >= 0.30 else 0.0

        # Normal to superior edge: scaling between 0.70x and 1.35x
        # 50% -> 1.0x, 60% -> 1.20x, 70% -> 1.35x
        delta = mean - BENCHMARK_WIN_RATE
        scale = 1.0 + (delta * 1.75)
        return round(max(0.20, min(1.35, scale)), 3)

    def to_dict(self) -> Dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict) -> BayesianDistributionState:
        return cls(
            alpha=float(data.get("alpha", DEFAULT_PRIOR_ALPHA)),
            beta=float(data.get("beta", DEFAULT_PRIOR_BETA)),
            trade_count=int(data.get("trade_count", 0)),
            win_count=int(data.get("win_count", 0)),
            loss_count=int(data.get("loss_count", 0)),
            total_pnl_usd=float(data.get("total_pnl_usd", 0.0)),
            last_updated=str(data.get("last_updated", "")),
            ewma_r_multiple=float(data.get("ewma_r_multiple", 0.0)),
            r_observations=int(data.get("r_observations", 0)),
        )


class BayesianStrategyWeightTracker:
    """Tracks and updates Bayesian performance distributions across strategies and regimes."""

    def __init__(
        self,
        decay_factor: float = DEFAULT_DECAY_FACTOR,
        prior_alpha: float = DEFAULT_PRIOR_ALPHA,
        prior_beta: float = DEFAULT_PRIOR_BETA,
        persistence_path: Optional[str] = None,
    ) -> None:
        self.decay_factor = max(0.50, min(1.0, decay_factor))
        self.prior_alpha = prior_alpha
        self.prior_beta = prior_beta
        self.persistence_path = persistence_path
        # Map: strategy_id -> regime -> BayesianDistributionState
        self._states: Dict[str, Dict[str, BayesianDistributionState]] = {}

        if self.persistence_path and os.path.exists(self.persistence_path):
            self.load_from_file(self.persistence_path)

    def _normalize_regime(self, regime: Optional[str]) -> str:
        if not regime or not isinstance(regime, str):
            return "GENERAL"
        clean = regime.strip().upper()
        if "BULL" in clean:
            return "TRENDING_BULL"
        if "BEAR" in clean:
            return "TRENDING_BEAR"
        if "RANGE" in clean or "RANGING" in clean:
            return "RANGING"
        if "VOLATILITY" in clean or "SPIKE" in clean:
            return "HIGH_VOLATILITY"
        if "OVERSOLD" in clean:
            return "EXTREME_VWAP_OVERSOLD"
        if "OVERBOUGHT" in clean:
            return "EXTREME_VWAP_OVERBOUGHT"
        return "GENERAL"

    def _state_key(self, regime: Optional[str], symbol: Optional[str] = None) -> str:
        reg_key = self._normalize_regime(regime)
        if symbol and str(symbol).strip():
            return f"{reg_key}@{str(symbol).strip().upper()}"
        return reg_key

    def get_state(
        self,
        strategy_id: str,
        regime: Optional[str] = None,
        symbol: Optional[str] = None,
    ) -> BayesianDistributionState:
        """Retrieve state for strategy in regime (optionally scoped by symbol), initializing with prior if new."""
        key = self._state_key(regime, symbol=symbol)
        if strategy_id not in self._states:
            self._states[strategy_id] = {}
        if key not in self._states[strategy_id]:
            self._states[strategy_id][key] = BayesianDistributionState(
                alpha=self.prior_alpha,
                beta=self.prior_beta,
                last_updated=datetime.now(timezone.utc).isoformat(),
            )
        return self._states[strategy_id][key]

    def _lookup_state(
        self,
        strategy_id: str,
        regime: Optional[str] = None,
        symbol: Optional[str] = None,
    ) -> BayesianDistributionState:
        """Read-only lookup preferring symbol-scoped state, falling back to regime-level state, then neutral prior."""
        strat_map = self._states.get(strategy_id, {})
        if symbol and str(symbol).strip():
            sym_key = self._state_key(regime, symbol=symbol)
            if sym_key in strat_map:
                return strat_map[sym_key]
        reg_key = self._normalize_regime(regime)
        if reg_key in strat_map:
            return strat_map[reg_key]
        return BayesianDistributionState(alpha=self.prior_alpha, beta=self.prior_beta)

    def get_edge_multiplier(
        self,
        strategy_id: str,
        regime: Optional[str] = None,
        symbol: Optional[str] = None,
    ) -> float:
        """Return posterior edge multiplier for `(strategy_id, regime, symbol)`."""
        return self._lookup_state(strategy_id, regime, symbol=symbol).edge_multiplier()

    def _apply_observation(
        self,
        state: BayesianDistributionState,
        is_win: bool,
        pnl_usd: float,
        r_multiple: Optional[float] = None,
    ) -> None:
        new_alpha = (self.decay_factor * state.alpha) + (1.0 if is_win else 0.0)
        new_beta = (self.decay_factor * state.beta) + (0.0 if is_win else 1.0)
        state.alpha = max(0.5, new_alpha)
        state.beta = max(0.5, new_beta)
        state.trade_count += 1
        if is_win:
            state.win_count += 1
        else:
            state.loss_count += 1
        state.total_pnl_usd += float(pnl_usd)
        if r_multiple is not None:
            r_val = float(r_multiple)
            if state.r_observations == 0:
                state.ewma_r_multiple = r_val
            else:
                # Blend recent R-multiples with decay while preserving multi-trade expectancy
                w = max(1.0 - self.decay_factor, 1.0 / (state.r_observations + 1))
                state.ewma_r_multiple = (1.0 - w) * state.ewma_r_multiple + w * r_val
            state.r_observations += 1
        state.last_updated = datetime.now(timezone.utc).isoformat()

    def record_trade_outcome(
        self,
        strategy_id: str,
        regime: Optional[str],
        pnl_usd: float,
        won: Optional[bool] = None,
        symbol: Optional[str] = None,
        r_multiple: Optional[float] = None,
    ) -> BayesianDistributionState:
        """Update Bayesian Beta distribution (and R-expectancy) with exponential decay upon trade resolution."""
        is_win = won if won is not None else (pnl_usd > 0.0)
        state = self.get_state(strategy_id, regime, symbol=symbol)
        self._apply_observation(state, is_win=is_win, pnl_usd=pnl_usd, r_multiple=r_multiple)

        # Also update symbol-level GENERAL or global GENERAL baseline
        reg_key = self._normalize_regime(regime)
        if symbol and str(symbol).strip():
            if reg_key != "GENERAL":
                gen_sym = self.get_state(strategy_id, "GENERAL", symbol=symbol)
                self._apply_observation(gen_sym, is_win=is_win, pnl_usd=pnl_usd, r_multiple=r_multiple)
        elif reg_key != "GENERAL":
            gen_state = self.get_state(strategy_id, "GENERAL")
            self._apply_observation(gen_state, is_win=is_win, pnl_usd=pnl_usd, r_multiple=r_multiple)

        if self.persistence_path:
            self.save_to_file(self.persistence_path)

        return state

    def record_outcome(
        self,
        strategy_id: str,
        regime: Optional[str],
        pnl_usd: float = 0.0,
        won: Optional[bool] = None,
        symbol: Optional[str] = None,
        r_multiple: Optional[float] = None,
    ) -> BayesianDistributionState:
        """Canonical alias for `record_trade_outcome`."""
        return self.record_trade_outcome(
            strategy_id=strategy_id,
            regime=regime,
            pnl_usd=pnl_usd,
            won=won,
            symbol=symbol,
            r_multiple=r_multiple,
        )

    def update_outcome(
        self,
        strategy_id: str,
        regime: Optional[str] = None,
        won: Optional[bool] = None,
        pnl_usd: float = 0.0,
        symbol: Optional[str] = None,
        r_multiple: Optional[float] = None,
    ) -> BayesianDistributionState:
        """Convenience alias for record_trade_outcome."""
        return self.record_trade_outcome(
            strategy_id=strategy_id,
            regime=regime,
            pnl_usd=pnl_usd,
            won=won,
            symbol=symbol,
            r_multiple=r_multiple,
        )

    def compute_regime_weights(
        self,
        strategy_ids: Sequence[str],
        regime: Optional[str] = None,
        symbol: Optional[str] = None,
    ) -> Dict[str, float]:
        """Compute normalized allocation weights (sum to 1.0) across strategies for a given regime."""
        if not strategy_ids:
            return {}
        if len(strategy_ids) == 1:
            return {strategy_ids[0]: 1.0}

        reg_norm = self._normalize_regime(regime)
        raw_scores: Dict[str, float] = {}
        for sid in strategy_ids:
            st = self._lookup_state(sid, regime, symbol=symbol)
            # Edge above neutral baseline, penalized by uncertainty
            mean = st.expected_win_rate()
            std = st.standard_deviation()
            edge = st.edge_multiplier()
            sid_l = sid.lower()
            regime_fit = 1.0
            if reg_norm in ("TRENDING_BULL", "TRENDING_BEAR"):
                if any(k in sid_l for k in ("trend", "pullback", "breakout")):
                    regime_fit = 1.12
                elif any(k in sid_l for k in ("fader", "reversion")):
                    regime_fit = 0.88
            elif reg_norm == "RANGING_MEAN_REVERT":
                if any(k in sid_l for k in ("fader", "reversion", "convexity")):
                    regime_fit = 1.12
                elif "breakout" in sid_l and "pullback" not in sid_l:
                    regime_fit = 0.88
            score = max(0.05, (mean - 0.5 * std) * edge * regime_fit) if edge > 0.0 else 0.0
            raw_scores[sid] = score

        total = sum(raw_scores.values())
        if total <= 0.0:
            uniform = 1.0 / len(strategy_ids)
            return {sid: uniform for sid in strategy_ids}

        return {sid: round(score / total, 4) for sid, score in raw_scores.items()}

    def resolve_consensus(
        self,
        candidates: Sequence[TradeSignalCandidate],
        regime: Optional[str] = None,
        strategy_weights: Optional[Dict[str, float]] = None,
        symbol: Optional[str] = None,
    ) -> Tuple[TradeSignalCandidate, List[TradeSignalCandidate], Dict[str, float]]:
        """Resolve multi-strategy consensus using Bayesian posterior regime weights & conflict attenuation."""
        if not candidates:
            raise ValueError("No candidates provided to resolve_consensus.")

        active_actions = {"BUY", "SELL", "BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"}
        active = [c for c in candidates if c.action.strip().upper() in active_actions]
        if not active:
            first = candidates[0]
            first.confidence = 0.0
            return first, list(candidates), {}

        eff_symbol = symbol or getattr(active[0], "symbol", None)
        cfg_weights = strategy_weights or {}

        # Filter out strategies whose Bayesian posterior edge multiplier collapsed to 0.0
        viable: List[TradeSignalCandidate] = []
        for c in active:
            edge = self.get_edge_multiplier(c.strategy_id, regime, symbol=eff_symbol)
            if edge > 0.0:
                viable.append(c)

        if not viable:
            ref = active[0]
            hold = TradeSignalCandidate(
                strategy_id="bayesian_consensus_filtered",
                symbol=ref.symbol,
                action="HOLD",
                entry_price=ref.entry_price,
                stop_loss=0.0,
                take_profit_1=0.0,
                take_profit_2=0.0,
                confidence=0.0,
                reward_risk_ratio=0.0,
                stop_distance_usd=0.0,
                atr_reference_usd=ref.atr_reference_usd,
                regime=ref.regime,
                rationale=["All active candidates filtered by Bayesian edge dimmer (edge_multiplier == 0.0)."],
                metrics={"bayesian_filtered": True},
                timestamp=ref.timestamp,
            )
            return hold, list(candidates), {}

        active = viable

        # Directional mapping
        def get_dir(act: str) -> str:
            u = act.strip().upper()
            return "BUY" if u in ("BUY", "BUY_LIMIT", "BUY_STOP") else "SELL"

        strategy_ids = [c.strategy_id for c in active]
        weights = self.compute_regime_weights(strategy_ids, regime, symbol=eff_symbol)

        # 1. Extreme Regime Priority: If convexity champion fires in extreme VWAP overbought/oversold,
        # it preserves structural precedence per arena-verified mandate.
        convexity_active = [c for c in active if "convexity" in c.strategy_id.lower()]
        if convexity_active and regime in ("EXTREME_VWAP_OVERSOLD", "EXTREME_VWAP_OVERBOUGHT"):
            best = convexity_active[0]
            edge_mult = self.get_edge_multiplier(best.strategy_id, regime, symbol=eff_symbol)
            best.confidence = round(min(0.95, best.confidence * edge_mult), 2)
            best.rationale.append(
                f"Bayesian Allocation: Convexity Champion assigned primary weight {weights.get(best.strategy_id, 1.0):.2f}."
            )
            return best, list(candidates), weights

        # 2. Bayesian Directional Voting (Probability Mass Aggregation weighted by strategy_weights)
        def _vote_mass(c: TradeSignalCandidate) -> float:
            b_w = weights.get(c.strategy_id, 1.0 / max(1, len(active)))
            cfg_w = float(cfg_weights.get(c.strategy_id, 1.0))
            return b_w * cfg_w * max(c.confidence, 0.05)

        buy_weight = sum(_vote_mass(c) for c in active if get_dir(c.action) == "BUY")
        sell_weight = sum(_vote_mass(c) for c in active if get_dir(c.action) == "SELL")

        dominant_dir = "BUY" if buy_weight >= sell_weight else "SELL"
        aligned = [c for c in active if get_dir(c.action) == dominant_dir]
        opposing = [c for c in active if get_dir(c.action) != dominant_dir]

        # Select candidate with highest combined Bayesian + configured weight * confidence
        best = max(
            aligned,
            key=lambda c: (_vote_mass(c), c.confidence, c.reward_risk_ratio),
        )

        # Sizing and confidence modulation from Bayesian state
        st = self._lookup_state(best.strategy_id, regime, symbol=eff_symbol)
        edge_mult = st.edge_multiplier()
        boosted_conf = round(min(0.95, max(0.10, best.confidence * edge_mult)), 2)

        merged_rationale = list(best.rationale)
        merged_rationale.append(
            f"Bayesian Consensus: Dominant {dominant_dir} (weight {max(buy_weight, sell_weight):.2f} vs {min(buy_weight, sell_weight):.2f}). "
            f"Posterior win-rate {st.expected_win_rate():.1%} (edge multiplier {edge_mult:.2f}x)."
        )

        # Opposing directional conflict attenuation: discount confidence proportionally to opposing mass
        if opposing and (buy_weight + sell_weight) > 0.0:
            conflict_ratio = min(buy_weight, sell_weight) / (buy_weight + sell_weight)
            boosted_conf = round(max(0.10, boosted_conf * (1.0 - 0.85 * conflict_ratio)), 2)
            merged_rationale.append(
                f"Conflict Attenuation: {len(opposing)} opposing signal(s) reduced conviction (conflict_ratio={conflict_ratio:.2f})."
            )

        # If multiple strategies agree, note confirmations
        if len(aligned) >= 2:
            for other in aligned:
                if other.strategy_id != best.strategy_id:
                    merged_rationale.append(
                        f"Confirmed by {other.strategy_id} (weight {weights.get(other.strategy_id, 0.0):.2f})."
                    )
            if not opposing:
                boosted_conf = round(min(0.95, boosted_conf + 0.05), 2)

        winner = TradeSignalCandidate(
            strategy_id=best.strategy_id,
            symbol=best.symbol,
            action=best.action,
            entry_price=best.entry_price,
            stop_loss=best.stop_loss,
            take_profit_1=best.take_profit_1,
            take_profit_2=best.take_profit_2,
            confidence=boosted_conf,
            reward_risk_ratio=best.reward_risk_ratio,
            stop_distance_usd=best.stop_distance_usd,
            atr_reference_usd=best.atr_reference_usd,
            regime=best.regime,
            rationale=merged_rationale,
            metrics={
                **best.metrics,
                "bayesian_edge_multiplier": edge_mult,
                "bayesian_win_rate": st.expected_win_rate(),
                "consensus_contributors": [c.strategy_id for c in aligned],
            },
            timestamp=best.timestamp,
        )

        return winner, list(candidates), weights

    def save_to_file(self, file_path: str) -> None:
        """Atomic write to file using temporary file and atomic replace."""
        dir_name = os.path.dirname(os.path.abspath(file_path))
        os.makedirs(dir_name, exist_ok=True)
        serialized = {
            "decay_factor": self.decay_factor,
            "prior_alpha": self.prior_alpha,
            "prior_beta": self.prior_beta,
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "strategies": {
                sid: {reg: st.to_dict() for reg, st in reg_map.items()}
                for sid, reg_map in self._states.items()
            },
        }

        fd, tmp_path = tempfile.mkstemp(dir=dir_name, prefix="bayesian_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(serialized, f, indent=2)
            os.replace(tmp_path, file_path)
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

    def load_from_file(self, file_path: str) -> None:
        """Load states from JSON file."""
        if not os.path.exists(file_path):
            return
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        self.decay_factor = float(data.get("decay_factor", self.decay_factor))
        self.prior_alpha = float(data.get("prior_alpha", self.prior_alpha))
        self.prior_beta = float(data.get("prior_beta", self.prior_beta))

        strategies_data = data.get("strategies", {})
        self._states = {}
        for sid, reg_map in strategies_data.items():
            self._states[sid] = {}
            for reg, st_dict in reg_map.items():
                self._states[sid][reg] = BayesianDistributionState.from_dict(st_dict)


# Canonical alias for pipeline and orchestrator integration
BayesianEnsembleCoordinator = BayesianStrategyWeightTracker

__all__ = [
    "BayesianDistributionState",
    "BayesianStrategyWeightTracker",
    "BayesianEnsembleCoordinator",
    "DEFAULT_DECAY_FACTOR",
    "DEFAULT_PRIOR_ALPHA",
    "DEFAULT_PRIOR_BETA",
    "MIN_ACTIVE_WIN_RATE",
    "BENCHMARK_WIN_RATE",
]

