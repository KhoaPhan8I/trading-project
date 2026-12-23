"""Tests for Global Research Hunter (`gold_trading_system/research_hunter.py`)."""
import json
from pathlib import Path
import pytest

from gold_trading_system.research_hunter import (
    StrategyCandidate,
    ResearchHunter,
    scan_repository_for_alphas,
    parse_mql5_strategy,
    parse_pinescript_strategy,
)


def test_strategy_candidate_dataclass():
    cand = StrategyCandidate(
        id="alpha_momentum_01",
        name="Trend Momentum Breakout",
        source_repo="quant-research-framework",
        author="WorldQuant/QuantResearch",
        hypothesis="H1 breakout followed by M15 pullback in direction of EMA50",
        preferred_regimes=["trending_up", "trending_down"],
        parameters={"ema_period": 50, "atr_multiplier": 1.5},
        status="DISCOVERED",
    )
    assert cand.id == "alpha_momentum_01"
    assert "trending_up" in cand.preferred_regimes
    d = cand.to_dict()
    assert d["status"] == "DISCOVERED"
    assert d["parameters"]["ema_period"] == 50

    reconstructed = StrategyCandidate.from_dict(d)
    assert reconstructed.id == cand.id
    assert reconstructed.hypothesis == cand.hypothesis


def test_research_hunter_catalog_and_discovery(tmp_path):
    hunter = ResearchHunter(workspace_root=tmp_path)
    candidates = hunter.discover_built_in_alphas()
    assert len(candidates) >= 5
    ids = [c.id for c in candidates]
    assert "vwap_fader_m15" in ids
    assert "asian_range_breakout" in ids

    out_file = tmp_path / "data" / "discovered_strategies.json"
    hunter.save_candidates(candidates, out_file)
    assert out_file.is_file()
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert len(loaded) >= 5
    assert any(item["id"] == "vwap_fader_m15" for item in loaded)


def test_scan_repository_for_alphas(tmp_path):
    # Create mock repo directory with a strategy file
    mock_repo = tmp_path / "mock_repo"
    mock_repo.mkdir()
    strat_file = mock_repo / "strategy_alpha.py"
    strat_file.write_text(
        """# Alpha 101 Volatility Scalper
class VolatilityScalper:
    def __init__(self, atr_len=14, mult=2.0):
        self.atr_len = atr_len
""",
        encoding="utf-8",
    )

    discovered = scan_repository_for_alphas(mock_repo)
    assert len(discovered) >= 1
    assert "VolatilityScalper" in discovered[0].name or "strategy_alpha" in discovered[0].id


def test_parse_mql5_strategy():
    mql5_code = """//+------------------------------------------------------------------+
//|                                     BullishEngulfingRSI.mq5       |
//+------------------------------------------------------------------+
#property version   "1.00"
input int InpPeriodRSI = 14; // RSI Period
input uint InpSL = 200; // Stop Loss in points
input uint InpTP = 350; // Take Profit in points
input double InpLot = 0.05; // Trading Lot
int OnInit() {
    int hRsi = iRSI(_Symbol, _Period, InpPeriodRSI, PRICE_CLOSE);
    return(INIT_SUCCEEDED);
}
"""
    cand = parse_mql5_strategy(mql5_code, filename="BullishEngulfingRSI.mq5", repo_name="ex5-backtest")
    assert cand is not None
    assert cand.name == "BullishEngulfingRSI"
    assert cand.source_repo == "ex5-backtest"
    assert "InpPeriodRSI" in cand.parameters
    assert cand.parameters["InpPeriodRSI"] == 14
    assert cand.parameters["InpSL"] == 200
    assert cand.parameters["InpTP"] == 350
    assert "rsi" in cand.hypothesis.lower() or "rsi" in str(cand.parameters).lower()


def test_parse_pinescript_strategy():
    pine_code = """//@version=6
strategy("Dynamic Breakout Suite", overlay=true, initial_capital=10000)
ema_len = input.int(50, "EMA Length")
atr_len = input.int(14, "ATR Length")
sl_mult = input.float(1.5, "SL ATR Multiplier")
tp_mult = input.float(2.5, "TP ATR Multiplier")
asian_sess = input.session("0000-0900", "Asian Session")
"""
    cand = parse_pinescript_strategy(pine_code, filename="xau_breakout.pine", repo_name="pine-suite")
    assert cand is not None
    assert "Dynamic Breakout Suite" in cand.name or "xau_breakout" in cand.id
    assert cand.parameters.get("ema_len") == 50
    assert cand.parameters.get("sl_mult") == 1.5
    assert cand.parameters.get("asian_sess") == "0000-0900"
    assert "trending_up" in cand.preferred_regimes or "ranging" in cand.preferred_regimes


def test_scan_repository_discovers_mq5_and_pine(tmp_path):
    repo_dir = tmp_path / "multi_quant_repo"
    repo_dir.mkdir()

    (repo_dir / "rsi_ea.mq5").write_text("input int InpPeriod=14;\ninput uint InpTP=300;\n", encoding="utf-8")
    (repo_dir / "trend.pine").write_text('//@version=5\nstrategy("TrendFollower")\nfast = input.int(20, "Fast")\n', encoding="utf-8")

    cands = scan_repository_for_alphas(repo_dir)
    assert len(cands) == 2
    ids = [c.id for c in cands]
    assert any("rsi_ea" in i for i in ids)
    assert any("trend" in i for i in ids)

