"""Unified Gold Trading Pipeline, Live Execution Engine & Shadow Ledger (`pipeline.py`).

Connects all verified modules into one deterministic, auditable workflow:
1. `MT5GoldBridge`: Live connection & execution on `C:\\Program Files\\MetaTrader 5 - Pro` (`184131385`, `Exness-MT5Real25`, `XAUUSDc`) + `.npz` historical cache.
2. `GoldDataEngine`: Multi-timeframe (`M5`, `M15`, `H1`, `H4`, `D1`) indicator & regime computation.
3. `GoldConsensusCoordinator`: Evaluates Session Breakout v4.1, VWAP Fader, and Trend Pullback Harvest.
4. `GoldRiskGovernor`: 10-Stage fail-closed risk & sizing validation.
5. `FCCAgentHub`: Dual-System AI audit (`Laya System-1 :8090` + `FCC Server System-2 :8082` with Evidence Grounding).
6. `TradingViewBridge`: Pine v6 alert/webhook validation + Desktop process inspection.
7. `ShadowLedgerDB`: Persistent SQLite WAL ledger recording every scan, signal, risk decision, AI review, live MT5 order, and paper position.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from gold_trading_system.backtest_engine import BacktestReport, GoldRealisticBacktester
from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.data_engine import GoldDataEngine, MultiTimeframeGoldSnapshot
from gold_trading_system.fcc_agents import FCCAgentHub
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.risk_governor import GoldRiskGovernor, PortfolioRiskState
from gold_trading_system.strategies import GoldConsensusCoordinator, TradeSignalCandidate
from gold_trading_system.tradingview_bridge import TradingViewBridge


class ShadowLedgerDB:
    """SQLite WAL state & audit database for Live Executions, Shadow Positions, and Decision Provenance."""

    def __init__(self, db_path: Path, initial_equity_usc: float = 1000.0) -> None:
        self.db_path = db_path
        self.initial_equity_usc = initial_equity_usc
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shadow_positions (
                    ticket INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_id TEXT UNIQUE,
                    strategy_id TEXT,
                    symbol TEXT,
                    action TEXT,
                    lot REAL,
                    entry_price REAL,
                    stop_loss REAL,
                    take_profit_1 REAL,
                    take_profit_2 REAL,
                    status TEXT,
                    opened_at TEXT,
                    closed_at TEXT,
                    close_price REAL,
                    realized_pnl_usc REAL DEFAULT 0.0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_executions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_id TEXT UNIQUE,
                    strategy_id TEXT,
                    symbol TEXT,
                    action TEXT,
                    lot REAL,
                    executed_price REAL,
                    stop_loss REAL,
                    take_profit REAL,
                    order_ticket INTEGER,
                    deal_ticket INTEGER,
                    retcode INTEGER,
                    comment TEXT,
                    executed_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT,
                    event_type TEXT,
                    symbol TEXT,
                    action TEXT,
                    approved INTEGER,
                    venue TEXT,
                    payload_json TEXT
                )
                """
            )

    def load_portfolio_state(self) -> PortfolioRiskState:
        with self._connect() as conn:
            open_rows = conn.execute(
                "SELECT * FROM shadow_positions WHERE status = 'OPEN'"
            ).fetchall()
            closed_rows = conn.execute(
                "SELECT * FROM shadow_positions WHERE status = 'CLOSED' ORDER BY ticket ASC"
            ).fetchall()
            seen_shadow = conn.execute("SELECT signal_id FROM shadow_positions").fetchall()
            seen_live = conn.execute("SELECT signal_id FROM live_executions").fetchall()

        realized = sum(float(r["realized_pnl_usc"] or 0.0) for r in closed_rows)
        cur_eq = self.initial_equity_usc + realized
        peak_eq = max(self.initial_equity_usc, cur_eq)

        consec_losses = 0
        for r in reversed(closed_rows):
            if float(r["realized_pnl_usc"] or 0.0) < 0:
                consec_losses += 1
            else:
                break

        seen_ids = {
            str(r["signal_id"])
            for r in (list(seen_shadow) + list(seen_live))
            if r["signal_id"]
        }
        open_dirs = {str(r["action"]).upper() for r in open_rows if r["action"]}
        return PortfolioRiskState(
            daily_realized_pnl_currency=round(realized, 2),
            peak_equity_currency=round(peak_eq, 2),
            current_equity_currency=round(cur_eq, 2),
            consecutive_losses=consec_losses,
            seen_signal_ids=seen_ids,
            open_shadow_positions=len(open_rows),
            open_directions=open_dirs,
        )

    def record_shadow_position(
        self, candidate: TradeSignalCandidate, lot: float
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO shadow_positions
                (signal_id, strategy_id, symbol, action, lot, entry_price, stop_loss, take_profit_1, take_profit_2, status, opened_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (
                    candidate.signal_id,
                    candidate.strategy_id,
                    candidate.symbol,
                    candidate.action,
                    lot,
                    candidate.entry_price,
                    candidate.stop_loss,
                    candidate.take_profit_1,
                    candidate.take_profit_2,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            return int(cur.lastrowid or 0)

    def record_live_execution(
        self,
        candidate: TradeSignalCandidate,
        exec_result: Any,
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO live_executions
                (signal_id, strategy_id, symbol, action, lot, executed_price, stop_loss, take_profit, order_ticket, deal_ticket, retcode, comment, executed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    candidate.signal_id,
                    candidate.strategy_id,
                    candidate.symbol,
                    candidate.action,
                    float(exec_result.executed_volume),
                    float(exec_result.executed_price),
                    float(exec_result.stop_loss),
                    float(exec_result.take_profit),
                    int(exec_result.order_ticket),
                    int(exec_result.deal_ticket),
                    int(exec_result.retcode),
                    str(exec_result.comment),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            return int(cur.lastrowid or 0)

    def mark_to_market_open_positions(
        self, snapshot: MultiTimeframeGoldSnapshot, bridge: MT5GoldBridge
    ) -> List[Dict[str, Any]]:
        """Update and auto-close open shadow positions if live Bid/Ask hits SL or TP1."""
        updated: List[Dict[str, Any]] = []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM shadow_positions WHERE status = 'OPEN'"
            ).fetchall()
            for r in rows:
                ticket = int(r["ticket"])
                action = str(r["action"])
                lot = float(r["lot"])
                entry = float(r["entry_price"])
                sl = float(r["stop_loss"])
                tp1 = float(r["take_profit_1"])
                mark_px = snapshot.bid if action == "BUY" else snapshot.ask
                unrealized = bridge.calculate_profit_for_move(
                    lot, entry, mark_px, action, snapshot.symbol
                )

                hit_sl = (action == "BUY" and snapshot.bid <= sl) or (
                    action == "SELL" and snapshot.ask >= sl
                )
                hit_tp = (action == "BUY" and snapshot.bid >= tp1) or (
                    action == "SELL" and snapshot.ask <= tp1
                )

                if hit_sl or hit_tp:
                    close_px = sl if hit_sl else tp1
                    realized = bridge.calculate_profit_for_move(
                        lot, entry, close_px, action, snapshot.symbol
                    )
                    conn.execute(
                        """
                        UPDATE shadow_positions
                        SET status = 'CLOSED', closed_at = ?, close_price = ?, realized_pnl_usc = ?
                        WHERE ticket = ?
                        """,
                        (
                            datetime.now(timezone.utc).isoformat(),
                            close_px,
                            round(realized, 2),
                            ticket,
                        ),
                    )
                    updated.append(
                        {
                            "ticket": ticket,
                            "action": action,
                            "status": "CLOSED_SL" if hit_sl else "CLOSED_TP1",
                            "close_price": close_px,
                            "realized_pnl_usc": round(realized, 2),
                        }
                    )
                else:
                    updated.append(
                        {
                            "ticket": ticket,
                            "action": action,
                            "lot": lot,
                            "entry_price": entry,
                            "mark_price": mark_px,
                            "stop_loss": sl,
                            "take_profit_1": tp1,
                            "unrealized_pnl_usc": round(unrealized, 2),
                            "status": "OPEN",
                        }
                    )
        return updated

    def record_audit_event(
        self,
        event_type: str,
        symbol: str,
        action: str,
        approved: bool,
        venue: str,
        payload: Dict[str, Any],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_events (created_at, event_type, symbol, action, approved, venue, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now(timezone.utc).isoformat(),
                    event_type,
                    symbol,
                    action,
                    1 if approved else 0,
                    venue,
                    json.dumps(payload, default=str),
                ),
            )


class GoldTradingSystem:
    """Master facade coordinating MT5, Data Engine, Strategies, Risk Governor, FCC AI, and TradingView."""

    def __init__(self, config: Optional[SystemConfig] = None) -> None:
        self.config = config or SystemConfig.from_env_or_file()
        self.bridge = MT5GoldBridge(self.config)
        self.data_engine = GoldDataEngine(self.bridge)
        self.coordinator = GoldConsensusCoordinator()
        self.risk_governor = GoldRiskGovernor(self.config.risk, self.bridge)
        self.fcc_hub = FCCAgentHub(self.config.fcc)
        self.tv_bridge = TradingViewBridge(
            self.config.tradingview, workspace_root=self.config.workspace_root
        )
        self.backtester = GoldRealisticBacktester(self.config)
        self.ledger = ShadowLedgerDB(
            self.config.state_db_path,
            initial_equity_usc=self.config.shadow_initial_equity_usc,
        )

    def _build_synchronized_risk_state(
        self, account_equity: float
    ) -> PortfolioRiskState:
        """Synchronize local SQLite state with live MT5 daily deal history when in LIVE_UNLOCKED mode."""
        p_state = self.ledger.load_portfolio_state()
        if self.config.execution_mode in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY):
            live_daily_pnl, live_consec_losses, _ = self.bridge.get_live_daily_performance(
                magic_only=True
            )
            p_state.daily_realized_pnl_currency = live_daily_pnl
            p_state.consecutive_losses = max(p_state.consecutive_losses, live_consec_losses)
            p_state.current_equity_currency = account_equity
            p_state.peak_equity_currency = max(account_equity, account_equity - live_daily_pnl)
        return p_state

    def get_system_status(self) -> Dict[str, Any]:
        """Collect complete live diagnostic status across MT5, FCC Server, Laya, and TradingView."""
        raw_state = self.ledger.load_portfolio_state()
        account = self.bridge.get_account_snapshot(
            shadow_equity=raw_state.current_equity_currency
        )
        p_state = self._build_synchronized_risk_state(account.effective_equity)
        quote = self.bridge.get_live_quote()
        fcc_health = self.fcc_hub.check_health()
        tv_status = self.tv_bridge.inspect_desktop_app()

        return {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "execution_mode": self.config.execution_mode.value,
            "magic_number": self.config.magic_number,
            "mt5_account": asdict(account),
            "live_gold_quote": asdict(quote) if quote else None,
            "portfolio_risk_state": {
                "daily_realized_pnl_usc": p_state.daily_realized_pnl_currency,
                "current_effective_equity_usc": p_state.current_equity_currency,
                "peak_effective_equity_usc": p_state.peak_equity_currency,
                "consecutive_losses": p_state.consecutive_losses,
                "open_live_positions": account.open_positions_count,
                "open_shadow_positions": p_state.open_shadow_positions,
            },
            "ai_infrastructure": fcc_health,
            "tradingview_desktop": tv_status.to_dict(),
        }

    def run_trading_cycle(
        self,
        prefer_live_data: bool = True,
        run_ai_review: bool = True,
        ai_lane: str = "fast",
        override_candidate: Optional[TradeSignalCandidate] = None,
    ) -> Dict[str, Any]:
        """Execute one complete end-to-end Gold analysis, live position guardian, risk gate, AI audit, and execution cycle."""
        snapshot = self.data_engine.build_snapshot(prefer_live=prefer_live_data)

        # 1. Run Autonomous Live Position Guardian (sets missing TP on manual positions & 2-stage profit lock)
        live_guardian_actions = self.bridge.manage_live_positions(
            m15_atr_usd=snapshot.m15_atr14,
            h1_atr_usd=snapshot.h1_atr14,
            symbol=snapshot.symbol,
        )
        if live_guardian_actions:
            self.ledger.record_audit_event(
                event_type="LIVE_POSITION_GUARDIAN",
                symbol=snapshot.symbol,
                action="MODIFY_SLTP",
                approved=True,
                venue="MT5_LIVE",
                payload={"modifications": live_guardian_actions},
            )

        # 2. Update shadow positions & fetch live account snapshot
        mtm_positions = self.ledger.mark_to_market_open_positions(snapshot, self.bridge)
        raw_state = self.ledger.load_portfolio_state()
        account = self.bridge.get_account_snapshot(
            shadow_equity=raw_state.current_equity_currency
        )
        p_state = self._build_synchronized_risk_state(account.effective_equity)

        # 3. Evaluate strategies
        if override_candidate is not None:
            best_candidate = override_candidate
            all_candidates = [override_candidate]
        else:
            best_candidate, all_candidates = self.coordinator.evaluate_all(snapshot)

        # 4. Run 10-Stage Deterministic Risk Governor
        risk_decision = self.risk_governor.evaluate(
            candidate=best_candidate,
            snapshot=snapshot,
            account=account,
            portfolio_state=p_state,
        )

        # 5. Run Dual-System AI Review (System-1 Laya + System-2 FCC) when candidate requests a trade
        sys1_verdict = None
        sys2_review = None
        if run_ai_review:
            sys1_verdict, sys2_review = self.fcc_hub.review_trade_candidate(
                snapshot=snapshot,
                candidate=best_candidate,
                risk_decision=risk_decision,
                lane=ai_lane,
            )

        executed_ticket = 0
        live_execution_result = None
        final_approved = risk_decision.approved and (
            sys2_review is None or sys2_review.stance != "VETO"
        )

        if final_approved:
            if risk_decision.target_execution_venue in ("MT5_LIVE", "MT5_DEMO"):
                exec_res = self.bridge.place_market_order(
                    action=best_candidate.action,
                    volume=risk_decision.approved_lot,
                    stop_loss=best_candidate.stop_loss,
                    take_profit=best_candidate.take_profit_1,
                    strategy_id=best_candidate.strategy_id,
                    symbol=snapshot.symbol,
                )
                live_execution_result = exec_res.to_dict()
                if exec_res.success:
                    executed_ticket = int(exec_res.order_ticket or exec_res.deal_ticket)
                    self.ledger.record_live_execution(best_candidate, exec_res)
            elif risk_decision.target_execution_venue == "SHADOW_PAPER":
                executed_ticket = self.ledger.record_shadow_position(
                    best_candidate, risk_decision.approved_lot
                )

        result = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "execution_mode": self.config.execution_mode.value,
            "symbol": snapshot.symbol,
            "market_snapshot": asdict(snapshot),
            "live_guardian_actions": live_guardian_actions,
            "selected_candidate": best_candidate.to_dict(),
            "all_strategy_candidates": [c.to_dict() for c in all_candidates],
            "risk_decision": risk_decision.to_dict(),
            "system1_laya": asdict(sys1_verdict) if sys1_verdict else None,
            "system2_fcc_review": sys2_review.to_dict() if sys2_review else None,
            "final_approved": final_approved,
            "executed_ticket": executed_ticket,
            "shadow_ticket": executed_ticket if risk_decision.target_execution_venue == "SHADOW_PAPER" else 0,
            "live_execution": live_execution_result,
            "open_live_positions": account.open_positions,
            "open_shadow_positions": mtm_positions,
        }

        self.ledger.record_audit_event(
            event_type="TRADING_CYCLE",
            symbol=snapshot.symbol,
            action=best_candidate.action,
            approved=final_approved,
            venue=risk_decision.target_execution_venue,
            payload={
                "strategy_id": best_candidate.strategy_id,
                "lot": risk_decision.approved_lot,
                "passed_gates": risk_decision.passed_gates,
                "rejected_reasons": risk_decision.rejected_reasons,
                "ai_stance": sys2_review.stance if sys2_review else "SKIPPED",
                "executed_ticket": executed_ticket,
                "live_execution": live_execution_result,
            },
        )
        return result

    def process_tradingview_webhook(
        self,
        payload: Dict[str, Any],
        provided_hmac: Optional[str] = None,
        run_ai_review: bool = True,
    ) -> Dict[str, Any]:
        """Validate a TradingView alert JSON payload and route it through the full Risk Governor & AI pipeline."""
        snapshot = self.data_engine.build_snapshot(prefer_live=True)
        valid, candidate, errors = self.tv_bridge.validate_and_parse_alert(
            payload=payload,
            live_snapshot=snapshot,
            max_age_sec=self.config.risk.max_signal_age_sec,
            provided_hmac=provided_hmac,
        )
        if not valid or candidate is None:
            self.ledger.record_audit_event(
                event_type="TRADINGVIEW_WEBHOOK_REJECTED",
                symbol=snapshot.symbol,
                action=str(payload.get("action", "UNKNOWN")),
                approved=False,
                venue="BLOCKED",
                payload={"errors": errors, "raw_payload": payload},
            )
            return {
                "accepted_by_bridge": False,
                "validation_errors": errors,
                "symbol": snapshot.symbol,
                "mt5_live_bid": snapshot.bid,
                "mt5_live_ask": snapshot.ask,
            }

        cycle_res = self.run_trading_cycle(
            prefer_live_data=True,
            run_ai_review=run_ai_review,
            override_candidate=candidate,
        )
        cycle_res["accepted_by_bridge"] = True
        cycle_res["validation_errors"] = []
        return cycle_res

    def run_validation_backtest(
        self,
        bars_count: int = 1500,
        strategy_mode: str = "unified_consensus",
        prefer_live_mt5_bars: bool = True,
    ) -> BacktestReport:
        """Run realistic walk-forward & Monte Carlo backtest on real Exness M15 Gold bars."""
        df_m15 = self.bridge.fetch_bars(
            "M15", count=bars_count, prefer_live=prefer_live_mt5_bars
        )
        return self.backtester.run_backtest(
            df_m15=df_m15,
            strategy_mode=strategy_mode,
            initial_equity_usc=self.config.shadow_initial_equity_usc,
        )
