"""Live-entry research gate.

A full-sample profit factor is not permission to trade the live account.
New live and demo orders stay closed unless the latest time-split walk-forward
clears a cautious or institutional verdict with an out-of-sample profit factor
of at least 1.0. Position management is outside this gate.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Tuple

ALLOWED_VERDICTS = {"PASS_CAUTIOUS", "PASS_INSTITUTIONAL_GRADE"}


def research_gate_path(workspace_root: Path) -> Path:
    return Path(workspace_root) / "data" / "research_gate.json"


def write_research_gate(workspace_root: Path, report: Any) -> Path:
    path = research_gate_path(workspace_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "strategy_id": report.strategy_id,
        "verdict": report.verdict,
        "profit_factor": report.profit_factor,
        "in_sample_pf": report.in_sample_pf,
        "out_of_sample_pf": report.out_of_sample_pf,
        "out_of_sample_trades": report.out_of_sample_trades,
        "total_trades": report.total_trades,
        "max_drawdown_pct": report.max_drawdown_pct,
        "period_start": report.period_start,
        "period_end": report.period_end,
        "bars_tested": report.bars_tested,
    }
    content = json.dumps(payload, indent=2)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".research_gate_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
        except OSError:
            pass
        raise
    return path


def live_entry_blocked(path: Path) -> Tuple[bool, str]:
    """Return (blocked, reason). Missing or weak evidence blocks the entry."""
    gate = Path(path)
    if not gate.is_file():
        return True, "G0_RESEARCH: No time-split research gate on disk. New live orders stay closed."
    try:
        payload = json.loads(gate.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True, "G0_RESEARCH: Research gate file is unreadable. New live orders stay closed."
    verdict = str(payload.get("verdict", ""))
    oos_pf = float(payload.get("out_of_sample_pf", 0.0) or 0.0)
    oos_n = int(payload.get("out_of_sample_trades", 0) or 0)
    dd = float(payload.get("max_drawdown_pct", 0.0) or 0.0)
    if verdict not in ALLOWED_VERDICTS or oos_pf < 1.0 or oos_n < 3:
        return (
            True,
            "G0_RESEARCH: Time-split out-of-sample evidence is "
            f"{verdict or 'MISSING'} (OOS PF {oos_pf}, OOS trades {oos_n}). New live orders stay closed.",
        )
    if dd > 25.0:
        return (
            True,
            f"G0_RESEARCH: Walk-forward drawdown ({dd:.2f}%) exceeds safety ceiling (25.0%). New live orders stay closed.",
        )
    return False, ""
