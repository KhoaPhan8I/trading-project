"""Local Parquet point-in-time (PIT) data lake with row-level provenance.

Layout: data/lake/bars/<symbol>/<timeframe>/<year>.parquet plus a
_provenance.json manifest.  Every row carries source_file, ingested_at_utc and
ingest_batch so a backtest can restrict itself to rows that were knowable at a
given time (PIT filter).  No network access is required; ingestion reads local
.npz / CSV bar files or an in-memory DataFrame.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

DEFAULT_LAKE_ROOT = Path(__file__).resolve().parent.parent / "data" / "lake"

BARS_SCHEMA_COLUMNS = (
    "time",
    "open",
    "high",
    "low",
    "close",
    "tick_volume",
    "spread",
    "real_volume",
    "source_file",
    "ingested_at_utc",
    "ingest_batch",
    "symbol",
    "timeframe",
)


@dataclass
class LakeManifest:
    root: Path
    entries: List[Dict[str, Any]] = field(default_factory=list)

    def path(self) -> Path:
        return self.root / "_provenance.json"

    def load(self) -> "LakeManifest":
        p = self.path()
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                self.entries = data.get("entries", []) if isinstance(data, dict) else []
            except (OSError, ValueError):
                self.entries = []
        return self

    def save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.path().write_text(
            json.dumps({"updated_at_utc": datetime.now(timezone.utc).isoformat(), "entries": self.entries}, indent=2),
            encoding="utf-8",
        )

    def add(self, entry: Dict[str, Any]) -> None:
        self.entries.append(entry)


def _normalize_bars(df: pd.DataFrame, symbol: str, timeframe: str, source_file: str, batch_id: str, ingested_at: str) -> pd.DataFrame:
    out = df.copy()
    if "time" in out.columns:
        t = out["time"]
        if pd.api.types.is_numeric_dtype(t):
            unit = "s" if float(pd.Series(t).abs().max() or 0) < 1e12 else "ms"
            out["time"] = pd.to_datetime(t, unit=unit, utc=True)
        else:
            out["time"] = pd.to_datetime(t, utc=True)
    else:
        out["time"] = pd.date_range("2026-01-01", periods=len(out), freq="min", tz="UTC")
    for col in ("open", "high", "low", "close"):
        if col not in out.columns:
            raise ValueError(f"bars missing required column: {col}")
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")
    for col in ("tick_volume", "spread", "real_volume"):
        if col not in out.columns:
            out[col] = 0
        out[col] = pd.to_numeric(out[col], errors="coerce").fillna(0).astype("int64")
    out["source_file"] = source_file
    out["ingested_at_utc"] = ingested_at
    out["ingest_batch"] = batch_id
    out["symbol"] = symbol
    out["timeframe"] = timeframe
    out = out.dropna(subset=["open", "high", "low", "close", "time"])
    out = out.sort_values("time").drop_duplicates(subset=["time"], keep="last")
    return out[list(BARS_SCHEMA_COLUMNS)]


def ingest_dataframe(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    source_file: str = "memory",
    lake_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Write bars to the lake partitioned by symbol/timeframe/year with provenance."""
    root = Path(lake_root or DEFAULT_LAKE_ROOT)
    batch_id = uuid.uuid4().hex[:12]
    ingested_at = datetime.now(timezone.utc).isoformat()
    norm = _normalize_bars(df, symbol, timeframe, source_file, batch_id, ingested_at)
    if norm.empty:
        return {"rows": 0, "batch_id": batch_id, "files": []}

    files: List[str] = []
    years = norm["time"].dt.year
    for year, part in norm.groupby(years):
        out_dir = root / "bars" / symbol / timeframe
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{int(year)}.parquet"
        existing = pd.read_parquet(out_path) if out_path.exists() else None
        combined = pd.concat([existing, part], ignore_index=True) if existing is not None else part
        combined = combined.drop_duplicates(subset=["time"], keep="last").sort_values("time")
        combined.to_parquet(out_path, index=False)
        files.append(str(out_path))
        manifest = LakeManifest(root).load()
        manifest.add(
            {
                "batch_id": batch_id,
                "symbol": symbol,
                "timeframe": timeframe,
                "year": int(year),
                "rows": int(len(part)),
                "source_file": source_file,
                "ingested_at_utc": ingested_at,
                "path": str(out_path),
            }
        )
        manifest.save()
    return {"rows": int(len(norm)), "batch_id": batch_id, "files": files}


def ingest_npz_cache(
    npz_path: str | Path,
    symbol: str,
    timeframe: str = "M1",
    lake_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Ingest an Exness bars_cache .npz (structured array under key 'bars')."""
    path = Path(npz_path)
    if not path.exists():
        return {"rows": 0, "batch_id": None, "files": [], "error": "npz_missing"}
    data = np.load(path, allow_pickle=True)
    if "bars" not in data.files:
        return {"rows": 0, "batch_id": None, "files": [], "error": "no_bars_key"}
    arr = data["bars"]
    df = pd.DataFrame({name: arr[name] for name in arr.dtype.names})
    return ingest_dataframe(df, symbol=symbol, timeframe=timeframe, source_file=str(path), lake_root=lake_root)


def read_bars(
    symbol: str,
    timeframe: str = "M1",
    lake_root: Optional[Path] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    as_of_utc: Optional[str] = None,
) -> pd.DataFrame:
    """Read lake bars; `as_of_utc` enforces point-in-time provenance filtering."""
    root = Path(lake_root or DEFAULT_LAKE_ROOT)
    base = root / "bars" / symbol / timeframe
    if not base.exists():
        return pd.DataFrame(columns=list(BARS_SCHEMA_COLUMNS))
    frames = [pd.read_parquet(p) for p in sorted(base.glob("*.parquet"))]
    if not frames:
        return pd.DataFrame(columns=list(BARS_SCHEMA_COLUMNS))
    df = pd.concat(frames, ignore_index=True)
    df["time"] = pd.to_datetime(df["time"], utc=True)
    if start:
        df = df[df["time"] >= pd.to_datetime(start, utc=True)]
    if end:
        df = df[df["time"] <= pd.to_datetime(end, utc=True)]
    if as_of_utc:
        cutoff = pd.to_datetime(as_of_utc, utc=True)
        ing = pd.to_datetime(df["ingested_at_utc"], utc=True)
        df = df[ing <= cutoff]
    return df.sort_values("time").reset_index(drop=True)


def list_manifest(lake_root: Optional[Path] = None) -> List[Dict[str, Any]]:
    return LakeManifest(Path(lake_root or DEFAULT_LAKE_ROOT)).load().entries


def provenance_summary(lake_root: Optional[Path] = None) -> Dict[str, Any]:
    entries = list_manifest(lake_root)
    by_symbol: Dict[str, int] = {}
    for e in entries:
        by_symbol[str(e.get("symbol"))] = by_symbol.get(str(e.get("symbol")), 0) + int(e.get("rows", 0))
    return {"batches": len(entries), "rows_by_symbol": by_symbol}
