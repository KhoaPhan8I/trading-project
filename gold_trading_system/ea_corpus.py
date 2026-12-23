"""EA corpus adapter + benchmark helpers (synthesis P1 item #7).

Reads the local `ea_portfolio/MASTER_CATALOG.json` into normalized
`StrategyCandidate` records (dedup by sha256, junk-name rejection) and provides a
benchmark comparison against `backtest_results.json` prior metrics.

Licensing note: EA names/metadata only; no MQL5 source or binaries are copied.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from gold_trading_system.research_hunter import StrategyCandidate
from gold_trading_system.research_integrity import is_strategy_candidate

DEFAULT_EA_CATALOG_PATH = Path(r"C:/makemoney/ea_portfolio/MASTER_CATALOG.json")
DEFAULT_EA_RESULTS_PATH = Path(r"C:/makemoney/ea_portfolio/backtest_results.json")

# Non-strategy utility families are still ingested but flagged so the incubator can skip them.
_UTILITY_FAMILIES = {"utility", "research", "auto_gen"}


def _ea_id(name: str, family: str) -> str:
    slug = "".join(ch if ch.isalnum() else "_" for ch in str(name).strip().lower()).strip("_")
    digest = hashlib.sha1(f"{family}:{name}".encode("utf-8")).hexdigest()[:8]
    return f"ea_{slug or 'unnamed'}_{digest}"


def load_ea_catalog(path: Optional[Path | str] = None) -> List[StrategyCandidate]:
    """Ingest MASTER_CATALOG.json into unique StrategyCandidate records."""
    catalog_path = Path(path) if path is not None else DEFAULT_EA_CATALOG_PATH
    if not catalog_path.is_file():
        return []
    try:
        raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []

    families = raw.get("families", {}) if isinstance(raw, dict) else {}
    members: List[Dict[str, Any]] = []
    for family_name, fam in families.items():
        if not isinstance(fam, dict):
            continue
        for member in fam.get("members", []) or []:
            if isinstance(member, dict):
                item = dict(member)
                item["_family"] = family_name
                members.append(item)

    # Dedup: prefer sha256, fall back to filename/name.
    seen_hashes: set = set()
    seen_names: set = set()
    candidates: List[StrategyCandidate] = []
    for item in members:
        name = str(item.get("name") or Path(str(item.get("filename", ""))).stem).strip()
        if not name:
            continue
        sha = str(item.get("sha256") or "").strip().lower()
        norm_name = name.lower()
        if sha and sha in seen_hashes:
            continue
        if not sha and norm_name in seen_names:
            continue

        family = str(item.get("_family") or "unknown")
        cand = StrategyCandidate(
            id=_ea_id(name, family),
            name=name,
            source_repo=f"ea_portfolio:{family}",
            author="ea_portfolio",
            hypothesis=(
                f"MQL5 Expert Advisor '{name}' from family '{family}' "
                f"(source_path={item.get('source_path', '')})."
            ),
            preferred_regimes=[family] if family not in _UTILITY_FAMILIES else ["utility"],
            parameters={
                "ea_family": family,
                "sha256": sha,
                "filename": str(item.get("filename") or ""),
                "product_id": item.get("product_id"),
                "version": str(item.get("version") or ""),
                "is_utility_family": family in _UTILITY_FAMILIES,
            },
            status="DISCOVERED",
        )
        ok, _reason = is_strategy_candidate(cand)
        if not ok:
            continue
        if sha:
            seen_hashes.add(sha)
        seen_names.add(norm_name)
        candidates.append(cand)
    return candidates


def load_ea_prior_results(path: Optional[Path | str] = None) -> Dict[str, Dict[str, Any]]:
    """Load prior EA backtest results keyed by lower-cased EA name."""
    results_path = Path(path) if path is not None else DEFAULT_EA_RESULTS_PATH
    if not results_path.is_file():
        return {}
    try:
        raw = json.loads(results_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw, dict):
        for key, val in raw.items():
            if isinstance(val, dict):
                out[str(key).strip().lower()] = val
    return out


def _numeric(val: Any) -> Optional[float]:
    try:
        if val is None:
            return None
        f = float(val)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def benchmark_candidates(
    candidates: Iterable[StrategyCandidate],
    results: Optional[Dict[str, Dict[str, Any]]] = None,
    min_trades: int = 1,
    top_n: int = 20,
) -> List[Dict[str, Any]]:
    """Rank candidates against prior EA metrics (PF, DD, net, trades)."""
    prior = results if results is not None else load_ea_prior_results()
    rows: List[Dict[str, Any]] = []
    for cand in candidates:
        key = cand.name.strip().lower()
        res = prior.get(key)
        if not res:
            continue
        trades = _numeric(res.get("trades"))
        if trades is not None and trades < min_trades:
            continue
        pf = _numeric(res.get("pf"))
        dd = _numeric(res.get("dd"))
        net = _numeric(res.get("net"))
        rf = _numeric(res.get("recovery_factor"))
        rows.append(
            {
                "id": cand.id,
                "name": cand.name,
                "family": cand.parameters.get("ea_family", ""),
                "pf": pf,
                "max_dd": dd,
                "net": net,
                "trades": int(trades) if trades is not None else 0,
                "recovery_factor": rf,
                "pass": bool(res.get("pass", False)),
                "verdict": res.get("verdict", ""),
            }
        )
    rows.sort(key=lambda r: (r["pf"] or 0.0, r["recovery_factor"] or 0.0, r["net"] or 0.0), reverse=True)
    return rows[: int(top_n)]
