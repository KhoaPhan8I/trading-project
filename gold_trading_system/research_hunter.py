"""Global Quant Research Hunter (`research_hunter.py`).

Continuously surveys, ingests, and normalizes quantitative trading strategies,
alpha formulations, and technical models from global repositories and institutional catalogs.
"""
from __future__ import annotations

import ast
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional


@dataclass
class StrategyCandidate:
    """Normalized quantitative trading strategy candidate."""

    id: str
    name: str
    source_repo: str
    author: str
    hypothesis: str
    preferred_regimes: List[str]
    parameters: Dict[str, Any] = field(default_factory=dict)
    status: str = "DISCOVERED"  # DISCOVERED, TESTING, INCUBATING, ACTIVE, DECOMMISSIONED
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> StrategyCandidate:
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            source_repo=str(data.get("source_repo", "")),
            author=str(data.get("author", "")),
            hypothesis=str(data.get("hypothesis", "")),
            preferred_regimes=list(data.get("preferred_regimes", [])),
            parameters=dict(data.get("parameters", {})),
            status=str(data.get("status", "DISCOVERED")),
            created_at=str(
                data.get(
                    "created_at",
                    datetime.now(timezone.utc).isoformat(),
                )
            ),
        )


BUILT_IN_ALPHA_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "vwap_fader_m15",
        "name": "M15 Dynamic VWAP Mean Reversion Fader",
        "source_repo": "internal-quant",
        "author": "Institutional Statistical Arbitrage",
        "hypothesis": (
            "Fades extreme statistical price deviations (VWAP +/- 2.0 sigma) "
            "when Wilder RSI(14) signals exhaustion (<25 or >75) in ranging regimes."
        ),
        "preferred_regimes": ["ranging", "choppy"],
        "parameters": {
            "timeframe": "M15",
            "vwap_stdev": 2.0,
            "rsi_oversold": 25.0,
            "rsi_overbought": 75.0,
            "take_profit_rr": 1.5,
        },
    },
    {
        "id": "asian_range_breakout",
        "name": "Asian Session Liquidity Range Breakout",
        "source_repo": "quant-research-framework",
        "author": "Microstructure Dynamics / London Sweep",
        "hypothesis": (
            "Captures expansion out of the 00:00-09:00 Asian consolidation box "
            "during the London/NY volatility transition with ATR volatility filter."
        ),
        "preferred_regimes": ["trending_up", "trending_down", "volatile_crash"],
        "parameters": {
            "session_start_hour": 0,
            "session_end_hour": 9,
            "entry_buffer_points": 15.0,
            "stop_loss_atr_mult": 1.5,
        },
    },
    {
        "id": "trend_pullback_continuation",
        "name": "Multi-Timeframe Trend Pullback Continuation",
        "source_repo": "TradingAgents",
        "author": "Trend Following Division",
        "hypothesis": (
            "Aligns with higher timeframe structural momentum (H4/H1 EMA50/200) "
            "and triggers limit entries when minor M15 pullbacks exhaust against the trend."
        ),
        "preferred_regimes": ["trending_up", "trending_down"],
        "parameters": {
            "fast_ema": 50,
            "slow_ema": 200,
            "pullback_depth_atr": 1.0,
            "trailing_stop_enabled": True,
        },
    },
    {
        "id": "volatility_expansion_breakout",
        "name": "Bollinger-Keltner Volatility Squeeze Breakout",
        "source_repo": "QuantDinger",
        "author": "Volatility Arbitrage",
        "hypothesis": (
            "Detects volatility compression when Bollinger Bands contract inside "
            "Keltner Channels, entering momentum bursts as volatility expands."
        ),
        "preferred_regimes": ["trending_up", "trending_down"],
        "parameters": {
            "bb_period": 20,
            "bb_mult": 2.0,
            "kc_period": 20,
            "kc_mult": 1.5,
        },
    },
    {
        "id": "contrarian_liquidity_sweep",
        "name": "Adversarial Liquidity Sweep Reversal",
        "source_repo": "TradingAgents",
        "author": "Red Team Liquidity Analyst",
        "hypothesis": (
            "Exploits false breakout stop hunts at daily/weekly highs and lows. "
            "Enters contrarian trades as stopped-out breakout traders provide exit liquidity."
        ),
        "preferred_regimes": ["ranging", "choppy"],
        "parameters": {
            "sweep_threshold_points": 20.0,
            "reversal_candle_pattern": "pinbar_engulfing",
            "max_holding_bars": 12,
        },
    },
    {
        "id": "scaled_equity_micro_accumulator",
        "name": "Scaled Equity Asymmetric Volatility Accumulator",
        "source_repo": "systematic-trading-framework",
        "author": "Robert Carver Volatility Parity",
        "hypothesis": (
            "Sizes positions inversely to 14-day Wilder ATR volatility while "
            "targeting fixed volatility risk dollars per trade."
        ),
        "preferred_regimes": ["trending_up", "ranging"],
        "parameters": {
            "annual_vol_target": 0.15,
            "risk_per_trade_bps": 25,
            "max_leverage": 3.0,
        },
    },
    {
        "id": "gold_institutional_order_flow_v1",
        "name": "Gold Institutional Order Flow V1 (FVG + Liquidity Sweep)",
        "source_repo": "internal-gold-core",
        "author": "Institutional SMC Engine",
        "hypothesis": (
            "Enters retests of unmitigated Fair Value Gaps and reclaimed swing liquidity sweeps "
            "aligned with H4 macro structure on XAUUSDc."
        ),
        "preferred_regimes": ["trending_bull", "trending_bear", "ranging_mean_revert", "extreme_volatility_caution"],
        "parameters": {
            "timeframe": "M15",
            "stop_atr_mult": 1.25,
            "take_profit_rr": 1.70,
            "fvg_min_atr": 0.15,
        },
    },
    {
        "id": "gold_session_breakout_v4_1",
        "name": "Gold Session Breakout V4.1 (Asian Box)",
        "source_repo": "internal-gold-core",
        "author": "Session Microstructure Engine",
        "hypothesis": (
            "Captures London/NY expansion breaks from the 00:00-09:00 UTC Asian consolidation range "
            "using pending stop orders bounded by regime filters."
        ),
        "preferred_regimes": ["trending_bull", "trending_bear", "ranging_mean_revert"],
        "parameters": {
            "timeframe": "M15",
            "min_box_usd": 2.5,
            "max_box_usd": 38.0,
            "stop_atr_mult": 1.20,
            "take_profit_rr": 1.80,
        },
    },
    {
        "id": "gold_session_liquidity_sweep",
        "name": "Gold Session Liquidity Sweep Reversal",
        "source_repo": "internal-gold-core",
        "author": "Institutional Liquidity Engine",
        "hypothesis": (
            "Fades confirmed stop-hunt sweeps around key intraday highs/lows when RSI and H4 alignment "
            "confirm exhausted breakout momentum."
        ),
        "preferred_regimes": ["ranging_mean_revert", "extreme_volatility_caution"],
        "parameters": {
            "timeframe": "M15",
            "stop_atr_mult": 1.20,
            "take_profit_rr": 2.00,
        },
    },
    {
        "id": "gold_h4_breakout_pullback_v1",
        "name": "Gold H4 Breakout Pullback V1",
        "source_repo": "internal-gold-core",
        "author": "Macro Trend Engine",
        "hypothesis": (
            "Rides confirmed H4 trend breakouts on orderly M15 pullbacks with multi-R profit targets."
        ),
        "preferred_regimes": ["trending_bull", "trending_bear"],
        "parameters": {
            "timeframe": "H4",
            "stop_atr_mult": 1.50,
            "take_profit_rr": 2.20,
        },
    },
    {
        "id": "gold_m30_vwap_pullback_v1",
        "name": "Gold M30 Institutional VWAP Pullback V1",
        "source_repo": "internal-gold-core",
        "author": "Institutional Execution Engine",
        "hypothesis": (
            "Captures H4-aligned institutional trend pullbacks to M30 VWAP bands."
        ),
        "preferred_regimes": ["trending_bull", "trending_bear"],
        "parameters": {
            "timeframe": "M30",
            "vwap_stdev": 0.5,
            "stop_atr_mult": 2.50,
            "take_profit_rr": 2.40,
        },
    },
]


def parse_mql5_strategy(
    code: str, filename: str = "", repo_name: str = ""
) -> Optional[StrategyCandidate]:
    """Extracts StrategyCandidate from MQL5 source code (.mq5 / .mq4)."""
    # Try finding EA name from header or filename
    name_match = re.search(r"//\|\s*([A-Za-z0-9_]+)\.(?:mq5|mq4)", code)
    if name_match:
        strat_name = name_match.group(1).strip()
    elif filename:
        strat_name = Path(filename).stem
    else:
        strat_name = "MQL5_Expert"

    stem = Path(filename).stem.lower() if filename else strat_name.lower()
    cand_id = f"mql5_{stem}"

    # Extract inputs: input [type] [name] = [val];
    params: Dict[str, Any] = {}
    if filename:
        params["source_file"] = filename

    input_pattern = re.compile(
        r"input\s+(int|uint|long|short|char|uchar|double|float|bool|string)\s+([A-Za-z0-9_]+)\s*=\s*([^;]+);",
        re.MULTILINE,
    )
    for match in input_pattern.finditer(code):
        var_type, var_name, raw_val = match.groups()
        clean_val = raw_val.split("//")[0].strip()
        if var_type in ("int", "uint", "long", "short", "char", "uchar"):
            try:
                params[var_name] = int(clean_val)
            except ValueError:
                params[var_name] = clean_val
        elif var_type in ("double", "float"):
            try:
                params[var_name] = float(clean_val)
            except ValueError:
                params[var_name] = clean_val
        elif var_type == "bool":
            params[var_name] = clean_val.lower() in ("true", "1")
        else:
            params[var_name] = clean_val.strip("\"'")

    indicators = sorted(set(re.findall(r"\b(i[A-Z][A-Za-z0-9_]+)\b", code)))
    if indicators:
        hypothesis = (
            f"MQL5 quantitative model implementing automated execution with indicators: "
            f"{', '.join(indicators)}."
        )
    else:
        hypothesis = f"MQL5 quantitative algorithmic model parsed from {filename or 'source'}."

    return StrategyCandidate(
        id=cand_id,
        name=strat_name,
        source_repo=repo_name or "mql5-catalog",
        author="MQL5 Automated Quant",
        hypothesis=hypothesis,
        preferred_regimes=["trending_up", "trending_down", "ranging"],
        parameters=params,
        status="DISCOVERED",
    )


def parse_pinescript_strategy(
    code: str, filename: str = "", repo_name: str = ""
) -> Optional[StrategyCandidate]:
    """Extracts StrategyCandidate from TradingView PineScript (.pine)."""
    name_match = re.search(r'(?:strategy|indicator)\s*\(\s*["\']([^"\']+)["\']', code)
    if name_match:
        strat_name = name_match.group(1).strip()
    elif filename:
        strat_name = Path(filename).stem
    else:
        strat_name = "PineScript_Strategy"

    stem = Path(filename).stem.lower() if filename else "pine"
    cand_id = f"pine_{stem}"

    params: Dict[str, Any] = {}
    if filename:
        params["source_file"] = filename

    # Extract inputs: var_name = input[.type](defval, ...)
    input_pattern = re.compile(
        r"([A-Za-z0-9_]+)\s*=\s*input(?:\.(?:int|float|string|bool|session|color|symbol|timeframe|source))?\s*\(\s*([^,\)\n]+)",
        re.MULTILINE,
    )
    for match in input_pattern.finditer(code):
        var_name, raw_val = match.groups()
        clean_val = raw_val.strip()
        if "defval" in clean_val:
            defval_match = re.search(r"defval\s*=\s*([^,\)\n]+)", clean_val)
            if defval_match:
                clean_val = defval_match.group(1).strip()

        # Parse numeric or string
        if clean_val.startswith(('"', "'")) and clean_val.endswith(('"', "'")):
            params[var_name] = clean_val.strip("\"'")
        elif clean_val.lower() in ("true", "false"):
            params[var_name] = clean_val.lower() == "true"
        else:
            try:
                params[var_name] = int(clean_val)
            except ValueError:
                try:
                    params[var_name] = float(clean_val)
                except ValueError:
                    params[var_name] = clean_val.strip("\"'")

    keywords = [
        kw
        for kw in ["EMA", "SMA", "RSI", "ATR", "MACD", "VWAP", "breakout", "session", "trend"]
        if kw.lower() in code.lower()
    ]
    hypothesis = (
        f"PineScript strategy model utilizing {', '.join(keywords)} technical logic."
        if keywords
        else "PineScript algorithmic trading strategy."
    )

    return StrategyCandidate(
        id=cand_id,
        name=strat_name,
        source_repo=repo_name or "pinescript-suite",
        author="PineScript TradingView Author",
        hypothesis=hypothesis,
        preferred_regimes=["trending_up", "trending_down", "ranging"],
        parameters=params,
        status="DISCOVERED",
    )


def scan_repository_for_alphas(repo_path: Path) -> List[StrategyCandidate]:
    """Scans Python, MQL5, and PineScript files in a repository directory to extract strategy candidates."""
    repo = Path(repo_path)
    if not repo.is_dir():
        return []

    candidates: List[StrategyCandidate] = []
    ignored_dirs = {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "tests",
        "node_modules",
        "data",
        "logs",
        "cache",
        ".pytest_cache",
        ".idea",
        ".vscode",
    }

    for root, dirs, files in os.walk(str(repo), topdown=True):
        dirs[:] = [d for d in dirs if d not in ignored_dirs and not d.startswith(".")]

        for f in files:
            file_path = Path(root) / f
            suffix = file_path.suffix.lower()

            if suffix == ".py":
                try:
                    content = file_path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue

                rel_parts = [p.lower() for p in file_path.relative_to(repo).parts]
                stem_l = file_path.stem.lower()
                if (
                    any(p in ("test", "tests", "__pycache__") for p in rel_parts[:-1])
                    or stem_l.startswith("test_")
                    or stem_l.endswith("_test")
                    or stem_l in ("setup", "conftest")
                    or "harvester" in stem_l
                    or "mutator" in stem_l
                ):
                    continue
                has_signal_method = bool(
                    re.search(
                        r"def\s+(?:evaluate|on_bar|on_tick|generate_signal|generate_signals|next|signal|predict|run_backtest)\s*\(",
                        content,
                    )
                )
                class_defs = re.findall(
                    r"class\s+([A-Za-z0-9_]*(?:Strategy|Scalper|Alpha|Trader|Model|Fader|Breakout)[A-Za-z0-9_]*)\s*(?:\(([^)]*)\))?:",
                    content,
                )
                excluded_suffixes = (
                    "Error", "Exception", "Config", "Response", "Request",
                    "Schema", "Attribute", "Column", "Table", "Filter",
                    "Doc", "Metadata", "State", "Summary", "Detail", "Card",
                    "List", "Entry", "Map", "Event", "Item", "Harvester",
                    "Adapter", "Mutator",
                )
                excluded_bases = ("Exception", "BaseException", "BaseModel", "TypedDict", "Enum")
                quant_model_keywords = (
                    "Trading", "Alpha", "Pricing", "Quant", "Execution",
                    "Predict", "Signal", "Risk", "Forecast", "Market",
                    "Regime", "Valuation", "Volatility", "Trend", "Momentum",
                    "Fader", "Breakout", "Strategy", "Scalper", "Arbitrage",
                )
                for cls_name, bases in class_defs:
                    if any(cls_name.endswith(ex) for ex in excluded_suffixes):
                        continue
                    if any(b in bases for b in excluded_bases):
                        continue
                    if not has_signal_method and not cls_name.endswith(("Strategy", "Scalper", "Fader", "Breakout")):
                        continue
                    if "Model" in cls_name and not any(k in cls_name for k in quant_model_keywords):
                        continue
                    # Reject non-strategy AST classes such as *Error, *Model, config/schema
                    try:
                        from gold_trading_system.research_integrity import is_strategy_candidate

                        probe = StrategyCandidate(
                            id=f"{file_path.stem}_{cls_name.lower()}",
                            name=cls_name,
                            source_repo=repo.name,
                            author="probe",
                            hypothesis="probe",
                            preferred_regimes=[],
                        )
                        ok, _why = is_strategy_candidate(probe)
                        if not ok:
                            continue
                    except Exception:
                        pass

                    cand_id = f"{file_path.stem}_{cls_name.lower()}"
                    hypothesis = "Discovered algorithmic model from repository source code analysis."
                    doc_match = re.search(
                        rf"class\s+{cls_name}[^:]*:\s*\"\"\"(.*?)\"\"\"",
                        content,
                        re.DOTALL,
                    )
                    if doc_match:
                        hypothesis = doc_match.group(1).strip().replace("\n", " ")

                    candidates.append(
                        StrategyCandidate(
                            id=cand_id,
                            name=cls_name,
                            source_repo=repo.name,
                            author="Discovered Quant Author",
                            hypothesis=hypothesis[:200],
                            preferred_regimes=["trending_up", "trending_down", "ranging"],
                            parameters={"source_file": str(file_path.name)},
                            status="DISCOVERED",
                        )
                    )

            elif suffix == ".mq5":
                try:
                    content = file_path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                cand = parse_mql5_strategy(content, filename=file_path.name, repo_name=repo.name)
                if cand:
                    candidates.append(cand)

            elif suffix == ".pine":
                try:
                    content = file_path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                cand = parse_pinescript_strategy(content, filename=file_path.name, repo_name=repo.name)
                if cand:
                    candidates.append(cand)

    return candidates


class ResearchHunter:
    """Manages continuous alpha research and strategy cataloging."""

    def __init__(self, workspace_root: Optional[Path] = None):
        self.workspace_root = Path(workspace_root or Path.cwd())

    def discover_built_in_alphas(self) -> List[StrategyCandidate]:
        """Returns normalized candidates from institutional catalog."""
        return [StrategyCandidate.from_dict(item) for item in BUILT_IN_ALPHA_CATALOG]

    def scan_all_local_repositories(
        self, repos_dir: Path
    ) -> List[StrategyCandidate]:
        """Scans all subdirectories in the centralized repos directory."""
        candidates: List[StrategyCandidate] = []
        target = Path(repos_dir)
        if not target.is_dir():
            return candidates

        for sub in target.iterdir():
            if sub.is_dir() and not sub.name.startswith("."):
                found = scan_repository_for_alphas(sub)
                candidates.extend(found)

        return candidates

    def save_candidates(
        self, candidates: List[StrategyCandidate], out_path: Path
    ) -> Path:
        """Saves strategy candidates atomically to JSON."""
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = [c.to_dict() for c in candidates]
        temp_file = target.with_suffix(".tmp")
        temp_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temp_file.replace(target)
        return target

    def load_candidates(self, in_path: Path) -> List[StrategyCandidate]:
        """Loads candidates from JSON."""
        target = Path(in_path)
        if not target.is_file():
            return []
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            return [StrategyCandidate.from_dict(item) for item in raw]
        except (json.JSONDecodeError, OSError):
            return []
