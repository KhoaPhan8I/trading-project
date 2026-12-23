"""Tests for Global Quant Harvester (`gold_trading_system/github_quant_harvester.py`)."""
import json
from pathlib import Path
import pytest

from gold_trading_system.github_quant_harvester import (
    GlobalQuantHarvester,
    AcademicPaper,
    CURATED_ACADEMIC_PAPERS,
)
from gold_trading_system.research_hunter import StrategyCandidate


def test_harvester_offline_academic_papers(tmp_path):
    harvester = GlobalQuantHarvester(workspace_root=tmp_path)
    papers = harvester.harvest_academic_papers(offline=True)

    assert len(papers) >= len(CURATED_ACADEMIC_PAPERS)
    assert all(isinstance(p, AcademicPaper) for p in papers)

    # Check mapping to candidates
    candidates = harvester.harvest_all(offline=True, scan_local_repos=False)
    assert len(candidates) >= 3
    assert all(isinstance(c, StrategyCandidate) for c in candidates)

    # Verify candidate attributes
    cand_ids = [c.id for c in candidates]
    assert any("order_flow" in cid or "volatility" in cid or "statistical_arbitrage" in cid for cid in cand_ids)

    # Verify saving to disk
    out_file = tmp_path / "data" / "harvested_alphas.json"
    harvester.save_harvest(candidates, output_path=out_file)
    assert out_file.is_file()

    with open(out_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert len(data) == len(candidates)


def test_harvester_local_repo_scanning(tmp_path):
    # Set up mock repos directory with python and mql5 files
    repos_dir = tmp_path / "repos"
    sample_repo = repos_dir / "quant_gold_lab"
    sample_repo.mkdir(parents=True)

    strategy_file = sample_repo / "vwap_momentum.py"
    strategy_file.write_text(
        """
import pandas as pd
# Strategy: Intraday VWAP Momentum Strategy
# Hypothesis: Momentum continuation when price breaks VWAP by 1.5 standard deviations.
class VWAPMomentumStrategy:
    def on_bar(self, bar):
        if bar['close'] > bar['vwap'] + 1.5 * bar['vwap_std']:
            return "BUY"
        elif bar['close'] < bar['vwap'] - 1.5 * bar['vwap_std']:
            return "SELL"
""",
        encoding="utf-8",
    )

    mql_file = sample_repo / "rsi_reversal.mq5"
    mql_file.write_text(
        """
//+------------------------------------------------------------------+
//| Strategy: RSI Mean Reversal Expert Advisor                       |
//| Hypothesis: Reversal when RSI reaches oversold/overbought levels |
//+------------------------------------------------------------------+
input double InpTakeProfit = 100.0;
input double InpStopLoss = 50.0;
void OnTick() {
    double rsi = iRSI(_Symbol, _Period, 14, PRICE_CLOSE, 0);
    if(rsi < 28.0) OrderSend(Symbol(), OP_BUY, 0.01, Ask, 3, Ask-InpStopLoss*_Point, Ask+InpTakeProfit*_Point);
}
""",
        encoding="utf-8",
    )

    harvester = GlobalQuantHarvester(workspace_root=tmp_path, repos_dir=repos_dir)
    candidates = harvester.harvest_all(offline=True, scan_local_repos=True)

    # Both academic + local repo candidates should be discovered
    assert len(candidates) > len(CURATED_ACADEMIC_PAPERS)
    found_py = any("quant_gold_lab" in c.source_repo and "vwap" in c.id for c in candidates)
    found_mq = any("quant_gold_lab" in c.source_repo and "rsi" in c.id for c in candidates)
    assert found_py or found_mq


def test_github_quant_repo_search(tmp_path):
    from gold_trading_system.github_quant_harvester import GitHubQuantHarvester
    harvester = GitHubQuantHarvester(workspace_root=tmp_path)
    repos = harvester.search_github_repositories(query="gold trading strategy", max_repos=3, offline=True)
    assert len(repos) >= 3
    assert any("gold" in r["name"].lower() for r in repos)
    assert all("html_url" in r and "stars" in r for r in repos)


# ---------------------------------------------------------------------------
# P0-2 citation provenance + candidate integrity gate
# ---------------------------------------------------------------------------

def test_verify_papers_against_arxiv_detects_title_mismatch():
    from gold_trading_system.research_integrity import verify_papers_against_arxiv

    fake_paper = {
        "id": "arxiv_fake",
        "arxiv_id": "arXiv:1112.0234",
        "title": "Order Flow Imbalance and Microstructure Price Impact in Gold Futures",
    }
    xml = (
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        b'<id>http://arxiv.org/abs/1112.0234</id>'
        b'<title>Hyperons and massive neutron stars: vector repulsion and SU(3) symmetry</title>'
        b'</entry></feed>'
    )
    res = verify_papers_against_arxiv([fake_paper], fetch_fn=lambda _u: xml)
    assert len(res) == 1
    assert res[0]["verified"] is False
    assert res[0]["reason"] == "title_mismatch"


def test_verify_papers_against_arxiv_accepts_matching_title():
    from gold_trading_system.research_integrity import verify_papers_against_arxiv

    paper = {"id": "arxiv_real", "arxiv_id": "arXiv:9999.00001", "title": "Stable Trend Alpha in Gold"}
    xml = (
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        b'<id>http://arxiv.org/abs/9999.00001</id>'
        b'<title>Stable Trend Alpha in Gold</title>'
        b'</entry></feed>'
    )
    res = verify_papers_against_arxiv([paper], fetch_fn=lambda _u: xml)
    assert res[0]["verified"] is True


def test_audit_curated_citations_flags_all_six_as_mismatched():
    harvester = GlobalQuantHarvester(workspace_root=tmp_path if False else Path("."))
    # each curated id resolves to unrelated title in this simulated API response
    xml_entries = b"".join(
        f'<entry xmlns="http://www.w3.org/2005/Atom"><id>http://arxiv.org/abs/{p["arxiv_id"].replace("arXiv:", "")}</id>'
        f'<title>Totally Unrelated Physics Paper {i}</title></entry>'.encode("utf-8")
        for i, p in enumerate(CURATED_ACADEMIC_PAPERS)
    )
    xml = b'<feed xmlns="http://www.w3.org/2005/Atom">' + xml_entries + b"</feed>"
    report = harvester.academic.audit_curated_citations(fetch_fn=lambda _u: xml)
    assert report["total"] == len(CURATED_ACADEMIC_PAPERS)
    assert report["verified_count"] == 0
    assert report["failed_count"] == len(CURATED_ACADEMIC_PAPERS)


def test_research_integrity_rejects_non_strategy_candidates():
    from gold_trading_system.research_integrity import filter_candidates

    def cand(cid, name=None):
        return StrategyCandidate(
            id=cid, name=name or cid, source_repo="repo", author="a",
            hypothesis="h", preferred_regimes=[],
        )

    cands = [
        cand("model_interchange_modelinterchangeerror"),
        cand("models_questionextractionlitemodel"),
        cand("agents_strategysummary"),
        cand("vwap_fader_m15"),
        cand("mql5_blackcrows whitesoldiers rsi_0e0d9"),
    ]
    kept, rejected = filter_candidates(cands)
    kept_ids = [c.id for c in kept]
    rej_ids = [r["id"] for r in rejected]
    assert "model_interchange_modelinterchangeerror" in rej_ids
    assert "models_questionextractionlitemodel" in rej_ids
    assert "agents_strategysummary" in rej_ids
    assert "vwap_fader_m15" in kept_ids
    assert len(kept) + len(rejected) == len(cands)


def test_coordinator_records_integrity_rejections(tmp_path):
    from gold_trading_system.self_improving_coordinator import SelfImprovingCoordinator

    coordinator = SelfImprovingCoordinator(
        workspace_root=tmp_path,
        db_path=tmp_path / "data" / "incubator.sqlite",
        memory_path=tmp_path / "data" / "trade_memory.json",
    )
    report = coordinator.run_improvement_cycle(
        scan_repos=False,
        harvest_academic=False,
        evolve_mutations=False,
        simulate_sample_trades=True,
    )
    for cid in report.incubating_strategy_ids:
        low = cid.lower()
        assert "error" not in low
        assert "questionextraction" not in low
    assert isinstance(report.rejected_count, int)
