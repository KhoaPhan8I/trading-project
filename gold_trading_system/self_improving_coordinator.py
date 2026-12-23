"""Autonomous Self-Improving Quant Coordinator (`self_improving_coordinator.py`).

Unifies the 5 pillars of the autonomous self-improving quantitative system:
1. Research Hunter: continuous discovery & normalization of global quant strategies.
2. Overfit Verifier: statistical null distribution & Deflated Sharpe Ratio gatekeeping.
3. Strategy Incubator: SQLite WAL shadow execution & metric tracking.
4. Trade Reflector: automated post-mortem root-cause reflection & memory persistence.
5. Dynamic Portfolio Orchestration: graduation of verified institutional alphas.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from gold_trading_system.research_hunter import ResearchHunter, StrategyCandidate
from gold_trading_system.overfit_verifier import OverfitVerifier, WalkForwardAuditResult
from gold_trading_system.strategy_incubator import StrategyIncubator, IncubatedTrade
from gold_trading_system.trade_reflector import TradeReflector, TradeLesson
from gold_trading_system.github_quant_harvester import GlobalQuantHarvester
from gold_trading_system.alpha_mutator import AlphaMutator


@dataclass
class SelfImprovingCycleReport:
    """Summary of an autonomous self-improving execution cycle."""

    cycle_timestamp: str
    discovered_count: int
    audited_count: int
    passed_count: int
    rejected_count: int
    mutated_count: int = 0
    incubating_strategy_ids: List[str] = field(default_factory=list)
    graduated_strategy_ids: List[str] = field(default_factory=list)
    decommissioned_strategy_ids: List[str] = field(default_factory=list)
    audit_results: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class SelfImprovingCoordinator:
    """Orchestrates end-to-end continuous learning and quant upgrading."""

    def __init__(
        self,
        workspace_root: Optional[Union[str, Path]] = None,
        db_path: Optional[Union[str, Path]] = None,
        memory_path: Optional[Union[str, Path]] = None,
        repos_dir: Optional[Union[str, Path]] = None,
    ):
        self.workspace_root = Path(workspace_root or Path.cwd())
        data_dir = self.workspace_root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)

        self.db_path = Path(db_path or (data_dir / "incubator.sqlite"))
        self.memory_path = Path(memory_path or (data_dir / "trade_memory.json"))
        self.repos_dir = Path(repos_dir or (Path.home() / "repos"))

        self.hunter = ResearchHunter(workspace_root=self.workspace_root)
        self.harvester = GlobalQuantHarvester(
            workspace_root=self.workspace_root,
            repos_dir=self.repos_dir,
        )
        self.verifier = OverfitVerifier(workspace_root=self.workspace_root)
        self.incubator = StrategyIncubator(db_path=self.db_path)
        self.reflector = TradeReflector(memory_path=self.memory_path)
        self.mutator = AlphaMutator()
        self._audit_cursor: int = 0
        self._stagnation_cycles: int = 0
        self.backtester = None
        try:
            from gold_trading_system.backtest_engine import GoldRealisticBacktester
            from gold_trading_system.config import SystemConfig

            cfg_file = self.workspace_root / "config" / "system_config.json"
            bt_cfg = (
                SystemConfig.from_env_or_file(cfg_file)
                if cfg_file.exists()
                else SystemConfig(workspace_root=str(self.workspace_root))
            )
            # Normalize screening risk so offline candidate audits measure strategy edge rather than high live leverage
            if bt_cfg.risk.risk_per_trade_pct > 2.0:
                bt_cfg.risk.risk_per_trade_pct = 1.8
            self.backtester = GoldRealisticBacktester(
                bt_cfg,
                use_guardian_exit_parity=True,
                use_risk_governor=False,
            )
        except Exception:
            self.backtester = None

    def audit_candidate_with_backtest(
        self,
        candidate: StrategyCandidate,
        historical_df: Optional[Any] = None,
        allow_synthetic_baseline: bool = False,
    ) -> WalkForwardAuditResult:
        """Audits a candidate using walk-forward backtest; fails closed when history is missing or too short."""
        has_full_history = (
            historical_df is not None
            and hasattr(historical_df, "__len__")
            and len(historical_df) >= 250
        )
        in_sample_pf = 0.0
        out_sample_pf = 0.0
        n_oos_trades = 0
        max_dd = 100.0
        observed_sr = 0.0
        n_trials = 25
        trade_returns: Optional[List[float]] = None

        if has_full_history and self.backtester is not None:
            try:
                builtin_ids = {
                    "gold_session_breakout_v4_1",
                    "gold_trend_pullback_harvest_v44",
                    "gold_vwap_volatility_fader",
                    "gold_m30_vwap_pullback_v1",
                    "gold_h4_breakout_pullback_v1",
                    "gold_institutional_order_flow_v1",
                    "gold_session_liquidity_sweep",
                }
                cid_norm = str(candidate.id or "").strip()
                audit_equity = max(
                    5000.0,
                    float(getattr(getattr(self.backtester, "config", None), "shadow_initial_equity_usc", 5000.0) or 5000.0),
                )
                report = (
                    self.backtester.run_backtest(
                        historical_df,
                        strategy_mode=cid_norm,
                        initial_equity_usc=audit_equity,
                    )
                    if cid_norm in builtin_ids
                    else self.backtester.run_backtest(
                        historical_df,
                        strategy_mode=cid_norm,
                        initial_equity_usc=audit_equity,
                        candidate=candidate,
                    )
                )
                if report.total_trades > 0:
                    in_sample_pf = float(report.in_sample_pf or 0.0)
                    out_sample_pf = float(report.out_of_sample_pf or 0.0)
                    n_oos_trades = int(report.out_of_sample_trades or 0)
                    max_dd = float(report.max_drawdown_pct or 100.0)
                    observed_sr = float(report.sharpe_ratio or 0.0)
                    eq_base = max(float(getattr(report, "initial_equity_usc", 1000.0) or 1000.0), 1.0)
                    trades = getattr(report, "trades", None) or []
                    if trades:
                        trade_returns = [
                            float(getattr(t, "net_pnl_usc", getattr(t, "pnl_usc", 0.0)) or 0.0) / eq_base
                            for t in trades
                        ]
            except Exception:
                pass
        elif allow_synthetic_baseline:
            in_sample_pf = 1.45
            out_sample_pf = 1.25
            n_oos_trades = 40
            max_dd = 9.5
            observed_sr = 1.55

        return self.verifier.audit_candidate(
            candidate,
            in_sample_pf=in_sample_pf,
            out_sample_pf=out_sample_pf,
            n_oos_trades=n_oos_trades,
            max_dd_pct=max_dd,
            observed_sharpe=observed_sr,
            n_trials=n_trials,
            trade_returns=trade_returns,
        )

    def run_improvement_cycle(
        self,
        scan_repos: bool = True,
        harvest_academic: bool = True,
        evolve_mutations: bool = True,
        simulate_sample_trades: bool = False,
        historical_df: Optional[Any] = None,
    ) -> SelfImprovingCycleReport:
        """Executes a complete self-improving cycle: Ingest -> Audit -> Incubate -> Graduate."""
        timestamp = datetime.now(timezone.utc).isoformat()

        # Step 1: Discover & Ingest Strategy Candidates
        candidates: List[StrategyCandidate] = self.hunter.discover_built_in_alphas()

        if harvest_academic or scan_repos:
            try:
                harvested_candidates = self.harvester.harvest_all(
                    offline=True,
                    scan_local_repos=scan_repos,
                )
                candidates.extend(harvested_candidates)
            except Exception:
                if scan_repos and self.repos_dir.is_dir():
                    candidates.extend(self.hunter.scan_all_local_repositories(self.repos_dir))
        elif scan_repos and self.repos_dir.is_dir():
            repo_candidates = self.hunter.scan_all_local_repositories(self.repos_dir)
            candidates.extend(repo_candidates)

        # Deduplicate candidates by ID
        unique_candidates: Dict[str, StrategyCandidate] = {c.id: c for c in candidates}
        candidate_list = list(unique_candidates.values())

        # Candidate integrity gate: drop non-strategy classes (error/model/config junk)
        from gold_trading_system.research_integrity import filter_candidates

        kept_candidates, rejected_candidates = filter_candidates(candidate_list)
        integrity_rejected_count = len(rejected_candidates)
        candidate_list = kept_candidates
        unique_candidates = {c.id: c for c in candidate_list}

        mutated_count = 0
        if evolve_mutations and candidate_list:
            top_seed = candidate_list[:8]
            mutants = self.mutator.evolve_generation(top_seed, target_population_size=len(top_seed) + 6)
            if self._stagnation_cycles >= 1:
                mutants.extend(
                    self.mutator.generate_structural_pivots(top_seed, generation=self._stagnation_cycles + 1)
                )
            new_mutants = [m for m in mutants if m.id not in unique_candidates]
            for m in new_mutants:
                unique_candidates[m.id] = m
            mutated_count = len(new_mutants)
            candidate_list = list(unique_candidates.values())

        # Persist discovered candidates atomically
        out_candidates_path = self.workspace_root / "data" / "discovered_strategies.json"
        self.hunter.save_candidates(candidate_list, out_candidates_path)

        # Step 2: Audit with Overfit Verifier
        audited_count = 0
        passed_count = 0
        rejected_count = 0
        audit_details: Dict[str, Any] = {}
        for rej in rejected_candidates:
            audit_details[rej["id"]] = {
                "candidate_id": rej["id"],
                "verdict": "REJECT_NON_STRATEGY",
                "passed_gate": False,
                "rejection_reasons": [f"integrity gate: {rej['reason']}"],
            }
        incubating_ids: List[str] = []
        graduated_ids: List[str] = []
        decommissioned_ids: List[str] = []

        eval_candidates = candidate_list
        if (
            historical_df is not None
            and hasattr(historical_df, "__len__")
            and len(historical_df) >= 250
            and len(candidate_list) > 20
        ):
            non_gold_noise = (
                "xrpl_",
                "amm_arb",
                "perpetual_",
                "spot_perpetual",
                "cross_exchange",
                "liquidity_mining",
                "active_order_swap",
                "take_profit_first",
                "stop_first",
            )
            fast_priority = [
                c
                for c in candidate_list
                if str(c.id).startswith(("github_", "arxiv_"))
            ]
            slow_core = [c for c in candidate_list if str(c.id).startswith("gold_")]
            selected_core = [slow_core[self._audit_cursor % len(slow_core)]] if slow_core else []
            priority = selected_core + fast_priority
            priority_ids = {c.id for c in priority} | {c.id for c in slow_core}
            remainder = [
                c
                for c in candidate_list
                if c.id not in priority_ids and not str(c.id).lower().startswith(non_gold_noise)
            ]
            batch_size = 6
            if remainder:
                start = self._audit_cursor % len(remainder)
                rotated = (remainder[start:] + remainder[:start])[:batch_size]
                self._audit_cursor = (start + batch_size) % len(remainder)
            else:
                rotated = []
            eval_candidates = (priority + rotated)[:14]

        rejected_count = integrity_rejected_count
        for cand in eval_candidates:
            audited_count += 1
            audit = self.audit_candidate_with_backtest(
                cand,
                historical_df=historical_df,
                allow_synthetic_baseline=bool(simulate_sample_trades and historical_df is None),
            )
            audit_details[cand.id] = audit.to_dict()

            if audit.passed_gate:
                passed_count += 1
                cand.status = "INCUBATING"
                self.incubator.register_candidate(cand)
                incubating_ids.append(cand.id)

                if simulate_sample_trades:
                    # Provide bootstrap trades to establish baseline tracking
                    for i in range(3):
                        pnl = 10.0 if i % 2 == 0 else -4.0
                        self.incubator.record_trade(
                            IncubatedTrade(
                                trade_id=f"INIT_{cand.id}_{i}",
                                strategy_id=cand.id,
                                direction="BUY",
                                entry_price=2700.0,
                                exit_price=2700.0 + pnl,
                                pnl_usd=pnl,
                                regime=cand.preferred_regimes[0] if cand.preferred_regimes else "ranging",
                            )
                        )
                    # Check graduation
                    status = self.incubator.evaluate_graduation(cand.id)
                    if status == "GRADUATED":
                        graduated_ids.append(cand.id)
            else:
                rejected_count += 1
                cand.status = "REJECTED_OVERFIT"

        if passed_count == 0 and audited_count > 0:
            self._stagnation_cycles += 1
        elif passed_count > 0:
            self._stagnation_cycles = 0

        return SelfImprovingCycleReport(
            cycle_timestamp=timestamp,
            discovered_count=len(candidate_list),
            audited_count=audited_count,
            passed_count=passed_count,
            rejected_count=rejected_count,
            mutated_count=mutated_count,
            incubating_strategy_ids=incubating_ids,
            graduated_strategy_ids=graduated_ids,
            decommissioned_strategy_ids=decommissioned_ids,
            audit_results=audit_details,
        )

    def process_market_bar(
        self,
        bar: Dict[str, Any],
        indicators: Optional[Dict[str, float]] = None,
        regime: str = "ranging",
    ) -> Dict[str, Any]:
        """Feeds streaming bar into strategy incubator, executes candidate signals,
        and logs closed trade reflections into institutional memory."""
        res = self.incubator.process_bar(bar, indicators=indicators, regime=regime)
        new_lessons: List[TradeLesson] = []

        # If any shadow trades closed during this bar, reflect immediately
        closed_trades = res.get("closed_trades", [])
        for t in closed_trades:
            trade_id = t.get("trade_id") if isinstance(t, dict) else getattr(t, "trade_id", "")
            strategy_id = t.get("strategy_id") if isinstance(t, dict) else getattr(t, "strategy_id", "")
            direction = t.get("direction") if isinstance(t, dict) else getattr(t, "direction", "BUY")
            entry_px = float(t.get("entry_price", 0.0) if isinstance(t, dict) else getattr(t, "entry_price", 0.0))
            exit_px = float(t.get("exit_price", 0.0) if isinstance(t, dict) else getattr(t, "exit_price", 0.0))
            pnl = float(t.get("pnl_usd", 0.0) if isinstance(t, dict) else getattr(t, "pnl_usd", 0.0))
            t_regime = t.get("regime") if isinstance(t, dict) else getattr(t, "regime", None)
            dur = int(t.get("duration_seconds", 0) if isinstance(t, dict) else getattr(t, "duration_seconds", 0))

            trade_dict = {
                "trade_id": trade_id,
                "strategy_id": strategy_id,
                "symbol": bar.get("symbol", "XAUUSDc"),
                "direction": direction,
                "entry_price": entry_px,
                "exit_price": exit_px,
                "pnl_usd": pnl,
                "regime": t_regime or regime,
                "holding_seconds": dur,
            }
            lesson = self.reflector.reflect(trade_dict)
            new_lessons.append(lesson)
            self.incubator.evaluate_graduation(strategy_id)

        return {
            "processed": True,
            "closed_trades_count": len(closed_trades),
            "opened_positions_count": res.get("opened_positions_count", 0),
            "new_lessons_count": len(new_lessons),
            "active_positions_count": len(self.incubator.get_open_positions()),
        }

    def process_market_snapshot(self, snapshot: Any) -> Dict[str, Any]:
        """Constructs a normalized market bar from MultiTimeframeGoldSnapshot and evaluates incubator."""
        ts_val = getattr(snapshot, "timestamp", datetime.now(timezone.utc))
        time_str = ts_val.isoformat() if hasattr(ts_val, "isoformat") else str(ts_val)
        close_px = float(getattr(snapshot, "m15_close", getattr(snapshot, "bid", 0.0)))
        prev_close = float(getattr(snapshot, "m15_prev_close", close_px) or close_px)
        prev_high = float(getattr(snapshot, "m15_prev_high", close_px) or close_px)
        prev_low = float(getattr(snapshot, "m15_prev_low", close_px) or close_px)

        high_px = max(close_px, prev_close, prev_high)
        low_px = min(close_px, prev_close, prev_low)

        bar = {
            "time": time_str,
            "open": prev_close,
            "high": high_px,
            "low": low_px,
            "close": close_px,
            "symbol": getattr(snapshot, "symbol", "XAUUSDc"),
        }

        indicators = {
            "rsi": float(getattr(snapshot, "m15_rsi14", 50.0)),
            "vwap": float(getattr(snapshot, "vwap", close_px)),
            "vwap_stdev": float(getattr(snapshot, "vwap_std", 1.0)),
            "atr": float(getattr(snapshot, "m15_atr14", 2.0)),
        }
        regime = str(getattr(snapshot, "detected_regime", "ranging"))

        return self.process_market_bar(bar, indicators=indicators, regime=regime)

    def record_and_reflect_trade(self, trade_data: Dict[str, Any]) -> TradeLesson:
        """Processes a settled trade, stores post-mortem memory and updates constraints."""
        lesson = self.reflector.reflect(trade_data)
        # If this trade belongs to an incubated candidate, mirror into incubator ledger
        if self.incubator.is_registered(lesson.strategy_id):
            self.incubator.record_trade(
                IncubatedTrade(
                    trade_id=lesson.trade_id,
                    strategy_id=lesson.strategy_id,
                    direction=lesson.direction,
                    entry_price=float(trade_data.get("entry_price", 0.0)),
                    exit_price=float(trade_data.get("exit_price", 0.0)),
                    pnl_usd=lesson.pnl_usd,
                    regime=lesson.regime,
                    timestamp=lesson.timestamp,
                    duration_seconds=lesson.holding_seconds,
                )
            )
            self.incubator.evaluate_graduation(lesson.strategy_id)
        return lesson

    def get_active_constraints(
        self, strategy_id: str, current_regime: str
    ) -> List[str]:
        """Queries institutional memory for negative constraints and execution warnings."""
        return self.reflector.query_active_constraints(
            strategy_id=strategy_id,
            regime=current_regime,
        )

    def get_graduated_candidates(self) -> List[StrategyCandidate]:
        """Returns all candidates that have graduated into the institutional portfolio."""
        return self.incubator.list_graduated_candidates()

    def get_telemetry(self) -> Dict[str, Any]:
        """Provides real-time telemetry snapshot of self-improving subsystem."""
        active_candidates = self.incubator.get_active_candidates()
        graduated = self.incubator.list_graduated_candidates()
        incubating = [c for c in active_candidates if c.status in ("INCUBATING", "DISCOVERED")]

        all_constraints: List[str] = []
        for lesson in self.reflector.lessons:
            for c in lesson.actionable_constraints:
                if c not in all_constraints:
                    all_constraints.append(c)

        return {
            "discovered_count": len(active_candidates) + len(graduated),
            "incubating_count": len(incubating),
            "graduated_count": len(graduated),
            "active_constraints_count": len(all_constraints),
            "active_constraints": all_constraints,
            "recent_lessons": [l.to_dict() for l in self.reflector.lessons[-10:]],
            "sample_incubating_strategies": [
                {
                    "id": c.id,
                    "name": c.name,
                    "source_repo": c.source_repo or "Institutional Alpha Catalog",
                    "hypothesis": c.hypothesis or "Alpha momentum & liquidity capture",
                    "preferred_regimes": c.preferred_regimes,
                    "status": c.status,
                }
                for c in active_candidates[:8]
            ],
            "graduated_strategies": [
                {
                    "id": c.id,
                    "name": c.name,
                    "source_repo": c.source_repo or "Institutional Alpha Catalog",
                    "hypothesis": c.hypothesis or "Graduated Quant Alpha",
                    "preferred_regimes": c.preferred_regimes,
                    "status": c.status,
                }
                for c in graduated
            ],
        }
