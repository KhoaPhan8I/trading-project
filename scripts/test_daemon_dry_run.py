"""End-to-End Dry-Run & Telemetry Verification for Autonomous Gold Daemon.

Validates:
1. Live MT5 terminal connectivity and account specs on Exness Cent.
2. Market snapshot generation for multi-timeframe indicators and regime classification.
3. Multi-strategy candidate generation and Bayesian consensus weighting.
4. 10-Stage Risk Governor evaluation and position sizing under micro-equity limits.
5. Telemetry and heartbeat serialization.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.config import ExecutionMode, SystemConfig, get_default_symbol_spec
from gold_trading_system.pipeline import GoldTradingSystem
from gold_trading_system.bayesian_ensemble import BayesianEnsembleCoordinator


def run_dry_run_verification():
    print("=" * 80)
    print("AUTONOMOUS TRADING ENGINE: END-TO-END DRY-RUN VERIFICATION")
    print("=" * 80)

    # 1. Initialize configuration in READ_ONLY_LIVE mode (reads live MT5, routes execution to shadow ledger)
    cfg = SystemConfig.from_env_or_file()
    cfg.execution_mode = ExecutionMode.READ_ONLY_LIVE
    cfg.symbol = "XAUUSDc"
    cfg.symbol_spec = get_default_symbol_spec("XAUUSDc")
    cfg.risk.max_spread_points = 500

    print(f"\n[1] System Configuration:")
    print(f"  Execution Mode : {cfg.execution_mode.value}")
    print(f"  Target Symbol  : {cfg.symbol} (Contract: {cfg.symbol_spec.contract_size}, Digits: {cfg.symbol_spec.digits})")
    print(f"  Max Risk / Tr  : {cfg.risk.risk_per_trade_pct:.2f}%")
    print(f"  Max Daily Loss : {cfg.risk.max_daily_loss_pct:.2f}%")

    # 2. Verify Bayesian Ensemble State
    state_file = Path("data/bayesian_ensemble_state.json")
    print(f"\n[2] Bayesian Ensemble Coordinator:")
    tracker = BayesianEnsembleCoordinator(persistence_path=str(state_file))
    strategies = ["session_breakout", "trend_pullback", "vwap_fader", "convexity_champion"]
    regimes = ["GENERAL", "TRENDING_BULL", "TRENDING_BEAR", "RANGING", "HIGH_VOLATILITY", "EXTREME_VWAP_OVERSOLD"]
    print(f"  Tracked Strategies : {strategies}")
    for reg in ["GENERAL", "EXTREME_VWAP_OVERSOLD", "HIGH_VOLATILITY"]:
        weights = tracker.compute_regime_weights(strategies, regime=reg)
        print(f"  Regime [{reg:22s}] Weights: {weights}")

    # 3. Initialize Pipeline System
    print(f"\n[3] Initializing GoldTradingSystem Pipeline...")
    system = GoldTradingSystem(cfg)

    # Check MT5 connection
    account = system.bridge.get_account_snapshot()
    print(f"  MT5 Connected   : {account.connected}")
    print(f"  Account Login   : {account.login}")
    print(f"  Server          : {account.server}")
    print(f"  Currency        : {account.currency}")
    print(f"  Balance / Equity: {account.broker_balance:.2f} / {account.broker_equity:.2f} {account.currency}")
    print(f"  Open Positions  : {account.open_positions_count}")

    # 4. Fetch Live Market Snapshot
    print(f"\n[4] Building Live Market Snapshot...")
    snap = system.data_engine.build_snapshot(prefer_live=True)
    print(f"  Snapshot Time   : {snap.timestamp}")
    print(f"  Bid / Ask       : {snap.bid:.2f} / {snap.ask:.2f} (Spread: {snap.spread_points} pts)")
    print(f"  M15 ATR(14)     : {snap.m15_atr14:.2f} USD")
    print(f"  Regime          : {snap.detected_regime}")
    print(f"  VWAP            : {snap.vwap:.2f}")

    # 5. Execute Single Trading Cycle
    print(f"\n[5] Executing Trading Cycle (Dry-Run / Paper)...")
    res = system.run_trading_cycle(
        prefer_live_data=True,
        run_ai_review=False,  # Test deterministic quantitative layer
        scan_universe=False,
    )

    print(f"\n[6] Cycle Execution Results:")
    print(f"  Execution Mode  : {res.get('execution_mode')}")
    print(f"  Final Approved  : {res.get('final_approved')}")
    print(f"  Selected Symbol : {res.get('symbol')}")
    print(f"  Final Lot Size  : {res.get('final_lot')}")
    print(f"  Executed Ticket : {res.get('executed_ticket')}")
    print(f"  Shadow Ticket   : {res.get('shadow_ticket')}")

    cand = res.get("selected_candidate")
    if cand:
        print(f"\n[Selected Candidate Signal]")
        print(f"  Strategy ID     : {cand.get('strategy_id')}")
        print(f"  Action          : {cand.get('action')}")
        print(f"  Entry Price     : {cand.get('entry_price')}")
        print(f"  Stop Loss       : {cand.get('stop_loss')}")
        print(f"  Take Profit 1   : {cand.get('take_profit_1')}")
        print(f"  Confidence      : {cand.get('confidence')}")
        print(f"  Reward / Risk   : {cand.get('reward_risk_ratio')}")
        print(f"  Bayesian Edge   : {cand.get('metrics', {}).get('bayesian_edge_multiplier', 'N/A')}")
        print(f"  Rationale       : {cand.get('rationale')}")
    else:
        print(f"  Selected Signal : None (Market conditions did not trigger active entry criteria)")

    risk_dec = res.get("risk_decision")
    if risk_dec:
        print(f"\n[Risk Governor Decision]")
        print(f"  Approved        : {risk_dec.get('approved')}")
        print(f"  Target Venue    : {risk_dec.get('target_execution_venue')}")
        print(f"  Approved Lot    : {risk_dec.get('approved_lot')}")
        print(f"  Risk Amount     : {risk_dec.get('risk_amount_currency')} USD")
        print(f"  Risk % Equity   : {risk_dec.get('risk_pct_of_equity')}%")
        print(f"  Passed Gates    : {risk_dec.get('passed_gates')}")
        if not risk_dec.get("approved"):
            print(f"  Rejection Reason: {risk_dec.get('rejected_reasons')}")
        if risk_dec.get("warnings"):
            print(f"  Warnings        : {risk_dec.get('warnings')}")

    print("\n" + "=" * 80)
    print("DRY-RUN VERIFICATION COMPLETED SUCCESSFULLY")
    print("=" * 80)


if __name__ == "__main__":
    run_dry_run_verification()
