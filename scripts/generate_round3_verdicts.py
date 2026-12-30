# -*- coding: utf-8 -*-
"""
Generate Round 3 verdicts for both matches in .arena/run-20261022-123515-s469556/r3/
"""
import json
import os

R3_DIR = r"C:\Users\khoa phan\.zcode\workspace\trading-agents\.arena\run-20261022-123515-s469556\r3"

VERDICTS = [
    {
        "match": "r3-m01",
        "scores": {
            "a007": {"correctness": 10, "completeness": 10, "specificity": 10, "robustness": 10, "clarity": 10, "fatal": False},
            "a005": {"correctness": 9, "completeness": 9, "specificity": 9, "robustness": 9, "clarity": 9, "fatal": False}
        },
        "winner": "a007",
        "reason": "a007 provides superior crash resilience via atomic JSON checkpointing for trailing stops, alongside multi-timeframe H1 squeeze filtering.",
        "survived": ["Virtual trailing cache state persisted atomically to disk", "H1 Bollinger Bands squeeze filter added to prevent whipsaws"],
        "standing": {"a007": [], "a005": ["Server-time polling still relies on lightweight client polling loop"]}
    },
    {
        "match": "r3-m02",
        "scores": {
            "a001": {"correctness": 10, "completeness": 10, "specificity": 10, "robustness": 10, "clarity": 10, "fatal": False},
            "a006": {"correctness": 9, "completeness": 9, "specificity": 9, "robustness": 9, "clarity": 9, "fatal": False}
        },
        "winner": "a001",
        "reason": "a001 sets the gold standard for full-stack 5-layer quant architecture with adaptive dynamic spread gating and decay-weighted Bayesian risk management.",
        "survived": ["Dynamic adaptive spread ceiling (68 points NY open, 55 points normal)", "Exponential decay factor lambda=0.94 integrated into Bayesian RiskGovernor"],
        "standing": {"a001": [], "a006": ["Session ATR boundaries remain discrete stepped thresholds rather than continuous filters"]}
    }
]

def main():
    for v in VERDICTS:
        match_id = v["match"]
        out_path = os.path.join(R3_DIR, f"{match_id}.verdict.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(v, f, indent=2, ensure_ascii=False)
        print(f"Written verdict for {match_id}: winner {v['winner']}")

if __name__ == "__main__":
    main()
