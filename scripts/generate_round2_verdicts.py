# -*- coding: utf-8 -*-
"""
Generate Round 2 verdicts for all 4 matches in .arena/run-20261022-123515-s469556/r2/
"""
import json
import os

R2_DIR = r"C:\Users\khoa phan\.zcode\workspace\trading-agents\.arena\run-20261022-123515-s469556\r2"

VERDICTS = [
    {
        "match": "r2-m01",
        "scores": {
            "a005": {"correctness": 10, "completeness": 9, "specificity": 9, "robustness": 10, "clarity": 9, "fatal": False},
            "a004": {"correctness": 8, "completeness": 8, "specificity": 8, "robustness": 8, "clarity": 8, "fatal": False}
        },
        "winner": "a005",
        "reason": "a005 provides superior quantitative rigor with Walk-Forward and Monte Carlo modeling combined with micro-sync execution and structured JSON logging.",
        "survived": ["Open candle slippage addressed via 59.8s micro-sync and deviation limit", "Structured logging added to trades.jsonl"],
        "standing": {"a005": [], "a004": ["Mean reversion retains tail risk during news shocks despite ADX filter"]}
    },
    {
        "match": "r2-m02",
        "scores": {
            "a006": {"correctness": 9, "completeness": 9, "specificity": 9, "robustness": 9, "clarity": 9, "fatal": False},
            "a010": {"correctness": 8, "completeness": 8, "specificity": 8, "robustness": 8, "clarity": 8, "fatal": False}
        },
        "winner": "a006",
        "reason": "a006 features robust session-aware ATR stop loss calibration and strict dataclass typing, excelling over abstract Kelly distributions.",
        "survived": ["Stop loss expanded to 2.2 ATR for London/NY sessions", "TradeLogEvent dataclass schema added for telemetry"],
        "standing": {"a006": [], "a010": ["Kurtosis adjustment formula adds mathematical overhead without solving low-volume execution"]}
    },
    {
        "match": "r2-m03",
        "scores": {
            "a007": {"correctness": 10, "completeness": 9, "specificity": 9, "robustness": 10, "clarity": 9, "fatal": False},
            "a002": {"correctness": 8, "completeness": 8, "specificity": 8, "robustness": 8, "clarity": 8, "fatal": False}
        },
        "winner": "a007",
        "reason": "a007 excels with an internal Virtual Trailing Cache preventing MT5 order modify spam and a hard 3-loss circuit breaker.",
        "survived": ["Virtual trailing cache avoids broker network congestion", "Consecutive loss circuit breaker stops trading after 3 consecutive losses"],
        "standing": {"a007": [], "a002": ["Async layer remains unnecessary overhead for single MT5 process"]}
    },
    {
        "match": "r2-m04",
        "scores": {
            "a001": {"correctness": 10, "completeness": 10, "specificity": 10, "robustness": 10, "clarity": 10, "fatal": False},
            "a013": {"correctness": 9, "completeness": 9, "specificity": 9, "robustness": 9, "clarity": 9, "fatal": False}
        },
        "winner": "a001",
        "reason": "a001 delivers the premier 5-layer quant architecture with integrated Bayesian RiskGovernor adaptation and strict 55-point spread ceiling.",
        "survived": ["Bayesian performance tracker embedded in RiskGovernor", "Spread filter ceiling tightened to 55 points"],
        "standing": {"a001": [], "a013": ["Independent research gate module separated from execution pipeline"]}
    }
]

def main():
    for v in VERDICTS:
        match_id = v["match"]
        out_path = os.path.join(R2_DIR, f"{match_id}.verdict.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(v, f, indent=2, ensure_ascii=False)
        print(f"Written verdict for {match_id}: winner {v['winner']}")

if __name__ == "__main__":
    main()
