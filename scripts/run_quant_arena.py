#!/usr/bin/env python3
"""CLI Runner for Quantitative Strategy & Signal Tournament Engine (`run_quant_arena.py`).

Usage:
    python scripts/run_quant_arena.py --agents 16 --symbol XAUUSDc
    python scripts/run_quant_arena.py --agents 8 --verbose
    python scripts/run_quant_arena.py --agents 32 --seed 777 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Add workspace root to sys.path
workspace_root = Path(__file__).resolve().parent.parent
if str(workspace_root) not in sys.path:
    sys.path.insert(0, str(workspace_root))

from gold_trading_system.quant_arena import (
    QuantArenaTournament,
    calculate_bracket_progression,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run an adversarial single-elimination tournament bracket to evolve and red-team quantitative trading strategies."
    )
    parser.add_argument(
        "--agents",
        "-n",
        type=int,
        default=16,
        help="Number of competing agents (default 16 for quick run, 32 or 100 for deep search).",
    )
    parser.add_argument(
        "--symbol",
        "-s",
        type=str,
        default="XAUUSDc",
        help="Target trading symbol (default: XAUUSDc).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Deterministic random seed for card dealing and bracket pairings.",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Print detailed match attacks, defenses, and judge rubrics.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output raw JSON results for downstream integration.",
    )

    args = parser.parse_args()

    if args.agents < 2:
        print("Error: Minimum 2 agents required for a tournament bracket.", file=sys.stderr)
        return 1

    tournament = QuantArenaTournament(seed=args.seed)
    progression = calculate_bracket_progression(args.agents)

    if not args.json:
        print("=" * 74)
        print(f"  QUANT ARENA: ADVERSARIAL STRATEGY TOURNAMENT ({args.symbol})")
        print("=" * 74)
        print(f"Run ID      : {tournament.run_id}")
        print(f"Seed        : {tournament.seed}")
        print(f"Competitors : {args.agents}")
        print(f"Progression : {' -> '.join(str(x) for x in progression)}")
        print("-" * 74)

    result = tournament.run_tournament(agents_count=args.agents, symbol=args.symbol)

    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
        return 0

    # Human-readable tournament breakdown
    rounds_map = {}
    for m in result.match_history:
        r_num = m.get("round", 1)
        rounds_map.setdefault(r_num, []).append(m)

    for r_num, matches in sorted(rounds_map.items()):
        print(f"\n[ROUND {r_num}] (Survivors: {len(matches)} matches)")
        for m in matches:
            if m.get("match") == "BYE":
                print(f"  - Match BYE: {m.get('candidate')} advances by bye")
            else:
                w = m.get("winner")
                reason = m.get("reason")
                cand_a = m.get("candidate_a")
                cand_b = m.get("candidate_b")
                print(f"  - Match {m.get('match')}: {cand_a} vs {cand_b}")
                print(f"    Winner: {w} ({reason})")
                if args.verbose:
                    print(f"    Score A: {m.get('score_a', {}).get('weighted_total')} | Score B: {m.get('score_b', {}).get('weighted_total')}")
                    print(f"    Attacks A: {m.get('attacks_a_count')} | Attacks B: {m.get('attacks_b_count')}")

    # Crowned Champion
    champ = result.champion
    print("\n" + "=" * 74)
    print(f"  CROWNED CHAMPION: {champ.name}")
    print("=" * 74)
    print(f"Strategy Card     : {champ.card.name}")
    print(f"Target Regime     : {champ.target_regime}")
    print(f"Expected R:R      : {champ.expected_rr_ratio:.2f}")
    print(f"Attacks Survived  : {len(champ.attacks_received)}")
    print(f"Revisions Made    : {len(champ.revisions)}")
    print(f"\nEntry Rules:")
    for rule in champ.entry_rules:
        print(f"  * {rule}")
    print(f"\nStop Loss Logic:")
    print(f"  * {champ.stop_loss_logic}")
    print(f"\nTake Profit Logic:")
    print(f"  * {champ.take_profit_logic}")
    print(f"\nRisk Governance Rules:")
    for rule in champ.risk_governance_rules:
        print(f"  * {rule}")
    if champ.revisions:
        print(f"\nAdversarial Revisions & Hardening:")
        for rev in champ.revisions:
            print(f"  [+] {rev}")

    receipt_path = tournament.output_dir / "arena_result.json"
    print("-" * 74)
    print(f"Receipt saved to disk: {receipt_path}")
    print("=" * 74)

    return 0


if __name__ == "__main__":
    sys.exit(main())
