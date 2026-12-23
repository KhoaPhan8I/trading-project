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
import logging
import math
import os
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger(__name__)


@dataclass
class SlippageMetric:
    ticket: int
    symbol: str
    intended_price: float
    executed_price: float
    slippage_usd: float
    slippage_points: float
    acceptable: bool
    detail: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ticket": self.ticket,
            "symbol": self.symbol,
            "intended_price": self.intended_price,
            "executed_price": self.executed_price,
            "slippage_usd": self.slippage_usd,
            "slippage_points": self.slippage_points,
            "acceptable": self.acceptable,
            "detail": self.detail,
            "timestamp": (
                self.timestamp.isoformat()
                if hasattr(self.timestamp, "isoformat")
                else str(self.timestamp)
            ),
        }

from gold_trading_system.backtest_engine import BacktestReport, GoldRealisticBacktester
from gold_trading_system.bayesian_ensemble import (
    BayesianDistributionState,
    BayesianEnsembleCoordinator,
)
from gold_trading_system.config import ExecutionMode, SystemConfig
from gold_trading_system.data_engine import GoldDataEngine, MultiTimeframeGoldSnapshot
from gold_trading_system.fcc_agents import FCCAgentHub
from gold_trading_system.macro_calendar import MacroCalendarGuard
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.research_gate import live_entry_blocked, research_gate_path
from gold_trading_system.risk_governor import (
    GoldRiskGovernor,
    PortfolioRiskState,
    account_equity_peak,
    bar_open_block,
    entry_pace_block,
    evaluate_entry_pace,
    loss_streak_pause_end,
)
from gold_trading_system.strategies import GoldConsensusCoordinator, TradeSignalCandidate
from gold_trading_system.tradingview_bridge import TradingViewBridge
from gold_trading_system.self_improving_coordinator import SelfImprovingCoordinator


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
                    signal_id TEXT,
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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS equity_peak (
                    login INTEGER PRIMARY KEY,
                    peak_equity REAL,
                    updated_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS processed_live_deals (
                    deal_ticket INTEGER PRIMARY KEY,
                    processed_at TEXT
                )
                """
            )
            # SQLite cannot drop a UNIQUE constraint in place; rebuild the table once to clear the
            # old `signal_id UNIQUE` that swallowed the second live order of a bar.
            live_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='live_executions'"
            ).fetchone()
            if live_sql and "signal_id TEXT UNIQUE" in str(live_sql[0]):
                conn.execute("ALTER TABLE live_executions RENAME TO live_executions_legacy")
                conn.execute(
                    """
                    CREATE TABLE live_executions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        signal_id TEXT,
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
                    "INSERT INTO live_executions (id, signal_id, strategy_id, symbol, action, lot, "
                    "executed_price, stop_loss, take_profit, order_ticket, deal_ticket, retcode, comment, executed_at) "
                    "SELECT id, signal_id, strategy_id, symbol, action, lot, executed_price, stop_loss, "
                    "take_profit, order_ticket, deal_ticket, retcode, comment, executed_at FROM live_executions_legacy"
                )
                conn.execute("DROP TABLE live_executions_legacy")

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

        all_realized = sum(float(r["realized_pnl_usc"] or 0.0) for r in closed_rows)
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        daily_realized = sum(
            float(r["realized_pnl_usc"] or 0.0)
            for r in closed_rows
            if not r["closed_at"] or str(r["closed_at"]).startswith(today_prefix)
        )
        cur_eq = self.initial_equity_usc + all_realized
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
        open_dirs_by_symbol: Dict[str, Set[str]] = {}
        for r in open_rows:
            act = str(r["action"] or "").upper()
            sym = str(r["symbol"] or "").strip()
            if act and sym:
                open_dirs_by_symbol.setdefault(sym, set()).add(act)
        return PortfolioRiskState(
            daily_realized_pnl_currency=round(daily_realized, 2),
            peak_equity_currency=round(peak_eq, 2),
            current_equity_currency=round(cur_eq, 2),
            consecutive_losses=consec_losses,
            seen_signal_ids=seen_ids,
            open_shadow_positions=len(open_rows),
            open_directions=open_dirs,
            open_directions_by_symbol=open_dirs_by_symbol,
        )

    def get_equity_peak(self, login: int) -> Optional[float]:
        """Persisted high-water mark. Never derived from today's P&L, so a losing day cannot erase it."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT peak_equity FROM equity_peak WHERE login = ?", (int(login),)
            ).fetchone()
        return float(row["peak_equity"]) if row and row["peak_equity"] is not None else None

    def bump_equity_peak(self, login: int, equity: float) -> float:
        """Ratchet the stored peak up to `equity`; a new account seeds it at the current mark."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT peak_equity FROM equity_peak WHERE login = ?", (int(login),)
            ).fetchone()
            current = float(row["peak_equity"]) if row and row["peak_equity"] is not None else None
            if current is None:
                peak = float(equity)
                conn.execute(
                    "INSERT INTO equity_peak (login, peak_equity, updated_at) VALUES (?, ?, ?)",
                    (int(login), peak, now_iso),
                )
            elif float(equity) > current:
                peak = float(equity)
                conn.execute(
                    "UPDATE equity_peak SET peak_equity = ?, updated_at = ? WHERE login = ?",
                    (peak, now_iso, int(login)),
                )
            else:
                peak = current
        return peak

    def reset_equity_peak(self, login: int, equity: float) -> float:
        """Explicitly re-anchor stored peak (e.g. to isolate agent from manual/external drawdowns)."""
        now_iso = datetime.now(timezone.utc).isoformat()
        peak = float(equity)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO equity_peak (login, peak_equity, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(login) DO UPDATE SET peak_equity = excluded.peak_equity, updated_at = excluded.updated_at",
                (int(login), peak, now_iso),
            )
        return peak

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
        # No `OR IGNORE`: live_executions used to carry `signal_id UNIQUE`, so a second live order
        # sharing an M15-bar signal_id vanished silently (ids 2 and 9, 2026-10-21). Those tickets
        # then had no original stop and the profit-lock guardian could not size 1R for them.
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO live_executions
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

    def original_stops_by_ticket(self) -> Dict[int, float]:
        """Map MT5 tickets saved at entry to the stop that defined 1R."""
        found: Dict[int, float] = {}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT order_ticket, deal_ticket, stop_loss FROM live_executions"
            ).fetchall()
        for row in rows:
            stop = float(row["stop_loss"] or 0.0)
            if stop <= 0:
                continue
            for key in ("order_ticket", "deal_ticket"):
                ticket = int(row[key] or 0)
                if ticket > 0:
                    found[ticket] = stop
        return found

    def is_deal_processed(self, deal_ticket: int) -> bool:
        """Check if an MT5 live deal ticket has already been recorded in Bayesian weights."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM processed_live_deals WHERE deal_ticket = ?", (int(deal_ticket),)
            ).fetchone()
        return row is not None

    def mark_deal_processed(self, deal_ticket: int) -> None:
        """Mark an MT5 live deal ticket as processed."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO processed_live_deals (deal_ticket, processed_at) VALUES (?, ?)",
                (int(deal_ticket), now_iso),
            )

    def get_execution_for_ticket(self, ticket: int) -> Optional[Dict[str, Any]]:
        """Look up original execution details (strategy_id, executed_price, stop_loss) by order or deal ticket."""
        if not ticket:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT strategy_id, symbol, action, executed_price, stop_loss, take_profit FROM live_executions "
                "WHERE order_ticket = ? OR deal_ticket = ? LIMIT 1",
                (int(ticket), int(ticket)),
            ).fetchone()
        return dict(row) if row else None

    def get_strategy_for_ticket(self, ticket: int) -> Optional[str]:
        """Look up original strategy_id by order or deal ticket."""
        info = self.get_execution_for_ticket(ticket)
        return str(info["strategy_id"]) if info and info.get("strategy_id") else None

    def mark_to_market_open_positions(
        self, snapshot: MultiTimeframeGoldSnapshot, bridge: MT5GoldBridge
    ) -> List[Dict[str, Any]]:
        """Update and auto-close open shadow positions matching `snapshot.symbol` if live Bid/Ask hits SL or TP1."""
        updated: List[Dict[str, Any]] = []
        snap_sym_up = str(getattr(snapshot, "symbol", "") or "").strip().upper()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM shadow_positions WHERE status = 'OPEN'"
            ).fetchall()
            for r in rows:
                pos_sym = str(r["symbol"] or "").strip()
                if snap_sym_up and pos_sym and pos_sym.upper() != snap_sym_up:
                    # Symbol isolation: never mark-to-market BTC with XAU prices or vice-versa
                    updated.append(
                        {
                            "ticket": int(r["ticket"]),
                            "signal_id": str(r["signal_id"]),
                            "strategy_id": str(r["strategy_id"]),
                            "symbol": pos_sym,
                            "action": str(r["action"]),
                            "lot": float(r["lot"]),
                            "entry_price": float(r["entry_price"]),
                            "stop_loss": float(r["stop_loss"]),
                            "take_profit_1": float(r["take_profit_1"]),
                            "status": "OPEN",
                            "unrealized_pnl_usc": 0.0,
                        }
                    )
                    continue
                ticket = int(r["ticket"])
                action = str(r["action"])
                is_buy = action.strip().upper().startswith("BUY")
                dir_norm = "BUY" if is_buy else "SELL"
                lot = float(r["lot"])
                entry = float(r["entry_price"])
                sl = float(r["stop_loss"])
                tp1 = float(r["take_profit_1"])
                mark_px = snapshot.bid if is_buy else snapshot.ask
                unrealized = bridge.calculate_profit_for_move(
                    lot, entry, mark_px, dir_norm, snapshot.symbol
                )

                hit_sl = (is_buy and snapshot.bid <= sl) or (
                    not is_buy and snapshot.ask >= sl
                )
                hit_tp = (is_buy and snapshot.bid >= tp1) or (
                    not is_buy and snapshot.ask <= tp1
                )

                if hit_sl or hit_tp:
                    close_px = sl if hit_sl else tp1
                    realized = bridge.calculate_profit_for_move(
                        lot, entry, close_px, dir_norm, snapshot.symbol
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
                            "strategy_id": str(r["strategy_id"]),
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

    def session_breakout_taken_today(self, symbol: Optional[str] = None) -> bool:
        """True when a session-breakout entry was already recorded during the current UTC day."""
        day = datetime.now(timezone.utc).date().isoformat()
        like = f"{day}%"
        with self._connect() as conn:
            if symbol:
                live = conn.execute(
                    """
                    SELECT 1 FROM live_executions
                    WHERE strategy_id LIKE '%session_breakout%' AND symbol = ? AND executed_at LIKE ?
                    LIMIT 1
                    """,
                    (symbol, like),
                ).fetchone()
                shadow = conn.execute(
                    """
                    SELECT 1 FROM shadow_positions
                    WHERE strategy_id LIKE '%session_breakout%' AND symbol = ? AND opened_at LIKE ?
                    LIMIT 1
                    """,
                    (symbol, like),
                ).fetchone()
            else:
                live = conn.execute(
                    """
                    SELECT 1 FROM live_executions
                    WHERE strategy_id LIKE '%session_breakout%' AND executed_at LIKE ?
                    LIMIT 1
                    """,
                    (like,),
                ).fetchone()
                shadow = conn.execute(
                    """
                    SELECT 1 FROM shadow_positions
                    WHERE strategy_id LIKE '%session_breakout%' AND opened_at LIKE ?
                    LIMIT 1
                    """,
                    (like,),
                ).fetchone()
        return live is not None or shadow is not None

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
        bayes_weights_path = str(self.config.get_account_state_path("bayesian_weights.json"))
        self.coordinator = GoldConsensusCoordinator(
            bayesian_persistence_path=bayes_weights_path,
            disabled_strategies=getattr(self.config, "disabled_strategies", None),
            strategy_weights=getattr(self.config, "strategy_weights", None),
        )
        self.bayesian_ensemble: BayesianEnsembleCoordinator = (
            getattr(self.coordinator, "bayesian_tracker", None)
            or BayesianEnsembleCoordinator(persistence_path=bayes_weights_path)
        )
        self.macro_calendar = MacroCalendarGuard(
            cache_path=Path(self.config.workspace_root) / "data" / "macro_calendar_cache.json",
            offline=(
                ("PYTEST_CURRENT_TEST" in os.environ)
                or (self.config.execution_mode == ExecutionMode.SIMULATION)
            ),
        )
        self.risk_governor = GoldRiskGovernor(
            self.config.risk,
            self.bridge,
            macro_calendar=self.macro_calendar,
        )
        self.fcc_hub = FCCAgentHub(self.config.fcc)
        self.tv_bridge = TradingViewBridge(
            self.config.tradingview, workspace_root=self.config.workspace_root
        )
        self.backtester = GoldRealisticBacktester(self.config)
        self.ledger = ShadowLedgerDB(
            self.config.state_db_path,
            initial_equity_usc=self.config.shadow_initial_equity_usc,
        )
        self.slippage_history: List[SlippageMetric] = []
        self._last_blocked_audit: Dict[str, tuple] = {}
        try:
            self.self_improving: Optional[SelfImprovingCoordinator] = SelfImprovingCoordinator(
                workspace_root=self.config.workspace_root,
                db_path=self.config.get_account_state_path("incubator.sqlite"),
                memory_path=self.config.get_account_state_path("trade_memory.json"),
            )
            if self.self_improving is not None and getattr(self.self_improving, "reflector", None) is not None:
                self.risk_governor.set_trade_reflector(self.self_improving.reflector)
            self._sync_graduated_strategies()
        except Exception:
            self.self_improving = None

    def _sync_graduated_strategies(self) -> int:
        """Synchronizes graduated institutional alphas into consensus coordinator."""
        if self.self_improving is None:
            return 0
        count = 0
        seen_ids: set = set()
        try:
            for cand in self.self_improving.get_graduated_candidates():
                self.coordinator.register_graduated_candidate(cand)
                seen_ids.add(getattr(cand, "id", ""))
                count += 1
        except Exception as exc:
            logger.debug("Error synchronizing graduated strategies: %s", exc)
        # Also pick up workspace-level graduated strategies produced by offline research cycles
        try:
            shared_db = Path(self.config.workspace_root) / "data" / "incubator.sqlite"
            acct_db = Path(getattr(self.self_improving.incubator, "db_path", ""))
            if shared_db.is_file() and shared_db.resolve() != acct_db.resolve():
                from gold_trading_system.strategy_incubator import StrategyIncubator
                shared_inc = StrategyIncubator(db_path=shared_db)
                for cand in shared_inc.list_graduated_candidates():
                    cid = getattr(cand, "id", "")
                    if cid and cid not in seen_ids:
                        self.coordinator.register_graduated_candidate(cand)
                        seen_ids.add(cid)
                        count += 1
        except Exception as exc:
            logger.debug("Error synchronizing shared workspace graduated strategies: %s", exc)
        return count

    def _build_synchronized_risk_state(
        self,
        account_equity: float,
        broker_balance: float,
        login: int = 0,
        open_positions: Optional[List[Dict[str, Any]]] = None,
    ) -> PortfolioRiskState:
        """Synchronize local SQLite state with live MT5 daily deal history when in LIVE_UNLOCKED mode."""
        p_state = self.ledger.load_portfolio_state()
        if self.config.execution_mode in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY):
            strict_sym = getattr(self.config, "strict_symbol_lock", None)
            live_daily_pnl, live_consec_losses, _ = self.bridge.get_live_daily_performance(
                magic_only=True,
                symbol=strict_sym,
            )
            p_state.daily_realized_pnl_currency = live_daily_pnl
            p_state.consecutive_losses = max(p_state.consecutive_losses, live_consec_losses)
            p_state.current_equity_currency = account_equity
            adopt_manual = getattr(self.config.risk, "adopt_orphan_manual_positions", False)
            peak_equity_basis = account_equity
            if not adopt_manual and broker_balance > 0:
                # Isolate trailing peak from manual magic=0 floating spikes when orphans are ignored.
                sys_floating = sum(
                    float(pos.get("profit", 0.0) or 0.0) + float(pos.get("swap", 0.0) or 0.0)
                    for pos in (open_positions or [])
                    if isinstance(pos, dict)
                    and int(pos.get("magic", self.config.magic_number)) == self.config.magic_number
                )
                peak_equity_basis = round(broker_balance + sys_floating, 2)
            if login:
                if not adopt_manual and broker_balance > 0:
                    max_allowed_peak = round(
                        broker_balance + sys_floating - min(0.0, float(live_daily_pnl)), 2
                    )
                    stored_peak = self.ledger.get_equity_peak(login)
                    if stored_peak is not None and stored_peak > max_allowed_peak:
                        peak = self.ledger.reset_equity_peak(login, max_allowed_peak)
                    else:
                        peak = self.ledger.bump_equity_peak(
                            login,
                            max(
                                peak_equity_basis,
                                account_equity_peak(peak_equity_basis, live_daily_pnl, broker_balance),
                            ),
                        )
                else:
                    peak = self.ledger.bump_equity_peak(
                        login,
                        max(
                            peak_equity_basis,
                            account_equity_peak(peak_equity_basis, live_daily_pnl, broker_balance),
                        ),
                    )
            else:
                peak = account_equity_peak(peak_equity_basis, live_daily_pnl, broker_balance)
            p_state.peak_equity_currency = peak
            loss_times = self.bridge.trailing_system_loss_times(symbol=strict_sym)
            if loss_times is None:
                p_state.cooldown_until_ts = datetime.now(timezone.utc).timestamp() + 86400.0
            else:
                pause_end = loss_streak_pause_end(
                    loss_times,
                    limit=max(1, int(getattr(self.config.risk, "max_consecutive_losses", 4))),
                    pause_seconds=max(
                        60, int(getattr(self.config.risk, "loss_streak_cooldown_minutes", 180)) * 60
                    ),
                )
                if pause_end is not None:
                    p_state.cooldown_until_ts = max(p_state.cooldown_until_ts, pause_end.timestamp())
                single_loss_cd = int(getattr(self.config.risk, "post_loss_cooldown_minutes", 0) or 0)
                if single_loss_cd > 0 and loss_times:
                    last_loss_dt = max(loss_times)
                    p_state.cooldown_until_ts = max(
                        p_state.cooldown_until_ts,
                        last_loss_dt.timestamp() + single_loss_cd * 60.0,
                    )
        return p_state

    def get_system_status(self) -> Dict[str, Any]:
        """Collect complete live diagnostic status across MT5, FCC Server, Laya, and TradingView."""
        raw_state = self.ledger.load_portfolio_state()
        account = self.bridge.get_account_snapshot(
            shadow_equity=raw_state.current_equity_currency
        )
        p_state = self._build_synchronized_risk_state(
            account.effective_equity,
            account.broker_balance,
            account.login,
            open_positions=account.open_positions,
        )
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
            "bayesian_ensemble": {
                "active": self.bayesian_ensemble is not None,
                "decay_factor": getattr(self.bayesian_ensemble, "decay_factor", 0.94),
                "tracked_strategies": list(getattr(self.bayesian_ensemble, "_states", {}).keys()),
            },
            "self_improving": {
                "active": self.self_improving is not None,
                "incubating_count": len(self.self_improving.incubator.get_active_candidates()) if self.self_improving else 0,
                "memory_lessons_count": len(self.self_improving.reflector.lessons) if self.self_improving else 0,
            },
        }

    def scan_universe_opportunities(
        self,
        symbols: Optional[List[str]] = None,
        max_symbols_to_scan: int = 20,
        prefer_live: bool = True,
    ) -> List[Dict[str, Any]]:
        """Screen active tradeable universe using local Laya System-1 for rapid probabilistic qualification."""
        strict_sym = getattr(self.config, "strict_symbol_lock", None)
        allowed_syms = list(getattr(self.config, "allowed_symbols", None) or [])
        if strict_sym:
            universe = [strict_sym]
        else:
            universe = symbols or getattr(self.config, "active_symbols", None) or self.bridge.get_available_tradeable_symbols()
            if allowed_syms:
                allowed_upper = {s.upper() for s in allowed_syms}
                filtered = [s for s in universe if s.upper() in allowed_upper]
                universe = filtered or allowed_syms
        if not universe:
            universe = [strict_sym or self.bridge.resolve_symbol()]

        self._sync_graduated_strategies()
        candidates: List[Dict[str, Any]] = []
        for sym in universe[:max_symbols_to_scan]:
            try:
                snap = self.data_engine.build_snapshot(prefer_live=prefer_live, symbol=sym)
                if self.ledger.session_breakout_taken_today(symbol=sym):
                    snap.data_notes["breakout_taken_today"] = "1"
                best_cand, all_cands = self.coordinator.evaluate_all(snap)
                valid_actions = {"BUY", "SELL", "BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"}
                if best_cand.action.strip().upper() in valid_actions:
                    bayes_edge = 1.0
                    bayes_win_rate = 0.50
                    if self.bayesian_ensemble is not None:
                        bayes_state = self.bayesian_ensemble.get_state(
                            best_cand.strategy_id, snap.detected_regime
                        )
                        bayes_edge = bayes_state.edge_multiplier()
                        bayes_win_rate = bayes_state.expected_win_rate()
                        if bayes_edge <= 0.0:
                            continue

                    state_desc = (
                        f"{sym} price={snap.bid:.5f} M15_RSI={snap.m15_rsi14:.1f} "
                        f"H1_ATR={snap.h1_atr14:.4f} Regime={snap.detected_regime}"
                    )
                    if not hasattr(best_cand, "metrics") or best_cand.metrics is None:
                        best_cand.metrics = {}
                    best_cand.metrics["bayesian_edge_multiplier"] = bayes_edge
                    best_cand.metrics["bayesian_win_rate"] = bayes_win_rate

                    laya_res = self.fcc_hub.evaluate_system1_laya(state_desc, best_cand.action)
                    if laya_res.setup_quality_choice != "reject_trap":
                        candidates.append({
                            "symbol": sym,
                            "candidate": best_cand,
                            "all_candidates": all_cands,
                            "snapshot": snap,
                            "laya_verdict": laya_res,
                            "priority": 1 if laya_res.setup_quality_choice == "high_conviction" else 2,
                            "confidence": laya_res.setup_quality_confidence,
                            "bayesian_edge": bayes_edge,
                            "bayesian_win_rate": bayes_win_rate,
                        })
            except Exception:
                continue

        candidates.sort(
            key=lambda x: (
                x["priority"],
                -(x["confidence"] * x.get("bayesian_edge", 1.0) * x.get("bayesian_win_rate", 0.5)),
            )
        )
        return candidates

    def run_trading_cycle(
        self,
        prefer_live_data: bool = True,
        run_ai_review: bool = True,
        ai_lane: str = "fast",
        override_candidate: Optional[TradeSignalCandidate] = None,
        symbol: Optional[str] = None,
        scan_universe: bool = False,
        _opportunities: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Execute one complete end-to-end multi-symbol analysis, live guardian, risk gate, AI audit, and execution cycle."""
        target_symbol = symbol or self.bridge.resolve_symbol()
        target_override = override_candidate
        candidate_pool: List[Dict[str, Any]] = []

        if scan_universe and target_override is None:
            opportunities = _opportunities if _opportunities is not None else self.scan_universe_opportunities(prefer_live=prefer_live_data)
            if opportunities:
                candidate_pool = opportunities
                top_opp = opportunities[0]
                target_symbol = top_opp["symbol"]
                target_override = top_opp["candidate"]

        snapshot = self.data_engine.build_snapshot(prefer_live=prefer_live_data, symbol=target_symbol)

        # 1. Run Autonomous Live Position Guardian (sets missing TP on manual positions & 2-stage profit lock)
        live_guardian_actions = self.bridge.manage_live_positions(
            m15_atr_usd=snapshot.m15_atr14,
            h1_atr_usd=snapshot.h1_atr14,
            symbol=snapshot.symbol,
            original_stops=self.ledger.original_stops_by_ticket(),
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

        # Forward evaluation: stream market snapshot into incubator for continuous shadow execution
        incubator_bar_res: Optional[Dict[str, Any]] = None
        if self.self_improving is not None:
            try:
                incubator_bar_res = self.self_improving.process_market_snapshot(snapshot)
            except Exception as exc:
                logger.debug("Strategy incubator bar processing error: %s", exc)

        # Online Bayesian Learning & Trade Reflection: Record closed trade outcomes (Shadow and Live MT5)
        if self.bayesian_ensemble is not None or self.self_improving is not None:
            # 2a. Process closed shadow positions
            for pos in mtm_positions:
                pos_status = str(pos.get("status", ""))
                if pos_status in ("CLOSED_SL", "CLOSED_TP1"):
                    strat_id = str(pos.get("strategy_id", ""))
                    pnl_val = float(pos.get("realized_pnl_usc", 0.0))
                    pos_sym = str(pos.get("symbol", snapshot.symbol))
                    if strat_id and self.bayesian_ensemble is not None:
                        self.bayesian_ensemble.record_trade_outcome(
                            strategy_id=strat_id,
                            regime=snapshot.detected_regime,
                            pnl_usd=pnl_val,
                            won=pnl_val > 0.0,
                            symbol=pos_sym,
                        )
                    if strat_id and self.self_improving is not None:
                        try:
                            self.self_improving.record_and_reflect_trade({
                                "trade_id": str(pos.get("signal_id", "")),
                                "strategy_id": strat_id,
                                "symbol": pos_sym,
                                "direction": str(pos.get("action", "")),
                                "pnl_usd": pnl_val,
                                "regime": snapshot.detected_regime,
                                "entry_price": float(pos.get("entry_price", 0.0)),
                                "exit_price": float(pos.get("close_price", 0.0)),
                            })
                        except Exception as exc:
                            logger.debug("Shadow trade reflection skipped: %s", exc)

            # 2b. Process closed live deals from MT5 broker
            if self.config.execution_mode in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY):
                try:
                    strict_sym = getattr(self.config, "strict_symbol_lock", None)
                    closed_deals = self.bridge.get_closed_deals_today(
                        magic_only=True,
                        symbol=strict_sym,
                    )
                    for d in closed_deals:
                        dtick = d["deal_ticket"]
                        if not self.ledger.is_deal_processed(dtick):
                            exec_info = (
                                self.ledger.get_execution_for_ticket(d.get("position_id", 0))
                                or self.ledger.get_execution_for_ticket(d.get("order_ticket", 0))
                            )
                            strat_id = (
                                (exec_info.get("strategy_id") if exec_info else None)
                                or "gold_live_execution"
                            )
                            deal_sym = str(d.get("symbol") or (exec_info.get("symbol") if exec_info else None) or snapshot.symbol)
                            pnl_deal = float(d.get("profit", 0.0))
                            if self.bayesian_ensemble is not None:
                                self.bayesian_ensemble.record_trade_outcome(
                                    strategy_id=strat_id,
                                    regime=snapshot.detected_regime,
                                    pnl_usd=pnl_deal,
                                    won=pnl_deal > 0.0,
                                    symbol=deal_sym,
                                )
                            if self.self_improving is not None:
                                try:
                                    deal_dir = str(
                                        d.get("position_direction")
                                        or ("SELL" if int(d.get("type", 0)) == 0 else "BUY")
                                    )
                                    entry_px = float(
                                        d.get("entry_price")
                                        or (exec_info.get("executed_price") if exec_info else 0.0)
                                        or d.get("price", 0.0)
                                    )
                                    exit_px = float(d.get("price", 0.0))
                                    self.self_improving.record_and_reflect_trade({
                                        "trade_id": str(dtick),
                                        "strategy_id": strat_id,
                                        "symbol": deal_sym,
                                        "direction": deal_dir,
                                        "pnl_usd": pnl_deal,
                                        "regime": snapshot.detected_regime,
                                        "entry_price": entry_px,
                                        "exit_price": exit_px,
                                    })
                                except Exception as exc:
                                    logger.debug("Live deal trade reflection skipped: %s", exc)
                            self.ledger.mark_deal_processed(dtick)
                except Exception as exc:
                    logger.debug("Live closed deals Bayesian sync skipped: %s", exc)

        raw_state = self.ledger.load_portfolio_state()
        account = self.bridge.get_account_snapshot(
            shadow_equity=raw_state.current_equity_currency
        )
        p_state = self._build_synchronized_risk_state(
            account.effective_equity,
            account.broker_balance,
            account.login,
            open_positions=account.open_positions,
        )

        # 3 & 4. Evaluate candidates and run 10-Stage Deterministic Risk Governor with Opportunity Cascade
        def _evaluate_candidate_risk(cand: TradeSignalCandidate, snap: MarketSnapshot):
            rd = self.risk_governor.evaluate(
                candidate=cand,
                snapshot=snap,
                account=account,
                portfolio_state=p_state,
            )
            g0_only = False
            if self.config.execution_mode in (ExecutionMode.LIVE_UNLOCKED, ExecutionMode.DEMO_ONLY):
                g0_blocked, g0_reason = live_entry_blocked(research_gate_path(Path(self.config.workspace_root)))
                if g0_blocked:
                    rd.approved = False
                    rd.target_execution_venue = "BLOCKED"
                    if g0_reason not in rd.rejected_reasons:
                        rd.rejected_reasons.append(g0_reason)
                    g0_only = all(
                        r.startswith("G0_RESEARCH") or r == g0_reason
                        for r in rd.rejected_reasons
                    )
                elif rd.approved:
                    cand_sym = (cand.symbol or snap.symbol or "").strip()
                    pace_sym = getattr(self.config, "strict_symbol_lock", None) or cand_sym or None
                    pace = self.bridge.system_entry_pace(symbol=pace_sym)
                    sys_positions = [
                        pos
                        for pos in account.open_positions
                        if int(pos.get("magic", 0)) == self.config.magic_number
                    ]
                    sym_sys_positions = [
                        pos for pos in sys_positions
                        if (not pos.get("symbol"))
                        or str(pos.get("symbol", "")).strip().upper() == cand_sym.upper()
                    ]
                    same_sym_open = bool(sym_sys_positions)
                    if (
                        same_sym_open
                        and bool(getattr(self.config.risk, "allow_profit_locked_pyramiding", False))
                        and len(sys_positions) < int(getattr(self.config.risk, "max_open_positions", 3))
                    ):
                        cand_side = cand.action.strip().upper().split("_")[0]
                        if all(
                            str(p.get("direction", "")).upper() == cand_side
                            and (
                                (cand_side == "BUY" and float(p.get("sl") or 0.0) > float(p.get("price_open") or 0.0) > 0.0)
                                or (cand_side == "SELL" and 0.0 < float(p.get("sl") or 0.0) < float(p.get("price_open") or 0.0))
                            )
                            for p in sym_sys_positions
                        ):
                            same_sym_open = False
                    magic_open = same_sym_open or (
                        len(sys_positions) >= int(getattr(self.config.risk, "max_open_positions", 3))
                    )
                    if pace is None:
                        blocked, reason = True, "G_PACE: Deal history unavailable. New live orders stay closed."
                    else:
                        cand_act = cand.action.strip().upper()
                        is_pending = cand_act in ("BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP")
                        now_utc = datetime.now(timezone.utc)
                        bar_block = "" if is_pending else bar_open_block(now_utc)
                        if bar_block and getattr(self.config.risk, "allow_midbar_entries", False):
                            bar_block = ""
                        elif (
                            bar_block
                            and cand.strategy_id
                            in ("gold_institutional_order_flow_v1", "gold_session_liquidity_sweep")
                            and getattr(self.config.risk, "max_volatility_surge_mult", 2.0) >= 2.5
                        ):
                            sec_in_bar = (now_utc.minute % 15) * 60 + now_utc.second
                            m15_atr = max(float(getattr(snap, "m15_atr14", 0.0) or 0.0), 1.0)
                            ref_close = float(getattr(snap, "m15_close", cand.entry_price) or cand.entry_price)
                            bar_drift = abs(float(cand.entry_price) - ref_close)
                            if sec_in_bar < 300 or bar_drift <= 0.4 * m15_atr:
                                bar_block = ""
                        pace_block = evaluate_entry_pace(
                            pace[0],
                            pace[1],
                            magic_open,
                            max_entries_today=int(getattr(self.config.risk, "max_daily_entries", 2)),
                            min_cooldown_seconds=float(getattr(self.config.risk, "post_exit_cooldown_minutes", 120)) * 60.0,
                        )
                        if is_pending and pace_block.startswith("G_PACE: A system position is already open."):
                            pace_block = ""
                        reason = pace_block or bar_block
                        blocked = bool(reason)
                    # With AutoTrading off every order_send answers retcode 10027 (TRADE_DISABLED), so
                    # the cycle burned ~25 s of scan+AI to fail the same way forever. SHADOW_PAPER is
                    # exempt: forward-testing never needs the broker.
                    if rd.target_execution_venue in ("MT5_LIVE", "MT5_DEMO") and not getattr(
                        account, "trade_allowed_by_terminal", True
                    ):
                        rd.approved = False
                        rd.target_execution_venue = "BLOCKED"
                        rd.rejected_reasons.append(
                            "G10_ALGO_TRADING_DISABLED: MT5 terminal has AutoTrading switched off; "
                            "an order would be rejected with retcode 10027 (TRADE_DISABLED). Enable Algo Trading to resume."
                        )
                    elif blocked:
                        rd.approved = False
                        rd.target_execution_venue = "BLOCKED"
                        rd.rejected_reasons.append(reason)
            if self.self_improving is not None and rd.approved:
                reflector = getattr(self.self_improving, "reflector", None)
                if reflector is not None and hasattr(reflector, "evaluate_strategy_regime_risk"):
                    streak_limit = max(
                        1,
                        int(getattr(self.config.risk, "reflector_loss_streak_block_threshold", 3) or 3),
                    )
                    try:
                        regime_eval = reflector.evaluate_strategy_regime_risk(
                            cand.strategy_id,
                            snap.detected_regime,
                            symbol=cand.symbol,
                            streak_block_threshold=streak_limit,
                        )
                    except TypeError:
                        regime_eval = reflector.evaluate_strategy_regime_risk(
                            cand.strategy_id, snap.detected_regime
                        )
                    if regime_eval.get("blocked"):
                        rd.approved = False
                        rd.target_execution_venue = "BLOCKED"
                        rd.rejected_reasons.append(
                            f"G_LEARNED_CONSTRAINT: {regime_eval.get('reason', 'Blocked by TradeReflector')}"
                        )
                    elif regime_eval.get("constraints"):
                        for lc in regime_eval["constraints"]:
                            rd.warnings.append(f"G_LEARNED_ADVISORY: {lc}")
                else:
                    learned_constraints = self.self_improving.get_active_constraints(
                        strategy_id=cand.strategy_id,
                        current_regime=snap.detected_regime,
                    )
                    if learned_constraints:
                        rd.approved = False
                        rd.target_execution_venue = "BLOCKED"
                        for lc in learned_constraints:
                            rd.rejected_reasons.append(f"G_LEARNED_CONSTRAINT: {lc}")
            return rd, g0_only

        disabled_set = set(getattr(self.config, "disabled_strategies", None) or [])
        strat_weights = dict(getattr(self.config, "strategy_weights", None) or {})

        def _apply_event_model_gate(cand: Any, snap: Any) -> None:
            """Attach causal event-model context to a candidate (advisory, never blocks)."""
            try:
                from gold_trading_system.event_models import evaluate_event_gate
                bars = None
                try:
                    bars = self.bridge.fetch_bars(timeframe="M15", count=120, symbol=getattr(cand, "symbol", None))
                except Exception:
                    bars = None
                if bars is None or len(bars) == 0:
                    gate = {"event_gate_ok": False, "event_gate_reason": "no_bars", "event_setups": 0}
                else:
                    gate = evaluate_event_gate(bars, getattr(cand, "action", "HOLD"), lookback_bars=60)
                metrics = getattr(cand, "metrics", None)
                if isinstance(metrics, dict):
                    metrics["event_gate_ok"] = 1.0 if gate.get("event_gate_ok") else 0.0
                    metrics["event_setups"] = float(gate.get("event_setups", 0))
                rationale = getattr(cand, "rationale", None)
                if isinstance(rationale, list):
                    rationale.append(
                        f"EVENT_MODEL_GATE: {gate.get('event_gate_reason')} (setups={gate.get('event_setups', 0)})"
                    )
            except Exception:
                return

        def _enabled_alt_cands(all_cands: List[Any], exclude_id: str) -> List[Any]:
            return sorted(
                [
                    c
                    for c in all_cands
                    if c.action.strip().upper() != "HOLD"
                    and c.strategy_id != exclude_id
                    and c.strategy_id not in disabled_set
                    and float(strat_weights.get(c.strategy_id, 1.0)) > 0.0
                ],
                key=lambda x: x.confidence,
                reverse=True,
            )

        best_candidate = None
        all_candidates = []
        risk_decision = None
        g0_only_rejection = False
        fallback_from = None

        if candidate_pool:
            first_opp = candidate_pool[0]
            first_sym = first_opp["symbol"]
            first_cand = first_opp["candidate"]
            first_all = first_opp.get("all_candidates") or [first_cand]
            first_snap = first_opp.get("snapshot") or self.data_engine.build_snapshot(prefer_live=prefer_live_data, symbol=first_sym)
            first_rd, first_g0 = _evaluate_candidate_risk(first_cand, first_snap)

            if not first_rd.approved and len(first_all) > 1:
                alt_cands = _enabled_alt_cands(first_all, first_cand.strategy_id)
                for alt_c in alt_cands:
                    alt_rd, alt_g0 = _evaluate_candidate_risk(alt_c, first_snap)
                    if alt_rd.approved:
                        first_cand = alt_c
                        first_rd = alt_rd
                        first_g0 = alt_g0
                        break

            target_symbol = first_sym
            snapshot = first_snap
            best_candidate = first_cand
            all_candidates = first_all
            risk_decision = first_rd
            g0_only_rejection = first_g0

            if not first_rd.approved and len(candidate_pool) > 1:
                # Top candidate rejected -> cascade through alternative opportunities
                for opp in candidate_pool[1:5]:
                    sym = opp["symbol"]
                    opp_cand = opp["candidate"]
                    opp_snap = opp.get("snapshot") or self.data_engine.build_snapshot(prefer_live=prefer_live_data, symbol=sym)
                    rd, g0_only = _evaluate_candidate_risk(opp_cand, opp_snap)
                    if rd.approved:
                        target_symbol = sym
                        snapshot = opp_snap
                        best_candidate = opp_cand
                        all_candidates = [opp_cand]
                        risk_decision = rd
                        g0_only_rejection = g0_only
                        fallback_from = {
                            "symbol": first_sym,
                            "rejected_reasons": first_rd.rejected_reasons,
                        }
                        break
        else:
            if self.ledger.session_breakout_taken_today(symbol=target_symbol):
                snapshot.data_notes["breakout_taken_today"] = "1"

            if target_override is not None:
                best_candidate = target_override
                all_candidates = [target_override]
            else:
                self._sync_graduated_strategies()
                best_candidate, all_candidates = self.coordinator.evaluate_all(snapshot)

            risk_decision, g0_only_rejection = _evaluate_candidate_risk(best_candidate, snapshot)
            if not risk_decision.approved and target_override is None and len(all_candidates) > 1:
                alt_cands = _enabled_alt_cands(all_candidates, best_candidate.strategy_id)
                for alt_c in alt_cands:
                    alt_rd, alt_g0 = _evaluate_candidate_risk(alt_c, snapshot)
                    if alt_rd.approved:
                        best_candidate = alt_c
                        risk_decision = alt_rd
                        g0_only_rejection = alt_g0
                        break

        # 5. Run Dual-System AI Review (System-1 Laya + System-2 FCC) when candidate requests a trade.
        # Skip it for candidates the deterministic governor already rejected: they cannot execute, and
        # reviewing each one burned a ~14s FCC round-trip on every 25s cycle.
        sys1_verdict = None
        sys2_review = None
        if best_candidate is not None and str(getattr(best_candidate, "action", "HOLD")).upper() != "HOLD":
            _apply_event_model_gate(best_candidate, snapshot)
        if run_ai_review and risk_decision.approved:
            sys1_verdict, sys2_review = self.fcc_hub.review_trade_candidate(
                snapshot=snapshot,
                candidate=best_candidate,
                risk_decision=risk_decision,
                lane=ai_lane,
                account_equity=account.effective_equity,
                account_currency=account.currency,
            )

        executed_ticket = 0
        live_execution_result = None
        final_approved = risk_decision.approved and (
            sys2_review is None or sys2_review.stance != "VETO"
        )

        final_lot = risk_decision.approved_lot if final_approved else 0.0
        min_lot_bound = getattr(self.config.risk, "min_lot", 0.01)
        hard_max_bound = getattr(self.config.risk, "hard_max_lot", 5.0)
        soft_breakers = bool(getattr(self.config.risk, "soft_circuit_breakers", False))
        soft_throttled = soft_breakers and any(
            "_THROTTLED(" in str(w) for w in (risk_decision.warnings or [])
        )

        if (
            final_approved
            and sys2_review is not None
            and sys2_review.debate_result is not None
        ):
            if (
                sys2_review.debate_result.suggested_lot is not None
                and self.config.risk.allow_agent_dynamic_lot
            ):
                book_exp_pipe = self.risk_governor.analyze_open_book_exposure(account)
                agent_lot, agent_risk, _ = self.risk_governor.calculate_safe_lot_size(
                    equity=account.effective_equity,
                    entry_price=best_candidate.entry_price,
                    stop_loss=best_candidate.stop_loss,
                    action=best_candidate.action,
                    symbol=snapshot.symbol,
                    agent_suggested_lot=sys2_review.debate_result.suggested_lot,
                    free_margin=account.broker_margin_free,
                    account_currency=account.currency,
                    open_positions_count=int(book_exp_pipe["open_positions_count"]),
                    locked_positions_count=int(book_exp_pipe["locked_positions_count"]),
                    pending_orders_count=int(book_exp_pipe["pending_orders_count"]),
                    open_book_risk_currency=float(book_exp_pipe["open_book_risk_currency"]),
                    open_volume_lots=float(book_exp_pipe["total_committed_volume"]),
                )
                # Re-enforce Gate 8 cumulative daily risk budget on debate suggested_lot
                book_risk = float(book_exp_pipe["open_book_risk_currency"])
                daily_budget = (
                    (account.effective_balance or account.effective_equity or 0.0)
                    * self.config.risk.daily_risk_pct_of_balance
                    / 100.0
                )
                realized_loss_today = max(0.0, -float(p_state.daily_realized_pnl_currency or 0.0))
                daily_loss_cap = (
                    account.effective_equity * (self.config.risk.max_daily_loss_pct / 100.0)
                    if account.effective_equity > 0
                    else daily_budget
                )
                eff_budget = min(daily_budget, max(0.0, daily_loss_cap - realized_loss_today)) if daily_budget > 0 else max(0.0, daily_loss_cap - realized_loss_today)
                if eff_budget > 0 and (book_risk + agent_risk) > eff_budget:
                    rem_budget = max(0.0, eff_budget - book_risk)
                    spec = self.bridge.get_symbol_spec(snapshot.symbol)
                    if agent_risk > 0 and agent_lot > 0:
                        scaled_lot = math.floor((agent_lot * (rem_budget / agent_risk)) / max(spec.volume_step, 1e-6)) * spec.volume_step
                        scaled_lot = round(scaled_lot, 2)
                    else:
                        scaled_lot = 0.0
                    if soft_breakers and scaled_lot < max(min_lot_bound, spec.volume_min):
                        final_lot = risk_decision.approved_lot
                    elif scaled_lot < max(min_lot_bound, spec.volume_min):
                        final_approved = False
                        final_lot = 0.0
                        risk_decision.approved = False
                        risk_decision.target_execution_venue = "BLOCKED"
                        risk_decision.rejected_reasons.append(
                            f"G8_CUMULATIVE_RISK_EXCEEDED: Debate suggested_lot {sys2_review.debate_result.suggested_lot:.2f} "
                            f"(risk {agent_risk:.2f}) + open book risk {book_risk:.2f} exceeds remaining daily budget {eff_budget:.2f}."
                        )
                    else:
                        final_lot = scaled_lot
                elif agent_lot < min_lot_bound:
                    final_approved = False
                    final_lot = 0.0
                    risk_decision.approved = False
                    risk_decision.target_execution_venue = "BLOCKED"
                    risk_decision.rejected_reasons.append(
                        f"G8_INSUFFICIENT_EQUITY_FOR_MIN_LOT: Debate suggested_lot resolved to {agent_lot:.2f} < {min_lot_bound:.2f}."
                    )
                else:
                    final_lot = agent_lot
                if soft_throttled:
                    final_lot = min(final_lot, risk_decision.approved_lot)
            elif sys2_review.debate_result.sizing_multiplier < 1.0:
                deb_mult = float(sys2_review.debate_result.sizing_multiplier)
                # When deterministic quantitative sizing owns lot allocation (`allow_agent_dynamic_lot=False`),
                # prevent habitual LLM CAUTION (0.50x) or timeout fallbacks from shrinking quantitative lot size.
                if not self.config.risk.allow_agent_dynamic_lot:
                    deb_mult = 1.0
                scaled = final_lot * deb_mult
                spec = self.bridge.get_symbol_spec(snapshot.symbol)
                step = spec.volume_step
                min_v = max(spec.volume_min, getattr(self.config.risk, "min_lot", spec.volume_min))
                max_v = getattr(self.config.risk, "hard_max_lot", 5.0)
                final_lot = max(min_v, min(max_v, round(round(scaled / step) * step, 2)))

        # Absolute enforcement of configured risk lot bounds when approved
        if final_approved:
            final_lot = round(max(min_lot_bound, min(hard_max_bound, final_lot)), 2)
        else:
            final_lot = 0.0

        if final_approved:
            action_upper = best_candidate.action.strip().upper()
            is_pending = action_upper in ("BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP")
            if risk_decision.target_execution_venue in ("MT5_LIVE", "MT5_DEMO"):
                order_comment = getattr(self.config, "order_comment", "AI trading") or "AI trading"
                if is_pending:
                    exec_res = self.bridge.place_pending_order(
                        action=action_upper,
                        price=best_candidate.entry_price,
                        volume=final_lot,
                        stop_loss=best_candidate.stop_loss,
                        take_profit=best_candidate.take_profit_1,
                        symbol=snapshot.symbol,
                        comment=order_comment,
                    )
                else:
                    exec_res = self.bridge.place_market_order(
                        action=action_upper,
                        volume=final_lot,
                        stop_loss=best_candidate.stop_loss,
                        take_profit=best_candidate.take_profit_1,
                        strategy_id=best_candidate.strategy_id,
                        symbol=snapshot.symbol,
                        risk_distance_usd=best_candidate.stop_distance_usd,
                        reward_distance_usd=abs(best_candidate.take_profit_1 - best_candidate.entry_price),
                        comment=order_comment,
                    )
                live_execution_result = exec_res.to_dict()
                if exec_res.success:
                    executed_ticket = int(exec_res.order_ticket or exec_res.deal_ticket)
                    self.ledger.record_live_execution(best_candidate, exec_res)
                    if not is_pending and exec_res.executed_price > 0.0:
                        slip_ok, slip_pts, slip_msg = self.risk_governor.validate_execution_slippage(
                            symbol=snapshot.symbol,
                            requested_price=best_candidate.entry_price,
                            executed_price=exec_res.executed_price,
                        )
                        live_execution_result["slippage_points"] = slip_pts
                        live_execution_result["slippage_acceptable"] = slip_ok
                        live_execution_result["slippage_detail"] = slip_msg
                        slip_usd = abs(float(exec_res.executed_price) - float(best_candidate.entry_price))
                        metric = SlippageMetric(
                            ticket=executed_ticket,
                            symbol=snapshot.symbol,
                            intended_price=float(best_candidate.entry_price),
                            executed_price=float(exec_res.executed_price),
                            slippage_usd=round(slip_usd, 4),
                            slippage_points=round(float(slip_pts), 2),
                            acceptable=bool(slip_ok),
                            detail=str(slip_msg),
                        )
                        self.slippage_history.append(metric)
                        live_execution_result["slippage_metric"] = metric.to_dict()
                        if not slip_ok:
                            logger.warning(
                                "[PIPELINE SLIPPAGE WARNING] Ticket %s on %s: %s",
                                executed_ticket,
                                snapshot.symbol,
                                slip_msg,
                            )
            elif risk_decision.target_execution_venue == "SHADOW_PAPER":
                executed_ticket = self.ledger.record_shadow_position(
                    best_candidate, final_lot
                )

        # The scan only ranked the top symbol; when risk vetoes it, the runner looks for a deeper
        # opportunity whose own symbol is not already committed. Without this, one rejected symbol
        # (e.g. GBPCHFc with its SELL book) starves two otherwise valid setups for the whole cycle.
        if (
            _opportunities
            and len(_opportunities) > 1
            and not final_approved
            and risk_decision.rejected_reasons
        ):
            rejected_signal = getattr(best_candidate, "signal_id", None)
            for opp in _opportunities[1:]:
                alt_cand = opp.get("candidate")
                if alt_cand is None or getattr(alt_cand, "signal_id", None) == rejected_signal:
                    continue
                alt_res = self.run_trading_cycle(
                    prefer_live_data=prefer_live_data,
                    run_ai_review=run_ai_review,
                    ai_lane=ai_lane,
                    override_candidate=alt_cand,
                    symbol=opp.get("symbol"),
                    scan_universe=False,
                )
                if alt_res.get("final_approved"):
                    alt_res["fallback_from"] = {
                        "symbol": snapshot.symbol,
                        "rejected_reasons": risk_decision.rejected_reasons,
                    }
                    self.ledger.record_audit_event(
                        event_type="UNIVERSE_FALLBACK",
                        symbol=alt_res.get("symbol") or "",
                        action=str((alt_res.get("selected_candidate") or {}).get("action", "")),
                        approved=True,
                        venue=str(alt_res.get("execution_mode", "")),
                        payload={
                            "primary_symbol": snapshot.symbol,
                            "primary_rejections": risk_decision.rejected_reasons,
                            "executed_ticket": alt_res.get("executed_ticket"),
                        },
                    )
                    return alt_res

        result = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "execution_mode": self.config.execution_mode.value,
            "symbol": snapshot.symbol,
            "market_snapshot": asdict(snapshot),
            "snapshot": {
                **asdict(snapshot),
                "order_flow": snapshot.order_flow,
            },
            "live_guardian_actions": live_guardian_actions,
            "selected_candidate": best_candidate.to_dict(),
            "all_strategy_candidates": [c.to_dict() for c in all_candidates],
            "risk_decision": risk_decision.to_dict(),
            "system1_laya": asdict(sys1_verdict) if sys1_verdict else None,
            "system2_fcc_review": sys2_review.to_dict() if sys2_review else None,
            "final_approved": final_approved,
            "final_lot": final_lot,
            "executed_ticket": executed_ticket,
            "shadow_ticket": executed_ticket if risk_decision.target_execution_venue == "SHADOW_PAPER" else 0,
            "live_execution": live_execution_result,
            "open_live_positions": account.open_positions,
            "open_shadow_positions": mtm_positions,
            "incubator_bar_res": incubator_bar_res,
        }
        if fallback_from:
            result["fallback_from"] = fallback_from

        first_rej = (risk_decision.rejected_reasons or [""])[0]
        bar_bucket = int(datetime.now(timezone.utc).timestamp() // 900)
        audit_sig = (
            snapshot.symbol,
            best_candidate.strategy_id,
            best_candidate.action,
            final_approved,
            risk_decision.target_execution_venue,
            first_rej,
            bar_bucket,
        )
        should_record_audit = True
        if not final_approved and risk_decision.target_execution_venue == "BLOCKED":
            if getattr(self, "_last_blocked_audit", {}).get(snapshot.symbol) == audit_sig:
                should_record_audit = False
            else:
                self._last_blocked_audit[snapshot.symbol] = audit_sig
        else:
            self._last_blocked_audit.pop(snapshot.symbol, None)

        if should_record_audit:
            self.ledger.record_audit_event(
                event_type="TRADING_CYCLE",
                symbol=snapshot.symbol,
                action=best_candidate.action,
                approved=final_approved,
                venue=risk_decision.target_execution_venue,
                payload={
                    "strategy_id": best_candidate.strategy_id,
                    "lot": final_lot,
                    "passed_gates": risk_decision.passed_gates,
                    "rejected_reasons": risk_decision.rejected_reasons,
                    "ai_stance": sys2_review.stance if sys2_review else "SKIPPED",
                    "debate_stance": (
                        sys2_review.debate_result.arbitrator_stance
                        if sys2_review and sys2_review.debate_result
                        else "NONE"
                    ),
                    "order_flow_sweeps": snapshot.order_flow.get("liquidity_sweeps", {}).get("detected", False),
                    "order_flow_fvg_count": len(snapshot.order_flow.get("fvg_imbalances", {}).get("unmitigated_fvgs", [])),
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
        raw_sym = str(payload.get("symbol", "")).strip()
        target_symbol = self.bridge.resolve_symbol(raw_sym) if raw_sym else self.bridge.resolve_symbol()
        snapshot = self.data_engine.build_snapshot(prefer_live=True, symbol=target_symbol)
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
            symbol=snapshot.symbol,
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
        initial_equity_usc: Optional[float] = None,
        cache_filename: str = "Exness-MT5Real25_2026.npz",
    ) -> BacktestReport:
        """Run realistic walk-forward & Monte Carlo backtest on real Exness M15 Gold bars."""
        df_m15 = self.bridge.fetch_bars(
            "M15",
            count=bars_count,
            prefer_live=prefer_live_mt5_bars,
            npz_filename=cache_filename,
        )
        eq = (
            float(initial_equity_usc)
            if initial_equity_usc is not None
            else self.config.shadow_initial_equity_usc
        )
        if initial_equity_usc is not None and eq > self.config.shadow_initial_equity_usc:
            self.backtester.config.risk.hard_max_risk_currency = max(
                self.config.risk.hard_max_risk_currency, eq * 0.02
            )
        return self.backtester.run_backtest(
            df_m15=df_m15,
            strategy_mode=strategy_mode,
            initial_equity_usc=eq,
        )

    def place_order(
        self,
        action: str,
        symbol: Optional[str] = None,
        volume: Optional[float] = None,
        price: float = 0.0,
        stop_loss: float = 0.0,
        take_profit: float = 0.0,
        comment: str = "AI trading",
        strategy_id: str = "manual_intervention",
    ) -> LiveOrderExecutionResult:
        """Place any order type: Market (BUY, SELL) or Pending (BUY_LIMIT, SELL_LIMIT, BUY_STOP, SELL_STOP)."""
        sym = self.bridge.resolve_symbol(symbol)
        action_upper = action.strip().upper()
        vol = float(volume or self.config.default_lot_size)
        is_pending = action_upper in ("BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP")

        if is_pending:
            return self.bridge.place_pending_order(
                action=action_upper,
                price=price,
                volume=vol,
                stop_loss=stop_loss,
                take_profit=take_profit,
                symbol=sym,
                comment=comment,
            )
        else:
            return self.bridge.place_market_order(
                action=action_upper,
                volume=vol,
                stop_loss=stop_loss,
                take_profit=take_profit,
                strategy_id=strategy_id,
                symbol=sym,
                comment=comment,
            )

    def cancel_pending_order(self, ticket: int, symbol: Optional[str] = None) -> Tuple[bool, int, str]:
        """Cancel an open pending order."""
        return self.bridge.cancel_pending_order(ticket=ticket, symbol=symbol)

    def modify_pending_order(
        self,
        ticket: int,
        new_price: float,
        new_sl: float = 0.0,
        new_tp: float = 0.0,
        symbol: Optional[str] = None,
    ) -> Tuple[bool, int, str]:
        """Modify open pending order price, stop-loss, and take-profit."""
        return self.bridge.modify_pending_order(
            ticket=ticket, new_price=new_price, new_sl=new_sl, new_tp=new_tp, symbol=symbol
        )

    def modify_position(
        self,
        ticket: int,
        new_sl: float,
        new_tp: float,
        symbol: Optional[str] = None,
    ) -> Tuple[bool, int, str]:
        """Modify open position stop-loss and take-profit."""
        return self.bridge.modify_position_sltp(
            ticket=ticket, new_sl=new_sl, new_tp=new_tp, symbol=symbol
        )

    def close_position(
        self,
        ticket: int,
        symbol: Optional[str] = None,
    ) -> Tuple[bool, int, str]:
        """Close an open position."""
        return self.bridge.close_system_position(ticket=ticket, symbol=symbol)

    def get_pending_orders(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Fetch all currently open pending orders from MT5."""
        return self.bridge.get_pending_orders(symbol=symbol)

    def get_tradable_symbols(self) -> List[str]:
        """Fetch all tradable symbols supported by this MT5 account."""
        return self.bridge.get_tradable_symbols()
