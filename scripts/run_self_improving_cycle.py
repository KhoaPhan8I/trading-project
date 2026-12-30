"""CLI runner for Autonomous Self-Improving Quant Cycle (`run_self_improving_cycle.py`).

Usage:
    python scripts/run_self_improving_cycle.py [--scan-repos] [--simulate-sample-trades] [--json-out PATH]
"""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
import sys

# Ensure root workspace is on python path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gold_trading_system.self_improving_coordinator import SelfImprovingCoordinator

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("SelfImprovingRunner")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run Autonomous Self-Improving Quant Cycle."
    )
    parser.add_argument(
        "--scan-repos",
        action="store_true",
        default=False,
        help="Scan centralized ~/repos directory for strategy discovery.",
    )
    parser.add_argument(
        "--simulate-sample-trades",
        action="store_true",
        default=False,
        help="Inject sample shadow trades for incubator bootstrap tracking.",
    )
    parser.add_argument(
        "--json-out",
        type=str,
        default="",
        help="Optional path to export JSON cycle report.",
    )
    args = parser.parse_args()

    workspace_root = Path(__file__).resolve().parent.parent
    logger.info("Initializing Autonomous Self-Improving Coordinator...")
    coordinator = SelfImprovingCoordinator(workspace_root=workspace_root)

    logger.info(
        "Executing improvement cycle (scan_repos=%s, simulate_sample_trades=%s)...",
        args.scan_repos,
        args.simulate_sample_trades,
    )
    report = coordinator.run_improvement_cycle(
        scan_repos=args.scan_repos,
        simulate_sample_trades=args.simulate_sample_trades,
    )

    print("\n" + "=" * 70)
    print("      AUTONOMOUS SELF-IMPROVING QUANT CYCLE REPORT")
    print("=" * 70)
    print(f"Timestamp:       {report.cycle_timestamp}")
    print(f"Discovered:      {report.discovered_count} strategies")
    print(f"Audited:         {report.audited_count} strategies")
    print(f"Passed Gates:    {report.passed_count}")
    print(f"Rejected:        {report.rejected_count}")
    print(f"Incubating IDs:  {', '.join(report.incubating_strategy_ids)}")
    print(f"Graduated IDs:   {', '.join(report.graduated_strategy_ids) if report.graduated_strategy_ids else 'None yet'}")
    print("=" * 70)

    # Print active memory lessons
    lessons = coordinator.reflector.lessons
    print(f"\nActive Memory Lessons: {len(lessons)} registered")
    for lesson in lessons[-5:]:
        print(f" - [{lesson.strategy_id}] Outcome: {lesson.outcome} | Regime: {lesson.regime} | PnL: ${lesson.pnl_usd:.2f}")
        for c in lesson.actionable_constraints:
            print(f"     * Constraint: {c}")

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
        logger.info("Saved cycle report to %s", out_path)


if __name__ == "__main__":
    main()
