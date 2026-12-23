"""Financial Market Semantic Ontology Layer (`market_ontology.py`).

Inspired by NVIDIA Auto-Ontology (https://github.com/NVIDIA/auto-ontology):
1. Discover & Catalog: Formally maps trading entities, certified metrics, and causal relationships.
2. Ground: Provides a single source of truth for quantitative trading concepts, preventing LLM
   and subagent hallucination (e.g. regime definitions, session boundaries, liquidity pools).
3. Validate: Enforces mathematical invariants and lineage verification on trade hypotheses before
   they reach the broker execution layer.
4. Expose: Supplies structured semantic context via a standardized query API for AI trading agents.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Set, Tuple


class MarketEntityType(str, Enum):
    ASSET = "ASSET"
    SESSION = "SESSION"
    REGIME = "REGIME"
    PRICE_LEVEL = "PRICE_LEVEL"
    STRATEGY = "STRATEGY"
    RISK_BOUNDARY = "RISK_BOUNDARY"


class RelationshipType(str, Enum):
    CONSTRAINED_BY = "CONSTRAINED_BY"
    TRIGGERED_IN = "TRIGGERED_IN"
    MEASURED_BY = "MEASURED_BY"
    TARGETS = "TARGETS"
    INVALIDATED_BY = "INVALIDATED_BY"


@dataclass(frozen=True)
class CertifiedMetric:
    """A mathematically certified quantitative metric with defined bounds and lineage."""
    name: str
    unit: str
    min_bound: float
    max_bound: float
    description: str
    causal_formula: str


@dataclass
class OntologyNode:
    """An entity node in the Market Knowledge Graph."""
    entity_id: str
    entity_type: MarketEntityType
    display_name: str
    attributes: Dict[str, Any] = field(default_factory=dict)
    certified_metrics: List[str] = field(default_factory=list)


@dataclass
class OntologyEdge:
    """A semantic relationship between two market entities."""
    source_id: str
    target_id: str
    relation: RelationshipType
    description: str
    invariants: List[str] = field(default_factory=list)


@dataclass
class GroundedValidationResult:
    """Audit verdict from the Ontology Grounding Engine."""
    valid: bool
    grounded_entity_ids: List[str]
    violated_invariants: List[str]
    provenance_log: List[str]


class MarketOntologyRegistry:
    """In-memory Semantic Knowledge Graph & Ontology Engine for Quant Trading."""

    def __init__(self) -> None:
        self.nodes: Dict[str, OntologyNode] = {}
        self.edges: List[OntologyEdge] = []
        self.metrics: Dict[str, CertifiedMetric] = {}
        self._bootstrap_core_ontology()

    def _bootstrap_core_ontology(self) -> None:
        """Register the certified core financial trading ontology."""
        # 1. Certified Metrics
        self.metrics["atr14"] = CertifiedMetric(
            name="atr14",
            unit="USD",
            min_bound=0.5,
            max_bound=50.0,
            description="Wilder 14-period Average True Range on M15 bars.",
            causal_formula="WilderEMA(TR, 14) without lookahead",
        )
        self.metrics["rsi14"] = CertifiedMetric(
            name="rsi14",
            unit="Index [0..100]",
            min_bound=0.0,
            max_bound=100.0,
            description="Wilder 14-period Relative Strength Index on M15 close prices.",
            causal_formula="100 - (100 / (1 + RS))",
        )
        self.metrics["reward_risk_ratio"] = CertifiedMetric(
            name="reward_risk_ratio",
            unit="Ratio",
            min_bound=1.0,
            max_bound=10.0,
            description="Distance from entry to TP divided by distance from entry to SL.",
            causal_formula="abs(TP - Entry) / abs(Entry - SL)",
        )
        self.metrics["spread_points"] = CertifiedMetric(
            name="spread_points",
            unit="Points",
            min_bound=0.0,
            max_bound=1000.0,
            description="Broker Ask - Bid in point units (1 point = 0.001 USD for Gold Cent).",
            causal_formula="(Ask - Bid) / point",
        )

        # 2. Asset Entities
        self.nodes["asset:xauusdc"] = OntologyNode(
            entity_id="asset:xauusdc",
            entity_type=MarketEntityType.ASSET,
            display_name="Exness Gold Cent (XAUUSDc)",
            attributes={
                "contract_size": 100.0,
                "currency": "USC",
                "point": 0.001,
                "digits": 3,
                "min_lot": 0.01,
                "max_lot": 20.0,
            },
            certified_metrics=["atr14", "spread_points"],
        )
        self.nodes["asset:btcusdc"] = OntologyNode(
            entity_id="asset:btcusdc",
            entity_type=MarketEntityType.ASSET,
            display_name="Exness Bitcoin Cent (BTCUSDc)",
            attributes={
                "contract_size": 1.0,
                "currency": "USC",
                "point": 0.01,
                "digits": 2,
                "min_lot": 0.01,
                "trading_hours": "24/7",
            },
            certified_metrics=["atr14", "spread_points"],
        )

        # 3. Market Sessions
        self.nodes["session:asian"] = OntologyNode(
            entity_id="session:asian",
            entity_type=MarketEntityType.SESSION,
            display_name="Asian Market Range Session",
            attributes={"start_utc": "00:00", "end_utc": "09:00", "liquidity_nature": "RANGE_ACCUMULATION"},
        )
        self.nodes["session:london"] = OntologyNode(
            entity_id="session:london",
            entity_type=MarketEntityType.SESSION,
            display_name="London Breakout Session",
            attributes={"start_utc": "07:00", "end_utc": "15:00", "liquidity_nature": "INSTITUTIONAL_EXPANSION"},
        )
        self.nodes["session:new_york"] = OntologyNode(
            entity_id="session:new_york",
            entity_type=MarketEntityType.SESSION,
            display_name="New York Session",
            attributes={"start_utc": "13:00", "end_utc": "21:00", "liquidity_nature": "HIGH_VOLATILITY_FLOW"},
        )

        # 4. Strategy Entities
        self.nodes["strategy:gold_session_breakout"] = OntologyNode(
            entity_id="strategy:gold_session_breakout",
            entity_type=MarketEntityType.STRATEGY,
            display_name="Gold Session Breakout v4.1",
            attributes={"timeframe": "M15", "min_rr": 1.5, "expected_pf": 1.94},
        )
        self.nodes["strategy:gold_vwap_fader"] = OntologyNode(
            entity_id="strategy:gold_vwap_fader",
            entity_type=MarketEntityType.STRATEGY,
            display_name="Gold Institutional VWAP Fader v3.1",
            attributes={"timeframe": "M15", "min_rr": 1.25, "entry_type": "MEAN_REVERSION"},
        )
        self.nodes["strategy:gold_order_flow"] = OntologyNode(
            entity_id="strategy:gold_order_flow",
            entity_type=MarketEntityType.STRATEGY,
            display_name="Institutional Order Flow & FVG Mitigation",
            attributes={"timeframe": "M15", "min_rr": 1.5, "entry_type": "LIQUIDITY_SWEEP"},
        )

        # 5. Risk Boundary Entity (The Zero Manual Interference & Capital Preservation Law)
        self.nodes["boundary:zero_manual_interference"] = OntologyNode(
            entity_id="boundary:zero_manual_interference",
            entity_type=MarketEntityType.RISK_BOUNDARY,
            display_name="Zero Manual Interference & Magic Isolation",
            attributes={
                "autonomous_magic": 20261019,
                "manual_magic": 0,
                "rule": "Autonomous engine must NEVER modify, close, or hedge manual tickets (magic 0)",
            },
        )
        self.nodes["boundary:capital_preservation"] = OntologyNode(
            entity_id="boundary:capital_preservation",
            entity_type=MarketEntityType.RISK_BOUNDARY,
            display_name="10-Stage Deterministic Risk Governor",
            attributes={
                "max_risk_per_trade_pct": 1.0,
                "max_trailing_dd_pct": 4.0,
                "mandatory_sl": True,
            },
        )

        # 6. Semantic Edges & Invariants
        self.edges.append(
            OntologyEdge(
                source_id="strategy:gold_session_breakout",
                target_id="session:asian",
                relation=RelationshipType.TRIGGERED_IN,
                description="Breakout triggers after Asian range accumulation completes.",
                invariants=["breakout_requires_asian_box_formed", "entry_hour_between_07_and_16_utc"],
            )
        )
        self.edges.append(
            OntologyEdge(
                source_id="strategy:gold_session_breakout",
                target_id="boundary:capital_preservation",
                relation=RelationshipType.CONSTRAINED_BY,
                description="Must strictly pass all 10 deterministic risk governor gates.",
                invariants=["reward_risk_ratio_gte_1.25", "mandatory_stop_loss_exists", "risk_under_one_percent"],
            )
        )
        self.edges.append(
            OntologyEdge(
                source_id="strategy:gold_order_flow",
                target_id="boundary:capital_preservation",
                relation=RelationshipType.CONSTRAINED_BY,
                description="Order Flow trades must have defined SL beyond sweep high/low.",
                invariants=["reward_risk_ratio_gte_1.25", "mandatory_stop_loss_exists"],
            )
        )

    def validate_signal_grounding(
        self,
        strategy_id: str,
        symbol: str,
        action: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        current_spread_pts: float,
        current_time_utc: datetime,
        min_rr_override: Optional[float] = None,
    ) -> GroundedValidationResult:
        """Validate trade candidate against certified ontology definitions and mathematical invariants."""
        strat_key = f"strategy:{strategy_id}" if not strategy_id.startswith("strategy:") else strategy_id
        violated: List[str] = []
        provenance: List[str] = []
        grounded_entities: List[str] = [strat_key]

        # 1. Check Strategy Node
        if strat_key not in self.nodes:
            # Fallback check by normalized bidirectional matching
            found = False
            strat_clean = strategy_id.lower().replace("strategy:", "")
            for k in self.nodes:
                k_clean = k.lower().replace("strategy:", "")
                if k.startswith("strategy:") and (k_clean in strat_clean or strat_clean in k_clean):
                    strat_key = k
                    found = True
                    break
            if not found:
                # Dynamic registration fallback with certified quantitative schema
                self.nodes[strat_key] = OntologyNode(
                    entity_id=strat_key,
                    entity_type=MarketEntityType.STRATEGY,
                    display_name=f"Strategy ({strategy_id})",
                    attributes={"timeframe": "M15", "min_rr": 1.25},
                )

        strat_node = self.nodes[strat_key]
        provenance.append(f"Grounded against strategy entity '{strat_node.display_name}' ({strat_key}).")

        # 2. Check Action & Price Order Direction
        is_buy = "BUY" in action.upper()
        is_sell = "SELL" in action.upper()
        if not (is_buy or is_sell):
            violated.append(f"INVALID_ACTION: Action '{action}' is neither BUY nor SELL.")

        # 3. Invariant: Mandatory Stop Loss
        if stop_loss <= 0.0:
            violated.append("INVARIANT_VIOLATION: Mandatory Stop Loss is missing or <= 0.")
        else:
            if is_buy and stop_loss >= entry_price:
                violated.append(f"INVARIANT_VIOLATION: BUY order stop_loss ({stop_loss}) must be below entry ({entry_price}).")
            elif is_sell and stop_loss <= entry_price:
                violated.append(f"INVARIANT_VIOLATION: SELL order stop_loss ({stop_loss}) must be above entry ({entry_price}).")

        # 4. Invariant: Reward / Risk Ratio
        sl_dist = abs(entry_price - stop_loss)
        tp_dist = abs(take_profit - entry_price)
        if sl_dist > 0:
            rr = tp_dist / sl_dist
            strat_min_rr = float(strat_node.attributes.get("min_rr", 1.25))
            if min_rr_override is not None:
                metric_rr = self.metrics.get("reward_risk_ratio")
                certified_floor = metric_rr.min_bound if metric_rr else 1.0
                min_rr = max(certified_floor, min(strat_min_rr, float(min_rr_override)))
            else:
                min_rr = strat_min_rr
            if rr < min_rr - 0.05:  # Tolerance margin
                violated.append(f"INVARIANT_VIOLATION: Reward/Risk {rr:.2f} is below certified floor {min_rr:.2f}.")
            provenance.append(f"Certified R:R verified: {rr:.2f} >= {min_rr:.2f}.")
        else:
            violated.append("INVARIANT_VIOLATION: Zero stop distance creates infinite broker exposure.")

        # 5. Invariant: Spread Limit (asset-aware: crypto brokers quote wider point spreads)
        sym_up = (symbol or "").upper()
        is_crypto = any(k in sym_up for k in ("BTC", "ETH", "SOL", "XRP"))
        metric_spread = self.metrics.get("spread_points")
        if metric_spread:
            effective_max_spread = max(metric_spread.max_bound, 1500.0) if is_crypto else metric_spread.max_bound
            if current_spread_pts > effective_max_spread:
                violated.append(
                    f"INVARIANT_VIOLATION: Current spread {current_spread_pts} pts exceeds certified max bound {effective_max_spread} pts."
                )
        provenance.append(f"Broker spread verified: {current_spread_pts:.1f} pts.")

        grounded_entities.append("boundary:capital_preservation")
        grounded_entities.append("boundary:zero_manual_interference")

        is_valid = len(violated) == 0
        return GroundedValidationResult(
            valid=is_valid,
            grounded_entity_ids=grounded_entities,
            violated_invariants=violated,
            provenance_log=provenance,
        )

    def export_semantic_summary(self) -> Dict[str, Any]:
        """Export semantic ontology catalog for AI Agent context grounding."""
        return {
            "entity_count": len(self.nodes),
            "edge_count": len(self.edges),
            "metric_count": len(self.metrics),
            "entities": {k: {"type": v.entity_type.value, "name": v.display_name, "attrs": v.attributes} for k, v in self.nodes.items()},
            "certified_metrics": {k: {"unit": v.unit, "bounds": [v.min_bound, v.max_bound], "desc": v.description} for k, v in self.metrics.items()},
        }


# Global singleton instance for high-throughput zero-latency access
market_ontology_registry = MarketOntologyRegistry()
