"""Unified Gold Trading Agent System (`gold_trading_system`).

Centralized, verifiable, risk-governed Gold (`XAUUSDc` / `XAUUSDm` / `XAUUSD`)
trading architecture integrating:
- MetaTrader 5 (`C:\\Program Files\\MetaTrader 5 - Pro`, `Exness-MT5Real25`, `184131385`)
- Multi-Timeframe Data Engine & Historical Exness `.npz` Bar Caches (`2024–2026`)
- Verified Gold Strategies (Session Breakout v4.1, VWAP Volatility Fader, Controlled Harvest DCA)
- 10-Stage Deterministic Risk Governor (3-State Broker Check, `order_calc_profit` safe sizing, anti-martingale caps)
- Dual-System Local AI Hub (Laya System-1 `:8090` + FCC Server System-2 `:8082` with Evidence Grounding)
- TradingView Desktop Integration (Pine Script v6 Suite + HMAC Webhook/Alert Bridge)
- Walk-Forward & Monte Carlo Backtest Validation Engine
"""

from gold_trading_system.config import (
    ExecutionMode,
    BrokerSymbolSpec,
    RiskGovernorConfig,
    FCCAgentConfig,
    TradingViewBridgeConfig,
    SystemConfig,
)

__version__ = "2.0.0"
__all__ = [
    "ExecutionMode",
    "BrokerSymbolSpec",
    "RiskGovernorConfig",
    "FCCAgentConfig",
    "TradingViewBridgeConfig",
    "SystemConfig",
    "__version__",
]
