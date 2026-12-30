# -*- coding: utf-8 -*-
"""
Generate Round 1 verdicts for all 8 matches in .arena/run-20261022-123515-s469556/r1/
"""
import json
import os

R1_DIR = r"C:\Users\khoa phan\.zcode\workspace\trading-agents\.arena\run-20261022-123515-s469556\r1"

VERDICTS = [
    {
        "match": "r1-m01",
        "scores": {
            "a007": {"correctness": 9, "completeness": 9, "specificity": 9, "robustness": 9, "clarity": 9, "fatal": False},
            "a009": {"correctness": 7, "completeness": 7, "specificity": 7, "robustness": 8, "clarity": 7, "fatal": False}
        },
        "winner": "a007",
        "reason": "a007 provides a superior end-to-end ATR trailing architecture and concrete, ready-to-deploy MT5 code with excellent handling of cent account equity thresholds.",
        "survived": ["Keltner channel overshoot addressed with ATR buffer", "Cent equity threshold softened to allow low-risk 0.01 lot mode down to 500 USC"],
        "standing": {"a007": [], "a009": ["Original architecture lacked signal generator before addendum"]}
    },
    {
        "match": "r1-m02",
        "scores": {
            "a005": {"correctness": 9, "completeness": 9, "specificity": 9, "robustness": 9, "clarity": 8, "fatal": False},
            "a014": {"correctness": 7, "completeness": 7, "specificity": 7, "robustness": 7, "clarity": 7, "fatal": False}
        },
        "winner": "a005",
        "reason": "a005 demonstrated rigorous Walk-Forward and Monte Carlo quantitative validation, while defending its polling mechanism against tick-overload concerns.",
        "survived": ["Parameter overfitting rebutted via freeze of secondary parameters", "Tick streaming bottleneck refuted by confirming lightweight 5s M5 polling"],
        "standing": {"a005": [], "a014": ["Trailing stop and order_send details were added as reactive patch"]}
    },
    {
        "match": "r1-m03",
        "scores": {
            "a001": {"correctness": 10, "completeness": 10, "specificity": 10, "robustness": 10, "clarity": 9, "fatal": False},
            "a003": {"correctness": 7, "completeness": 8, "specificity": 7, "robustness": 7, "clarity": 8, "fatal": False}
        },
        "winner": "a001",
        "reason": "a001 features the most comprehensive, production-grade 5-layer quant architecture perfectly aligned with the repository's codebase and Exness cent fatal constraints.",
        "survived": ["Latency attack refuted by sub-12ms execution profiling", "Spread threshold adapted dynamically up to 75 points for Exness cent conditions"],
        "standing": {"a001": [], "a003": ["Original version had unhandled zero tick value fatal flaw"]}
    },
    {
        "match": "r1-m04",
        "scores": {
            "a002": {"correctness": 9, "completeness": 8, "specificity": 8, "robustness": 9, "clarity": 8, "fatal": False},
            "a008": {"correctness": 7, "completeness": 7, "specificity": 7, "robustness": 7, "clarity": 8, "fatal": False}
        },
        "winner": "a002",
        "reason": "a002 offers a resilient async queue architecture isolating MT5 network operations with robust exception handling and trade retcode validation.",
        "survived": ["Async complexity justified by MT5 network decoupling", "Trade retcode error handling comprehensively implemented"],
        "standing": {"a002": [], "a008": ["Oversimplified RSI filter required wide relaxation to generate trades"]}
    },
    {
        "match": "r1-m05",
        "scores": {
            "a010": {"correctness": 9, "completeness": 9, "specificity": 9, "robustness": 9, "clarity": 8, "fatal": False},
            "a011": {"correctness": 8, "completeness": 7, "specificity": 7, "robustness": 8, "clarity": 8, "fatal": False}
        },
        "winner": "a010",
        "reason": "a010 combines sound mathematical probability (Fractional Kelly) with realistic cent account boundary conditions and full MT5 daemon loop integration.",
        "survived": ["Kelly impossibility on sub-2500 USC resolved with fixed 0.01 lot floor", "Complete MT5 daemon loop provided"],
        "standing": {"a010": [], "a011": ["TMR voting mechanism relied on high-level metaphors"]}
    },
    {
        "match": "r1-m06",
        "scores": {
            "a004": {"correctness": 9, "completeness": 8, "specificity": 8, "robustness": 9, "clarity": 8, "fatal": False},
            "a012": {"correctness": 7, "completeness": 7, "specificity": 7, "robustness": 7, "clarity": 7, "fatal": False}
        },
        "winner": "a004",
        "reason": "a004 provides realistic defensive trading controls including order concurrency lock and post-loss cooldown while maintaining uninterrupted daemon execution.",
        "survived": ["Concurrency guard added to restrict max 1 active trade", "3-bar cooldown period integrated following stop loss hits"],
        "standing": {"a004": [], "a012": ["Initial implementation crashed daemon via unhandled ValueError"]}
    },
    {
        "match": "r1-m07",
        "scores": {
            "a006": {"correctness": 9, "completeness": 9, "specificity": 8, "robustness": 9, "clarity": 8, "fatal": False},
            "a015": {"correctness": 7, "completeness": 7, "specificity": 7, "robustness": 7, "clarity": 8, "fatal": False}
        },
        "winner": "a006",
        "reason": "a006 presents a mathematically grounded regime-based framework adapting stop loss parameters to volatility while respecting cent account drawdown ceilings.",
        "survived": ["Stop loss distance calibrated down to 1.5 ATR with D1 trend alignment", "JSON telemetry and CLI status logging integrated"],
        "standing": {"a006": [], "a015": ["Heuristic user empathy lacked deterministic algorithmic backtest rigor"]}
    },
    {
        "match": "r1-m08",
        "scores": {
            "a013": {"correctness": 9, "completeness": 9, "specificity": 9, "robustness": 9, "clarity": 8, "fatal": False},
            "a016": {"correctness": 6, "completeness": 7, "specificity": 7, "robustness": 6, "clarity": 8, "fatal": False}
        },
        "winner": "a013",
        "reason": "a013 provides adaptive Bayesian probability belief updating with informative prior distribution, vastly outperforming naive EMA crossover in ranging gold markets.",
        "survived": ["Sample size extended to 150 bars with informative Beta(12,8) prior", "Lot sizing scale-up threshold raised to 5000 USC for safety"],
        "standing": {"a013": [], "a016": ["Naive EMA crossover is inherently vulnerable to choppy sideways chop"]}
    }
]

def main():
    for v in VERDICTS:
        match_id = v["match"]
        out_path = os.path.join(R1_DIR, f"{match_id}.verdict.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(v, f, indent=2, ensure_ascii=False)
        print(f"Written verdict for {match_id}: winner {v['winner']}")

if __name__ == "__main__":
    main()
