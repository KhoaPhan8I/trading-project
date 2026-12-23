"""100% on-chart AGI trading layer (`gold_trading_system.onchart`).

Replaces the website dashboard with an MT5-native on-chart experience:
- a localhost companion bridge (`bridge.py`) exposing a stable, versioned
  ``onchart_state`` JSON document (schema v1) plus action endpoints,
- an FCC-backed AGI council loop (`engine.py`) with deterministic risk caps,
  bounded memory/journal feedback, and PAPER-default execution,
- cocoloop-style ``skills/<role>/SKILL.md`` prompts loaded for the council,
- the MT5 Expert Advisor ``gold_trading_system/mql5/AGI_OnChart.mq5`` that
  renders the HUD, council panel, buttons, event log and trade overlays
  directly on the chart using CCanvas + OBJ_* + ChartEvent controls.

No live orders are ever placed by this package.
"""

from gold_trading_system.onchart.schema import (
    ONCHART_SCHEMA,
    ONCHART_SCHEMA_VERSION,
    STATE_ACTIONS,
    validate_state,
)
from gold_trading_system.onchart.risk import RiskLimits, RiskManager, RiskDecision

__all__ = [
    "ONCHART_SCHEMA",
    "ONCHART_SCHEMA_VERSION",
    "STATE_ACTIONS",
    "validate_state",
    "RiskLimits",
    "RiskManager",
    "RiskDecision",
]

ONCHART_PACKAGE_VERSION = "1.0.0"
