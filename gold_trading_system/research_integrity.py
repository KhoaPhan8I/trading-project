"""Harvester citation provenance + candidate classification gate.

Two independent failure modes inflated the original self-improving loop to 720/720
"passed" (see `data/cycle_report.json` 2026-11-10):

1. `CURATED_ACADEMIC_PAPERS` carried arXiv ids that do not resolve to the titles
   they claimed (all 6 pointed at unrelated physics/math papers).
2. `research_hunter.scan_repository_for_alphas` emitted non-strategy classes such
   as `model_interchange_modelinterchangeerror` and
   `models_questionextractionlitemodel` as incubating strategies.

This module supplies the reusable checks: an arXiv metadata verifier that can be
mocked or pointed at `export.arxiv.org`, plus a conservative candidate classifier
that rejects non-strategy names and non-strategy source metadata.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

logger = logging.getLogger(__name__)

# A candidate id/name is rejected when any of these appear as a delimited token.
NON_STRATEGY_TOKENS = (
    "error",
    "exception",
    "warning",
    "response",
    "request",
    "schema",
    "modelformat",
    "modelcolumn",
    "modeltable",
    "config",
    "settings",
    "metadata",
    "schema",
    "validator",
    "checkmodel",
    "responsemodel",
    "questionextraction",
    "questionintent",
    "tableremoval",
    "tablerelevance",
    "customanalysisrelevance",
    "customanalysisfilter",
    "candidatefilter",
    "combinedcandidatefilter",
    "anchorcolumn",
    "followupresolution",
    "sqlgeneration",
    "sqlparse",
    "intentvalidation",
    "visualizationdecision",
    "synonymextraction",
    "apimodel",
    "importvalidation",
    "interchange",
    "kumomodel",
    "pqlvalidator",
    "pqlgen",
    "strictmodel",
    "emptylike",
    "prompts",
    "prompt",
    "schemas",
    "agent",
    "tool",
    "client",
    "provider",
    "server",
    "database",
    "sqlite",
    "incubator",
    "harvester",
    "mutator",
    "reflector",
    "coordinator",
    "dashboard",
    "backtester",
)

# Tokens that strongly indicate a real strategy/trading candidate.
STRATEGY_SIGNAL_TOKENS = (
    "strategy",
    "alpha",
    "scalper",
    "fader",
    "breakout",
    "sweep",
    "momentum",
    "meanreversion",
    "mean_reversion",
    "trend",
    "vwap",
    "pullback",
    "volatility",
    "arbitrage",
    "grid",
    "martingale",
    "reversal",
    "continuation",
    "dca",
    "hedge",
    "turtle",
    "carry",
    "orderflow",
    "order_flow",
    "liquidity",
    "imbalance",
    "vpin",
    "hawkes",
    "cointegration",
    "statarb",
    "stat_arb",
    "gamma",
    "ehlers",
    "gold",
    "xau",
    "trade",
    "trade",
    "signal",
)


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def titles_match(expected: str, actual: str, threshold: float = 0.85) -> bool:
    """Loose title match tolerant of whitespace/case/punctuation differences."""
    a = normalize_title(expected)
    b = normalize_title(actual)
    if not a or not b:
        return False
    if a == b:
        return True
    if a in b or b in a:
        return True
    return SequenceMatcher(None, a, b).ratio() >= threshold


def parse_arxiv_id(arxiv_id: str) -> str:
    cleaned = str(arxiv_id or "").strip()
    cleaned = re.sub(r"^(?:arxiv:|https?://arxiv\.org/abs/)", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip("/")


def verify_papers_against_arxiv(
    papers: Iterable[Dict[str, Any]],
    fetch_fn: Optional[Any] = None,
    timeout: float = 8.0,
) -> List[Dict[str, Any]]:
    """Verify each curated paper's arXiv id resolves to its claimed title.

    ``papers`` entries need ``arxiv_id`` and ``title``. ``fetch_fn`` (if supplied)
    receives the arXiv API URL and must return raw Atom XML bytes; tests use this
    to avoid the network. Returns one dict per paper with
    ``{paper_id, arxiv_id, expected_title, actual_title, verified}``.
    """
    papers_list = list(papers)
    if not papers_list:
        return []
    ids = [parse_arxiv_id(p.get("arxiv_id", "")) for p in papers_list]
    query = "id_list=" + ",".join(ids)
    url = f"https://export.arxiv.org/api/query?{query}"
    if fetch_fn is None:
        def fetch_fn(u: str) -> bytes:
            req = urllib.request.Request(
                u, headers={"User-Agent": "AutonomousQuantAgent/1.0 (citation-check)"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
    try:
        xml_bytes = fetch_fn(url)
        root = ET.fromstring(xml_bytes)
    except Exception as exc:
        logger.info("arXiv metadata verification unavailable: %s", exc)
        return [
            {
                "paper_id": p.get("id", p.get("arxiv_id")),
                "arxiv_id": p.get("arxiv_id"),
                "expected_title": p.get("title", ""),
                "actual_title": None,
                "verified": False,
                "reason": "arxiv_lookup_failed",
            }
            for p in papers_list
        ]

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    actual: Dict[str, str] = {}
    for entry in root.findall("atom:entry", ns):
        id_elem = entry.find("atom:id", ns)
        title_elem = entry.find("atom:title", ns)
        if id_elem is None or id_elem.text is None:
            continue
        entry_id = parse_arxiv_id(id_elem.text.split("/abs/")[-1] if "/abs/" in id_elem.text else id_elem.text)
        title = re.sub(r"\s+", " ", (title_elem.text or "").strip()) if title_elem is not None else ""
        actual[entry_id] = title

    results: List[Dict[str, Any]] = []
    for p in papers_list:
        a_id = parse_arxiv_id(p.get("arxiv_id", ""))
        expected = p.get("title", "")
        got = actual.get(a_id, "")
        verified = bool(got) and titles_match(expected, got)
        results.append(
            {
                "paper_id": p.get("id", a_id),
                "arxiv_id": p.get("arxiv_id"),
                "expected_title": expected,
                "actual_title": got or None,
                "verified": verified,
                "reason": "" if verified else "title_mismatch" if got else "not_found",
            }
        )
    return results


def is_strategy_candidate(candidate: Any, *, allow_curated_repo: bool = True) -> tuple[bool, str]:
    """Classify whether a StrategyCandidate looks like a real trading strategy.

    Returns ``(ok, reason)``. Strict rules:
    - any id/name containing a non-strategy token (delimiter-bounded) is rejected;
    - ids ending in ``error``/``model`` with no strategy signal are rejected;
    - candidates must have a non-empty hypothesis and name.
    """
    cand_id = str(getattr(candidate, "id", "") or "").strip()
    name = str(getattr(candidate, "name", "") or "").strip()
    hypothesis = str(getattr(candidate, "hypothesis", "") or "").strip()
    source_repo = str(getattr(candidate, "source_repo", "") or "").strip()

    if not cand_id or not name:
        return False, "missing_id_or_name"
    if not hypothesis:
        return False, "missing_hypothesis"

    combined = f"{cand_id} {name}".lower().replace("-", "_").replace(" ", "_")
    tokens = [t for t in re.split(r"[_\s]+", combined) if t]
    token_set = set(tokens)

    for bad in NON_STRATEGY_TOKENS:
        if bad in token_set:
            return False, f"non_strategy_token:{bad}"
        if len(bad) >= 6 and bad in combined:
            return False, f"non_strategy_token:{bad}"

    lowered_id = cand_id.lower()
    if lowered_id.endswith(("error", "exception")):
        return False, "non_strategy_suffix"
    if lowered_id.endswith(("model", "schema", "response", "request", "config")):
        # allow only when a clear strategy signal is present alongside
        if not any(sig in lowered_id for sig in ("strategy", "alpha", "scalper", "fader", "breakout")):
            return False, "non_strategy_suffix"

    # "strategy_strategy", "agents_strategysummary", "schemas_modelcolumn" and friends:
    # these are code-structure wrappers, not tradeable hypotheses.
    if re.match(r"^(strategy|strategies|agents?|schemas?|models?|types?|lm\d+_|harvest|prompts?)_", lowered_id):
        if re.search(
            r"(strategy|model|schema|agent|prompt|inference|support|origin|info|card|detail|summary|store|handler|registry|manager|wrapper|base|interface)$",
            lowered_id,
        ):
            return False, "non_strategy_wrapper"
        if lowered_id.endswith(("summary", "store", "handler", "registry", "manager", "wrapper", "base", "interface")):
            return False, "non_strategy_wrapper"
        if lowered_id in ("strategy_strategy", "strategy_strategystore"):
            return False, "non_strategy_wrapper"

    if not any(sig in combined for sig in STRATEGY_SIGNAL_TOKENS):
        if not allow_curated_repo or not source_repo:
            return False, "no_strategy_signal"

    return True, ""


def filter_candidates(
    candidates: Sequence[Any],
) -> tuple[List[Any], List[Dict[str, Any]]]:
    """Split candidates into (kept, rejected) with rejection reasons recorded."""
    kept: List[Any] = []
    rejected: List[Dict[str, Any]] = []
    for c in candidates:
        ok, reason = is_strategy_candidate(c)
        if ok:
            kept.append(c)
        else:
            rejected.append(
                {
                    "id": str(getattr(c, "id", "") or ""),
                    "name": str(getattr(c, "name", "") or ""),
                    "reason": reason,
                }
            )
    return kept, rejected
