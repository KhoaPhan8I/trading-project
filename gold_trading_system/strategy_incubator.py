"""Strategy Incubator (`strategy_incubator.py`).

Provides safe shadow paper-trading for newly discovered alpha strategies:
1. SQLite WAL-backed isolated trade ledger to track real-time forward performance without risking real capital.
2. In-flight forward metrics computation: Out-of-sample win rate, profit factor, gross pnl, and drawdown.
3. Automated Lifecycle Graduation: Automatically promotes institutional-grade alphas to the portfolio
   or decommissions overfitted/decaying strategies based on hard statistical limits.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional, Union

from gold_trading_system.config import get_default_symbol_spec
from gold_trading_system.research_hunter import StrategyCandidate


@dataclass
class IncubatedTrade:
    """Normalized record of a forward shadow trade executed by an incubating strategy."""

    trade_id: str
    strategy_id: str
    direction: str  # BUY or SELL
    entry_price: float
    exit_price: float
    pnl_usd: float
    regime: str
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    duration_seconds: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PaperPosition:
    """Normalized active shadow/paper position held by an incubating strategy."""

    position_id: str
    strategy_id: str
    direction: str  # BUY or SELL
    entry_price: float
    entry_time: str
    stop_loss: float
    take_profit: float
    volume: float = 0.01
    regime: str = "ranging"
    symbol: str = "XAUUSDc"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class IncubationMetrics:
    """Aggregated statistical metrics of an incubated strategy candidate."""

    strategy_id: str
    trade_count: int
    winning_trades: int
    losing_trades: int
    win_rate: float
    total_pnl: float
    gross_profit: float
    gross_loss: float
    profit_factor: float
    max_drawdown_usd: float
    max_drawdown_pct: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def __getitem__(self, item: str) -> Any:
        return getattr(self, item)


class StrategyIncubator:
    """Manages continuous shadow testing, tracking, and promotion of alpha strategies."""

    def __init__(
        self,
        db_path: Optional[Union[str, Path]] = None,
        graduation_min_trades: int = 20,
        graduation_min_pf: float = 1.15,
        graduation_max_dd_pct: float = 15.0,
        max_allowable_loss_usd: float = -50.0,
    ):
        self.db_path = Path(db_path or (Path.cwd() / "data" / "incubator.sqlite"))
        self.graduation_min_trades = graduation_min_trades
        self.graduation_min_pf = graduation_min_pf
        self.graduation_max_dd_pct = graduation_max_dd_pct
        self.max_allowable_loss_usd = max_allowable_loss_usd
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS candidates (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    source_repo TEXT,
                    author TEXT,
                    hypothesis TEXT,
                    preferred_regimes TEXT,
                    parameters TEXT,
                    status TEXT,
                    created_at TEXT,
                    updated_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS incubated_trades (
                    trade_id TEXT PRIMARY KEY,
                    strategy_id TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL NOT NULL,
                    pnl_usd REAL NOT NULL,
                    regime TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    duration_seconds INTEGER DEFAULT 0,
                    FOREIGN KEY (strategy_id) REFERENCES candidates(id)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_trades_strategy_id
                ON incubated_trades(strategy_id)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS incubated_positions (
                    position_id TEXT PRIMARY KEY,
                    strategy_id TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    entry_time TEXT NOT NULL,
                    stop_loss REAL NOT NULL,
                    take_profit REAL NOT NULL,
                    volume REAL DEFAULT 0.01,
                    regime TEXT NOT NULL,
                    symbol TEXT DEFAULT 'XAUUSDc',
                    FOREIGN KEY (strategy_id) REFERENCES candidates(id)
                )
                """
            )
            # Migrate existing DBs that predate the symbol column
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(incubated_positions)").fetchall()
            }
            if "symbol" not in cols:
                conn.execute("ALTER TABLE incubated_positions ADD COLUMN symbol TEXT DEFAULT 'XAUUSDc'")
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_positions_strategy_id
                ON incubated_positions(strategy_id)
                """
            )

    def register_candidate(self, candidate: StrategyCandidate) -> None:
        """Enrolls a strategy candidate into the incubation registry."""
        now = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO candidates (
                    id, name, source_repo, author, hypothesis,
                    preferred_regimes, parameters, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    source_repo = excluded.source_repo,
                    author = excluded.author,
                    hypothesis = excluded.hypothesis,
                    preferred_regimes = excluded.preferred_regimes,
                    parameters = excluded.parameters,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    candidate.id,
                    candidate.name,
                    candidate.source_repo,
                    candidate.author,
                    candidate.hypothesis,
                    json.dumps(candidate.preferred_regimes),
                    json.dumps(candidate.parameters),
                    candidate.status,
                    candidate.created_at,
                    now,
                ),
            )

    def is_registered(self, candidate_id: str) -> bool:
        """Checks if a strategy candidate is enrolled."""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM candidates WHERE id = ?", (candidate_id,)
            ).fetchone()
            return row is not None

    def get_candidate(self, candidate_id: str) -> Optional[StrategyCandidate]:
        """Fetches strategy candidate details."""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM candidates WHERE id = ?", (candidate_id,)
            ).fetchone()
            if not row:
                return None
            return StrategyCandidate(
                id=row["id"],
                name=row["name"],
                source_repo=row["source_repo"],
                author=row["author"],
                hypothesis=row["hypothesis"],
                preferred_regimes=json.loads(row["preferred_regimes"]),
                parameters=json.loads(row["parameters"]),
                status=row["status"],
                created_at=row["created_at"],
            )

    def list_active_candidates(self) -> List[StrategyCandidate]:
        """Lists candidates currently in active incubation."""
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM candidates WHERE status IN ('DISCOVERED', 'INCUBATING')"
            ).fetchall()
            return [
                StrategyCandidate(
                    id=row["id"],
                    name=row["name"],
                    source_repo=row["source_repo"],
                    author=row["author"],
                    hypothesis=row["hypothesis"],
                    preferred_regimes=json.loads(row["preferred_regimes"]),
                    parameters=json.loads(row["parameters"]),
                    status=row["status"],
                    created_at=row["created_at"],
                )
                for row in rows
            ]

    # Alias for list_active_candidates
    get_active_candidates = list_active_candidates

    def list_graduated_candidates(self) -> List[StrategyCandidate]:
        """Lists candidates that successfully graduated into the institutional portfolio."""
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM candidates WHERE status = 'GRADUATED'"
            ).fetchall()
            return [
                StrategyCandidate(
                    id=row["id"],
                    name=row["name"],
                    source_repo=row["source_repo"],
                    author=row["author"],
                    hypothesis=row["hypothesis"],
                    preferred_regimes=json.loads(row["preferred_regimes"]),
                    parameters=json.loads(row["parameters"]),
                    status=row["status"],
                    created_at=row["created_at"],
                )
                for row in rows
            ]

    def record_trade(self, trade: IncubatedTrade) -> None:
        """Records an executed shadow trade into the SQLite ledger."""
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO incubated_trades (
                    trade_id, strategy_id, direction, entry_price, exit_price,
                    pnl_usd, regime, timestamp, duration_seconds
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade.trade_id,
                    trade.strategy_id,
                    trade.direction,
                    trade.entry_price,
                    trade.exit_price,
                    trade.pnl_usd,
                    trade.regime,
                    trade.timestamp,
                    trade.duration_seconds,
                ),
            )

    def get_candidate_trades(self, strategy_id: str) -> List[IncubatedTrade]:
        """Retrieves all trades executed by a candidate."""
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT trade_id, strategy_id, direction, entry_price, exit_price,
                       pnl_usd, regime, timestamp, duration_seconds
                FROM incubated_trades
                WHERE strategy_id = ?
                ORDER BY timestamp ASC
                """,
                (strategy_id,),
            ).fetchall()
            return [
                IncubatedTrade(
                    trade_id=row["trade_id"],
                    strategy_id=row["strategy_id"],
                    direction=row["direction"],
                    entry_price=float(row["entry_price"]),
                    exit_price=float(row["exit_price"]),
                    pnl_usd=float(row["pnl_usd"]),
                    regime=row["regime"],
                    timestamp=row["timestamp"],
                    duration_seconds=int(row["duration_seconds"]),
                )
                for row in rows
            ]

    def get_candidate_metrics(self, strategy_id: str) -> IncubationMetrics:
        """Computes statistical performance metrics across all incubated trades."""
        trades = self.get_candidate_trades(strategy_id)
        if not trades:
            return IncubationMetrics(
                strategy_id=strategy_id,
                trade_count=0,
                winning_trades=0,
                losing_trades=0,
                win_rate=0.0,
                total_pnl=0.0,
                gross_profit=0.0,
                gross_loss=0.0,
                profit_factor=0.0,
                max_drawdown_usd=0.0,
                max_drawdown_pct=0.0,
            )

        n_trades = len(trades)
        wins = [t.pnl_usd for t in trades if t.pnl_usd > 0.0]
        losses = [t.pnl_usd for t in trades if t.pnl_usd < 0.0]

        gross_profit = float(sum(wins))
        gross_loss = float(abs(sum(losses)))
        total_pnl = float(sum(t.pnl_usd for t in trades))
        win_rate = len(wins) / n_trades if n_trades > 0 else 0.0

        if gross_loss > 0.0:
            profit_factor = round(gross_profit / gross_loss, 4)
        else:
            profit_factor = 999.0 if gross_profit > 0 else 0.0

        # Calculate high water mark drawdown
        peak = 0.0
        running_equity = 0.0
        max_dd_usd = 0.0
        for t in trades:
            running_equity += t.pnl_usd
            if running_equity > peak:
                peak = running_equity
            dd = peak - running_equity
            if dd > max_dd_usd:
                max_dd_usd = dd

        # Relative drawdown percentage assuming starting baseline 1000.0 USD
        baseline = 1000.0
        max_dd_pct = round((max_dd_usd / baseline) * 100.0, 2)

        return IncubationMetrics(
            strategy_id=strategy_id,
            trade_count=n_trades,
            winning_trades=len(wins),
            losing_trades=len(losses),
            win_rate=round(win_rate, 4),
            total_pnl=round(total_pnl, 2),
            gross_profit=round(gross_profit, 2),
            gross_loss=round(gross_loss, 2),
            profit_factor=profit_factor,
            max_drawdown_usd=round(max_dd_usd, 2),
            max_drawdown_pct=max_dd_pct,
        )

    def evaluate_graduation(self, strategy_id: str) -> str:
        """Determines if a candidate graduates to live portfolio or is decommissioned."""
        metrics = self.get_candidate_metrics(strategy_id)

        # 1. Check decommissioning conditions
        if metrics.total_pnl <= self.max_allowable_loss_usd:
            self._update_candidate_status(strategy_id, "DECOMMISSIONED")
            return "DECOMMISSIONED"

        if metrics.max_drawdown_pct > 25.0:
            self._update_candidate_status(strategy_id, "DECOMMISSIONED")
            return "DECOMMISSIONED"

        # 2. Check graduation conditions
        if (
            metrics.trade_count >= self.graduation_min_trades
            and metrics.profit_factor >= self.graduation_min_pf
            and metrics.max_drawdown_pct <= self.graduation_max_dd_pct
        ):
            self._update_candidate_status(strategy_id, "GRADUATED")
            return "GRADUATED"

        return "INCUBATING"

    def _update_candidate_status(self, strategy_id: str, status: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE candidates SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, strategy_id),
            )

    def open_position(self, position: PaperPosition) -> None:
        """Opens and registers an active shadow paper position."""
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO incubated_positions (
                    position_id, strategy_id, direction, entry_price, entry_time,
                    stop_loss, take_profit, volume, regime, symbol
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    position.position_id,
                    position.strategy_id,
                    position.direction,
                    position.entry_price,
                    position.entry_time,
                    position.stop_loss,
                    position.take_profit,
                    position.volume,
                    position.regime,
                    position.symbol,
                ),
            )

    def get_open_positions(
        self, strategy_id: Optional[str] = None
    ) -> List[PaperPosition]:
        """Returns all currently open shadow positions, optionally filtered by strategy_id."""
        with self._get_connection() as conn:
            if strategy_id:
                rows = conn.execute(
                    "SELECT * FROM incubated_positions WHERE strategy_id = ? ORDER BY entry_time ASC",
                    (strategy_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM incubated_positions ORDER BY entry_time ASC"
                ).fetchall()

            return [
                PaperPosition(
                    position_id=row["position_id"],
                    strategy_id=row["strategy_id"],
                    direction=row["direction"],
                    entry_price=float(row["entry_price"]),
                    entry_time=row["entry_time"],
                    stop_loss=float(row["stop_loss"]),
                    take_profit=float(row["take_profit"]),
                    volume=float(row["volume"]),
                    regime=row["regime"],
                    symbol=str(row["symbol"] if "symbol" in row.keys() and row["symbol"] else "XAUUSDc"),
                )
                for row in rows
            ]

    def close_position(
        self,
        position_id: str,
        exit_price: float,
        exit_time: str,
        reason: str = "TP",
        symbol: Optional[str] = None,
    ) -> Optional[IncubatedTrade]:
        """Closes an open paper position, records trade metrics, and evaluates graduation."""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM incubated_positions WHERE position_id = ?",
                (position_id,),
            ).fetchone()
            if not row:
                return None

            direction = row["direction"]
            entry_price = float(row["entry_price"])
            volume = float(row["volume"])
            strategy_id = row["strategy_id"]
            regime = row["regime"]
            eff_symbol = (
                symbol
                or (row["symbol"] if "symbol" in row.keys() and row["symbol"] else None)
                or "XAUUSDc"
            )
            spec = get_default_symbol_spec(eff_symbol)
            val_per_dollar_per_lot = float(spec.value_per_dollar_move_per_lot)

            if direction == "BUY":
                pnl = (exit_price - entry_price) * val_per_dollar_per_lot * volume
            else:
                pnl = (entry_price - exit_price) * val_per_dollar_per_lot * volume
            pnl_usd = round(pnl, 2)

            conn.execute(
                "DELETE FROM incubated_positions WHERE position_id = ?",
                (position_id,),
            )

        trade = IncubatedTrade(
            trade_id=position_id,
            strategy_id=strategy_id,
            direction=direction,
            entry_price=entry_price,
            exit_price=exit_price,
            pnl_usd=pnl_usd,
            regime=regime,
            timestamp=exit_time,
        )
        self.record_trade(trade)
        self.evaluate_graduation(strategy_id)
        return trade

    def evaluate_signal(
        self,
        candidate: StrategyCandidate,
        bar: Any,
        indicators: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Evaluates forward strategy signals against streaming bar & indicator data."""
        ind = indicators or {}
        bar_close = float(self._extract_bar_val(bar, "close", 0.0))

        # 1. VWAP / RSI Mean Reversion Fader
        if any(k in candidate.id.lower() for k in ("vwap", "fader", "rsi", "reversion")):
            rsi = ind.get("rsi")
            vwap = ind.get("vwap")
            stdev = ind.get("vwap_stdev", 2.0)
            oversold = float(candidate.parameters.get("rsi_oversold", 25.0))
            overbought = float(candidate.parameters.get("rsi_overbought", 75.0))

            if rsi is not None and rsi <= oversold:
                return {"action": "BUY", "sl_dist": 10.0, "tp_dist": 15.0}
            elif rsi is not None and rsi >= overbought:
                return {"action": "SELL", "sl_dist": 10.0, "tp_dist": 15.0}
            elif vwap is not None and bar_close <= (vwap - 2.0 * stdev):
                return {"action": "BUY", "sl_dist": 10.0, "tp_dist": 15.0}
            elif vwap is not None and bar_close >= (vwap + 2.0 * stdev):
                return {"action": "SELL", "sl_dist": 10.0, "tp_dist": 15.0}

        # 2. Asian / Liquidity Range Breakout
        if "breakout" in candidate.id.lower() or "asian" in candidate.id.lower():
            asian_high = ind.get("asian_high")
            asian_low = ind.get("asian_low")
            if asian_high is not None and bar_close > asian_high:
                return {"action": "BUY", "sl_dist": 12.0, "tp_dist": 20.0}
            elif asian_low is not None and bar_close < asian_low:
                return {"action": "SELL", "sl_dist": 12.0, "tp_dist": 20.0}

        # 3. Trend Pullback Continuation
        if "trend" in candidate.id.lower() or "pullback" in candidate.id.lower():
            ema_fast = ind.get("fast_ema") or ind.get("ema50") or ind.get("ema_fast")
            ema_slow = ind.get("slow_ema") or ind.get("ema200") or ind.get("ema_slow")
            bar_low = float(self._extract_bar_val(bar, "low", bar_close))
            bar_high = float(self._extract_bar_val(bar, "high", bar_close))
            if ema_fast is not None and ema_slow is not None:
                if ema_fast > ema_slow and bar_low <= ema_fast and bar_close > ema_fast:
                    return {"action": "BUY", "sl_dist": 12.0, "tp_dist": 24.0}
                elif ema_fast < ema_slow and bar_high >= ema_fast and bar_close < ema_fast:
                    return {"action": "SELL", "sl_dist": 12.0, "tp_dist": 24.0}

        # 4. Explicit signal in indicators
        if "signal" in ind:
            sig = ind["signal"]
            if isinstance(sig, dict):
                return sig
            if isinstance(sig, str) and sig.upper() in ("BUY", "SELL"):
                return {"action": sig.upper(), "sl_dist": 10.0, "tp_dist": 15.0}

        return None

    @staticmethod
    def _extract_bar_val(bar: Any, key: str, default: Any = None) -> Any:
        if isinstance(bar, dict):
            return bar.get(key, default)
        return getattr(bar, key, default)

    def process_bar(
        self,
        bar: Any,
        indicators: Optional[Dict[str, Any]] = None,
        regime: str = "ranging",
    ) -> Dict[str, Any]:
        """Processes a streaming bar across active positions (SL/TP check) and active candidates (signal evaluation)."""
        bar_time = self._extract_bar_val(bar, "time", datetime.now(timezone.utc).isoformat())
        bar_close = float(self._extract_bar_val(bar, "close", 0.0))
        bar_high = float(self._extract_bar_val(bar, "high", bar_close))
        bar_low = float(self._extract_bar_val(bar, "low", bar_close))
        bar_symbol = str(self._extract_bar_val(bar, "symbol", "XAUUSDc") or "XAUUSDc")

        closed_trades: List[IncubatedTrade] = []
        opened_positions: List[PaperPosition] = []

        # 1. Check SL / TP for all open shadow positions matching this bar's symbol
        current_positions = self.get_open_positions()
        for pos in current_positions:
            if pos.symbol.upper() != bar_symbol.upper():
                continue
            if pos.direction == "BUY":
                if bar_low <= pos.stop_loss:
                    tr = self.close_position(pos.position_id, pos.stop_loss, str(bar_time), reason="SL", symbol=pos.symbol)
                    if tr:
                        closed_trades.append(tr)
                elif bar_high >= pos.take_profit:
                    tr = self.close_position(pos.position_id, pos.take_profit, str(bar_time), reason="TP", symbol=pos.symbol)
                    if tr:
                        closed_trades.append(tr)
            elif pos.direction == "SELL":
                if bar_high >= pos.stop_loss:
                    tr = self.close_position(pos.position_id, pos.stop_loss, str(bar_time), reason="SL", symbol=pos.symbol)
                    if tr:
                        closed_trades.append(tr)
                elif bar_low <= pos.take_profit:
                    tr = self.close_position(pos.position_id, pos.take_profit, str(bar_time), reason="TP", symbol=pos.symbol)
                    if tr:
                        closed_trades.append(tr)

        # 2. Check signal entries for incubating candidates with no active position
        active_positions = self.get_open_positions()
        busy_strategies = {p.strategy_id for p in active_positions}

        active_candidates = self.list_active_candidates()
        for cand in active_candidates:
            if cand.id in busy_strategies:
                continue
            if cand.preferred_regimes and regime not in cand.preferred_regimes and "all" not in cand.preferred_regimes:
                continue

            sig = self.evaluate_signal(cand, bar, indicators)
            if sig and sig.get("action") in ("BUY", "SELL"):
                action = sig["action"]
                entry_price = bar_close
                sl_dist = float(sig.get("sl_dist", 10.0))
                tp_dist = float(sig.get("tp_dist", 15.0))
                sl = entry_price - sl_dist if action == "BUY" else entry_price + sl_dist
                tp = entry_price + tp_dist if action == "BUY" else entry_price - tp_dist

                pos_id = f"POS_{cand.id}_{int(datetime.now(timezone.utc).timestamp()*1000)}"
                pos = PaperPosition(
                    position_id=pos_id,
                    strategy_id=cand.id,
                    direction=action,
                    entry_price=entry_price,
                    entry_time=str(bar_time),
                    stop_loss=sl,
                    take_profit=tp,
                    volume=0.01,
                    regime=regime,
                    symbol=bar_symbol,
                )
                self.open_position(pos)
                opened_positions.append(pos)
                busy_strategies.add(cand.id)

        return {
            "processed": True,
            "timestamp": str(bar_time),
            "closed_trades_count": len(closed_trades),
            "opened_positions_count": len(opened_positions),
            "closed_trades": [t.to_dict() for t in closed_trades],
            "opened_positions": [p.to_dict() for p in opened_positions],
        }
