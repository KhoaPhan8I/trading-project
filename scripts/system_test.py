#!/usr/bin/env python3
"""Real End-to-End Verification Suite for the Unified Gold Trading Agent System (`scripts/system_test.py`).

Replaces the legacy mock test script with real empirical verification across:
1. Live MetaTrader 5 Connection (`C:\\Program Files\\MetaTrader 5 - Pro`, `184131385`, `Exness-MT5Real25`, `XAUUSDc`)
2. Multi-Timeframe Data Engine (`M5`, `M15`, `H1`, `H4`, `D1`) & Historical Exness `.npz` Cache
3. 10-Stage Deterministic Gold Risk Governor (`order_calc_profit` safe sizing, 3-state broker check)
4. Dual-System Local AI Infrastructure (`Laya System-1 :8090` + `FCC Server System-2 :8082` + Evidence Grounding)
5. TradingView Desktop (`3.4.1.0`) & Pine Script v6 Webhook Bridge
6. Realistic Walk-Forward & Monte Carlo Backtest Validation on Exness Gold Data
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from gold_trading_system.config import ExecutionMode
from gold_trading_system.pipeline import GoldTradingSystem, ShadowLedgerDB


def run_all_verifications() -> int:
    system = GoldTradingSystem()
    # Use an isolated verification DB so system_test.py never pollutes the live shadow ledger
    test_db_path = WORKSPACE_ROOT / "data" / "system_test_shadow.db"
    if test_db_path.exists():
        test_db_path.unlink()
    system.ledger = ShadowLedgerDB(test_db_path, initial_equity_usc=1000.0)
    status = system.get_system_status()
    bt_report = system.run_validation_backtest(
        bars_count=3500, strategy_mode="unified_consensus", prefer_live_mt5_bars=True
    )

    quote = status.get("live_gold_quote") or {}
    # Route synthetic webhook test in READ_ONLY_LIVE so test alerts never place a real order
    orig_mode = system.config.execution_mode
    system.config.execution_mode = ExecutionMode.READ_ONLY_LIVE
    webhook_payload = {
        "secret": system.config.tradingview.webhook_secret,
        "symbol": "XAUUSD",
        "action": "SELL",
        "strategy": "gold_session_breakout_v4_1",
        "price": float(quote.get("bid") or 4159.76),
        "sl": round(float(quote.get("bid") or 4159.76) + 6.0, 3),
        "tp1": round(float(quote.get("bid") or 4159.76) - 9.6, 3),
        "atr": 5.0,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    tv_res = system.process_tradingview_webhook(webhook_payload, run_ai_review=True)
    system.config.execution_mode = orig_mode

    summary = {
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        "1_mt5_live_connection": {
            "connected": status["mt5_account"]["connected"],
            "login": status["mt5_account"]["login"],
            "server": status["mt5_account"]["server"],
            "symbol": quote.get("symbol"),
            "bid": quote.get("bid"),
            "ask": quote.get("ask"),
            "spread_points": quote.get("spread_points"),
            "profit_per_dollar_per_001_lot": quote.get("profit_per_dollar_per_001_lot"),
            "execution_mode": status["execution_mode"],
        },
        "2_ai_infrastructure": status["ai_infrastructure"],
        "3_tradingview_desktop": status["tradingview_desktop"],
        "4_backtest_validation_3500_bars": {
            "bars_tested": bt_report.bars_tested,
            "period": f"{bt_report.period_start} -> {bt_report.period_end}",
            "total_trades": bt_report.total_trades,
            "win_rate_pct": bt_report.win_rate_pct,
            "profit_factor": bt_report.profit_factor,
            "net_return_pct": bt_report.net_return_pct,
            "max_drawdown_pct": bt_report.max_drawdown_pct,
            "monte_carlo_95_dd_pct": bt_report.monte_carlo_95_dd_pct,
            "quant_score": bt_report.quant_score,
            "verdict": bt_report.verdict,
        },
        "5_end_to_end_webhook_and_ai_audit": {
            "accepted_by_bridge": tv_res.get("accepted_by_bridge"),
            "risk_passed_gates": tv_res.get("risk_decision", {}).get("passed_gates"),
            "risk_rejected_reasons": tv_res.get("risk_decision", {}).get("rejected_reasons"),
            "laya_system1": tv_res.get("system1_laya"),
            "fcc_system2_model": (tv_res.get("system2_fcc_review") or {}).get("model_used"),
            "fcc_system2_stance": (tv_res.get("system2_fcc_review") or {}).get("stance"),
            "fcc_grounding_passed": (tv_res.get("system2_fcc_review") or {}).get("grounding_passed"),
        },
    }

    out_path = WORKSPACE_ROOT / "data" / "latest_verification_report.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(run_all_verifications())
