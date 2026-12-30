"""TradingWebApp — application core behind the REST API (stdlib only)."""
from __future__ import annotations

import copy
import json
import os
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import csv
import io
import math

from . import advisor, evolution, live_auto, paper as paper_mod, performance, structure, systems_view
from .agent_activity import AgentChartController
from .agent_loop import HOLD_STATES, LOOP_STAGES, AgentLoop
from .chart_registry import VALID_KINDS as CHART_VALID_KINDS, VALID_STATES as CHART_VALID_STATES, ChartObjectRegistry
from .control_plane import ControlPlane
from .existing_systems import ExistingSystems
from .live_broker import LiveAuditLog, LiveBroker, evaluate_live_order
from .market import MarketService, TF_SECONDS
from .onchart_bridge import council, schema
from .onchart_bridge.fcc_client import FCCClient
from .onchart_bridge.memory import MemoryStore
from .onchart_bridge.skills_loader import SkillLoader
from .paper import PaperBroker

APP_NAME = "AGI Trading Terminal"
APP_VERSION = "3.2.1"
_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
AUTO_MIN_INTERVAL = 30
AUTO_MAX_INTERVAL = 600
HISTORY_LIMIT = 50


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _atomic_write_json(path: str, obj: Any) -> None:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1, default=str)
        os.replace(tmp, path)
    except OSError:
        pass


def _truthy(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_profile(profile: str) -> Dict[str, Any]:
    """Load a named profile overlay from ``trading_web/profiles/<name>.json`` or a file path."""
    raw = str(profile or "").strip()
    if not raw:
        return {}
    candidates = [raw]
    if not raw.lower().endswith(".json"):
        candidates.append(os.path.join(_MODULE_DIR, "profiles", raw + ".json"))
    else:
        candidates.append(os.path.join(_MODULE_DIR, "profiles", os.path.basename(raw)))
    for path in candidates:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError(f"profile must be a JSON object: {path}")
            return data
    raise FileNotFoundError(f"trading_web profile not found: {raw}")


def load_config(path: Optional[str] = None, overrides: Optional[Dict[str, Any]] = None,
                profile: Optional[str] = None) -> Dict[str, Any]:
    cfg_path = path or os.environ.get("TRADING_WEB_CONFIG") or os.path.join(_MODULE_DIR, "config.json")
    with open(cfg_path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    prof_name = profile if profile is not None else os.environ.get("TRADING_WEB_PROFILE")
    if prof_name:
        cfg = _deep_merge(cfg, load_profile(prof_name))
        cfg["_profile"] = str(prof_name)
    env_map = {
        "TRADING_WEB_HOST": ("host", str),
        "TRADING_WEB_PORT": ("port", int),
        "TRADING_WEB_SYMBOL": ("default_symbol", str),
        "TRADING_WEB_TIMEFRAME": ("default_timeframe", str),
        "FCC_BASE_URL": ("fcc_base_url", str),
        "FCC_API_KEY": ("fcc_api_key", str),
    }
    for env_key, (cfg_key, caster) in env_map.items():
        val = os.environ.get(env_key)
        if val:
            try:
                cfg[cfg_key] = caster(val)
            except ValueError:
                pass
    # LIVE execution is off unless explicitly enabled in config OR this env var.
    live_env = os.environ.get("TRADING_WEB_LIVE_EXECUTION_ENABLED")
    if live_env is not None:
        cfg.setdefault("safety", {})["live_execution_enabled"] = _truthy(live_env)
    evo_env = os.environ.get("TRADING_WEB_EVOLUTION_ENABLED")
    if evo_env is not None:
        cfg.setdefault("evolution", {})["enabled"] = _truthy(evo_env)
    if overrides:
        cfg = _deep_merge(cfg, overrides)
    cfg["_config_path"] = cfg_path
    return cfg


class TradingWebApp:
    def __init__(self, cfg: Dict[str, Any], state_dir: Optional[str] = None,
                 market: Optional[Any] = None, existing: Optional[Any] = None,
                 client: Optional[Any] = None, memory: Optional[MemoryStore] = None,
                 skills: Optional[SkillLoader] = None, clock=time.time,
                 start_scheduler: bool = True, broker: Optional[Any] = None):
        self.cfg = cfg
        self.clock = clock
        self.state_dir = state_dir or os.environ.get("TRADING_WEB_STATE_DIR") or os.path.join(
            os.path.dirname(_MODULE_DIR), "data", "trading_web")
        os.makedirs(self.state_dir, exist_ok=True)
        self._log_dir = os.path.join(self.state_dir, "logs")
        os.makedirs(self._log_dir, exist_ok=True)
        self._log_lock = threading.Lock()
        self._started_at = time.time()
        self._stop = threading.Event()

        self.symbols = {s["symbol"]: s for s in cfg.get("symbols", [])}
        self.timeframes = list(cfg.get("timeframes", list(TF_SECONDS.keys())))
        default_symbol = cfg.get("default_symbol") or next(iter(self.symbols), "XAUUSDc")
        default_tf = cfg.get("default_timeframe") or "M5"
        if default_symbol not in self.symbols:
            default_symbol = next(iter(self.symbols), default_symbol)
        self.watched = {"symbol": default_symbol, "timeframe": default_tf if default_tf in TF_SECONDS else "M5"}

        self.existing = existing if existing is not None else ExistingSystems(cfg, clock=clock)
        self.market = market if market is not None else MarketService(
            cfg, snapshot_provider=lambda: self.existing.collect(), clock=clock)
        self.memory = memory if memory is not None else MemoryStore(os.path.join(self.state_dir, "council"), cfg)
        skills_dir = self._resolve_skills_dir(cfg)
        self.skills = skills if skills is not None else SkillLoader(skills_dir)
        self.client = client if client is not None else FCCClient(
            base_url=cfg.get("fcc_base_url", "http://127.0.0.1:8082"),
            api_key=cfg.get("fcc_api_key", "test"),
            health_timeout=float(cfg.get("fcc_health_timeout_sec", 2.0)),
            request_timeout=float(cfg.get("fcc_request_timeout_sec", 20.0)),
            cooldown_sec=float(cfg.get("model_cooldown_sec", 15.0)),
        )
        self.paper = PaperBroker(os.path.join(self.state_dir, "paper.json"), cfg, clock=clock)

        safety = cfg.get("safety") or {}
        self.live_execution_enabled = bool(safety.get("live_execution_enabled", False))
        self.live_confirm_phrase = str(safety.get("live_confirm_phrase", "LIVE READ-ONLY"))
        self.live_execution_phrase = str(safety.get("live_execution_confirm_phrase", "XAC NHAN LIVE"))
        self.live_cfg = dict(cfg.get("live") or {})
        if "symbol_whitelist" not in self.live_cfg or self.live_cfg.get("symbol_whitelist") is None:
            self.live_cfg["symbol_whitelist"] = [self.watched["symbol"]]
        self._sl_modify_ts: Dict[str, float] = {}
        self.mode = "PAPER"  # PAPER is always the default; LIVE requires double confirm.
        self.live_broker = broker if broker is not None else LiveBroker(
            cfg, python_finder=(self.market.find_mt5_python if hasattr(self.market, "find_mt5_python") else None),
            clock=clock)
        self.live_audit = LiveAuditLog(os.path.join(self.state_dir, "live_audit.jsonl"))
        self._live_token: Optional[str] = None
        self._live_token_expires = 0.0
        self._live_armed_at = 0.0
        self._live_day_path = os.path.join(self.state_dir, "live_day_state.json")
        # Phase 4: persistent LIVE AUTO arm/circuit state + live-only performance tracking.
        self._live_auto_path = os.path.join(self.state_dir, "live_auto_state.json")
        self._live_perf_path = os.path.join(self.state_dir, "live_performance.json")
        self._live_auto_lock = threading.RLock()
        self._live_auto_state = live_auto.load_live_auto_state(self._live_auto_path, self.clock())
        # Anti-spam: track last block reason + timestamp to dedup audit events.
        self._live_auto_block_last_reason: Optional[str] = None
        self._live_auto_block_last_ts: float = 0.0
        self._live_perf = live_auto.load_live_perf(self._live_perf_path, self.clock())
        self._position_features_path = os.path.join(self.state_dir, "position_features.json")
        self._position_features_lock = threading.RLock()
        self._position_features = self._load_position_features()
        # Expire any stale arm on startup and persist the transition.
        try:
            live_auto.save_live_auto_state(self._live_auto_path, self._live_auto_state)
            live_auto.save_live_perf(self._live_perf_path, self._live_perf, self.clock())
        except Exception:  # noqa: BLE001
            pass

        acfg = cfg.get("auto_cycle") or {}
        raw_ac_syms = acfg.get("symbols")
        ac_syms = ([self.watched["symbol"]] if raw_ac_syms is None
                   else [str(s) for s in raw_ac_syms if str(s) in self.symbols])
        self.auto_cycle = {
            "enabled": bool(acfg.get("enabled", False)),
            "interval_sec": max(AUTO_MIN_INTERVAL, min(AUTO_MAX_INTERVAL, int(acfg.get("interval_sec", 60) or 60))),
            "symbols": ac_syms,
            "auto_execute": bool(acfg.get("auto_execute", True)),
            "next_cycle_at": None,
            "last_cycle_at": None,
            "last_cycle_symbols": [],
            "consecutive_failures": 0,
            "cooldown_until": None,
            "last_error": None,
        }
        self._auto_config_path = os.path.join(self.state_dir, "auto_config.json")
        self._restore_auto_config()
        if self.auto_cycle["enabled"]:
            self.auto_cycle["next_cycle_at"] = self.clock() + self.auto_cycle["interval_sec"]

        self._lock = threading.RLock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._job_order: List[str] = []
        self._latest: Dict[str, Dict[str, Any]] = {}
        self._latest_path = os.path.join(self.state_dir, "latest_verdicts.json")
        self._restore_latest()
        self._seq = 0
        self._fcc_health: Dict[str, Any] = {"healthy": False, "latency_ms": 0, "error": "not checked", "model": ""}
        self._fcc_health_at = 0.0
        self._offline_events: Dict[str, float] = {}
        self._fcc_fail_streak = int(self.auto_cycle.get("consecutive_failures") or 0)
        self._fcc_cooldown_until = float(self.auto_cycle.get("cooldown_until") or 0.0)
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tw-council")
        # Phase 3: read-only "Hỏi AGI" advisory jobs + history, watchlist cache.
        self._ask_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tw-ask")
        self._ask_jobs: Dict[str, Dict[str, Any]] = {}
        self._ask_order: List[str] = []
        self._ask_history_path = os.path.join(self.state_dir, "ask_history.jsonl")
        self._ask_history: List[Dict[str, Any]] = []
        self._load_ask_history()
        self._last_ask_at = 0.0
        self._watchlist_cache: Dict[str, Any] = {"ts": 0.0, "data": None}
        # Phase 4: self-evolution engine (bounded genome + evaluator + FCC reflection).
        self.evolution = evolution.EvolutionEngine(self.cfg, self.state_dir, memory=self.memory,
                                                   client=self.client, clock=self.clock,
                                                   outcomes=lambda: self.paper.all_closed())
        # SuperChart Phase 4: ChartObjectRegistry + AgentChartController (Only View workspace).
        self.chart_registry = ChartObjectRegistry(self.state_dir, clock=self.clock)
        self.chart_controller = AgentChartController(
            self.chart_registry,
            self.state_dir,
            default_symbol=self.watched["symbol"],
            default_timeframe=self.watched["timeframe"],
            valid_symbols=list(self.symbols.keys()),
            valid_timeframes=list(self.timeframes),
            clock=self.clock,
        )
        # LIVE AUTO order markers (magic 20261224): the controller stamps them with the app's magic,
        # and any open/closed magic 20261224 trade persisted from a previous run is reconciled on the chart.
        self.chart_controller.set_live_magic(self._live_auto_magic())
        try:
            self.reconcile_live_order_markers()
        except Exception:  # noqa: BLE001
            pass
        self.loop = AgentLoop(self)
        self.control = ControlPlane(self)
        self._wire_chart_activity()
        self._scheduler: Optional[threading.Thread] = None
        if start_scheduler:
            self._scheduler = threading.Thread(target=self._scheduler_loop, name="tw-auto-cycle", daemon=True)
            self._scheduler.start()

    def _wire_chart_activity(self) -> None:
        """Every live event carries the AI cursor at emission time; every order-fill event is mirrored
        onto the order's chart marker (LIVE magic 20261224 only -- other EAs' orders are never touched)."""
        ctl = self.chart_controller
        ctl.activity.set_cursor_provider(lambda: ctl.viewport.to_dict()["ai_cursor"])
        existing = ctl.activity._on_emit

        def _on_emit(ev: Dict[str, Any]) -> None:
            if callable(existing):
                try:
                    existing(ev)
                except Exception:  # noqa: BLE001
                    pass
            try:
                self._mirror_order_event_to_marker(ev)
            except Exception:  # noqa: BLE001
                pass

        ctl.activity._on_emit = _on_emit

    def _mirror_order_event_to_marker(self, ev: Dict[str, Any]) -> None:
        etype = str(ev.get("type") or "")
        if etype not in ("SUBMITTING_ORDER", "ORDER_FILLED", "MODIFYING_SL_TP", "ORDER_REJECTED",
                         "LIVE_REJECTED", "CLOSING_POSITION"):
            return
        oid = ev.get("object_id")
        obj = self.chart_registry.get(oid) if oid else None
        if not isinstance(obj, dict) or obj.get("kind") != "order_marker":
            return
        meta = obj.get("meta") or {}
        magic = meta.get("magic")
        if magic is None or int(magic) != int(self._live_auto_magic()):
            return
        ev_meta = ev.setdefault("meta", {})
        ev_meta.setdefault("order_marker_id", oid)
        ev_meta.setdefault("ticket", meta.get("ticket"))

    def _resolve_live_currency(self, acct: Optional[Dict[str, Any]] = None) -> str:
        """Resolve live account currency (broker snapshot -> persisted perf -> USC for *c cent symbols)."""
        if isinstance(acct, dict):
            cur = str(acct.get("currency") or "").strip().upper()
            if cur:
                return cur
        cur = str((self._live_perf or {}).get("currency") or "").strip().upper()
        if cur:
            return cur
        candidates = [str(self.watched.get("symbol") or "")]
        candidates.extend(str(s) for s in (self.live_cfg.get("symbol_whitelist") or []))
        if any(sym.strip().lower().endswith("c") for sym in candidates if sym.strip()):
            return "USC"
        return ""

    def reconcile_live_order_markers(self, live_perf: Optional[Dict[str, Any]] = None) -> int:
        """Idempotently backfill ``order_marker`` chart objects for ``magic == self._live_auto_magic()`` only.

        Strictly read-only toward MT5: reads persisted ``live_performance.json`` rows (open + last 50 closed),
        ignores ``magic 0`` and any non-app magic, and returns the count of markers created or updated.
        """
        target_magic = int(self._live_auto_magic())
        perf = self._live_perf if live_perf is None else live_perf
        if not isinstance(perf, dict):
            return 0
        existing_objs = self.chart_registry.list_objects(kind="order_marker")
        by_dedup: Dict[str, Dict[str, Any]] = {}
        by_ticket: Dict[str, Dict[str, Any]] = {}
        for obj in existing_objs:
            dk = str(obj.get("dedup_key") or "")
            if dk:
                by_dedup[dk] = obj
            tk = (obj.get("meta") or {}).get("ticket")
            if tk is not None and str(tk) != "":
                by_ticket[str(tk)] = obj

        def _is_target_magic(row: Dict[str, Any]) -> bool:
            raw = row.get("magic")
            if raw is None or raw == "":
                return False
            try:
                return int(float(raw)) == target_magic
            except (TypeError, ValueError):
                return False

        changed = 0
        open_rows = [r for r in (perf.get("open") or []) if isinstance(r, dict)]
        closed_rows = [r for r in (perf.get("closed") or [])[-50:] if isinstance(r, dict)]
        with self.chart_controller._lock:
            for row in open_rows:
                if not _is_target_magic(row) or row.get("ticket") is None or str(row.get("ticket")) == "":
                    continue
                tid = row.get("ticket")
                tkey = str(tid)
                dkey = f"live_order:{tkey}"
                ex = by_dedup.get(dkey) or by_ticket.get(tkey)
                if ex is not None and ex.get("state") == "active" and (ex.get("meta") or {}).get("status") == "filled":
                    self.chart_controller._remember_live_marker(tid, ex["id"])
                    continue
                sym = str(row.get("symbol") or self.watched["symbol"])
                tf = str(row.get("timeframe") or self.watched["timeframe"]).strip().upper()
                side_u = str(row.get("side") or "").strip().upper()
                px = float(row.get("entry") or 0.0)
                lot = float(row.get("lot") or row.get("volume") or 0.0)
                sl, tp = float(row.get("sl") or 0.0), float(row.get("tp") or 0.0)
                opened_ts = row.get("opened_ts")
                spec: Dict[str, Any] = {
                    "kind": "order_marker", "symbol": sym, "timeframe": tf,
                    "dedup_key": dkey,
                    "coords": {"t0": opened_ts, "t1": opened_ts, "p0": sl if sl else None,
                               "p1": tp if tp else None, "price": px},
                    "label": f"Filled {side_u} {lot:g} lot @ {px:g} (LIVE)",
                    "bias": "BULLISH" if side_u == "BUY" else "BEARISH",
                    "state": "active",
                    "source": {"agent_id": "agi_core", "strategy_id": "live_auto",
                               "decision_id": row.get("decision_id"), "origin": "live_auto"},
                    "meta": {"ticket": tid, "side": side_u, "entry": px, "sl": sl, "tp": tp,
                             "position_size": lot, "lot": lot, "status": "filled",
                             "magic": target_magic, "live": True, "opened_at_t": opened_ts,
                             "filled": True, "fill_price": px, "seen_open": bool(row.get("seen_open"))},
                }
                if ex is not None:
                    spec["id"] = ex["id"]
                obj = self.chart_registry.upsert(spec)
                self.chart_controller._remember_live_marker(tid, obj["id"])
                by_dedup[dkey] = obj
                by_ticket[tkey] = obj
                changed += 1

            for row in closed_rows:
                if not _is_target_magic(row) or row.get("ticket") is None or str(row.get("ticket")) == "":
                    continue
                tid = row.get("ticket")
                tkey = str(tid)
                dkey = f"live_order:{tkey}"
                ex = by_dedup.get(dkey) or by_ticket.get(tkey)
                if ex is not None and ex.get("state") == "consumed" and (ex.get("meta") or {}).get("status") == "closed":
                    self.chart_controller._remember_live_marker(tid, ex["id"])
                    continue
                sym = str(row.get("symbol") or self.watched["symbol"])
                tf = str(row.get("timeframe") or self.watched["timeframe"]).strip().upper()
                side_u = str(row.get("side") or "").strip().upper()
                entry = float(row.get("entry") or 0.0)
                exit_px = float(row.get("exit") or entry)
                lot = float(row.get("lot") or row.get("volume") or 0.0)
                sl, tp = float(row.get("sl") or 0.0), float(row.get("tp") or 0.0)
                pnl = row.get("pnl")
                reason = str(row.get("exit_reason") or "")
                opened_ts = row.get("opened_ts")
                closed_ts = row.get("closed_ts") or opened_ts
                pnl_txt = f" ({float(pnl):+.2f})" if pnl is not None else ""
                spec = {
                    "kind": "order_marker", "symbol": sym, "timeframe": tf,
                    "dedup_key": dkey,
                    "coords": {"t0": opened_ts, "t1": closed_ts, "p0": sl if sl else None,
                               "p1": tp if tp else None, "price": entry},
                    "label": f"Closed LIVE {side_u} {lot:g} @ {exit_px:g}{pnl_txt}" + (f" · {reason}" if reason else ""),
                    "bias": "BULLISH" if side_u == "BUY" else "BEARISH",
                    "state": "consumed",
                    "source": {"agent_id": "agi_core", "strategy_id": "live_auto",
                               "decision_id": row.get("decision_id"), "origin": "live_auto"},
                    "meta": {"ticket": tid, "side": side_u, "entry": entry, "sl": sl, "tp": tp,
                             "position_size": lot, "lot": lot, "status": "closed",
                             "magic": target_magic, "live": True, "opened_at_t": opened_ts,
                             "closed_at_t": closed_ts, "closed_price": exit_px,
                             "close_reason": reason, "pnl": pnl, "filled": True,
                             "fill_price": entry, "seen_open": True},
                }
                if ex is not None:
                    spec["id"] = ex["id"]
                obj = self.chart_registry.upsert(spec)
                self.chart_controller._remember_live_marker(tid, obj["id"])
                by_dedup[dkey] = obj
                by_ticket[tkey] = obj
                changed += 1
        return changed
        ev_meta.setdefault("live", True)
        if etype == "CLOSING_POSITION":
            ev_meta.setdefault("status", "closed")
        elif etype == "MODIFYING_SL_TP":
            ev_meta.setdefault("status", "modified")
        elif etype == "ORDER_FILLED":
            ev_meta.setdefault("status", "filled")
        elif etype in ("ORDER_REJECTED", "LIVE_REJECTED"):
            ev_meta.setdefault("status", "rejected")

    # ---------------------------------------------------------------- helpers
    def _log(self, level: str, text: str) -> None:
        """Append a line to <state_dir>/logs/app.log (best effort, never raises)."""
        try:
            line = f"{_iso(time.time())} [{level}] {text}\n"
            with self._log_lock:
                with open(os.path.join(self._log_dir, "app.log"), "a", encoding="utf-8") as fh:
                    fh.write(line)
        except OSError:
            pass

    # ------------------------------------------------------------ ask helpers
    def _ask_cfg(self) -> Dict[str, Any]:
        acfg = dict(self.cfg.get("ask") or {})
        acfg.setdefault("min_interval_sec", 10.0)
        acfg.setdefault("max_tokens", 1200)
        acfg.setdefault("timeout_sec", 30.0)
        acfg.setdefault("history_limit", 100)
        return acfg

    def _load_ask_history(self) -> None:
        rows: List[Dict[str, Any]] = []
        try:
            if os.path.isfile(self._ask_history_path):
                with open(self._ask_history_path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                            if isinstance(obj, dict):
                                rows.append(obj)
                        except ValueError:
                            continue
        except OSError:
            rows = []
        limit = int(self._ask_cfg().get("history_limit", 100) or 100)
        self._ask_history = rows[-limit:]

    def _save_ask_history(self) -> None:
        try:
            os.makedirs(self.state_dir, exist_ok=True)
            tmp = self._ask_history_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                for row in self._ask_history:
                    fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            os.replace(tmp, self._ask_history_path)
        except OSError:
            pass

    def _restore_auto_config(self) -> None:
        try:
            with open(self._auto_config_path, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
            if not isinstance(obj, dict):
                return
            if "enabled" in obj:
                self.auto_cycle["enabled"] = bool(obj.get("enabled"))
            if "interval_sec" in obj:
                try:
                    self.auto_cycle["interval_sec"] = max(AUTO_MIN_INTERVAL, min(AUTO_MAX_INTERVAL, int(obj["interval_sec"])))
                except (TypeError, ValueError):
                    pass
            if "symbols" in obj and isinstance(obj["symbols"], list):
                self.auto_cycle["symbols"] = [str(s) for s in obj["symbols"] if str(s) in self.symbols]
            if "auto_execute" in obj:
                self.auto_cycle["auto_execute"] = bool(obj.get("auto_execute"))
            for k in ("last_cycle_at", "cooldown_until", "consecutive_failures", "last_error"):
                if k in obj:
                    self.auto_cycle[k] = obj.get(k)
        except (OSError, ValueError):
            pass

    def _save_auto_config(self) -> None:
        with self._lock:
            data = {
                "enabled": bool(self.auto_cycle.get("enabled")),
                "interval_sec": int(self.auto_cycle.get("interval_sec") or 60),
                "symbols": list(self.auto_cycle.get("symbols") or []),
                "auto_execute": bool(self.auto_cycle.get("auto_execute", True)),
                "last_cycle_at": self.auto_cycle.get("last_cycle_at"),
                "cooldown_until": self.auto_cycle.get("cooldown_until"),
                "consecutive_failures": int(self.auto_cycle.get("consecutive_failures") or 0),
                "last_error": self.auto_cycle.get("last_error"),
            }
        _atomic_write_json(self._auto_config_path, data)

    def _restore_latest(self) -> None:
        try:
            with open(self._latest_path, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if isinstance(v, dict) and "|" in str(k):
                        self._latest[str(k)] = v
        except (OSError, ValueError):
            pass

    def _save_latest(self) -> None:
        with self._lock:
            data = {k: v for k, v in self._latest.items()}
        _atomic_write_json(self._latest_path, data)

    def _auto_symbols(self) -> List[str]:
        syms = [s for s in (self.auto_cycle.get("symbols") or []) if s in self.symbols]
        if not syms:
            syms = [self.watched["symbol"]]
        return syms

    def _max_stale_bars(self) -> float:
        data_cfg = self.cfg.get("data") if isinstance(self.cfg.get("data"), dict) else {}
        try:
            val = float(data_cfg.get("max_stale_bars", 10))
        except (TypeError, ValueError):
            val = 10.0
        if val != val or val < 0:
            val = 10.0
        return val

    def _market_stale_info(self, md: Optional[Dict[str, Any]] = None, symbol: Optional[str] = None,
                           tf: Optional[str] = None, now: Optional[float] = None) -> Dict[str, Any]:
        """Detect frozen/closed market using the latest CLOSED bar timestamp."""
        now = self.clock() if now is None else float(now)
        symbol = symbol or self.watched["symbol"]
        tf = (tf or self.watched["timeframe"]).upper()
        bar_sec = TF_SECONDS.get(tf, 300)
        max_bars = self._max_stale_bars()
        limit_sec = max_bars * bar_sec
        err = None
        if md is None:
            try:
                md = self.market.get_market(symbol, tf, 120, source="auto")
            except Exception as exc:  # noqa: BLE001
                md = None
                err = f"{type(exc).__name__}: {exc}"[:160]
        last_t = 0.0
        if isinstance(md, dict):
            try:
                closed = structure.closed_bars_from_market(md)
                if closed:
                    last_t = float(closed[-1].get("t") or 0.0)
                if last_t <= 0:
                    bars = md.get("bars") or []
                    if bars:
                        last_t = float(bars[-1].get("t") or 0.0)
                if last_t <= 0:
                    last_t = float(md.get("last_bar_time") or md.get("bar_time") or 0.0)
            except Exception:  # noqa: BLE001
                last_t = 0.0
        stale_sec = max(0, int(round(now - last_t))) if last_t > 0 else None
        stale = True if last_t <= 0 else ((now - last_t) > limit_sec)
        info = {
            "market_stale": bool(stale),
            "last_bar_time": int(last_t) if last_t > 0 else None,
            "last_bar_time_iso": _iso(last_t) if last_t > 0 else None,
            "stale_sec": stale_sec,
            "stale_limit_sec": limit_sec,
            "stale_bars": max_bars,
            "max_stale_bars": max_bars,
            "bar_seconds": bar_sec,
            "symbol": symbol,
            "timeframe": tf,
            "stale_reason": ("no_bars" if last_t <= 0 else ("market_unavailable" if err else ("stale" if stale else None))),
        }
        if err:
            info["error"] = err
        return info

    def _traded_stale_info(self, now: float) -> Dict[str, Any]:
        """Freshness of every symbol the auto cycle trades, never of the merely watched one.

        Scalar fields describe the first stale symbol (the first traded symbol when all are fresh).
        """
        infos = [self._market_stale_info(symbol=s, tf=self.watched["timeframe"], now=now) for s in self._auto_symbols()]
        stale = [i for i in infos if i.get("market_stale")]
        return {**((stale or infos)[0] if infos else {}), "market_stale": bool(stale), "stale_symbols": stale}

    def _auto_view(self, now: float) -> Dict[str, Any]:
        with self._lock:
            ac = dict(self.auto_cycle)
        nxt = ac.get("next_cycle_at")
        cool = ac.get("cooldown_until")
        try:
            stale_info = self._traded_stale_info(now)
        except Exception:  # noqa: BLE001
            stale_info = {}
        stale_info = stale_info or {}
        market_stale = bool(stale_info.get("market_stale"))
        loop_state = self.loop.state()["state"]
        safe_lock = loop_state == "SAFE_LOCK"
        hold_reason = {"EMERGENCY_STOP": "emergency_stop", "PAUSED": "agent_paused"}.get(loop_state) or (
            "safe_lock" if safe_lock else None)
        return {
            "enabled": bool(ac["enabled"]), "interval_sec": int(ac["interval_sec"]),
            "symbols": list(ac.get("symbols") or []), "effective_symbols": self._auto_symbols(),
            "auto_execute": bool(ac.get("auto_execute", True)),
            "agent_paused": loop_state == "PAUSED",
            "emergency_stop": loop_state == "EMERGENCY_STOP",
            "safe_lock": safe_lock,
            "next_cycle_at": nxt,
            "next_cycle_at_iso": _iso(nxt) if nxt else None,
            "remaining_sec": max(0, int(round(nxt - now))) if (ac["enabled"] and nxt) else None,
            "last_cycle_at": ac.get("last_cycle_at"),
            "last_cycle_at_iso": _iso(ac["last_cycle_at"]) if ac.get("last_cycle_at") else None,
            "last_cycle_symbols": list(ac.get("last_cycle_symbols") or []),
            "consecutive_failures": int(ac.get("consecutive_failures") or 0),
            "cooldown_until": cool,
            "cooldown_remaining_sec": max(0, int(round(cool - now))) if cool and cool > now else 0,
            "backing_off": bool(cool and cool > now),
            "last_error": ac.get("last_error"),
            "evolution": ac.get("evolution"),
            "market_stale": market_stale,
            "stale_data": market_stale,
            "stale_symbols": [i.get("symbol") for i in (stale_info.get("stale_symbols") or [])],
            "stale": list(stale_info.get("stale_symbols") or []),
            "last_bar_time": stale_info.get("last_bar_time"),
            "last_bar_time_iso": stale_info.get("last_bar_time_iso"),
            "stale_sec": stale_info.get("stale_sec"),
            "stale_limit_sec": stale_info.get("stale_limit_sec"),
            "stale_bars": stale_info.get("stale_bars"),
            "max_stale_bars": stale_info.get("max_stale_bars"),
            "auto_paused": bool(ac["enabled"] and (market_stale or hold_reason)),
            "paused_reason": hold_reason or ("market_stale" if market_stale else None),
            "min_interval_sec": AUTO_MIN_INTERVAL, "max_interval_sec": AUTO_MAX_INTERVAL,
        }

    @staticmethod
    def _resolve_skills_dir(cfg: Dict[str, Any]) -> str:
        raw = str(cfg.get("skills_dir") or "skills")
        if os.path.isabs(raw):
            base = raw
        else:
            cfg_dir = os.path.dirname(os.path.abspath(cfg.get("_config_path") or os.path.join(_MODULE_DIR, "config.json")))
            base = os.path.join(cfg_dir, raw)
        if os.path.isdir(base):
            return base
        return os.path.join(_MODULE_DIR, "skills")

    @staticmethod
    def _key(symbol: str, tf: str) -> str:
        return f"{symbol}|{tf}"

    def _quant_autonomous_enabled(self) -> bool:
        cc = self.cfg.get("council") or {}
        return (str(cc.get("mode") or "classic").strip().lower() == "quant_hybrid"
                and bool(cc.get("quant_fallback_enabled", False)))

    def risk_limits(self, symbol: str) -> Dict[str, Any]:
        out = dict(self.cfg.get("risk") or {})
        overrides = (self.cfg.get("risk_by_symbol") or {}).get(symbol) or {}
        out.update(overrides)
        # Phase 4: active evolution genome overrides the risk/council thresholds
        # for BOTH PAPER and LIVE (bounded 0.25..1.0% risk unless profile sets hard_max_risk_pct > 1.0).
        evo = getattr(self, "evolution", None)
        if evo is not None:
            try:
                evo_ov = dict(evo.risk_overrides())
                base_hard = float((self.cfg.get("risk") or {}).get("hard_max_risk_pct", 1.0) or 1.0)
                if base_hard > 1.0 + 1e-9:
                    evo_ov.pop("max_risk_pct", None)
                    evo_ov.pop("risk_pct", None)
                out.update(evo_ov)
            except Exception:  # noqa: BLE001
                pass
        return out

    def _validate_symbol_tf(self, symbol: str, timeframe: str) -> Optional[str]:
        if symbol not in self.symbols:
            return f"symbol không hợp lệ: {symbol}"
        if timeframe not in TF_SECONDS or (self.timeframes and timeframe not in self.timeframes):
            return f"timeframe không hợp lệ: {timeframe}"
        return None

    def _refresh_fcc_health(self, force: bool = False) -> Dict[str, Any]:
        now = self.clock()
        with self._lock:
            if not force and (now - self._fcc_health_at) < 5.0:
                return dict(self._fcc_health)
        try:
            h = self.client.health()
            if not isinstance(h, dict):
                h = {"healthy": False, "latency_ms": 0, "error": "bad health response", "model": ""}
        except Exception as exc:  # noqa: BLE001
            h = {"healthy": False, "latency_ms": 0, "error": f"{type(exc).__name__}: {exc}"[:200], "model": ""}
        h = {
            "healthy": bool(h.get("healthy")),
            "latency_ms": int(h.get("latency_ms") or 0),
            "error": h.get("error"),
            "model": str(h.get("model") or ""),
        }
        if not h["model"]:
            # FCC /health on this machine does not report the active model; use the last council's model.
            with self._lock:
                for v in reversed(list(self._latest.values())):
                    m = (v.get("fcc") or {}).get("model_used")
                    if m:
                        h["model"] = str(m)
                        break
        with self._lock:
            self._fcc_health = h
            self._fcc_health_at = self.clock()
        return dict(h)

    def _apply_paper_currency_from_md(self, md: Optional[Dict[str, Any]]) -> None:
        """Paper P&L math uses symbol tick_value/tick_size, i.e. the live MT5
        account currency. Use live account currency when available; otherwise
        keep paper.currency (config fallback). Currency is display-only and
        never mutates balances/pnl/pnl_r."""
        try:
            acct = md.get("live_account") if isinstance(md, dict) else None
            if isinstance(acct, dict):
                cur = str(acct.get("currency") or "").strip().upper()
                if cur and cur != self.paper.currency:
                    self.paper.set_currency(cur)
                    self._log("info", f"paper currency -> {cur} (live MT5 account currency)")
        except Exception:  # noqa: BLE001
            pass

    def _paper_quotes(self, md: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
        if md is None:
            try:
                md = self.market.get_market(self.watched["symbol"], self.watched["timeframe"], 120, source="auto")
            except Exception:  # noqa: BLE001
                md = None
        if md:
            self._apply_paper_currency_from_md(md)
        quotes: Dict[str, Dict[str, Any]] = {}
        if md:
            quotes[md["symbol"]] = md
            for sym, q in (md.get("other_quotes") or {}).items():
                if isinstance(q, dict):
                    quotes[sym] = q
        return quotes

    # ------------------------------------------ evaluation feature persistence
    def _load_position_features(self) -> Dict[str, Any]:
        try:
            with open(self._position_features_path, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
            if isinstance(obj, dict):
                return obj
        except (OSError, ValueError):
            pass
        return {}

    def _save_position_features(self) -> None:
        with self._position_features_lock:
            try:
                items = list(self._position_features.items())[-1000:]
                self._position_features = dict(items)
                _atomic_write_json(self._position_features_path, self._position_features)
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _decision_features(decision: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Extract bounded evaluation features from a verdict/decision dict."""
        if not isinstance(decision, dict):
            return {}
        risk_obj = decision.get("risk") if isinstance(decision.get("risk"), dict) else {}
        votes = decision.get("votes") if isinstance(decision.get("votes"), dict) else {}
        feat = decision.get("features") if isinstance(decision.get("features"), dict) else {}
        confidence = feat.get("confidence", decision.get("confidence"))
        uncertainty = feat.get("uncertainty", decision.get("uncertainty"))
        rr = feat.get("rr", risk_obj.get("rr"))
        if rr is None:
            rr = decision.get("rr")
        if rr is None or float(rr or 0.0) <= 0:
            entry = float(decision.get("entry") or 0.0)
            sl = float(decision.get("sl") or 0.0)
            tp = float(decision.get("tp") or 0.0)
            if entry > 0 and sl > 0 and tp > 0 and abs(entry - sl) > 0:
                rr = abs(tp - entry) / abs(entry - sl)
        align = feat.get("vote_alignment", votes.get("agent_alignment"))
        if align is None:
            align = decision.get("vote_alignment")
        if align is None and votes:
            try:
                bull = float(votes.get("bull", 0.0) or 0.0)
                bear = float(votes.get("bear", 0.0) or 0.0)
                act = str(decision.get("action") or decision.get("side") or "").upper()
                align = (bull - bear) if act == "BUY" else ((bear - bull) if act == "SELL" else 0.0)
            except (TypeError, ValueError):
                align = None
        sl_atr = feat.get("sl_atr", risk_obj.get("sl_atr"))
        if sl_atr is None:
            atr = float(risk_obj.get("atr") or 0.0)
            sl_dist = float(risk_obj.get("sl_distance") or 0.0)
            if atr > 0 and sl_dist > 0:
                sl_atr = sl_dist / atr
        out = {
            "confidence": confidence,
            "uncertainty": uncertainty,
            "rr": rr,
            "vote_alignment": align,
            "regime": feat.get("regime", decision.get("regime")),
            "sl_atr": sl_atr,
            "symbol": feat.get("symbol", decision.get("symbol")),
        }
        return out

    def _remember_position_features(self, position_id: Optional[str] = None,
                                    decision_id: Optional[str] = None,
                                    features: Optional[Dict[str, Any]] = None) -> None:
        if not features:
            return
        clean = {k: v for k, v in features.items() if v is not None}
        if not clean:
            return
        with self._position_features_lock:
            if position_id:
                self._position_features[f"pos:{position_id}"] = dict(clean)
            if decision_id:
                self._position_features[f"dec:{decision_id}"] = dict(clean)
        self._save_position_features()

    def _get_position_features(self, trade: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(trade, dict):
            return {}
        own = trade.get("features")
        if isinstance(own, dict) and any(own.get(k) is not None for k in ("confidence", "uncertainty", "rr")):
            return dict(own)
        pid = trade.get("position_id")
        did = trade.get("decision_id")
        with self._position_features_lock:
            if pid and isinstance(self._position_features.get(f"pos:{pid}"), dict):
                return dict(self._position_features[f"pos:{pid}"])
            if did and isinstance(self._position_features.get(f"dec:{did}"), dict):
                return dict(self._position_features[f"dec:{did}"])
        return {}

    def _record_paper_trade(self, trade: Dict[str, Any]) -> None:
        # Carry evaluation features onto the outcome row even after the decision
        # row was evicted from bounded decision memory.
        feats = self._get_position_features(trade)
        did = trade.get("decision_id")
        if not feats and did and hasattr(self.memory, "decision_by_id"):
            try:
                dec = self.memory.decision_by_id(str(did))
                feats = self._decision_features(dec) if isinstance(dec, dict) else {}
            except Exception:  # noqa: BLE001
                feats = {}
        if not feats:
            feats = {k: trade.get(k) for k in ("confidence", "uncertainty", "rr", "vote_alignment", "regime", "sl_atr")
                     if trade.get(k) is not None}
        feats = {**feats}
        for k in ("confidence", "uncertainty", "rr", "vote_alignment", "regime", "sl_atr"):
            if feats.get(k) is None and trade.get(k) is not None:
                feats[k] = trade.get(k)
        if (any(feats.get(k) is not None for k in ("confidence", "uncertainty"))
                and (feats.get("rr") is None or float(feats.get("rr") or 0.0) <= 0)):
            try:
                entry = float(trade.get("entry") or 0.0)
                sl = float(trade.get("sl") or 0.0)
                tp = float(trade.get("tp") or 0.0)
                if entry > 0 and sl > 0 and tp > 0 and abs(entry - sl) > 0:
                    feats["rr"] = round(abs(tp - entry) / abs(entry - sl), 4)
            except (TypeError, ValueError):
                pass
        if feats and feats.get("symbol") is None:
            feats["symbol"] = trade.get("symbol")
        if feats and feats.get("regime") is None:
            feats["regime"] = trade.get("regime")
        has_feats = any(feats.get(k) is not None for k in ("confidence", "uncertainty", "rr"))
        try:
            self.memory.record_outcome({
                "symbol": trade.get("symbol"), "side": trade.get("side"), "action": "PAPER",
                "source": "PAPER", "mode": "PAPER",
                "regime": trade.get("regime") or feats.get("regime") or "",
                "outcome": trade.get("outcome"), "pnl": trade.get("pnl"),
                "pnl_r": trade.get("pnl_r"), "exit_reason": trade.get("exit_reason"),
                "decision_id": did,
                "confidence": feats.get("confidence"), "uncertainty": feats.get("uncertainty"),
                "rr": feats.get("rr"), "vote_alignment": feats.get("vote_alignment"),
                "sl_atr": feats.get("sl_atr"),
                "features": feats if has_feats else None,
                "note": f"PAPER {trade.get('id')} entry={trade.get('entry')} exit={trade.get('exit')} lot={trade.get('lot')}",
            })
        except Exception:  # noqa: BLE001
            pass
        if did and hasattr(self.memory, "update_decision_outcome"):
            try:
                self.memory.update_decision_outcome(str(did), trade)
            except Exception:  # noqa: BLE001
                pass
        self._log("outcome", f"PAPER {trade.get('symbol')} {trade.get('side')} {trade.get('outcome')} "
                             f"pnl={trade.get('pnl')} R={trade.get('pnl_r')} reason={trade.get('exit_reason')}")

    def _deliver_paper_closes(self, trades: List[Dict[str, Any]], timeframe: Optional[str] = None,
                              origin: str = "broker", meta: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Hand each broker-confirmed close to memory, the journal and the chart; the ledger delivers it once."""
        for t in trades or []:
            self._record_paper_trade(t)
            result = f"{t['symbol']} {t['outcome']} {t['pnl']:+.2f} ({t['exit_reason']})"
            if origin == "broker":
                text = (f"PAPER tự động đóng {t['symbol']} {t['exit_reason']}: {t['outcome']} "
                        f"{t['pnl']:+.2f} ({t['pnl_r']:+.2f}R)")
                level = "outcome"
            elif origin == "council":
                text = f"Hội đồng → đóng PAPER {result}"
                level = "outcome"
            elif origin == "risk":
                text = f"RISK {(meta or {}).get('risk_gate')} → đóng PAPER {result}"
                level = "outcome"
            elif origin == "strategy":
                text = f"Chiến lược ({(meta or {}).get('rule')}) → đóng PAPER {result}"
                level = "outcome"
            elif origin == "emergency":
                text = f"EMERGENCY STOP → đóng PAPER {result}"
                level = "warn"
            else:
                text = (f"PAPER đóng {t['symbol']} {t['side']} {t['lot']} @ {t['exit']} → {t['outcome']} "
                        f"{t['pnl']:+.2f} ({t['exit_reason']})")
                level = "info"
            self.memory.record_event(level, text, t["symbol"])
            self.chart_controller.notify_position_closed(
                float(t.get("exit") or 0.0), side=str(t.get("side") or ""), pnl=t.get("pnl"),
                reason=str(t.get("exit_reason") or ""), symbol=t.get("symbol"), timeframe=timeframe,
                decision_id=t.get("decision_id"), t=float(t.get("closed_ts") or 0) or None, meta=meta)
        return list(trades or [])

    # --------------------------------------------------------------- health
    def health(self) -> Dict[str, Any]:
        fcc = self._refresh_fcc_health(force=False)
        md: Optional[Dict[str, Any]] = None
        try:
            md = self.market.get_market(self.watched["symbol"], self.watched["timeframe"], 120, source="auto")
            market_info = {"symbol": md["symbol"], "source": md["source"], "source_label": md["source_label"],
                           "is_live": md["is_live"], "is_demo": md["is_demo"], "stale": md["stale"],
                           "age_sec": md["age_sec"], "bid": md["bid"], "ask": md["ask"]}
        except Exception as exc:  # noqa: BLE001
            market_info = {"error": f"{type(exc).__name__}: {exc}"[:160]}
        stale_info = self._market_stale_info(md=md, now=self.clock())
        with self._lock:
            running = [j for j in self._jobs.values() if j.get("status") == "running"]
            last_seq = self._seq
        return {
            "ok": True, "status": "healthy", "service": "trading-web", "app": APP_NAME,
            "version": APP_VERSION, "uptime_sec": int(time.time() - self._started_at),
            "port": int(self.cfg.get("port", 8788)),
            "mode": self.mode, "paper_only": not self.live_execution_enabled,
            "live_execution_enabled": self.live_execution_enabled,
            "live_execution_active": self._live_session_armed(),
            "fcc": fcc, "market": market_info,
            "market_stale": bool(stale_info.get("market_stale")),
            "last_bar_time": stale_info.get("last_bar_time"),
            "last_bar_time_iso": stale_info.get("last_bar_time_iso"),
            "stale_sec": stale_info.get("stale_sec"),
            "mt5_python": self.market.find_mt5_python() if hasattr(self.market, "find_mt5_python") else None,
            "pending_jobs": len(running), "last_seq": last_seq,
            "skills": self.skills.names() if hasattr(self.skills, "names") else [],
            "memory": self.memory.stats() if hasattr(self.memory, "stats") else {},
            "auto": self._auto_view(self.clock()),
            "live_session_armed": self._live_session_armed(),
            "live_auto": self.live_auto_status(),
            "control": self.control.status(),
            "evolution": {"enabled": bool(getattr(self.evolution, "enabled", True)),
                          "generation": int(getattr(self.evolution, "state", {}).get("generation") or 0)}
            if getattr(self, "evolution", None) is not None else None,
            "server_time": _iso(time.time()),
        }

    # -------------------------------------------------------------- candles
    def get_candles(self, symbol: str, timeframe: str, limit: int = 300, source: str = "auto") -> Tuple[int, Dict[str, Any]]:
        err = self._validate_symbol_tf(symbol, timeframe)
        if err:
            return 400, {"ok": False, "error": err}
        try:
            md = self.market.get_market(symbol, timeframe, limit, source=source)
        except Exception as exc:  # noqa: BLE001
            return 500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        quotes = self._paper_quotes()
        quotes.setdefault(symbol, md)
        self._deliver_paper_closes(self.paper.mark(quotes), timeframe)
        if self.live_execution_enabled and self.mode == "LIVE" and self._live_perf.get("open"):
            try:
                self.manage_open_positions(md_by_symbol={symbol: md}, now=self.clock())
            except Exception:  # noqa: BLE001
                pass
        pv = self.paper.view(quotes)
        latest = self._latest.get(self._key(symbol, timeframe))
        levels, markers = self._levels_and_markers(symbol, timeframe, md, pv, latest)
        level_lines: List[Dict[str, Any]] = []
        if isinstance(levels, dict):
            for kind, key in (("ENTRY", "entry"), ("SL", "sl"), ("TP", "tp")):
                val = levels.get(key)
                if val is not None and float(val or 0) > 0:
                    level_lines.append({"kind": kind, "price": val, "action": levels.get("action"),
                                        "from": levels.get("from"), "veto": bool(levels.get("veto"))})
        closed_bars = structure.closed_bars_from_market(md)
        struct = structure.compute_structure(closed_bars, float(md.get("point") or 0.01), int(md.get("digits") or 2))
        return 200, {
            "ok": True, "symbol": md["symbol"], "timeframe": md["timeframe"],
            "source": md["source"], "source_label": md["source_label"], "quote_source": md["quote_source"],
            "is_live": md["is_live"], "is_demo": md["is_demo"], "stale": md["stale"],
            "age_sec": md["age_sec"], "as_of": md["as_of"], "note": md["note"],
            "bid": md["bid"], "ask": md["ask"], "mid": md.get("mid"), "last": md.get("mid"),
            "spread": md["spread"], "spread_points": md["spread_points"],
            "digits": md["digits"], "point": md["point"], "bars": md["bars"],
            "indicators": md["indicators"], "levels": levels, "level_lines": level_lines,
            "markers": markers, "structure": struct,
            "fetched_at": md["fetched_at"], "latency_ms": md["latency_ms"],
            "forming_last": md["forming_last"],
        }

    def get_structure(self, symbol: str, timeframe: str, limit: int = 300,
                      source: str = "auto") -> Tuple[int, Dict[str, Any]]:
        """GET /api/structure — swings, BOS/CHoCH, supply/demand zones, ATR context (closed candles only)."""
        err = self._validate_symbol_tf(symbol, timeframe)
        if err:
            return 400, {"ok": False, "error": err}
        try:
            md = self.market.get_market(symbol, timeframe, max(60, min(int(limit or 300), 600)), source=source)
        except Exception as exc:  # noqa: BLE001
            return 500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        closed = structure.closed_bars_from_market(md)
        st = structure.compute_structure(closed, float(md.get("point") or 0.01), int(md.get("digits") or 2))
        return 200, {
            "ok": True, "symbol": md["symbol"], "timeframe": md["timeframe"],
            "source": md["source"], "source_label": md["source_label"],
            "is_live": md["is_live"], "is_demo": md["is_demo"], "stale": md["stale"],
            "as_of": md["as_of"], "digits": md.get("digits"), "point": md.get("point"),
            "forming_last": md.get("forming_last"), "closed_bars": len(closed),
            "summary_vi": structure.structure_summary_text(st),
            "structure": st,
            "disclaimer": "Chỉ tính trên nến đã đóng (loại nến đang hình thành) — không lookahead.",
        }

    def _levels_and_markers(self, symbol: str, tf: str, md: Dict[str, Any], pv: Dict[str, Any],
                            latest: Optional[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        levels: Optional[Dict[str, Any]] = None
        actions = ("BUY", "SELL", "HOLD", "CLOSE")
        if latest and latest.get("symbol") == symbol and latest.get("action") in actions and not latest.get("risk", {}).get("veto"):
            if latest.get("action") in ("BUY", "SELL") and float(latest.get("entry") or 0) > 0:
                levels = {
                    "action": latest["action"], "side": latest.get("side"), "entry": latest.get("entry"),
                    "sl": latest.get("sl"), "tp": latest.get("tp"), "lot": latest.get("lot"),
                    "confidence": latest.get("confidence"), "from": "COUNCIL", "id": latest.get("id"),
                }
        if levels is None:
            pos = next((p for p in pv["positions"] if p.get("symbol") == symbol), None)
            if pos:
                levels = {"action": pos["side"], "side": pos["side"], "entry": pos["entry"], "sl": pos["sl"],
                          "tp": pos["tp"], "lot": pos["lot"], "confidence": pos.get("confidence"),
                          "from": "PAPER_POSITION", "id": pos.get("id")}
        if levels is not None and latest and latest.get("symbol") == symbol and latest.get("risk", {}).get("veto"):
            levels["veto"] = True
        step = TF_SECONDS.get(tf, 300)
        markers: List[Dict[str, Any]] = []
        for p in pv["positions"]:
            if p.get("symbol") != symbol:
                continue
            ts = float(p.get("opened_ts") or 0)
            markers.append({"t": int(ts // step * step), "price": p["entry"], "kind": p["side"],
                            "label": f"PAPER {p['side']} {p['lot']}", "source": "PAPER"})
        for t in pv["closed"][:20]:
            if t.get("symbol") != symbol:
                continue
            ts = float(t.get("closed_ts") or 0)
            markers.append({"t": int(ts // step * step), "price": t["exit"], "kind": "EXIT",
                            "outcome": t.get("outcome"), "label": f"{t['outcome']} {t.get('pnl_r', 0):+.2f}R",
                            "source": "PAPER"})
        return levels, markers

    # --------------------------------------------------------------- council
    def build_council_snapshot(self, symbol: str, tf: str, md: Dict[str, Any]) -> Dict[str, Any]:
        scfg = self.symbols[symbol]
        bars = md.get("bars") or []
        if md.get("forming_last") and len(bars) > 60:
            closed = bars[:-1]
        else:
            closed = list(bars)
        if len(closed) < 30:
            raise ValueError("không đủ nến đóng để chạy hội đồng")
        meta = md.get("meta") or {}
        quotes = self._paper_quotes(md)
        quotes.setdefault(symbol, md)
        pv = self.paper.view(quotes)
        positions = [
            {"ticket": p.get("id"), "symbol": p.get("symbol"), "side": p.get("side"), "lot": p.get("lot"),
             "entry": p.get("entry"), "sl": p.get("sl"), "tp": p.get("tp"), "profit": p.get("pnl", 0.0)}
            for p in pv["positions"]
        ]
        equity = float(pv["equity"])
        acct = {
            "equity": equity, "balance": float(pv["balance"]), "margin_free": equity,
            "currency": pv.get("currency", "USD"), "leverage": 100,
            "tick_size": float(meta.get("tick_size") or scfg.get("tick_size") or 0.0),
            "tick_value": float(meta.get("tick_value") or scfg.get("tick_value") or 0.0),
            "contract_size": float(meta.get("contract_size") or scfg.get("contract_size") or 1.0),
            "lot_min": float(meta.get("lot_min") or scfg.get("lot_min") or 0.01),
            "lot_step": float(meta.get("lot_step") or scfg.get("lot_step") or 0.01),
            "lot_max": float(meta.get("lot_max") or scfg.get("lot_max") or 50.0),
        }
        risk_state = {
            "daily_loss_pct": float(pv["day"]["daily_loss_pct"]),
            "open_positions": len(pv["positions"]),
            "trades_today": int(pv["stats"]["trades_today"]),
            "spread_points": float(md.get("spread_points") or 0.0),
        }
        return {
            "symbol": symbol, "timeframe": tf, "mode": "PAPER",
            "point": float(md.get("point") or scfg.get("point") or 0.01),
            "digits": int(md.get("digits") or scfg.get("digits") or 2),
            "market": {"bid": md.get("bid"), "ask": md.get("ask"), "spread_points": md.get("spread_points"),
                       "point": md.get("point"), "digits": md.get("digits"), "symbol": symbol},
            "account": acct,
            "symbol_info": {"tick_size": acct["tick_size"], "tick_value": acct["tick_value"],
                            "contract_size": acct["contract_size"], "lot_min": acct["lot_min"],
                            "lot_step": acct["lot_step"], "lot_max": acct["lot_max"]},
            "bars": closed,
            "positions": positions,
            "risk": risk_state,
            "news": "",
            "bar_time": int(closed[-1].get("t") or 0),
            "market_source": md.get("source"), "is_demo_data": md.get("is_demo"),
        }

    def _safe_wait_verdict(self, symbol: str, tf: str, reason: str) -> Dict[str, Any]:
        now = _iso(self.clock())
        v = {
            "schema_version": schema.SCHEMA_VERSION, "id": schema.new_decision_id(),
            "symbol": symbol, "timeframe": tf, "created_at": now, "bar_time": 0, "mode": "PAPER",
            "action": "WAIT", "side": "NONE", "entry": 0.0, "sl": 0.0, "tp": 0.0, "lot": 0.0,
            "risk_pct": 0.0, "confidence": 0.0, "uncertainty": 1.0, "abstain": True,
            "regime": "UNCERTAIN",
            "votes": {"bull": 0.0, "bear": 0.0, "neutral": 0.0, "bull_count": 0, "bear_count": 0, "neutral_count": 0},
            "council": [],
            "risk": {"approved": False, "veto": True, "veto_reasons": [reason], "checks": [], "caps_applied": [],
                     "risk_pct": 0.0, "lot": 0.0, "rr": 0.0, "risk_amount": 0.0, "effective_risk_pct": 0.0,
                     "llm_veto": False, "llm_reasons": [], "llm_notes": ""},
            "proposed": {"action": "WAIT", "entry": 0.0, "sl": 0.0, "tp": 0.0},
            "rationale": reason, "latency_ms": 0,
            "fcc": {"healthy": False, "model_used": "", "latency_ms": 0, "degraded": True, "error": reason, "attempts": []},
        }
        v["summary_vi"] = f"WAIT — {reason}"
        return v

    def run_council_async(self, symbol: Optional[str] = None, timeframe: Optional[str] = None,
                          source: str = "auto", auto_run: bool = False) -> Tuple[int, Dict[str, Any]]:
        symbol = symbol or self.watched["symbol"]
        tf = timeframe or self.watched["timeframe"]
        err = self._validate_symbol_tf(symbol, tf)
        if err:
            return 400, {"ok": False, "error": err}
        held = self.loop.state()["state"]
        if held in HOLD_STATES:
            return 409, {"ok": False, "error": f"agent is {held} — no council cycle", "loop_state": held}
        now = self.clock()
        with self._lock:
            for j in self._jobs.values():
                if j.get("status") == "running" and j.get("symbol") == symbol and j.get("timeframe") == tf:
                    return 202, {"ok": True, "accepted": True, "job_id": j["job_id"], "status": "running",
                                 "running": True, "dedup": True, "symbol": symbol, "timeframe": tf}
            self._seq += 1
            job_id = "job_" + uuid.uuid4().hex[:10]
            job = {
                "job_id": job_id, "symbol": symbol, "timeframe": tf, "status": "running",
                "started_at": _iso(now), "started_ts": now, "finished_at": None, "finished_ts": None,
                "error": None, "result": None, "seq": self._seq, "requested_source": source or "auto",
                "market_source": None, "dedup": False, "trigger": "auto" if auto_run else "manual",
                "auto_run": bool(auto_run),
            }
            self._jobs[job_id] = job
            self._job_order.append(job_id)
            while len(self._job_order) > 40:
                old = self._job_order[0]
                if self._jobs.get(old, {}).get("status") == "running":
                    break
                self._job_order.pop(0)
                self._jobs.pop(old, None)
        self.memory.record_event("info", f"Bắt đầu chạy hội đồng AGI {symbol} {tf}" + (" (AUTO)" if auto_run else ""), symbol)
        try:
            self._executor.submit(self._run_council_job, job_id, symbol, tf, source or "auto", auto_run)
        except RuntimeError as exc:
            with self._lock:
                job.update({"status": "error", "error": str(exc), "finished_at": _iso(self.clock()), "finished_ts": self.clock()})
            return 503, {"ok": False, "error": f"executor unavailable: {exc}"}
        return 202, {"ok": True, "accepted": True, "job_id": job_id, "status": "running",
                     "running": True, "dedup": False, "symbol": symbol, "timeframe": tf, "seq": self._seq,
                     "trigger": "auto" if auto_run else "manual"}

    def _run_council_job(self, job_id: str, symbol: str, tf: str, source: str, auto_run: bool = False) -> None:
        try:
            res = self.loop.run_cycle(symbol, tf, source, auto_run=auto_run, job_id=job_id)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            res = {"cycle_id": None, "verdict": None, "md": None, "error": f"{type(exc).__name__}: {exc}"[:240],
                   "paused": "loop_error", "stale_info": {}, "stages": {}, "stage_meta": {},
                   "execution": {"auto": bool(auto_run), "opened": False, "closed": [], "note": ""}}
        verdict, err = res.get("verdict"), res.get("error")
        stale_info = res.get("stale_info") or {}
        stale_paused = verdict is None and res.get("paused") == "stale_data"
        if verdict is None:
            if stale_paused:
                verdict = self._safe_wait_verdict(symbol, tf, f"stale_data — dữ liệu đông cứng (bar {stale_info.get('last_bar_time')}), bỏ qua thực thi AUTO")
            else:
                verdict = self._safe_wait_verdict(symbol, tf, f"LỖI HỆ THỐNG — fallback WAIT ({err})")
                res["execution"]["note"] = "LỖI HỆ THỐNG — fail-closed WAIT"
            md = res.get("md") or {}
            verdict.update({
                "market_source": md.get("source"), "market_source_label": md.get("source_label"),
                "is_demo_data": bool(md.get("is_demo")), "is_live_data": bool(md.get("is_live")),
                "auto_cycle": bool(auto_run), "job_id": job_id,
                "stale_data": bool(stale_info.get("market_stale")), "stale_sec": stale_info.get("stale_sec"),
                "last_bar_time": stale_info.get("last_bar_time"), "stale_limit_sec": stale_info.get("stale_limit_sec"),
            })
            try:
                schema.validate_verdict(verdict)
            except Exception:  # noqa: BLE001
                pass
        execution = res["execution"]
        if err and not stale_paused and "LỖI HỆ THỐNG" not in str(execution.get("note") or ""):
            failed = [s for s, o in (res.get("stages") or {}).items() if o == "error"]
            execution["note"] = f"{execution.get('note') or ''} · LỖI HỆ THỐNG — fail-closed ({', '.join(failed) or err})".strip(" ·")
        verdict["execution"] = execution
        verdict["loop"] = {"cycle_id": res.get("cycle_id"), "stages": res.get("stages") or {},
                           "paused": res.get("paused")}
        with self._lock:
            # Before the job reads as finished: the scheduler's backoff must already be in effect.
            if auto_run:
                try:
                    if err:
                        self._note_fcc_result(ok=False, error=err)
                    elif not stale_paused:
                        # A fallback verdict has no model answer behind it: it counts as a failure for the backoff.
                        quant_ok = (str(verdict.get("source") or "") in ("quant_hybrid", "quant_fallback")) and not verdict.get("fallback")
                        fcc_ok = quant_ok or (bool((verdict.get("fcc") or {}).get("healthy")) and not verdict.get("fallback"))
                        self._note_fcc_result(ok=fcc_ok, error=None if fcc_ok else str(
                            (verdict.get("fcc") or {}).get("error") or "FCC OFFLINE"))
                except OSError as exc:
                    self._log("error", f"backoff bookkeeping failed: {type(exc).__name__}: {exc}"[:200])
            job = self._jobs.get(job_id)
            verdict["seq"] = job.get("seq") if job else None
            self._latest[self._key(symbol, tf)] = verdict
        self._save_latest()
        if err:
            if not (res.get("stages") or {}).get("VALIDATE") == "ok":
                self.memory.record_decision(verdict)
            self.memory.record_event("error", f"Hội đồng lỗi {symbol} {tf}: {err}", symbol)
            self._log("error", f"council error {symbol} {tf}: {err}")
        else:
            try:
                if hasattr(self.memory, "update_decision"):
                    self.memory.update_decision(str(verdict.get("id")), {
                        "execution": execution, "auto_cycle": bool(auto_run),
                        "stale_data": bool(stale_info.get("market_stale")),
                        "stale_sec": stale_info.get("stale_sec"),
                        "last_bar_time": stale_info.get("last_bar_time"),
                        "summary_vi": verdict.get("summary_vi"), "proposed": verdict.get("proposed"),
                        "votes": verdict.get("votes"),
                    })
            except Exception:  # noqa: BLE001
                self._log("error", "decision bookkeeping failed: " + traceback.format_exc()[-300:])
            self.memory.record_event("info", f"Hội đồng xong {symbol} {tf}: {verdict.get('summary_vi', '')[:140]}"
                                             + (f" · AUTO: {execution.get('note', '')}" if auto_run else ""), symbol)
            self._log("info", f"council done {symbol} {tf} action={verdict.get('action')} auto={auto_run} "
                              f"exec={execution.get('note')} stages={res.get('stages')}")
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.update({"status": "error" if err else "done", "finished_at": _iso(self.clock()),
                            "finished_ts": self.clock(), "result": verdict,
                            "market_source": verdict.get("market_source"), "error": err})

    # ------------------------------------------------------- phase 4 LIVE AUTO
    def _live_auto_magic(self) -> int:
        try:
            return int(self.live_cfg.get("magic", live_auto.DEFAULT_MAGIC) or live_auto.DEFAULT_MAGIC)
        except (TypeError, ValueError):
            return live_auto.DEFAULT_MAGIC

    def _live_auto_ttl(self) -> int:
        try:
            ttl = int(self.live_cfg.get("auto_arm_ttl_sec", live_auto.DEFAULT_ARM_TTL_SEC) or live_auto.DEFAULT_ARM_TTL_SEC)
            return max(30, min(365 * 24 * 3600, ttl))
        except (TypeError, ValueError):
            return live_auto.DEFAULT_ARM_TTL_SEC

    def _persist_live_auto_state(self) -> None:
        live_auto.save_live_auto_state(self._live_auto_path, self._live_auto_state)

    def _persist_live_perf(self, now: Optional[float] = None) -> None:
        live_auto.save_live_perf(self._live_perf_path, self._live_perf, self.clock() if now is None else now)

    def _live_perf_ensure_day(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = self.clock() if now is None else float(now)
        today = live_auto.day_str(now)
        day = self._live_perf.setdefault("day", {})
        if day.get("date") != today:
            streak = int(day.get("consecutive_losses") or 0)
            self._live_perf["day"] = {
                "date": today, "trades": 0, "realized_pnl": 0.0,
                "consecutive_losses": streak, "errors": 0, "last_attempt_ts": {},
                "last_entry_ts": {}, "last_entry_bar_ts": {},
            }
        else:
            day.setdefault("last_entry_ts", {})
            day.setdefault("last_entry_bar_ts", {})
        return self._live_perf["day"]

    def _trip_live_auto_circuit(self, reason: str, detail: Optional[Dict[str, Any]] = None,
                                now: Optional[float] = None) -> None:
        now = self.clock() if now is None else float(now)
        today = live_auto.day_str(now)
        with self._live_auto_lock:
            st = self._live_auto_state
            already = bool(st.get("circuit_open")) and st.get("circuit_date") == today and st.get("circuit_reason") == reason
            was_armed = bool(st.get("armed"))
            st.update({
                "armed": False, "circuit_open": True, "circuit_reason": reason,
                "circuit_date": today, "circuit_tripped_at": live_auto.iso_utc(now),
                "updated_at": live_auto.iso_utc(now),
            })
            self._persist_live_auto_state()
        if not already:
            self.live_audit.append("live_auto_circuit_breaker", {
                "reason": reason, "date": today, "detail": detail or {}, "was_armed": was_armed,
                "auto_disarmed": True,
            })
            try:
                self.memory.record_event("warn", f"LIVE AUTO CIRCUIT BREAKER ({reason}) — đã tự disarm và khoá LIVE AUTO hết ngày {today}", "")
            except Exception:  # noqa: BLE001
                pass
            self._log("warn", f"live auto circuit breaker reason={reason} date={today} detail={detail}")

    def _refresh_live_auto_state(self, now: Optional[float] = None, audit: bool = True) -> Dict[str, Any]:
        now = self.clock() if now is None else float(now)
        today = live_auto.day_str(now)
        events: List[Tuple[str, Dict[str, Any]]] = []
        with self._live_auto_lock:
            st = self._live_auto_state
            # 1) expiry auto-disarm
            if st.get("armed"):
                try:
                    exp = float(st.get("expires_at") or 0.0)
                except (TypeError, ValueError):
                    exp = 0.0
                if exp <= 0 or now >= exp:
                    st["armed"] = False
                    st["last_expired_at"] = live_auto.iso_utc(now)
                    st["updated_at"] = live_auto.iso_utc(now)
                    events.append(("live_auto_expired", {"expires_at": st.get("expires_at")}))
            # 2) new day clears circuit breaker lock
            if st.get("circuit_open") and st.get("circuit_date") != today:
                st.update({"circuit_open": False, "circuit_reason": None,
                           "circuit_date": None, "circuit_tripped_at": None})
                st["updated_at"] = live_auto.iso_utc(now)
                events.append(("live_auto_circuit_reset_new_day", {"date": today}))
            # 3) streak/error breaker from persisted live performance
            day = self._live_perf_ensure_day(now)
            max_losses = int(float(self.live_cfg.get("max_consecutive_losses", 2) or 2))
            max_errors = int(float(self.live_cfg.get("max_errors", 5) or 5))
            breaker_reason = None
            if int(day.get("consecutive_losses") or 0) >= max_losses:
                breaker_reason = "max_consecutive_losses"
            elif int(day.get("errors") or 0) >= max_errors:
                breaker_reason = "too_many_errors"
            if breaker_reason and not (st.get("circuit_open") and st.get("circuit_date") == today):
                st.update({
                    "armed": False, "circuit_open": True, "circuit_reason": breaker_reason,
                    "circuit_date": today, "circuit_tripped_at": live_auto.iso_utc(now),
                    "updated_at": live_auto.iso_utc(now),
                })
                if not any(e[0] == "live_auto_circuit_breaker" for e in events):
                    events.append(("live_auto_circuit_breaker", {
                        "reason": breaker_reason, "date": today,
                        "consecutive_losses": day.get("consecutive_losses"), "errors": day.get("errors"),
                    }))
            self._persist_live_auto_state()
        if audit:
            for ev, data in events:
                self.live_audit.append(ev, data)
                if ev == "live_auto_expired":
                    try:
                        self.memory.record_event("warn", "LIVE AUTO đã hết hạn arm — tự động disarm", "")
                    except Exception:  # noqa: BLE001
                        pass
                    self._log("warn", "live auto arm expired — auto-disarmed")
            if events:
                self._persist_live_perf(now)
        with self._live_auto_lock:
            return copy.deepcopy(self._live_auto_state)

    def _should_isolate_magic_pnl(self, all_positions: Optional[List[Dict[str, Any]]] = None) -> bool:
        """True when daily loss stop must isolate AGI's own magic P&L from shared-account EAs."""
        if bool(self.live_cfg.get("isolate_magic_pnl", False)):
            return True
        if float(self.live_cfg.get("min_target_lot") or 0.0) > 0:
            return True
        if float(self.live_cfg.get("target_equity_usc") or 0.0) > 0:
            return True
        magic = self._live_auto_magic()
        for p in all_positions or []:
            if not isinstance(p, dict):
                continue
            try:
                if int(float(p.get("magic") or 0)) != magic:
                    return True
            except (TypeError, ValueError):
                return True
        return False

    def _own_positions_from_list(self, positions: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        magic = self._live_auto_magic()
        out: List[Dict[str, Any]] = []
        for p in positions or []:
            if not isinstance(p, dict):
                continue
            try:
                if int(float(p.get("magic") or 0)) == magic:
                    out.append(p)
            except (TypeError, ValueError):
                continue
        return out

    def _check_live_target_lock(self, account: Dict[str, Any], own_positions: List[Dict[str, Any]],
                                now: Optional[float] = None) -> bool:
        """Auto-disarm and persist target_locked when equity >= target_equity_usc and no own position is open."""
        now = self.clock() if now is None else float(now)
        try:
            target_eq = float(self.live_cfg.get("target_equity_usc") or 0.0)
        except (TypeError, ValueError):
            target_eq = 0.0
        with self._live_auto_lock:
            st = self._live_auto_state
            if st.get("target_locked"):
                return True
        if target_eq <= 0:
            return False
        equity = float((account or {}).get("equity") or (account or {}).get("balance") or 0.0)
        if equity < target_eq or len(own_positions or []) > 0:
            return False
        with self._live_auto_lock:
            st = self._live_auto_state
            if st.get("target_locked"):
                return True
            st.update({
                "armed": False,
                "target_locked": True,
                "target_reached_at": live_auto.iso_utc(now),
                "target_reached_equity": round(equity, 4),
                "updated_at": live_auto.iso_utc(now),
            })
            self._persist_live_auto_state()
        self.live_audit.append("live_auto_target_reached", {
            "target_equity_usc": target_eq, "equity": round(equity, 4),
            "magic": self._live_auto_magic(), "auto_disarmed": True,
        })
        try:
            self.memory.record_event(
                "warn",
                f"ĐẠT MỤC TIÊU x10: equity={equity:.2f} >= {target_eq:.2f} USC — tự động disarm & khoá LIVE AUTO",
                self.watched["symbol"],
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            self.chart_controller.emit_stage(
                "tgt_" + uuid.uuid4().hex[:8], "MONITOR", "target_reached",
                symbol=self.watched["symbol"], timeframe=self.watched["timeframe"],
                label=f"Target reached {equity:.2f} >= {target_eq:.2f} USC — LIVE AUTO locked",
                meta={"equity": round(equity, 4), "target_equity_usc": target_eq, "target_locked": True},
            )
        except Exception:  # noqa: BLE001
            pass
        self._log("warn", f"LIVE AUTO TARGET REACHED equity={equity:.2f} >= {target_eq:.2f} — target_locked=True")
        return True

    def manage_open_positions(self, snap: Optional[Dict[str, Any]] = None,
                              md_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
                              now: Optional[float] = None) -> List[Dict[str, Any]]:
        """Broker-side Breakeven (+1.0R) & ATR trailing stop (+1.8R), strictly own magic on XAUUSDc."""
        now = self.clock() if now is None else float(now)
        if not (self.live_execution_enabled and self.mode == "LIVE"):
            return []
        if not hasattr(self.live_broker, "modify_position_sltp"):
            return []
        if snap is None:
            try:
                snap = self.live_broker.snapshot(force=False)
            except Exception:  # noqa: BLE001
                return []
        if not isinstance(snap, dict) or not snap.get("ok"):
            return []
        magic = self._live_auto_magic()
        quotes = snap.get("quotes") or {}
        own_positions = self._own_positions_from_list(snap.get("positions") or [])
        if not own_positions:
            return []
        cooldown = max(15.0, float(self.live_cfg.get("modify_cooldown_sec", 15.0) or 15.0))
        be_r = float(self.live_cfg.get("trailing_be_r", 1.0) or 1.0)
        start_r = float(self.live_cfg.get("trailing_start_r", 1.8) or 1.8)
        atr_mult = float(self.live_cfg.get("trailing_atr_mult", 1.0) or 1.0)
        be_buf = float(self.live_cfg.get("trailing_be_atr_buffer", 0.15) or 0.15)
        actions: List[Dict[str, Any]] = []
        for pos in own_positions:
            sym = str(pos.get("symbol") or "").strip()
            if sym != "XAUUSDc":
                continue
            try:
                pos_magic = int(float(pos.get("magic") or 0))
                ticket = int(pos.get("ticket") or 0)
            except (TypeError, ValueError):
                continue
            if pos_magic != magic or ticket <= 0:
                continue
            last_mod = float(self._sl_modify_ts.get(str(ticket), 0.0) or 0.0)
            if last_mod and (now - last_mod) < cooldown:
                continue
            side = str(pos.get("side") or "").strip().upper()
            entry = float(pos.get("entry") or pos.get("price_open") or 0.0)
            cur_sl = float(pos.get("sl") or 0.0)
            cur_tp = float(pos.get("tp") or 0.0)
            q = quotes.get(sym) or {}
            scfg = self.symbols.get(sym) or {}
            point = float(q.get("point") or scfg.get("point") or 0.001)
            digits = int(q.get("digits") or scfg.get("digits") or 3)
            stops_level = int(q.get("stops_level") or 0)
            spread_points = float(q.get("spread_points") or 0.0)
            bid = float(q.get("bid") or 0.0)
            ask = float(q.get("ask") or 0.0)
            cur_px = (bid if side == "BUY" else ask) or float(pos.get("price") or pos.get("price_current") or 0.0)
            if entry <= 0 or cur_px <= 0:
                continue
            md = (md_by_symbol or {}).get(sym)
            if md is None:
                try:
                    md = self.market.get_market(sym, self.watched["timeframe"], 120, source="auto")
                except Exception:  # noqa: BLE001
                    md = None
            atr = float(((md or {}).get("indicators") or {}).get("atr14") or 0.0)
            if atr <= 0:
                continue
            tracked = None
            with self._live_auto_lock:
                for tr in self._live_perf.get("open") or []:
                    try:
                        if int(tr.get("ticket")) == ticket:
                            tracked = tr
                            break
                    except (TypeError, ValueError):
                        continue
            init_dist = 0.0
            if tracked is not None:
                init_dist = float(tracked.get("initial_risk_dist") or 0.0)
                if init_dist <= 0 and float(tracked.get("initial_sl") or 0.0) > 0:
                    init_dist = abs(entry - float(tracked.get("initial_sl") or 0.0))
            if init_dist <= 0 and cur_sl > 0:
                if (side == "BUY" and cur_sl < entry) or (side == "SELL" and cur_sl > entry):
                    init_dist = abs(entry - cur_sl)
            if init_dist <= 0:
                init_dist = atr * float((self.cfg.get("risk") or {}).get("default_sl_atr", 1.15) or 1.15)
            plan = live_auto.compute_trailing_sl(
                side=side, entry=entry, current_sl=cur_sl, current_tp=cur_tp,
                current_price=cur_px, initial_risk_dist=init_dist, atr=atr,
                point=point, digits=digits, stops_level=stops_level, spread_points=spread_points,
                trailing_be_r=be_r, trailing_start_r=start_r, trailing_atr_mult=atr_mult, be_atr_buffer=be_buf,
            )
            if not plan.get("should_modify"):
                continue
            new_sl = float(plan["new_sl"])
            res = self.live_broker.modify_position_sltp(ticket, sl=new_sl, tp=cur_tp, symbol=sym, magic=magic)
            if res.get("ok"):
                self._sl_modify_ts[str(ticket)] = now
                if tracked is not None:
                    with self._live_auto_lock:
                        if not tracked.get("initial_sl") and cur_sl > 0:
                            tracked["initial_sl"] = cur_sl
                        if not tracked.get("initial_risk_dist"):
                            tracked["initial_risk_dist"] = round(init_dist, 6)
                        tracked["sl"] = new_sl
                        tracked["trailing_stage"] = plan.get("stage")
                        self._persist_live_perf(now)
                audit_data = {
                    "ticket": ticket, "symbol": sym, "side": side, "magic": magic,
                    "stage": plan.get("stage"), "unrealized_r": plan.get("unrealized_r"),
                    "old_sl": cur_sl, "new_sl": new_sl, "tp": cur_tp, "atr": round(atr, 6),
                    "entry": entry, "current_price": cur_px,
                }
                self.live_audit.append("live_sl_trailed", audit_data)
                try:
                    marker = self.chart_controller.live_marker_for_ticket(ticket)
                    oid = marker["id"] if isinstance(marker, dict) else None
                    self.chart_controller.notify_sl_tp_modified(
                        sl=new_sl, tp=cur_tp, symbol=sym, timeframe=self.watched["timeframe"],
                        object_id=oid, ticket=ticket, t=now,
                    )
                except Exception:  # noqa: BLE001
                    pass
                self._log("trade", f"LIVE SL TRAILED ticket={ticket} {plan.get('stage')} {cur_sl}->{new_sl} ({plan.get('unrealized_r')}R)")
                actions.append(audit_data)
        return actions

    def _live_auto_armed(self, now: Optional[float] = None) -> bool:
        st = self._refresh_live_auto_state(now=now, audit=True)
        try:
            exp = float(st.get("expires_at") or 0.0)
        except (TypeError, ValueError):
            exp = 0.0
        now = self.clock() if now is None else float(now)
        return bool(st.get("armed") and not st.get("circuit_open") and not st.get("target_locked") and exp > now)

    def _check_live_circuit_breakers(self, account: Dict[str, Any], now: Optional[float] = None,
                                     positions: Optional[List[Dict[str, Any]]] = None) -> bool:
        """Trip (and persist) circuit breaker on daily loss stop / streak / errors.
        Returns True when the live auto lock is active.

        On shared accounts (or when x10 isolation is active), ``daily_loss_stop_pct``
        is computed strictly from AGI's own closed + floating P&L (``magic == self.magic``).
        """
        now = self.clock() if now is None else float(now)
        st = self._refresh_live_auto_state(now=now, audit=True)
        today = live_auto.day_str(now)
        if st.get("circuit_open") and st.get("circuit_date") == today:
            return True
        day_state = self._live_day_state(account)
        day = self._live_perf_ensure_day(now)
        start_eq = float(day_state.get("start_equity") or 0.0)
        equity = float(account.get("equity") or account.get("balance") or 0.0)
        limit = float(self.live_cfg.get("daily_loss_stop_pct", 3.0) or 3.0)
        isolated = self._should_isolate_magic_pnl(positions)
        own_detail: Dict[str, Any] = {}
        if isolated:
            own_positions = self._own_positions_from_list(positions)
            own_info = live_auto.compute_own_daily_loss_pct(account, own_positions, day, day_state)
            daily_loss_pct = own_info["daily_loss_pct"]
            own_detail = {"isolated_magic_pnl": True, **own_info}
        else:
            daily_loss_pct = max(0.0, (start_eq - equity) / start_eq * 100.0) if start_eq > 0 else 0.0
        if daily_loss_pct >= limit:
            self._trip_live_auto_circuit("daily_loss_stop", {
                "daily_loss_pct": round(daily_loss_pct, 3), "limit": limit,
                "start_equity": start_eq, "equity": equity, **own_detail,
            }, now=now)
            return True
        max_losses = int(float(self.live_cfg.get("max_consecutive_losses", 2) or 2))
        max_errors = int(float(self.live_cfg.get("max_errors", 5) or 5))
        if int(day.get("consecutive_losses") or 0) >= max_losses:
            self._trip_live_auto_circuit("max_consecutive_losses", {
                "consecutive_losses": day.get("consecutive_losses"), "limit": max_losses}, now=now)
            return True
        if int(day.get("errors") or 0) >= max_errors:
            self._trip_live_auto_circuit("too_many_errors", {"errors": day.get("errors"), "limit": max_errors}, now=now)
            return True
        return False

    def _record_live_closed_trade(self, trade: Dict[str, Any], perf: Dict[str, Any],
                                  now: Optional[float] = None) -> None:
        now = self.clock() if now is None else float(now)
        closed = dict(trade)
        closed["closed_at"] = live_auto.iso_utc(now)
        closed["closed_ts"] = now
        perf["closed"].append(closed)
        perf["closed"] = perf["closed"][-1000:]
        day = self._live_perf_ensure_day(now)
        pnl = float(closed.get("pnl") or 0.0)
        day["realized_pnl"] = round(float(day.get("realized_pnl") or 0.0) + pnl, 4)
        oc = str(closed.get("outcome") or "").upper()
        if oc == "LOSS":
            day["consecutive_losses"] = int(day.get("consecutive_losses") or 0) + 1
        elif oc == "WIN":
            day["consecutive_losses"] = 0
        self.live_audit.append("live_auto_trade_closed", {
            "ticket": closed.get("ticket"), "symbol": closed.get("symbol"), "side": closed.get("side"),
            "lot": closed.get("lot"), "pnl": closed.get("pnl"), "pnl_r": closed.get("pnl_r"),
            "outcome": closed.get("outcome"), "exit_reason": closed.get("exit_reason"),
            "source": closed.get("source", "LIVE_AUTO"), "magic": closed.get("magic"),
        })
        # LIVE AUTO closed trades also become outcome rows in the shared memory
        # store (marked LIVE / LIVE_AUTO vs PAPER) with the decision features.
        feats = closed.get("features") if isinstance(closed.get("features"), dict) else {}
        if not feats:
            feats = self._get_position_features(closed)
        feats = {**feats} if feats else {}
        if feats:
            if feats.get("symbol") is None:
                feats["symbol"] = closed.get("symbol")
            if feats.get("regime") is None:
                feats["regime"] = closed.get("regime")
        has_feats = any(feats.get(k) is not None for k in ("confidence", "uncertainty", "rr"))
        try:
            self.memory.record_outcome({
                "symbol": closed.get("symbol"), "side": closed.get("side"), "action": "LIVE",
                "source": closed.get("source", "LIVE_AUTO"), "mode": "LIVE", "is_live": True,
                "regime": closed.get("regime") or feats.get("regime") or "",
                "outcome": closed.get("outcome"), "pnl": closed.get("pnl"),
                "pnl_r": closed.get("pnl_r"), "exit_reason": closed.get("exit_reason"),
                "decision_id": closed.get("decision_id"), "ticket": closed.get("ticket"),
                "confidence": feats.get("confidence"), "uncertainty": feats.get("uncertainty"),
                "rr": feats.get("rr"), "vote_alignment": feats.get("vote_alignment"),
                "sl_atr": feats.get("sl_atr"),
                "features": feats if has_feats else None,
                "note": (f"LIVE_AUTO {closed.get('id')} ticket={closed.get('ticket')} entry={closed.get('entry')} "
                         f"exit={closed.get('exit')} lot={closed.get('lot')} magic={closed.get('magic')}"),
            })
            did = closed.get("decision_id")
            if did and hasattr(self.memory, "update_decision_outcome"):
                self.memory.update_decision_outcome(str(did), closed)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.memory.record_event("outcome" if oc != "LOSS" else "warn",
                                     f"LIVE AUTO đóng {closed.get('symbol')} {closed.get('side')} {oc} {pnl:+.2f} ({closed.get('exit_reason')})",
                                     str(closed.get("symbol") or ""))
        except Exception:  # noqa: BLE001
            pass
        self._log("trade", f"LIVE AUTO CLOSED {closed.get('symbol')} {closed.get('side')} ticket={closed.get('ticket')} "
                           f"{oc} pnl={pnl} R={closed.get('pnl_r')} reason={closed.get('exit_reason')}")
        max_losses = int(float(self.live_cfg.get("max_consecutive_losses", 2) or 2))
        if oc == "LOSS" and int(day.get("consecutive_losses") or 0) >= max_losses:
            self._trip_live_auto_circuit("max_consecutive_losses", {
                "consecutive_losses": day.get("consecutive_losses"), "limit": max_losses,
                "ticket": closed.get("ticket")}, now=now)

    def _sync_live_performance(self, snap: Optional[Dict[str, Any]] = None, now: Optional[float] = None,
                               force: bool = False) -> Dict[str, Any]:
        """Sync tracked LIVE AUTO trades with broker positions/deal history.

        Broker-side SL/TP closes are detected when a tracked ticket disappears
        from our magic's open positions; PnL comes from MT5 deal history when
        available, else inferred from the last quote.  PAPER stats untouched.
        """
        now = self.clock() if now is None else float(now)
        if not force:
            last = float(getattr(self, "_live_perf_last_sync", 0.0) or 0.0)
            if last and (now - last) < 1.5:
                return live_auto.compute_perf_summary(self._live_perf, now)
        self._live_perf_last_sync = now
        magic = self._live_auto_magic()
        perf = self._live_perf
        with self._live_auto_lock:
            self._live_perf_ensure_day(now)
            if snap is None:
                try:
                    snap = self.live_broker.snapshot(force=False)
                except Exception as exc:  # noqa: BLE001
                    return live_auto.compute_perf_summary(perf, now)
            if not isinstance(snap, dict) or not snap.get("ok"):
                return live_auto.compute_perf_summary(perf, now, default_currency=self._resolve_live_currency())
            changed = False
            acct_snap = snap.get("account") if isinstance(snap.get("account"), dict) else None
            if acct_snap:
                acct_ccy = str(acct_snap.get("currency") or "").strip().upper()
                if acct_ccy and perf.get("currency") != acct_ccy:
                    perf["currency"] = acct_ccy
                    changed = True
            positions = [p for p in (snap.get("positions") or []) if isinstance(p, dict)]
            own_positions = []
            for p in positions:
                try:
                    if int(float(p.get("magic") or 0)) == int(magic):
                        own_positions.append(p)
                except (TypeError, ValueError):
                    continue
            open_tickets = set()
            for p in own_positions:
                try:
                    open_tickets.add(int(p.get("ticket")))
                except (TypeError, ValueError):
                    pass
            quotes = snap.get("quotes") or {}
            tracked = list(perf.get("open") or [])
            to_close: List[Dict[str, Any]] = []
            for tr in tracked:
                if not isinstance(tr, dict):
                    continue
                try:
                    tid = int(tr.get("ticket")) if tr.get("ticket") is not None else None
                except (TypeError, ValueError):
                    tid = None
                if tid is not None and tid in open_tickets:
                    if not tr.get("seen_open"):
                        tr["seen_open"] = True
                        changed = True
                        try:
                            self.chart_controller.notify_live_marker_filled(
                                tid, price=float(tr.get("entry") or 0.0) or None,
                                decision_id=tr.get("decision_id"))
                        except Exception:  # noqa: BLE001
                            pass
                    q = quotes.get(str(tr.get("symbol") or "")) or {}
                    bid = float(q.get("bid") or 0.0)
                    ask = float(q.get("ask") or 0.0)
                    if bid > 0 and ask > 0:
                        tr["last_mark"] = round((bid + ask) / 2.0, 8)
                    continue
                # Not present in our magic's open positions → candidate closed.
                to_close.append(tr)
            if not to_close:
                if changed:
                    self._persist_live_perf(now)
                return live_auto.compute_perf_summary(perf, now)
            deals: List[Dict[str, Any]] = []
            hist_ok = False
            history_fn = getattr(self.live_broker, "history", None)
            if callable(history_fn):
                try:
                    since = min([float(t.get("opened_ts") or now) for t in to_close] + [now]) - 300.0
                    hres = history_fn(since, magic)
                    if isinstance(hres, dict) and hres.get("ok") and isinstance(hres.get("deals"), list):
                        deals = hres["deals"]
                        hist_ok = True
                    elif isinstance(hres, list):
                        deals = hres
                        hist_ok = True
                except Exception:  # noqa: BLE001
                    hist_ok = False
            for tr in to_close:
                tid = tr.get("ticket")
                deal = live_auto.summarize_deals_for_position(deals, tid) if (hist_ok and tid is not None) else None
                age = now - float(tr.get("opened_ts") or now)
                if deal is None and not tr.get("seen_open") and age < 300.0:
                    # Grace period: mock/exotic brokers may not echo positions for a new order.
                    continue
                symbol = str(tr.get("symbol") or "")
                side = str(tr.get("side") or "").upper()
                lot = float(tr.get("lot") or tr.get("volume") or 0.0)
                entry = float(tr.get("entry") or 0.0)
                sl = float(tr.get("sl") or 0.0)
                tp = float(tr.get("tp") or 0.0)
                vpp = float(tr.get("vpp") or 100.0)
                risk_amount = float(tr.get("risk_amount") or 0.0)
                if deal is not None:
                    pnl = float(deal.get("pnl") or 0.0)
                    exit_price = float(deal.get("exit") or 0.0)
                    exit_reason = "BROKER_SL_TP_OR_CLOSE"
                else:
                    q = quotes.get(symbol) or {}
                    bid = float(q.get("bid") or 0.0)
                    ask = float(q.get("ask") or 0.0)
                    exit_price = bid if side == "BUY" else ask
                    if exit_price <= 0:
                        exit_price = float(tr.get("last_mark") or entry)
                    direction = 1.0 if side == "BUY" else -1.0
                    pnl = (exit_price - entry) * direction * lot * vpp
                    exit_reason = "BROKER_CLOSED"
                    if side == "BUY":
                        if sl > 0 and exit_price <= sl + 1e-9:
                            exit_reason = "SL_HIT"
                        elif tp > 0 and exit_price >= tp - 1e-9:
                            exit_reason = "TP_HIT"
                    else:
                        if sl > 0 and exit_price >= sl - 1e-9:
                            exit_reason = "SL_HIT"
                        elif tp > 0 and exit_price <= tp + 1e-9:
                            exit_reason = "TP_HIT"
                pnl = round(pnl, 4)
                if pnl > 0.0001:
                    outcome = "WIN"
                elif pnl < -0.0001:
                    outcome = "LOSS"
                else:
                    outcome = "BE"
                pnl_r = round(pnl / risk_amount, 4) if risk_amount > 0 else 0.0
                tr_feats = tr.get("features") if isinstance(tr.get("features"), dict) else {}
                tr_feats = dict(tr_feats)
                if tr_feats.get("rr") is None or float(tr_feats.get("rr") or 0.0) <= 0:
                    init_sl_f = float(tr.get("initial_sl") or sl or 0.0)
                    if entry > 0 and init_sl_f > 0 and tp > 0 and abs(entry - init_sl_f) > 0:
                        tr_feats["rr"] = round(abs(tp - entry) / abs(entry - init_sl_f), 4)
                if tr_feats.get("regime") is None and tr.get("regime"):
                    tr_feats["regime"] = tr.get("regime")
                if tr_feats.get("symbol") is None:
                    tr_feats["symbol"] = symbol
                closed_row = {
                    "id": "lt_" + uuid.uuid4().hex[:10],
                    "ticket": tid, "symbol": symbol, "side": side, "lot": lot,
                    "entry": entry, "exit": exit_price, "sl": sl, "tp": tp,
                    "pnl": pnl, "pnl_r": pnl_r, "outcome": outcome,
                    "exit_reason": exit_reason, "magic": magic,
                    "decision_id": tr.get("decision_id"), "source": "LIVE_AUTO",
                    "regime": tr.get("regime") or tr_feats.get("regime") or "",
                    "confidence": tr_feats.get("confidence"), "uncertainty": tr_feats.get("uncertainty"),
                    "rr": tr_feats.get("rr"), "vote_alignment": tr_feats.get("vote_alignment"),
                    "sl_atr": tr_feats.get("sl_atr"),
                    "features": tr_feats if tr_feats else None,
                    "opened_ts": tr.get("opened_ts"), "opened_at": tr.get("opened_at"),
                }
                self._record_live_closed_trade(closed_row, perf, now=now)
                try:
                    perf["open"].remove(tr)
                except ValueError:
                    pass
                try:
                    self.chart_controller.notify_live_marker_closed(
                        tid, exit_price, reason=exit_reason, pnl=pnl,
                        decision_id=closed_row.get("decision_id"))
                except Exception:  # noqa: BLE001
                    pass
                changed = True
            if changed:
                self._persist_live_perf(now)
                try:
                    self.reconcile_live_order_markers(perf)
                except Exception:  # noqa: BLE001
                    pass
            if isinstance(snap.get("account"), dict):
                remaining_own = [
                    p for p in own_positions
                    if p.get("ticket") in {t.get("ticket") for t in perf.get("open") or []}
                    or int(float(p.get("magic") or 0)) == magic
                ]
                self._check_live_target_lock(snap["account"], remaining_own, now=now)
            return live_auto.compute_perf_summary(perf, now, default_currency=self._resolve_live_currency(snap.get("account")))

    def _live_perf_summary(self, now: Optional[float] = None) -> Dict[str, Any]:
        with self._live_auto_lock:
            summary = live_auto.compute_perf_summary(
                self._live_perf, self.clock() if now is None else now,
                default_currency=self._resolve_live_currency(),
            )
        st = self._live_auto_state
        summary["circuit_breaker"] = {
            "open": bool(st.get("circuit_open")),
            "reason": st.get("circuit_reason"),
            "date": st.get("circuit_date"),
            "tripped_at": st.get("circuit_tripped_at"),
            "locked_for_day": bool(st.get("circuit_open") and st.get("circuit_date") == live_auto.day_str(now if now is not None else self.clock())),
        }
        return summary

    def live_auto_status(self) -> Dict[str, Any]:
        now = self.clock()
        st = self._refresh_live_auto_state(now=now, audit=True)
        # Best-effort sync of closed broker-side trades (throttled; no forced subprocess)
        # and proactive daily-loss circuit breaker / x10 target check while armed.
        own_pnl_info: Dict[str, Any] = {}
        try:
            if self.live_execution_enabled and (st.get("armed") or self._live_perf.get("open")):
                self._sync_live_performance(now=now, force=False)
                snap = self.live_broker.snapshot(force=False)
                if isinstance(snap, dict) and snap.get("ok") and isinstance(snap.get("account"), dict):
                    acct_ccy = str(snap["account"].get("currency") or "").strip().upper()
                    if acct_ccy and self._live_perf.get("currency") != acct_ccy:
                        with self._live_auto_lock:
                            self._live_perf["currency"] = acct_ccy
                            self._persist_live_perf(now)
                    snap_positions = snap.get("positions") or []
                    snap_own = self._own_positions_from_list(snap_positions)
                    self._check_live_target_lock(snap["account"], snap_own, now=now)
                    self._check_live_circuit_breakers(snap["account"], now=now, positions=snap_positions)
                    st = self._refresh_live_auto_state(now=now, audit=True)
                    own_pnl_info = live_auto.compute_own_daily_loss_pct(
                        snap["account"], snap_own, self._live_perf_ensure_day(now), self._live_day_state(snap["account"])
                    )
                else:
                    st = self._refresh_live_auto_state(now=now, audit=True)
        except Exception:  # noqa: BLE001
            pass
        enabled = bool(self.live_execution_enabled)
        mode_live = self.mode == "LIVE"
        circuit = bool(st.get("circuit_open"))
        target_locked = bool(st.get("target_locked"))
        armed = bool(st.get("armed")) and not circuit and not target_locked
        try:
            exp = float(st.get("expires_at") or 0.0)
        except (TypeError, ValueError):
            exp = 0.0
        active = bool(enabled and mode_live and armed and exp > now)
        can_arm = bool(enabled and mode_live and not circuit and not target_locked)
        if not enabled:
            arm_blocked_reason = "LIVE EXECUTION đang tắt để an toàn (live_execution_enabled=false)."
        elif not mode_live:
            arm_blocked_reason = "Phải chuyển sang chế độ LIVE (xác nhận 2 lớp) trước khi arm LIVE AUTO."
        elif target_locked:
            arm_blocked_reason = f"LIVE AUTO đã ĐẠT MỤC TIÊU x10 ({st.get('target_reached_equity')}) và tự khoá."
        elif circuit:
            arm_blocked_reason = f"LIVE AUTO đang bị KHÓA CIRCUIT BREAKER ({st.get('circuit_reason')}) cho hôm nay {st.get('circuit_date')}."
        else:
            arm_blocked_reason = None
        perf = self._live_perf_summary(now=now)
        magic = self._live_auto_magic()
        try:
            stale_info = self._traded_stale_info(now)
        except Exception:  # noqa: BLE001
            stale_info = {}
        stale_data = bool(stale_info.get("market_stale"))
        can_trade = bool(active and not circuit and not target_locked and not stale_data)
        block_reasons = []
        if target_locked:
            block_reasons.append("target_locked")
        if circuit:
            block_reasons.append("circuit_breaker")
        if stale_data:
            block_reasons.append("stale_data")
        if not enabled:
            block_reasons.append("live_execution_disabled")
        if not mode_live:
            block_reasons.append("mode_not_live")
        if not armed:
            block_reasons.append("live_auto_not_armed")
        block_reason = block_reasons[0] if block_reasons else None
        hard_max_risk_cfg = live_auto._resolve_hard_max_risk_pct(self.live_cfg)
        min_target_lot = float(self.live_cfg.get("min_target_lot") or 0.0)
        target_equity_usc = float(self.live_cfg.get("target_equity_usc") or 0.0)
        min_account_equity_usc = float(self.live_cfg.get("min_account_equity_usc") or 0.0)
        return {
            "ok": True,
            "enabled": enabled,
            "mode": self.mode,
            "armed": armed,
            "active": active,
            "can_trade": can_trade,
            "min_target_lot": min_target_lot,
            "target_equity_usc": target_equity_usc,
            "target_locked": target_locked,
            "target_reached_at": st.get("target_reached_at"),
            "target_reached_equity": st.get("target_reached_equity"),
            "min_account_equity_usc": min_account_equity_usc,
            "own_day_pl": own_pnl_info.get("own_day_pl"),
            "own_floating_pnl": own_pnl_info.get("own_floating"),
            "own_daily_loss_pct": own_pnl_info.get("daily_loss_pct"),
            "trade_block_reason": block_reason,
            "cannot_trade_reason": block_reason,
            "block_reason": block_reason,
            "block_reasons": block_reasons,
            "stale_data": stale_data,
            "market_stale": stale_data,
            "stale_symbols": [i.get("symbol") for i in (stale_info.get("stale_symbols") or [])],
            "stale_sec": stale_info.get("stale_sec"),
            "last_bar_time": stale_info.get("last_bar_time"),
            "last_bar_time_iso": stale_info.get("last_bar_time_iso"),
            "stale_limit_sec": stale_info.get("stale_limit_sec"),
            "stale_bars": stale_info.get("stale_bars"),
            "armed_at": st.get("armed_at"),
            "armed_at_iso": live_auto.iso_utc(float(st["armed_at"])) if st.get("armed_at") else None,
            "expires_at": exp if armed else None,
            "expires_at_iso": live_auto.iso_utc(exp) if (armed and exp > 0) else None,
            "remaining_sec": max(0, int(exp - now)) if (armed and exp > 0) else 0,
            "ttl_sec": self._live_auto_ttl(),
            "armed_by": st.get("armed_by"),
            "note": st.get("note") or "",
            "last_expired_at": st.get("last_expired_at"),
            "circuit_breaker": {
                "open": circuit,
                "reason": st.get("circuit_reason"),
                "date": st.get("circuit_date"),
                "tripped_at": st.get("circuit_tripped_at"),
                "locked_for_day": bool(circuit and st.get("circuit_date") == live_auto.day_str(now)),
            },
            "can_arm": can_arm,
            "arm_blocked_reason": arm_blocked_reason,
            "status_label": ("ĐẠT MỤC TIÊU (KHOÁ)" if target_locked else
                             ("KHÓA CIRCUIT BREAKER" if circuit else
                              ("ĐÃ ARM" if armed else "TẮT"))),
            "magic": magic,
            "confirm_phrase_required": self.live_execution_phrase,
            "requires_confirm_auto_risk": True,
            "risk_gates": {
                "symbol_whitelist": list(self.live_cfg.get("symbol_whitelist") or []),
                "max_risk_pct": float(self.live_cfg.get("max_risk_pct", 0.5)),
                "hard_max_risk_pct": hard_max_risk_cfg,
                "min_target_lot": min_target_lot,
                "target_equity_usc": target_equity_usc,
                "min_account_equity_usc": min_account_equity_usc,
                "daily_loss_stop_pct": float(self.live_cfg.get("daily_loss_stop_pct", 3.0)),
                "max_positions": int(self.live_cfg.get("max_positions", 2)),
                "max_positions_per_symbol": int(self.live_cfg.get("max_positions_per_symbol", 1) or 1),
                "one_entry_per_signal_bar": bool(self.live_cfg.get("one_entry_per_signal_bar", False)),
                "pyramid_requires_breakeven": bool(self.live_cfg.get("pyramid_requires_breakeven", False)),
                "sizing_equity_basis": str(self.live_cfg.get("sizing_equity_basis") or "equity"),
                "max_spread_points": float(self.live_cfg.get("max_spread_points", 350.0)),
                "max_volume": float(self.live_cfg.get("max_volume", 1.0)),
                "max_daily_trades": int(self.live_cfg.get("max_daily_trades", 5) or 5),
                "max_consecutive_losses": int(self.live_cfg.get("max_consecutive_losses", 2) or 2),
                "max_errors": int(self.live_cfg.get("max_errors", 5) or 5),
                "order_retry_cooldown_sec": float(self.live_cfg.get("order_retry_cooldown_sec", 60.0) or 60.0),
                "magic": magic,
            },
            "performance": perf,
            "audit_tail": [e for e in self.live_audit.tail(200) if str(e.get("event", "")).startswith("live_auto")][-12:],
        }

    def arm_live_auto(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        payload = payload or {}
        now = self.clock()
        if not self.live_execution_enabled:
            self.live_audit.append("live_auto_arm_rejected_disabled", {"reason": "live_execution_enabled=false"})
            return 403, {**self._live_disabled_error(), "live_auto": self.live_auto_status()}
        if self.mode != "LIVE":
            self.live_audit.append("live_auto_arm_rejected_mode", {"mode": self.mode})
            return 403, {"ok": False, "error": "Phải chuyển sang chế độ LIVE (xác nhận 2 lớp) trước khi arm LIVE AUTO.",
                         "mode": self.mode, "live_auto": self.live_auto_status()}
        st = self._refresh_live_auto_state(now=now, audit=True)
        today = live_auto.day_str(now)
        if st.get("target_locked"):
            self.live_audit.append("live_auto_arm_rejected_target_locked", {
                "target_equity_usc": float(self.live_cfg.get("target_equity_usc") or 0.0),
                "target_reached_equity": st.get("target_reached_equity"),
            })
            return 423, {
                "ok": False,
                "error": "LIVE AUTO đã ĐẠT MỤC TIÊU x10 và tự khoá (target_locked=true).",
                "target_locked": True,
                "live_auto": self.live_auto_status(),
            }
        if st.get("circuit_open") and st.get("circuit_date") == today:
            self.live_audit.append("live_auto_arm_rejected_circuit", {
                "reason": st.get("circuit_reason"), "date": st.get("circuit_date")})
            return 423, {"ok": False,
                         "error": f"LIVE AUTO đang bị KHÓA CIRCUIT BREAKER ({st.get('circuit_reason')}) cho hôm nay {today}. "
                                  "Tự mở khoá vào ngày mai hoặc xử lý thủ công (/api/live/auto-disarm {reset_circuit:true}).",
                         "circuit_breaker": {"open": True, "reason": st.get("circuit_reason"), "date": st.get("circuit_date")},
                         "live_auto": self.live_auto_status()}
        phrase = str(payload.get("confirm_phrase") or "").strip().upper()
        confirm_risk = payload.get("confirm_auto_risk") is True
        confirm_live_ok = payload.get("confirm_live") is not False  # accepted if omitted or true
        if not (confirm_risk and confirm_live_ok and phrase == self.live_execution_phrase.strip().upper()):
            self.live_audit.append("live_auto_arm_rejected_confirm", {
                "confirm_auto_risk": payload.get("confirm_auto_risk") is True,
                "confirm_live": payload.get("confirm_live"),
                "phrase_ok": phrase == self.live_execution_phrase.strip().upper()})
            return 400, {"ok": False,
                         "error": "Cần xác nhận: confirm_auto_risk=true, cụm từ xác nhận đúng (và confirm_live không phải false).",
                         "required_phrase": self.live_execution_phrase,
                         "requires_confirm_auto_risk": True}
        ttl = self._live_auto_ttl()
        with self._live_auto_lock:
            st = self._live_auto_state
            st.update({
                "armed": True, "armed_at": now, "expires_at": now + ttl,
                "armed_by": str(payload.get("armed_by") or payload.get("by") or "owner")[:80],
                "note": str(payload.get("note") or "")[:300],
                "updated_at": live_auto.iso_utc(now),
            })
            self._persist_live_auto_state()
        row = self.live_audit.append("live_auto_armed", {
            "ttl_sec": ttl, "expires_at": live_auto.iso_utc(now + ttl),
            "armed_by": st.get("armed_by"), "note": st.get("note"), "magic": self._live_auto_magic(),
        })
        try:
            self.memory.record_event("warn", f"LIVE AUTO đã ARM tới {live_auto.iso_utc(now + ttl)} (magic {self._live_auto_magic()}) — AUTO sẽ gửi lệnh THẬT khi mode LIVE", "")
        except Exception:  # noqa: BLE001
            pass
        self._log("warn", f"live auto armed ttl={ttl}s audit={row.get('id')}")
        return 200, {"ok": True, "armed": True, "expires_at": live_auto.iso_utc(now + ttl),
                     "expires_at_epoch": now + ttl, "ttl_sec": ttl, "audit_id": row.get("id"),
                     "magic": self._live_auto_magic(), "live_auto": self.live_auto_status()}

    def disarm_live_auto(self, payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
        payload = payload or {}
        now = self.clock()
        with self._live_auto_lock:
            st = self._live_auto_state
            was_armed = bool(st.get("armed"))
            st["armed"] = False
            st["updated_at"] = live_auto.iso_utc(now)
            reset_cb = bool(payload.get("reset_circuit") or payload.get("reset_circuit_breaker"))
            reset_target = bool(payload.get("reset_target_lock"))
            if reset_cb:
                st.update({"circuit_open": False, "circuit_reason": None,
                           "circuit_date": None, "circuit_tripped_at": None})
            if reset_target:
                st.update({"target_locked": False, "target_reached_at": None, "target_reached_equity": None})
            self._persist_live_auto_state()
            if reset_cb:
                with self._live_auto_lock:
                    day = self._live_perf_ensure_day(now)
                    day["consecutive_losses"] = 0
                    day["errors"] = 0
                    day["last_attempt_ts"] = {}
                    self._persist_live_perf(now)
                # manual circuit reset also re-baselines the daily loss reference
                try:
                    if os.path.isfile(self._live_day_path):
                        os.remove(self._live_day_path)
                except OSError:
                    pass
        reason = str(payload.get("reason") or "user")
        self.live_audit.append("live_auto_disarmed", {
            "reason": reason, "was_armed": was_armed,
            "reset_circuit": bool(payload.get("reset_circuit") or payload.get("reset_circuit_breaker"))})
        if was_armed:
            try:
                self.memory.record_event("info", f"LIVE AUTO đã disarm ({reason})", "")
            except Exception:  # noqa: BLE001
                pass
            self._log("info", f"live auto disarmed reason={reason}")
        return 200, {"ok": True, "armed": False,
                     "live_execution_enabled": self.live_execution_enabled,
                     "live_auto": self.live_auto_status()}

    def _live_auto_block(self, reason: str, data: Optional[Dict[str, Any]] = None,
                         audit_event: str = "live_auto_blocked") -> None:
        now = self.clock()
        # Dedup / throttle: only audit + warn when the reason changes or after 300s.
        # Prevents spamming live_audit.jsonl and waking trading-web-watch on every tick
        # when a persistent block condition (e.g. account_equity_below_floor) holds.
        same_reason = (reason == self._live_auto_block_last_reason)
        recent = (now - self._live_auto_block_last_ts) < 300.0
        if same_reason and recent:
            # Still update data for diagnostics, but skip audit + log.
            return
        payload = {"reason": reason, **(data or {})}
        self.live_audit.append(audit_event, payload)
        self._log("warn", f"LIVE AUTO blocked: {reason} {str(data or '')[:200]}")
        self._live_auto_block_last_reason = reason
        self._live_auto_block_last_ts = now

    def _process_live_auto_verdict(self, verdict: Dict[str, Any], md: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Execute an AUTO verdict on real MT5 — ONLY when LIVE AUTO armed + all gates pass.

        Only positions/orders carrying our ``live.magic`` are ever managed.
        Other EAs' positions (magic 0 etc.) are always left untouched.
        """
        now = self.clock()
        symbol = str(verdict.get("symbol") or "")
        action = str(verdict.get("action") or "WAIT").upper()
        magic = self._live_auto_magic()
        out: Dict[str, Any] = {"auto": True, "opened": False, "closed": [], "note": "",
                               "live": True, "live_auto": True, "magic": magic}
        if not bool(self.auto_cycle.get("enabled")):
            out["note"] = "auto_cycle đang tắt — LIVE AUTO không chạy"
            return out
        if not self.live_execution_enabled:
            self._live_auto_block("live_execution_disabled", {"symbol": symbol, "action": action})
            out["note"] = "LIVE EXECUTION đang tắt để an toàn — không gửi lệnh thật"
            return out
        if self.mode != "LIVE":
            self._live_auto_block("mode_not_live", {"symbol": symbol, "action": action, "mode": self.mode})
            out["note"] = "không ở chế độ LIVE — không gửi lệnh thật"
            return out
        if self.control.emergency_stopped():
            self._live_auto_block("emergency_stop", {"symbol": symbol, "action": action})
            out.update({"emergency_stop": True, "note": "EMERGENCY STOP đang bật — không gửi lệnh thật"})
            return out
        st = self._refresh_live_auto_state(now=now, audit=True)
        today = live_auto.day_str(now)
        if st.get("target_locked"):
            self._live_auto_block("target_locked", {"symbol": symbol, "action": action,
                                                    "target_reached_equity": st.get("target_reached_equity")})
            out["note"] = "LIVE AUTO đã ĐẠT MỤC TIÊU x10 (target_locked) — không gửi lệnh thật"
            return out
        if st.get("circuit_open") and st.get("circuit_date") == today:
            self._live_auto_block("circuit_breaker", {
                "symbol": symbol, "action": action, "circuit_reason": st.get("circuit_reason"),
                "circuit_date": st.get("circuit_date")})
            out["note"] = f"LIVE AUTO KHÓA CIRCUIT BREAKER ({st.get('circuit_reason')}) — không gửi lệnh thật"
            return out
        if not self._live_auto_armed(now):
            self._live_auto_block("live_auto_not_armed", {"symbol": symbol, "action": action, "expires_at": st.get("expires_at")})
            out["note"] = "LIVE AUTO chưa arm hoặc đã hết hạn — không gửi lệnh thật"
            return out
        # Phase 4 follow-up: stale/frozen data is a hard no-trade condition for
        # LIVE AUTO. Arm stays intact; every order attempt is vetoed + audited.
        if (md or {}).get("symbol") != symbol:
            md = None  # another symbol's bars are no proof of the traded symbol's freshness
        stale_info = self._market_stale_info(
            md=md, symbol=symbol, tf=(verdict.get("timeframe") or self.watched["timeframe"]), now=now)
        if stale_info.get("market_stale") or verdict.get("stale_data"):
            self._live_auto_block("stale_data", {
                "symbol": symbol, "action": action,
                "stale_sec": stale_info.get("stale_sec"),
                "last_bar_time": stale_info.get("last_bar_time"),
                "stale_limit_sec": stale_info.get("stale_limit_sec"),
                "verdict_stale_data": bool(verdict.get("stale_data")),
            })
            out.update({
                "stale_data": True, "stale": stale_info,
                "note": (f"LIVE AUTO BỊ CHẶN: stale_data — dữ liệu đông cứng từ bar "
                         f"{stale_info.get('last_bar_time_iso') or stale_info.get('last_bar_time') or '—'} "
                         f"({stale_info.get('stale_sec')}s > {stale_info.get('stale_limit_sec')}s)"),
            })
            return out
        snap = self.live_broker.snapshot(force=True)
        if not snap.get("ok") or not isinstance(snap.get("account"), dict):
            day = self._live_perf_ensure_day(now)
            day["errors"] = int(day.get("errors") or 0) + 1
            self._persist_live_perf(now)
            self._live_auto_block("broker_snapshot_failed", {"symbol": symbol, "error": snap.get("error")})
            max_errors = int(float(self.live_cfg.get("max_errors", 5) or 5))
            if day["errors"] >= max_errors:
                self._trip_live_auto_circuit("too_many_errors", {"errors": day["errors"], "limit": max_errors}, now=now)
            out["note"] = f"Không đọc được tài khoản MT5: {snap.get('error') or 'unknown'}"
            return out
        account = snap["account"]
        positions = [p for p in (snap.get("positions") or []) if isinstance(p, dict)]
        own_positions = []
        for p in positions:
            try:
                if int(float(p.get("magic") or 0)) == magic:
                    own_positions.append(p)
            except (TypeError, ValueError):
                continue
        quotes = snap.get("quotes") or {}
        quote = quotes.get(symbol) or {}
        # Sync tracked LIVE trades first (broker-side SL/TP closes, target lock, circuit breaker).
        self._sync_live_performance(snap=snap, now=now, force=True)
        if self._check_live_target_lock(account, own_positions, now=now):
            self._live_auto_block("target_locked", {"symbol": symbol, "action": action,
                                                    "equity": account.get("equity")})
            out["note"] = "LIVE AUTO ĐẠT MỤC TIÊU x10 — đã tự disarm và khoá target_locked"
            return out
        if self._check_live_circuit_breakers(account, now=now, positions=positions):
            st2 = self._live_auto_state
            self._live_auto_block("circuit_breaker", {
                "symbol": symbol, "action": action, "circuit_reason": st2.get("circuit_reason"),
                "circuit_date": st2.get("circuit_date")})
            out["note"] = f"LIVE AUTO KHÓA CIRCUIT BREAKER ({st2.get('circuit_reason')}) — không gửi lệnh thật"
            return out
        min_eq_floor = float(self.live_cfg.get("min_account_equity_usc") or 0.0)
        acct_available = bool(account.get("_available", True))
        equity_now = float(account.get("equity") or account.get("balance") or 0.0)
        if not acct_available:
            self._live_auto_block("mt5_account_not_logged_in", {
                "symbol": symbol, "action": action, "equity": 0.0, "floor": min_eq_floor})
            out["note"] = "LIVE AUTO BỊ CHẶN: MT5 account_info() không trả về dữ liệu (terminal chưa đăng nhập)"
            return out
        if min_eq_floor > 0 and equity_now < min_eq_floor:
            self._live_auto_block("account_equity_below_floor", {
                "symbol": symbol, "action": action, "equity": equity_now, "floor": min_eq_floor,
                "login": account.get("login"), "server": account.get("server")})
            out["note"] = f"LIVE AUTO BỊ CHẶN: account_equity_below_floor ({equity_now:.2f} < {min_eq_floor:.2f})"
            return out
        quant_allowed = (
            self._quant_autonomous_enabled()
            and str(verdict.get("source") or "") in ("quant_hybrid", "quant_fallback")
            and not verdict.get("fallback")
        )
        if quant_allowed:
            fcc_ok = True
        else:
            fcc = self._refresh_fcc_health(force=False)
            v_fcc = verdict.get("fcc") if isinstance(verdict.get("fcc"), dict) else {}
            fcc_ok = bool(fcc.get("healthy")) and bool(v_fcc.get("healthy", True))
            if not fcc_ok:
                self._live_auto_block("fcc_offline", {
                    "symbol": symbol, "action": action,
                    "fcc_error": fcc.get("error") or v_fcc.get("error") or "FCC offline"})
                out["note"] = "FCC OFFLINE — LIVE AUTO không gửi lệnh thật"
                return out
        day = self._live_perf_ensure_day(now)
        out["live_auto"] = {"armed": True, "expires_at": self._live_auto_state.get("expires_at"),
                            "magic": magic, "action": action}

        def _close_own(pos: Dict[str, Any], reason_txt: str) -> Tuple[bool, Dict[str, Any]]:
            try:
                ticket = int(pos.get("ticket") or 0)
            except (TypeError, ValueError):
                ticket = 0
            if ticket <= 0:
                return False, {"ok": False, "error": "invalid_ticket"}
            # Double-check magic immediately before calling the broker.
            try:
                if int(float(pos.get("magic") or 0)) != magic:
                    return False, {"ok": False, "error": "magic_mismatch"}
            except (TypeError, ValueError):
                return False, {"ok": False, "error": "magic_mismatch"}
            self.live_audit.append("live_auto_close_attempt", {
                "ticket": ticket, "symbol": pos.get("symbol"), "magic": magic, "reason": reason_txt})
            res = self.live_broker.close_position(ticket, magic=magic)
            self.live_audit.append("live_auto_close_result", {"ticket": ticket, "result": res, "reason": reason_txt})
            self._log("warn" if res.get("ok") else "error",
                      f"LIVE AUTO close ticket={ticket} reason={reason_txt} -> ok={res.get('ok')} {res.get('error') or ''}")
            if not res.get("ok"):
                day["errors"] = int(day.get("errors") or 0) + 1
                day.setdefault("last_attempt_ts", {})[symbol] = now
                self._persist_live_perf(now)
                max_errors = int(float(self.live_cfg.get("max_errors", 5) or 5))
                if day["errors"] >= max_errors:
                    self._trip_live_auto_circuit("too_many_errors", {"errors": day["errors"], "limit": max_errors}, now=now)
            return bool(res.get("ok")), res

        if action in ("CLOSE", "HOLD"):
            if action == "HOLD":
                out["note"] = "HOLD — LIVE AUTO giữ nguyên vị thế (SL/TP bảo vệ phía broker)"
                return out
            own_symbol = [p for p in own_positions if str(p.get("symbol") or "") == symbol]
            if not own_symbol:
                out["note"] = "CLOSE — không có vị thế LIVE của app (magic) cho symbol này để đóng"
                return out
            closed = []
            for p in own_symbol:
                ok_c, res = _close_own(p, "council_close")
                closed.append({"ticket": p.get("ticket"), "ok": ok_c, "result": res})
                if ok_c:
                    out["closed"].append(p.get("ticket"))
            out["close_results"] = closed
            out["note"] = (f"LIVE AUTO đóng {len(out['closed'])}/{len(own_symbol)} vị thế của app (magic {magic})"
                           if out["closed"] else "LIVE AUTO CLOSE thất bại — xem audit")
            return out
        if action not in ("BUY", "SELL"):
            out["note"] = f"{action} — LIVE AUTO không có hành động"
            return out

        # Reverse: only allow early AI-driven close/flip on a confirmed opposite signal after min_hold_sec_before_flip.
        own_symbol = [p for p in own_positions if str(p.get("symbol") or "") == symbol]
        opposite = [p for p in own_symbol if str(p.get("side") or "").upper() != action]
        if opposite:
            blocked_flip = None
            for p in opposite:
                p_info = dict(p)
                if not p_info.get("opened_ts"):
                    with self._live_auto_lock:
                        for tr in self._live_perf.get("open") or []:
                            try:
                                if int(tr.get("ticket")) == int(p.get("ticket")):
                                    p_info["opened_ts"] = tr.get("opened_ts")
                                    break
                            except (TypeError, ValueError):
                                continue
                ok_flip, flip_reason = live_auto.can_flip_opposite_position(p_info, verdict, now, self.cfg)
                if not ok_flip:
                    blocked_flip = (p.get("ticket"), flip_reason)
                    break
            if blocked_flip is not None:
                self._live_auto_block("flip_guard_blocked", {
                    "symbol": symbol, "action": action,
                    "ticket": blocked_flip[0], "detail": blocked_flip[1],
                })
                out["note"] = f"LIVE AUTO giữ vị thế ngược chiều — chưa đủ điều kiện đảo chiều ({blocked_flip[1]})"
                return out
            failed = False
            for p in opposite:
                ok_c, res = _close_own(p, "confirmed_opposite_flip")
                if ok_c:
                    out["closed"].append(p.get("ticket"))
                    try:
                        own_positions.remove(p)
                    except ValueError:
                        pass
                else:
                    failed = True
            if failed:
                out["note"] = "LIVE AUTO không đóng được vị thế ngược chiều — bỏ qua entry mới"
                self._live_auto_block("reverse_close_failed", {"symbol": symbol, "action": action})
                return out
        # Retry cooldown: never hammer a failing broker in a tight loop.
        cooldown = float(self.live_cfg.get("order_retry_cooldown_sec", 60.0) or 60.0)
        last_fail = float((day.get("last_attempt_ts") or {}).get(symbol) or 0.0)
        if last_fail and (now - last_fail) < cooldown:
            self._live_auto_block("retry_cooldown", {
                "symbol": symbol, "action": action, "remaining_sec": round(cooldown - (now - last_fail), 1)})
            out["note"] = f"LIVE AUTO tạm hoãn retry {round(cooldown - (now - last_fail), 1)}s sau lỗi broker"
            return out

        limits = self.risk_limits(symbol)
        eff_day_state = dict(self._live_day_state(account))
        if self._should_isolate_magic_pnl(positions):
            own_info = live_auto.compute_own_daily_loss_pct(account, own_positions, day, eff_day_state)
            eff_day_state.update({"isolated_magic_pnl": True, **own_info})
        gates = live_auto.evaluate_live_auto_entry(
            verdict, account=account, positions_own=own_positions, quote=quote,
            day_state=eff_day_state, live_cfg=self.live_cfg,
            risk_limits=limits, fcc_healthy=fcc_ok, symbol_cfg=self.symbols.get(symbol),
            perf_day=day, tracked_open=list(self._live_perf.get("open") or []), now=now,
            market_stale=bool(stale_info.get("market_stale")))
        out["gates"] = gates
        if not gates.get("approved"):
            reasons = list(gates.get("reasons") or [])
            self._live_auto_block("; ".join(reasons)[:400], {
                "symbol": symbol, "action": action, "reasons": reasons, "gates": gates.get("checks"),
                "order": gates.get("order")})
            try:
                self.memory.record_event("warn", f"LIVE AUTO VETO {symbol} {action}: {'; '.join(reasons)[:160]}", symbol)
            except Exception:  # noqa: BLE001
                pass
            if any("daily_loss_stop" in str(r) for r in reasons):
                acc = account
                self._trip_live_auto_circuit("daily_loss_stop", {"reasons": reasons, "equity": acc.get("equity")}, now=now)
            out["note"] = "LIVE AUTO BỊ CHẶN: " + "; ".join(reasons)[:300]
            return out
        order = gates.get("order") or {}
        volume = float(order.get("volume") or 0.0)
        sl = float(order.get("sl") or 0.0)
        tp = float(order.get("tp") or 0.0)
        try:
            live_tf = str((verdict or {}).get("timeframe") or self.watched.get("timeframe") or "M5")
            live_bar_t = (md or {}).get("bar_time")
            self.chart_controller.notify_order_submitted(
                action, float(order.get("entry") or gates.get("entry") or 0.0) or float(quote.get("ask") or quote.get("bid") or 0.0),
                volume, symbol=symbol, timeframe=live_tf, sl=sl, tp=tp,
                t=float(live_bar_t) if live_bar_t else None)
        except Exception:  # noqa: BLE001
            pass
        self.live_audit.append("live_auto_order_approved", {
            "order": order, "gates": gates.get("checks"), "magic": magic,
            "decision_id": verdict.get("id"), "risk_pct": gates.get("risk_pct"), "rr": gates.get("rr")})
        res = self.live_broker.place_order(symbol, action, volume, sl, tp,
                                           comment="agi-web-auto", magic=magic)
        row = self.live_audit.append("live_auto_order_result", {
            "order": order, "result": res, "magic": magic, "decision_id": verdict.get("id")})
        if not res.get("ok"):
            day["errors"] = int(day.get("errors") or 0) + 1
            day.setdefault("last_attempt_ts", {})[symbol] = now
            self._persist_live_perf(now)
            max_errors = int(float(self.live_cfg.get("max_errors", 5) or 5))
            if day["errors"] >= max_errors:
                self._trip_live_auto_circuit("too_many_errors", {"errors": day["errors"], "limit": max_errors}, now=now)
            out["note"] = f"LIVE AUTO broker từ chối lệnh: {res.get('error') or 'unknown'}"
            self._log("error", f"LIVE AUTO ORDER FAILED {symbol} {action} {volume} -> {res.get('error')}")
            try:
                self.chart_controller.notify_live_rejected(
                    action, float(order.get("entry") or gates.get("entry") or 0.0), volume,
                    reason=str(res.get("error") or "broker_rejected"),
                    symbol=symbol, timeframe=str(verdict.get("timeframe") or self.watched.get("timeframe") or "M5"),
                    decision_id=verdict.get("id"), meta={"magic": magic, "live": True})
            except Exception:  # noqa: BLE001
                pass
            return out
        day["trades"] = int(day.get("trades") or 0) + 1
        day["errors"] = 0
        day.setdefault("last_attempt_ts", {}).pop(symbol, None)
        day.setdefault("last_entry_ts", {})[symbol] = now
        try:
            bar_t = int(float(verdict.get("bar_time") or 0))
        except (TypeError, ValueError):
            bar_t = 0
        if bar_t > 0:
            day.setdefault("last_entry_bar_ts", {})[symbol] = bar_t
        ticket = res.get("ticket") or res.get("order") or res.get("deal") or ("lv_" + uuid.uuid4().hex[:10])
        entry_px = float(res.get("price") or gates.get("entry") or 0.0)
        qmeta = live_auto._quote_meta(quote, self.symbols.get(symbol))
        vpp = (qmeta["tick_value"] / qmeta["tick_size"]) if (qmeta["tick_size"] > 0 and qmeta["tick_value"] > 0) else (qmeta["contract_size"] or 1.0)
        risk_amount = abs(entry_px - sl) * volume * vpp if entry_px > 0 else 0.0
        tracked_feats = self._decision_features(verdict)
        if tracked_feats.get("rr") is None or float(tracked_feats.get("rr") or 0.0) <= 0:
            if entry_px > 0 and sl > 0 and tp > 0 and abs(entry_px - sl) > 0:
                tracked_feats["rr"] = round(abs(tp - entry_px) / abs(entry_px - sl), 4)
        tracked = {
            "id": "lo_" + uuid.uuid4().hex[:10], "ticket": ticket, "symbol": symbol,
            "side": action, "lot": volume, "volume": volume, "entry": entry_px,
            "sl": sl, "initial_sl": sl, "initial_risk_dist": round(abs(entry_px - sl), 6) if entry_px > 0 and sl > 0 else 0.0,
            "tp": tp, "magic": magic, "decision_id": verdict.get("id"),
            "entry_bar_time": bar_t,
            "opened_at": live_auto.iso_utc(now), "opened_ts": now, "seen_open": False,
            "risk_amount": round(risk_amount, 4), "vpp": vpp, "last_mark": entry_px,
            "source": "LIVE_AUTO", "sentiment": None, "regime": verdict.get("regime"),
            "features": tracked_feats,
        }
        self._remember_position_features(str(ticket), verdict.get("id"), tracked_feats)
        with self._live_auto_lock:
            self._live_perf.setdefault("open", []).append(tracked)
            self._persist_live_perf(now)
        self.live_audit.append("live_auto_trade_opened", {
            "ticket": ticket, "symbol": symbol, "side": action, "lot": volume,
            "entry": entry_px, "sl": sl, "tp": tp, "magic": magic,
            "decision_id": verdict.get("id"), "audit_id": row.get("id")})
        out.update({
            "opened": True, "ticket": ticket, "side": action, "lot": volume,
            "entry": entry_px, "sl": sl, "tp": tp,
            "note": f"LIVE AUTO đã mở {action} {volume} lot {symbol} @ {entry_px} (SL {sl}, TP {tp}, magic {magic})",
        })
        try:
            self.memory.record_event("trade", out["note"], symbol)
        except Exception:  # noqa: BLE001
            pass
        self._log("trade", f"LIVE AUTO OPEN {symbol} {action} lot={volume} entry={entry_px} sl={sl} tp={tp} "
                           f"magic={magic} ticket={ticket} decision={verdict.get('id')}")
        try:
            live_tf = str(verdict.get("timeframe") or self.watched.get("timeframe") or "M5")
            live_bar_t = (md or {}).get("bar_time")
            ctl = self.chart_controller
            ctl.notify_live_order_opened(
                action, entry_px, volume, sl=sl, tp=tp, ticket=ticket, symbol=symbol,
                timeframe=live_tf, decision_id=verdict.get("id"),
                t=float(live_bar_t) if live_bar_t else None)
        except Exception:  # noqa: BLE001
            pass
        return out

    # ------------------------------------------------------- phase 4 evolution
    def _evolution_tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = self.clock() if now is None else float(now)
        try:
            if getattr(self, "evolution", None) is None:
                return {"enabled": False}
            held = self.loop.state()["state"]
            if held in HOLD_STATES:
                return {"enabled": True, "held": held}
            return self.evolution.tick(now=now)
        except Exception as exc:  # noqa: BLE001
            self._log("error", f"evolution tick error: {type(exc).__name__}: {exc}"[:300])
            return {"enabled": True, "error": str(exc)[:200]}

    def evolution_view(self) -> Dict[str, Any]:
        evo = getattr(self, "evolution", None)
        if evo is None:
            return {"ok": True, "enabled": False, "generation": 0, "active_genome": {}}
        try:
            status = evo.status()
            samples = evo.samples()
            stats = evolution.summary_stats(samples)
            active_metrics = evolution.replay_genome(evo.active_genome(), samples, evo.recency_decay)
            try:
                mem_lessons = self.memory.evolution_lessons(10) if hasattr(self.memory, "evolution_lessons") else []
            except Exception:  # noqa: BLE001
                mem_lessons = []
            return {
                "ok": True, **status,
                "stats": stats,
                "active_metrics": active_metrics,
                "samples": len(samples),
                "memory_lessons": mem_lessons,
                "risk_overrides": evo.risk_overrides(),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200], "enabled": True}

    def evolution_status(self) -> Dict[str, Any]:
        return self.evolution_view()

    def run_evolution_cycle(self) -> Dict[str, Any]:
        evo = getattr(self, "evolution", None)
        if evo is None:
            return {"ok": False, "error": "evolution unavailable"}
        return evo.run_cycle()

    def trigger_evolution_cycle(self) -> Dict[str, Any]:
        return self.run_evolution_cycle()

    def trigger_evolution_reflection(self) -> Dict[str, Any]:
        evo = getattr(self, "evolution", None)
        if evo is None:
            return {"ok": False, "error": "evolution unavailable"}
        return evo.reflect_once(force=True)

    def _note_fcc_result(self, ok: bool, error: Optional[str], now: Optional[float] = None) -> None:
        now = self.clock() if now is None else float(now)
        with self._lock:
            if ok:
                changed = self._fcc_fail_streak > 0
                self._fcc_fail_streak = 0
                self._fcc_cooldown_until = 0.0
                self.auto_cycle["consecutive_failures"] = 0
                self.auto_cycle["cooldown_until"] = None
                if changed:
                    self.auto_cycle["last_error"] = None
            else:
                self._fcc_fail_streak += 1
                base = float(self.live_cfg.get("backoff_base_sec", 15.0) or 15.0)
                cap = float(self.live_cfg.get("backoff_max_sec", 300.0) or 300.0)
                delay = min(cap, base * (2 ** max(0, self._fcc_fail_streak - 1)))
                self._fcc_cooldown_until = now + delay
                self.auto_cycle["consecutive_failures"] = self._fcc_fail_streak
                self.auto_cycle["cooldown_until"] = self._fcc_cooldown_until
                self.auto_cycle["last_error"] = (error or "FCC lỗi")[:200]
        self._save_auto_config()

    def council_status(self, job_id: str) -> Tuple[int, Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return 404, {"ok": False, "error": f"job không tồn tại: {job_id}"}
            out = dict(job)
            now = self.clock()
            out["elapsed_ms"] = int(((job.get("finished_ts") or now) - float(job.get("started_ts") or now)) * 1000)
            return 200, {"ok": True, **out}

    def council_latest(self, symbol: Optional[str] = None, timeframe: Optional[str] = None) -> Dict[str, Any]:
        symbol = symbol or self.watched["symbol"]
        tf = timeframe or self.watched["timeframe"]
        with self._lock:
            v = self._latest.get(self._key(symbol, tf))
        return {"ok": True, "symbol": symbol, "timeframe": tf, "verdict": v}

    # ----------------------------------------------------------- mode/config
    def set_mode(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        mode = str(payload.get("mode") or "").strip().upper()
        if mode not in ("PAPER", "LIVE"):
            return 400, {"ok": False, "error": "mode phải là PAPER hoặc LIVE"}
        if mode == "LIVE":
            phrase = str(payload.get("confirm_phrase") or "").strip().upper()
            ok = (payload.get("confirm_live") is True and payload.get("confirm_risk") is True
                  and phrase == self.live_confirm_phrase.upper())
            if not ok:
                return 400, {
                    "ok": False, "error": "LIVE yêu cầu xác nhận 2 lớp: confirm_live=true, confirm_risk=true và confirm_phrase đúng.",
                    "required_phrase": self.live_confirm_phrase,
                }
        prev = self.mode
        self.mode = mode
        if mode != "LIVE":
            self._live_token = None
            self._live_token_expires = 0.0
            self._live_armed_at = 0.0
        if mode != prev:
            self.memory.record_event("warn" if mode == "LIVE" else "info",
                                     f"Chuyển chế độ {prev} → {mode}" + (" (LIVE — mọi lệnh thật cần arm + risk gate)" if mode == "LIVE" else ""))
            self._log("warn" if mode == "LIVE" else "info", f"mode {prev} -> {mode}")
        return 200, {"ok": True, "mode": self.mode, "live_execution_enabled": self.live_execution_enabled,
                     "live_execution_active": self._live_session_armed(), "live_read_only": not self._live_session_armed(),
                     "live_session_armed": self._live_session_armed()}

    # ------------------------------------------------------ LIVE execution
    def _live_session_armed(self) -> bool:
        return bool(self.live_execution_enabled and self._live_token and self.clock() < self._live_token_expires)

    def _live_ttl(self) -> int:
        try:
            return max(30, min(3600, int(self.live_cfg.get("token_ttl_sec", 600) or 600)))
        except (TypeError, ValueError):
            return 600

    def _live_disabled_error(self) -> Dict[str, Any]:
        return {
            "ok": False, "error": "LIVE EXECUTION đang tắt để an toàn (live_execution_enabled=false). "
                                  "Bật trong config.json safety.live_execution_enabled hoặc env TRADING_WEB_LIVE_EXECUTION_ENABLED=1.",
            "live_execution_enabled": False, "live_execution_active": False,
        }

    def live_status(self) -> Dict[str, Any]:
        armed = self._live_session_armed()
        auto_status = self.live_auto_status()
        return {
            "ok": True,
            "live_execution_enabled": self.live_execution_enabled,
            "armed": armed,
            "armed_until": _iso(self._live_token_expires) if armed else None,
            "armed_remaining_sec": max(0, int(self._live_token_expires - self.clock())) if armed else 0,
            "mode": self.mode,
            "confirm_phrase_required": self.live_execution_phrase,
            "risk_gates": {
                "symbol_whitelist": list(self.live_cfg.get("symbol_whitelist") or []),
                "max_risk_pct": float(self.live_cfg.get("max_risk_pct", 0.5)),
                "hard_max_risk_pct": live_auto._resolve_hard_max_risk_pct(self.live_cfg),
                "min_target_lot": float(self.live_cfg.get("min_target_lot") or 0.0),
                "target_equity_usc": float(self.live_cfg.get("target_equity_usc") or 0.0),
                "min_account_equity_usc": float(self.live_cfg.get("min_account_equity_usc") or 0.0),
                "daily_loss_stop_pct": float(self.live_cfg.get("daily_loss_stop_pct", 3.0)),
                "max_positions": int(self.live_cfg.get("max_positions", 2)),
                "max_spread_points": float(self.live_cfg.get("max_spread_points", 350.0)),
                "max_volume": float(self.live_cfg.get("max_volume", 1.0)),
            },
            "target_locked": bool(auto_status.get("target_locked")),
            "auto": auto_status,
            "live_auto": auto_status,
            "live_auto_armed": auto_status.get("armed"),
            "live_auto_active": auto_status.get("active"),
            "live_auto_expires_at": auto_status.get("expires_at"),
            "live_auto_expires_at_iso": auto_status.get("expires_at_iso"),
            "circuit_breaker": auto_status.get("circuit_breaker"),
            "performance": auto_status.get("performance"),
            "audit_tail": self.live_audit.tail(12),
        }

    def arm_live_execution(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        payload = payload or {}
        if not self.live_execution_enabled:
            self.live_audit.append("arm_rejected_disabled", {"reason": "live_execution_enabled=false"})
            return 403, self._live_disabled_error()
        phrase = str(payload.get("confirm_phrase") or "").strip().upper()
        if not (payload.get("confirm_live") is True and payload.get("confirm_risk") is True
                and phrase == self.live_execution_phrase.strip().upper()):
            self.live_audit.append("arm_rejected_confirm", {"confirm_live": bool(payload.get("confirm_live")),
                                                            "confirm_risk": bool(payload.get("confirm_risk")),
                                                            "phrase_ok": phrase == self.live_execution_phrase.strip().upper()})
            return 400, {"ok": False, "error": "Cần xác nhận 2 lớp: confirm_live=true, confirm_risk=true và nhập đúng cụm từ xác nhận.",
                         "required_phrase": self.live_execution_phrase}
        if self.mode != "LIVE":
            return 403, {"ok": False, "error": "Phải chuyển sang chế độ LIVE (xác nhận 2 lớp) trước khi arm LIVE execution."}
        now = self.clock()
        ttl = self._live_ttl()
        self._live_token = "lv_" + uuid.uuid4().hex
        self._live_token_expires = now + ttl
        self._live_armed_at = now
        row = self.live_audit.append("session_armed", {"ttl_sec": ttl, "expires_at": _iso(self._live_token_expires)})
        self.memory.record_event("warn", f"LIVE EXECUTION đã arm trong {ttl}s — mọi lệnh thật phải qua risk gate")
        self._log("warn", f"live session armed ttl={ttl}s audit={row.get('id')}")
        return 200, {"ok": True, "token": self._live_token, "expires_at": _iso(self._live_token_expires),
                     "ttl_sec": ttl, "audit_id": row.get("id"), "live_execution_enabled": True, "armed": True}

    def disarm_live_execution(self, payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
        was = self._live_session_armed()
        self._live_token = None
        self._live_token_expires = 0.0
        self._live_armed_at = 0.0
        if was:
            self.live_audit.append("session_disarmed", {"reason": str((payload or {}).get("reason") or "user")})
            self.memory.record_event("info", "LIVE EXECUTION đã disarm")
            self._log("info", "live session disarmed")
        return 200, {"ok": True, "armed": False, "live_execution_enabled": self.live_execution_enabled}

    def _check_live_token(self, token: Any) -> Tuple[bool, int, str]:
        if not self._live_token or not self._live_token_expires or self.clock() >= self._live_token_expires:
            return False, 403, "live session chưa được xác nhận (arm) hoặc đã hết hạn — gọi /api/live/arm trước."
        if not isinstance(token, str) or token != self._live_token:
            return False, 403, "live session token không hợp lệ."
        if self.mode != "LIVE":
            return False, 403, "phải ở chế độ LIVE (xác nhận 2 lớp) trước khi giao dịch thật."
        return True, 200, ""

    def _live_day_state(self, account: Dict[str, Any]) -> Dict[str, Any]:
        today = datetime.fromtimestamp(self.clock()).strftime("%Y-%m-%d")
        equity = float(account.get("equity") or account.get("balance") or 0.0)
        state: Dict[str, Any] = {}
        try:
            with open(self._live_day_path, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
            if isinstance(obj, dict):
                state = obj
        except (OSError, ValueError):
            state = {}
        if state.get("date") != today:
            state = {"date": today, "start_equity": equity, "peak_equity": equity}
        else:
            if not state.get("start_equity"):
                state["start_equity"] = equity
            state["peak_equity"] = max(float(state.get("peak_equity") or equity), equity)
        state["last_equity"] = equity
        _atomic_write_json(self._live_day_path, state)
        return state

    def live_order(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        payload = payload or {}
        if not self.live_execution_enabled:
            self.live_audit.append("order_rejected_disabled", {"symbol": payload.get("symbol")})
            return 403, self._live_disabled_error()
        ok, code, err = self._check_live_token(payload.get("token"))
        if not ok:
            self.live_audit.append("order_rejected_token", {"symbol": payload.get("symbol"), "reason": err})
            return code, {"ok": False, "error": err}
        symbol = str(payload.get("symbol") or "").strip()
        side = str(payload.get("side") or "").strip().upper()
        try:
            volume = float(payload.get("volume") if payload.get("volume") is not None else payload.get("lot") or 0.0)
            sl = float(payload.get("sl") or 0.0)
            tp = float(payload.get("tp") or 0.0)
        except (TypeError, ValueError):
            return 400, {"ok": False, "error": "volume/sl/tp không hợp lệ"}
        if self.control.emergency_stopped():
            self.live_audit.append("order_rejected_emergency_stop", {"symbol": symbol, "side": side})
            return 409, {"ok": False, "error": "EMERGENCY STOP đang bật — không gửi lệnh mới", "emergency_stop": True}
        snap = self.live_broker.snapshot(force=True)
        if not snap.get("ok") or not isinstance(snap.get("account"), dict):
            self.live_audit.append("order_rejected_broker", {"symbol": symbol, "error": snap.get("error")})
            return 502, {"ok": False, "error": f"Không đọc được tài khoản MT5: {snap.get('error') or 'unknown'}"}
        account = snap["account"]
        positions = snap.get("positions") or []
        quote = (snap.get("quotes") or {}).get(symbol) or {}
        day_state = self._live_day_state(account)
        order = {"symbol": symbol, "side": side, "volume": volume, "sl": sl, "tp": tp}
        gates = evaluate_live_order(order, account=account, positions=positions, quote=quote,
                                    day_state=day_state, live_cfg=self.live_cfg,
                                    symbol_cfg=self.symbols.get(symbol))
        if not gates["approved"]:
            self.live_audit.append("order_rejected_gates", {"order": order, "reasons": gates["reasons"], "checks": gates["checks"]})
            self._log("warn", f"LIVE order rejected gates: {gates['reasons']}")
            return 400, {"ok": False, "error": "BỊ CHẶN BỞI RISK GATE: " + "; ".join(gates["reasons"]),
                         "gates": gates, "live_execution_enabled": True}
        magic = int(self.live_cfg.get("magic", 0) or 0)
        comment = str(payload.get("comment") or "agi-webapp")[:30]
        self.live_audit.append("order_approved", {"order": order, "gates": gates, "magic": magic})
        res = self.live_broker.place_order(symbol, side, volume, sl, tp, comment=comment, magic=magic)
        audit_row = self.live_audit.append("order_result", {"order": order, "result": res})
        self._log("warn" if res.get("ok") else "error", f"LIVE order {symbol} {side} {volume} -> ok={res.get('ok')} {res.get('error') or ''}")
        if not res.get("ok"):
            return 502, {"ok": False, "error": f"Broker từ chối lệnh: {res.get('error') or 'unknown'}", "result": res, "gates": gates}
        return 200, {"ok": True, "result": res, "gates": gates, "audit_id": audit_row.get("id"), "mode": "LIVE"}

    def live_close(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        payload = payload or {}
        if not self.live_execution_enabled:
            self.live_audit.append("close_rejected_disabled", {"ticket": payload.get("ticket")})
            return 403, self._live_disabled_error()
        ok, code, err = self._check_live_token(payload.get("token"))
        if not ok:
            self.live_audit.append("close_rejected_token", {"ticket": payload.get("ticket"), "reason": err})
            return code, {"ok": False, "error": err}
        try:
            ticket = int(payload.get("ticket") or 0)
        except (TypeError, ValueError):
            ticket = 0
        if ticket <= 0:
            return 400, {"ok": False, "error": "ticket không hợp lệ"}
        magic = int(self.live_cfg.get("magic", 0) or 0)
        self.live_audit.append("close_attempt", {"ticket": ticket})
        res = self.live_broker.close_position(ticket, magic=magic)
        audit_row = self.live_audit.append("close_result", {"ticket": ticket, "result": res})
        self._log("warn" if res.get("ok") else "error", f"LIVE close ticket={ticket} -> ok={res.get('ok')} {res.get('error') or ''}")
        if not res.get("ok"):
            return 502, {"ok": False, "error": f"Không đóng được vị thế {ticket}: {res.get('error') or 'unknown'}", "result": res}
        return 200, {"ok": True, "result": res, "audit_id": audit_row.get("id")}

    def live_close_all(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        payload = payload or {}
        if not self.live_execution_enabled:
            self.live_audit.append("close_all_rejected_disabled", {})
            return 403, self._live_disabled_error()
        ok, code, err = self._check_live_token(payload.get("token"))
        if not ok:
            self.live_audit.append("close_all_rejected_token", {"reason": err})
            return code, {"ok": False, "error": err}
        if payload.get("confirm") is not True:
            return 400, {"ok": False, "error": "close_all yêu cầu confirm=true"}
        symbol = str(payload.get("symbol") or "").strip()
        whitelist = [str(s) for s in (self.live_cfg.get("symbol_whitelist") or [])]
        if symbol and whitelist and symbol not in whitelist:
            return 400, {"ok": False, "error": f"symbol ngoài whitelist: {symbol}"}
        magic = int(self.live_cfg.get("magic", 0) or 0) if payload.get("only_magic", True) else 0
        self.live_audit.append("close_all_attempt", {"symbol": symbol, "magic": magic})
        res = self.live_broker.close_all(symbol, magic=magic)
        audit_row = self.live_audit.append("close_all_result", {"symbol": symbol, "result": res})
        self._log("warn", f"LIVE close_all symbol={symbol or '*'} -> closed={len(res.get('closed') or [])} errors={len(res.get('errors') or [])}")
        if not res.get("ok"):
            return 502, {"ok": False, "error": f"close_all có lỗi: {res.get('errors')}", "result": res}
        return 200, {"ok": True, "result": res, "audit_id": audit_row.get("id")}

    def live_readonly_positions(self) -> Dict[str, Any]:
        """Read-only MT5 account/positions/orders snapshot (works even when execution is disabled)."""
        snap = self.live_broker.read_snapshot()
        return {**snap, "live_execution_enabled": self.live_execution_enabled}

    def update_config(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        now = self.clock()
        ac = payload.get("auto_cycle")
        interval = payload.get("interval_sec")
        if isinstance(ac, dict):
            if "interval_sec" in ac:
                interval = ac["interval_sec"]
        # Validate auto interval before mutating anything.
        if interval is not None:
            try:
                iv = int(interval)
            except (TypeError, ValueError):
                return 400, {"ok": False, "error": "interval_sec không hợp lệ"}
            if iv < AUTO_MIN_INTERVAL or iv > AUTO_MAX_INTERVAL:
                return 400, {"ok": False, "error": f"interval_sec phải trong khoảng {AUTO_MIN_INTERVAL}..{AUTO_MAX_INTERVAL}"}
        with self._lock:
            symbol = str(payload.get("symbol") or self.watched["symbol"]).strip()
            tf = str(payload.get("timeframe") or self.watched["timeframe"]).strip().upper()
            err = self._validate_symbol_tf(symbol, tf)
            if err:
                return 400, {"ok": False, "error": err}
            self.watched["symbol"] = symbol
            self.watched["timeframe"] = tf
            auto_changed = False
            if isinstance(ac, dict):
                if "enabled" in ac:
                    self.auto_cycle["enabled"] = bool(ac["enabled"])
                    auto_changed = True
                if "symbols" in ac and isinstance(ac["symbols"], list):
                    syms = [str(s) for s in ac["symbols"] if str(s) in self.symbols]
                    if len(syms) != len(ac["symbols"]):
                        return 400, {"ok": False, "error": "auto symbols chứa symbol không hợp lệ"}
                    self.auto_cycle["symbols"] = syms
                    auto_changed = True
                if "auto_execute" in ac:
                    self.auto_cycle["auto_execute"] = bool(ac["auto_execute"])
                    auto_changed = True
            elif ac is not None:
                self.auto_cycle["enabled"] = bool(ac)
                auto_changed = True
            if interval is not None:
                if int(interval) != self.auto_cycle["interval_sec"]:
                    self.auto_cycle["interval_sec"] = int(interval)
                    auto_changed = True
            if self.auto_cycle["enabled"]:
                if auto_changed or not self.auto_cycle.get("next_cycle_at"):
                    self.auto_cycle["next_cycle_at"] = now + self.auto_cycle["interval_sec"]
            else:
                self.auto_cycle["next_cycle_at"] = None
            ac_state = dict(self.auto_cycle)
        if auto_changed:
            self._save_auto_config()
            self.memory.record_event("info", f"Cấu hình auto-cycle: {'BẬT' if ac_state['enabled'] else 'TẮT'} mỗi {ac_state['interval_sec']}s")
            self._log("info", f"auto config enabled={ac_state['enabled']} interval={ac_state['interval_sec']} symbols={ac_state.get('symbols')}")
        auto_view = self._auto_view(now)
        return 200, {"ok": True, "symbol": symbol, "timeframe": tf, "auto": auto_view, "auto_cycle": auto_view}

    def set_auto(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """POST /api/auto — {enabled, interval_sec?, symbols?, auto_execute?}."""
        payload = payload or {}
        if "enabled" not in payload and "interval_sec" not in payload and "symbols" not in payload:
            return 400, {"ok": False, "error": "cần ít nhất enabled hoặc interval_sec"}
        ac: Dict[str, Any] = {}
        if "enabled" in payload:
            ac["enabled"] = bool(payload["enabled"])
        if "symbols" in payload:
            if not isinstance(payload["symbols"], list):
                return 400, {"ok": False, "error": "symbols phải là mảng"}
            ac["symbols"] = payload["symbols"]
        if "auto_execute" in payload:
            ac["auto_execute"] = bool(payload["auto_execute"])
        body: Dict[str, Any] = {"auto_cycle": ac}
        if payload.get("interval_sec") is not None:
            body["interval_sec"] = payload["interval_sec"]
        code, res = self.update_config(body)
        if code != 200:
            return code, res
        return 200, {"ok": True, "auto": res["auto"], "auto_cycle": res["auto"]}

    def _auto_tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        """One scheduler step (pure-ish, testable with an injected clock)."""
        now = self.clock() if now is None else float(now)
        # Phase 4: autonomous evolution scheduling (timer + outcome counter).
        try:
            self._evolution_tick(now)
        except Exception:  # noqa: BLE001
            pass
        # Sync LIVE AUTO performance / trailing BE+ATR / circuit breakers when armed or positions tracked.
        try:
            if self.live_execution_enabled and self.mode == "LIVE" and (
                    self._live_auto_armed(now) or bool(self._live_perf.get("open"))):
                self._sync_live_performance(now=now, force=False)
                self.manage_open_positions(now=now)
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            enabled = bool(self.auto_cycle["enabled"])
            due = self.auto_cycle.get("next_cycle_at")
            interval = int(self.auto_cycle["interval_sec"])
            watcher_tf = self.watched["timeframe"]
            cool = float(self._fcc_cooldown_until or 0.0)
            symbols = self._auto_symbols()
            auto_execute = bool(self.auto_cycle.get("auto_execute", True))
        result: Dict[str, Any] = {"ran": False, "launched": [], "skipped": None, "now": now}
        if not enabled or not due:
            return result
        held = self.loop.state()["state"]
        if held in HOLD_STATES:
            return {**result, "skipped": f"agent_{held.lower()}", "paused_reason": held.lower()}
        if cool and now < cool:
            result["skipped"] = f"cooldown {int(cool - now)}s"
            return result
        if now < due:
            return result
        # No overlapping runs: if any auto job is still running, retry in 2s.
        running = [j for j in list(self._jobs.values()) if j.get("status") == "running"]
        if running:
            with self._lock:
                self.auto_cycle["next_cycle_at"] = now + 2
            result["skipped"] = "council đang chạy — chờ xong"
            return result
        # Phase 4 follow-up: frozen/closed market guard — skip council entirely
        # (zero LLM calls, no decision row appended, no memory eviction).
        stale_skipped: List[Dict[str, Any]] = []
        fresh_symbols: List[str] = []
        for sym in symbols:
            if sym not in self.symbols:
                continue
            try:
                md_sym = self.market.get_market(sym, watcher_tf, 120, source="auto")
            except Exception:  # noqa: BLE001
                md_sym = None
            sinfo = self._market_stale_info(md=md_sym, symbol=sym, tf=watcher_tf, now=now)
            if sinfo.get("market_stale"):
                stale_skipped.append({
                    "symbol": sym,
                    **{k: sinfo.get(k) for k in ("last_bar_time", "last_bar_time_iso", "stale_sec",
                                                 "stale_limit_sec", "stale_reason")},
                })
            else:
                fresh_symbols.append(sym)
        if symbols and not fresh_symbols:
            first = stale_skipped[0] if stale_skipped else {"symbol": symbols[0]}
            with self._lock:
                self.auto_cycle["next_cycle_at"] = now + interval
                self.auto_cycle["last_cycle_at"] = now
                self.auto_cycle["last_cycle_symbols"] = []
            self._save_auto_config()
            stale_names = ", ".join(str(x.get("symbol")) for x in stale_skipped) or "—"
            reason = (f"market_stale (stale_data) — {stale_names}: dữ liệu đông cứng từ bar "
                      f"{first.get('last_bar_time_iso') or first.get('last_bar_time') or '—'} "
                      f"({first.get('stale_sec')}s trước > giới hạn {first.get('stale_limit_sec')}s) "
                      f"— tạm dừng auto cycle, không gọi hội đồng")
            result.update({"ran": False, "skipped": reason, "market_stale": True, "stale_data": True,
                           "stale": stale_skipped, "stale_symbols": [x.get("symbol") for x in stale_skipped],
                           "paused_reason": "market_stale"})
            try:
                self.memory.record_event("warn", f"Auto-cycle tạm dừng: {reason}",
                                         first.get("symbol") or (symbols[0] if symbols else ""))
            except Exception:  # noqa: BLE001
                pass
            self._log("info", f"auto tick paused: {reason} symbols={[x.get('symbol') for x in stale_skipped]}")
            self.loop.emit_hold("OBSERVE", "stale_data", first.get("symbol") or "", watcher_tf, {
                "reason": "market_stale", "stale_symbol": first.get("symbol"),
                "stale_symbols": [x.get("symbol") for x in stale_skipped],
                "last_bar_time": first.get("last_bar_time"), "stale_sec": first.get("stale_sec"),
                "stale_limit_sec": first.get("stale_limit_sec")})
            return result
        if stale_skipped:
            result["stale_symbols"] = [x.get("symbol") for x in stale_skipped]
            result["stale"] = stale_skipped
        symbols = fresh_symbols or symbols
        if not self._quant_autonomous_enabled():
            fcc = self._refresh_fcc_health(force=False)
            if not fcc.get("healthy"):
                self._note_fcc_result(ok=False, error=f"FCC OFFLINE: {fcc.get('error')}", now=now)
                wait = max(10, int(self._fcc_cooldown_until - now))
                with self._lock:
                    self.auto_cycle["next_cycle_at"] = self._fcc_cooldown_until
                result["skipped"] = f"FCC offline — backoff {wait}s"
                self.memory.record_event("warn", f"Auto-cycle: FCC OFFLINE — bỏ qua chu kỳ, backoff {wait}s", symbols[0] if symbols else "")
                self._log("warn", f"auto tick skipped: FCC offline, backoff={wait}s")
                self._save_auto_config()
                symbol = symbols[0] if symbols else self.watched["symbol"]
                self.loop.set_state("SAFE_LOCK", f"agent_error: FCC OFFLINE: {str(fcc.get('error') or '')[:160]}")
                self.loop.emit_hold("VALIDATE", "agent_error", symbol, watcher_tf, {
                    "reason": "fcc_offline", "error": fcc.get("error"),
                    "consecutive_failures": int(self.auto_cycle["consecutive_failures"]),
                    "cooldown_until": self._fcc_cooldown_until, "backoff_sec": wait})
                return result
        launched: List[str] = []
        for sym in symbols:
            if sym not in self.symbols:
                continue
            code, res = self.run_council_async(sym, watcher_tf, source="auto", auto_run=True)
            if code == 202 and not res.get("dedup"):
                launched.append(sym)
            elif code == 202 and res.get("dedup"):
                result.setdefault("dedup", []).append(sym)
        with self._lock:
            self.auto_cycle["next_cycle_at"] = now + interval
            self.auto_cycle["last_cycle_at"] = now
            self.auto_cycle["last_cycle_symbols"] = launched or symbols
        self._save_auto_config()
        result.update({"ran": True, "launched": launched})
        self._log("info", f"auto tick launched={launched} interval={interval}s")
        return result

    def _scheduler_loop(self) -> None:
        while not self._stop.wait(0.3):
            try:
                self._auto_tick(self.clock())
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                self._log("error", "scheduler loop exception: " + traceback.format_exc()[-400:])
                time.sleep(0.5)
            try:
                self._evolution_tick(self.clock())
            except Exception:  # noqa: BLE001
                self._log("error", "evolution loop exception: " + traceback.format_exc()[-300:])
            try:
                evo = self._evolution_tick(self.clock())
                if evo:
                    with self._lock:
                        self.auto_cycle["evolution"] = {
                            "last_tick": _iso(self.clock()), "last": evo,
                        }
            except Exception:  # noqa: BLE001
                self._log("error", "evolution tick failed: " + traceback.format_exc()[-400:])

    # ---------------------------------------------------------------- paper
    def open_paper_order(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        if self.mode != "PAPER":
            return 400, {"ok": False, "error": "Chỉ mở lệnh PAPER ở chế độ PAPER. LIVE là read-only, không gửi lệnh thật."}
        decision = None
        data = dict(payload or {})
        if data.get("decision_id"):
            did = str(data["decision_id"])
            found: Optional[Dict[str, Any]] = None
            with self._lock:
                for v in self._latest.values():
                    if v.get("id") == did:
                        found = v
                        break
                if found is None:
                    for j in self._jobs.values():
                        r = j.get("result")
                        if isinstance(r, dict) and r.get("id") == did:
                            found = r
                            break
            if found is None:
                return 404, {"ok": False, "error": f"không tìm thấy quyết định: {did}"}
            if found.get("action") not in ("BUY", "SELL"):
                if (found.get("risk") or {}).get("veto"):
                    return 400, {"ok": False, "error": "Quyết định bị Risk Manager VETO — không thể vào lệnh paper.",
                                 "action": found.get("action"), "veto_reasons": (found.get("risk") or {}).get("veto_reasons", [])}
                return 400, {"ok": False, "error": "Quyết định không phải BUY/SELL — không thể vào lệnh paper.",
                             "action": found.get("action"), "veto_reasons": (found.get("risk") or {}).get("veto_reasons", [])}
            if (found.get("risk") or {}).get("veto") or float(found.get("lot") or 0) <= 0:
                return 400, {"ok": False, "error": "Quyết định bị Risk Manager VETO — không thể vào lệnh paper.",
                             "veto_reasons": (found.get("risk") or {}).get("veto_reasons", [])}
            decision = found
            data.update({"symbol": found.get("symbol"), "side": found.get("action"), "lot": found.get("lot"),
                         "entry": found.get("entry"), "sl": found.get("sl"), "tp": found.get("tp"),
                         "source": "COUNCIL", "decision_id": found.get("id")})
        symbol = str(data.get("symbol") or self.watched["symbol"]).strip()
        err = self._validate_symbol_tf(symbol, self.watched["timeframe"])
        if err:
            return 400, {"ok": False, "error": err}
        md = self.market.get_market(symbol, self.watched["timeframe"], 120, source="auto")
        quotes = self._paper_quotes(md)
        quotes.setdefault(symbol, md)
        # The engine's independent risk policy (11 gates) is the only authority on this order.
        feats = self._decision_features(decision) if decision else {}
        if not feats and isinstance(data.get("features"), dict):
            feats = dict(data.get("features"))
        if feats:
            data["features"] = feats
        res, perr = self.paper.open_position(data, quotes, decision=decision)
        tf_now = self.watched["timeframe"]
        outcome = getattr(self.paper, "last_outcome", None)
        if perr:
            if outcome is not None:
                self.chart_controller.notify_order_rejected(
                    str(data.get("side") or ""), float(data.get("entry") or 0.0), float(data.get("lot") or 0.0),
                    status=str(outcome.status), block_reasons=list(outcome.block_reasons or []),
                    symbol=symbol, timeframe=tf_now, decision_id=data.get("decision_id"), t=self.clock())
            return 400, {"ok": False, "error": perr,
                         "block_reasons": list(getattr(outcome, "block_reasons", None) or [])}
        o = res["order"]
        pos_obj = res.get("position") or {}
        if feats:
            self._remember_position_features(pos_obj.get("id"), data.get("decision_id"), feats)
        if res.get("idempotent_replay"):
            return 200, {"ok": True, **res}
        self.memory.record_event("info", f"PAPER mở lệnh {o['side']} {o['lot']} {o['symbol']} @ {o['entry']} (SL {o['sl']}, TP {o['tp']})", o["symbol"])
        self.chart_controller.notify_order_filled(
            o["side"], float(o["entry"]), float(o["lot"]), symbol=o["symbol"], timeframe=tf_now,
            sl=o.get("sl"), tp=o.get("tp"), ticket=pos_obj.get("ticket"), decision_id=data.get("decision_id"),
            t=self.clock())
        return 200, {"ok": True, **res}

    def close_paper_position(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        pid = str((payload or {}).get("id") or (payload or {}).get("position_id") or "").strip()
        if not pid:
            return 400, {"ok": False, "error": "thiếu id vị thế paper"}
        quotes = self._paper_quotes()
        trade, perr = self.paper.close_position(pid, quotes)
        if perr:
            code = 404 if "not found" in perr else 400
            return code, {"ok": False, "error": perr}
        self._deliver_paper_closes([trade], self.watched["timeframe"], origin="manual")
        return 200, {"ok": True, "trade": trade}

    def reset_paper(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        if (payload or {}).get("confirm") is not True:
            return 400, {"ok": False, "error": "reset yêu cầu confirm=true"}
        res = self.paper.reset()
        self.control.reapply()
        self.memory.record_event("warn", "Đặt lại tài khoản PAPER về số dư ban đầu")
        return 200, {"ok": True, **res}

    # ---------------------------------------------------------------- state
    def _journal(self, pv: Dict[str, Any], existing: Dict[str, Any]) -> Dict[str, Any]:
        memory_outcomes = list(reversed(self.memory.recent_outcomes(20)))
        memory_lessons = self.memory.lessons(20) if hasattr(self.memory, "lessons") else []
        dca_lessons = []
        dca_memory_count = None
        council_feed_lines = None
        try:
            dca = existing.get("dca_bot") or {}
            dca_lessons = (dca.get("memory") or {}).get("recent") or []
            dca_memory_count = (dca.get("memory") or {}).get("count") or dca.get("memory_count")
            council_feed_lines = dca.get("council_feed_lines")
        except Exception:  # noqa: BLE001
            dca_lessons = []
        return {
            "paper_trades": pv.get("closed", [])[:20],
            "memory_outcomes": memory_outcomes,
            "memory_lessons": memory_lessons,
            "lessons": dca_lessons[:10],
            "stats": self.memory.stats(),
            "paper_stats": {
                "wins": pv["stats"].get("wins"), "losses": pv["stats"].get("losses"),
                "winrate": pv["stats"].get("winrate"), "total_pnl": pv["stats"].get("total_pnl"),
                "total_pnl_r": pv["stats"].get("total_pnl_r"), "streak": pv["stats"].get("streak"),
            },
            "dca_memory_count": dca_memory_count,
            "dca_council_feed_lines": council_feed_lines,
        }

    def _council_block(self, existing: Dict[str, Any], fcc: Dict[str, Any], now: float) -> Dict[str, Any]:
        symbol = self.watched["symbol"]
        tf = self.watched["timeframe"]
        key = self._key(symbol, tf)
        with self._lock:
            latest = self._latest.get(key)
            running = next((j for j in self._jobs.values() if j.get("status") == "running" and j.get("symbol") == symbol and j.get("timeframe") == tf), None)
            any_running = next((j for j in self._jobs.values() if j.get("status") == "running"), None)
            last_job = None
            for jid in reversed(self._job_order):
                j = self._jobs.get(jid)
                if j and j.get("symbol") == symbol and j.get("timeframe") == tf:
                    last_job = j
                    break
            running_count = sum(1 for j in self._jobs.values() if j.get("status") == "running")
        hist = list(reversed(self.memory.recent_decisions(HISTORY_LIMIT)))
        events = list(reversed(self.memory.recent_feed(25, symbol)))
        ac_out = self._auto_view(now)
        job_obj = None
        jref = running or last_job or any_running
        if jref is not None:
            job_obj = {
                "job_id": jref.get("job_id"), "symbol": jref.get("symbol"), "timeframe": jref.get("timeframe"),
                "status": jref.get("status"), "trigger": jref.get("trigger"),
                "started_at": jref.get("started_at"),
                "elapsed_sec": round(max(0.0, (jref.get("finished_ts") or now) - float(jref.get("started_ts") or now)), 1),
                "error": jref.get("error"),
                "progress": "3 analyst → Execution Trader → Risk Manager…" if jref.get("status") == "running" else "hoàn tất",
            }
        return {
            "status": "running" if running else ("done" if latest else "idle"),
            "running": bool(running or any_running),
            "running_symbols": [j.get("symbol") for j in self._jobs.values() if j.get("status") == "running"],
            "job_id": (running or any_running or last_job or {}).get("job_id") if (running or any_running or last_job) else None,
            "job": job_obj,
            "latest": latest,
            "history": hist,
            "history_limit": HISTORY_LIMIT,
            "auto_cycle": ac_out,
            "fcc": fcc,
            "pending_jobs": running_count,
            "models": {
                "analyst": list((self.cfg.get("models") or {}).get("analyst", [])),
                "judge": list((self.cfg.get("models") or {}).get("judge", [])),
                "risk": list((self.cfg.get("models") or {}).get("risk", [])),
            },
            "activity": events,
        }

    def _risk_block(self, pv: Dict[str, Any], md: Optional[Dict[str, Any]], latest: Optional[Dict[str, Any]], symbol: str) -> Dict[str, Any]:
        limits = self.risk_limits(symbol)
        spread_pts = float(md.get("spread_points") or 0.0) if md else None
        cur = {
            "daily_loss_pct": pv["day"]["daily_loss_pct"],
            "open_positions": len(pv["positions"]),
            "trades_today": pv["stats"]["trades_today"],
            "spread_points": spread_pts,
            "equity": pv["equity"],
        }
        cur["daily_loss_ok"] = cur["daily_loss_pct"] < float(limits.get("daily_loss_stop_pct", 3.0))
        cur["max_daily_loss_amount"] = round(float(pv["day"]["start_equity"]) * float(limits.get("daily_loss_stop_pct", 3.0)) / 100.0, 2)
        cur["positions_ok"] = cur["open_positions"] < int(limits.get("max_positions", 2))
        cur["trades_ok"] = cur["trades_today"] < int(limits.get("max_daily_trades", 10))
        cur["spread_ok"] = (spread_pts is None) or (spread_pts <= float(limits.get("max_spread_points", 60)))
        veto_reasons = list((latest or {}).get("risk", {}).get("veto_reasons", []))
        gates = [
            {"name": "daily_loss_stop", "label": "Dừng lỗ ngày", "passed": bool(cur["daily_loss_ok"]),
             "value": cur["daily_loss_pct"], "limit": float(limits.get("daily_loss_stop_pct", 3.0)), "unit": "%"},
            {"name": "spread_filter", "label": "Bộ lọc spread", "passed": bool(cur["spread_ok"]),
             "value": cur["spread_points"] if cur["spread_points"] is not None else 0.0,
             "limit": float(limits.get("max_spread_points", 60)), "unit": "pts"},
            {"name": "max_positions", "label": "Số vị thế tối đa", "passed": bool(cur["positions_ok"]),
             "value": cur["open_positions"], "limit": int(limits.get("max_positions", 2)), "unit": "lệnh"},
            {"name": "max_daily_trades", "label": "Số lệnh/ngày", "passed": bool(cur["trades_ok"]),
             "value": cur["trades_today"], "limit": int(limits.get("max_daily_trades", 10)), "unit": "lệnh"},
        ]
        return {
            "limits": limits,
            "current": cur,
            "gates": gates,
            "latest_checks": list((latest or {}).get("risk", {}).get("checks", [])),
            "veto_reasons": veto_reasons,
            "latest_veto": bool((latest or {}).get("risk", {}).get("veto", False)) if latest else None,
        }

    def _loop_view(self) -> Dict[str, Any]:
        st = self.loop.state()
        return {**st, "cycles_completed": self.loop.cycles_completed, "stages": list(LOOP_STAGES)}

    def get_state(self) -> Dict[str, Any]:
        now = self.clock()
        symbol = self.watched["symbol"]
        tf = self.watched["timeframe"]
        errors: List[str] = []
        md: Optional[Dict[str, Any]] = None
        try:
            md = self.market.get_market(symbol, tf, 300, source="auto")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"market: {type(exc).__name__}: {exc}"[:200])
        quotes = self._paper_quotes()
        if quotes:
            self._deliver_paper_closes(self.paper.mark(quotes), tf)
        pv = self.paper.view(quotes)
        try:
            existing = self.existing.collect()
        except Exception as exc:  # noqa: BLE001
            existing = {"dca_bot": {"available": False}, "gold_daemon": {"available": False}, "services": {}, "errors": [str(exc)[:160]]}
            errors.append(f"existing: {type(exc).__name__}: {exc}"[:160])
        fcc = self._refresh_fcc_health(force=False)
        with self._lock:
            latest = self._latest.get(self._key(symbol, tf))
        market_view: Dict[str, Any] = {"symbol": symbol, "timeframe": tf, "source": None, "source_label": "N/A",
                                       "quote_source": None, "is_live": False, "is_demo": False, "bid": None,
                                       "ask": None, "spread": None, "spread_points": None}
        indicators: Dict[str, Any] = {}
        if md:
            market_view = {k: md.get(k) for k in (
                "symbol", "symbol_label", "timeframe", "source", "source_label", "quote_source", "is_live", "is_demo",
                "bid", "ask", "mid", "last", "spread", "spread_points", "point", "digits", "change_pct",
                "bars_count", "forming_last", "as_of", "age_sec", "stale", "note", "fetched_at", "latency_ms",
                "feed_detail", "other_quotes", "cache_age_sec")}
            indicators = md.get("indicators") or {}
        armed = self._live_session_armed()
        live_info = self.live_status()
        live_auto_info = live_info.get("auto") or self.live_auto_status()
        try:
            evolution_info = self.evolution_view()
        except Exception:  # noqa: BLE001
            evolution_info = {"ok": False, "enabled": True, "generation": 0, "active_genome": {}}
        safety = {
            "paper_default": True, "live_requires_double_confirm": True,
            "live_confirm_phrase": self.live_confirm_phrase,
            "live_execution_confirm_phrase": self.live_execution_phrase,
            "live_execution_enabled": self.live_execution_enabled,
            "live_execution_active": armed,
            "live_session_armed": armed,
            "live_auto_armed": bool(live_auto_info.get("armed")),
            "live_auto_active": bool(live_auto_info.get("active")),
            "live_auto_circuit_open": bool((live_auto_info.get("circuit_breaker") or {}).get("open")),
            "live_auto_magic": live_auto_info.get("magic"),
            "live_armed_until": _iso(self._live_token_expires) if armed else None,
            "live_armed_remaining_sec": max(0, int(self._live_token_expires - now)) if armed else 0,
            "live_read_only": not armed,
            "live_note": ("LIVE EXECUTION đang BẬT (do cấu hình) — mọi lệnh thật yêu cầu chế độ LIVE + arm + mật mã + risk gate."
                          if self.live_execution_enabled else
                          "LIVE EXECUTION đang tắt để an toàn. Chế độ LIVE chỉ hiển thị dữ liệu MT5 read-only."),
            "live_risk_gates": live_info.get("risk_gates"),
            "live_auto_risk_gates": live_auto_info.get("risk_gates"),
            "live_auto_confirm_phrase": live_auto_info.get("confirm_phrase_required"),
        }
        mt5_info = {
            "python": self.market.find_mt5_python() if hasattr(self.market, "find_mt5_python") else None,
            "available": bool(md and md.get("quote_source") == "MT5_LIVE"),
            "source": md.get("source") if md else None,
            "error": getattr(self.market, "_last_error", None),
            "read_only": True,
            "orders": (md.get("live_orders") or []) if md else [],
        }
        stale_info = self._market_stale_info(md=md, symbol=symbol, tf=tf, now=now)
        council_block = self._council_block(existing, fcc, now)
        latest = council_block.get("latest")
        auto_block = self._auto_view(now)
        structure_block: Dict[str, Any] = {}
        if md:
            try:
                structure_block = structure.compute_structure(
                    structure.closed_bars_from_market(md), float(md.get("point") or 0.01), int(md.get("digits") or 2))
            except Exception:  # noqa: BLE001
                structure_block = {}
        try:
            perf = self._performance_block()
        except Exception:  # noqa: BLE001
            perf = {}
        try:
            watch = self.get_watchlist(md=md, existing=existing)
        except Exception:  # noqa: BLE001
            watch = {"ok": False, "items": [], "error": "watchlist unavailable"}
        ask_cfg = self._ask_cfg()
        return {
            "ok": True, "app": {"name": APP_NAME, "version": APP_VERSION},
            "server_time": _iso(time.time()), "server_epoch": time.time(),
            "uptime_sec": int(time.time() - self._started_at),
            "mode": self.mode,
            "safety": safety,
            "live": live_info,
            "live_auto": live_auto_info,
            "live_performance": live_auto_info.get("performance") or {},
            "evolution": evolution_info,
            "auto": auto_block,
            "loop": self._loop_view(),
            "control": {**self.control.status(), "risk_limits": self.control.risk_limits()},
            "market_stale": bool(stale_info.get("market_stale")),
            "last_bar_time": stale_info.get("last_bar_time"),
            "last_bar_time_iso": stale_info.get("last_bar_time_iso"),
            "stale_sec": stale_info.get("stale_sec"),
            "stale_limit_sec": stale_info.get("stale_limit_sec"),
            "stale_bars": stale_info.get("stale_bars"),
            "watched": {"symbol": symbol, "timeframe": tf},
            "symbols": [{"symbol": s["symbol"], "label": s.get("label", s["symbol"])} for s in self.cfg.get("symbols", [])],
            "timeframes": self.timeframes,
            "market": market_view,
            "indicators": indicators,
            "structure": structure_block,
            "chart_workspace": self.chart_controller.workspace_summary(),
            "watchlist": watch,
            "account": {
                "mode": self.mode, "currency": pv["currency"], "balance": pv["balance"], "equity": pv["equity"],
                "floating_pnl": pv["floating_pnl"], "initial_balance": pv["initial_balance"],
                "is_cent_currency": paper_mod.is_cent_currency(pv["currency"]),
                **({
                    "usd_factor": paper_mod.CENT_CURRENCY_USD_FACTOR,
                    "equity_usd": round(pv["equity"] * paper_mod.CENT_CURRENCY_USD_FACTOR, 2),
                    "balance_usd": round(pv["balance"] * paper_mod.CENT_CURRENCY_USD_FACTOR, 2),
                    "floating_pnl_usd": round(pv["floating_pnl"] * paper_mod.CENT_CURRENCY_USD_FACTOR, 2),
                } if paper_mod.is_cent_currency(pv["currency"]) else {}),
                "live_readonly": md.get("live_account") if md else None,
                "live_positions": (md.get("live_positions") or []) if md else [],
                "live_orders": (md.get("live_orders") or []) if md else [],
            },
            "positions": pv["positions"],
            "orders": pv["orders"],
            "closed_trades": pv["closed"],
            "equity_curve": pv["equity_curve"],
            "paper_stats": pv["stats"],
            "performance": perf,
            "ask": {"min_interval_sec": float(ask_cfg.get("min_interval_sec", 10.0)),
                    "last": self._ask_history[-1] if self._ask_history else None},
            "risk": self._risk_block(pv, md, latest, symbol),
            "council": council_block,
            "journal": self._journal(pv, existing),
            "systems": {
                "dca_bot": existing.get("dca_bot"),
                "gold_daemon": existing.get("gold_daemon"),
                "services": existing.get("services"),
                "mt5": mt5_info,
                "collected_at": existing.get("collected_at"),
                "errors": existing.get("errors") or [],
            },
            "errors": errors,
        }

    # ---------------------------------------------------------- phase 3 data
    def _performance_block(self) -> Dict[str, Any]:
        """From the ledger: its closed trades and its restart-persistent realized equity curve.

        The mark-to-market display curve in paper.json is not used: it can be flat or trimmed while the
        ledger holds every closed trade (Phase 6a, audit lead 3).
        """
        try:
            paper = self.paper
            with paper._lock:
                closed = paper.all_closed()
                curve = paper.ledger.equity_curve()
            init = float(paper.initial_balance or 0.0)
            decisions_n = int((self.memory.stats() or {}).get("decisions") or 0)
        except Exception:  # noqa: BLE001
            closed, curve, init, decisions_n = [], [], 0.0, 0
        return {**performance.compute_performance(closed, curve, init, decisions_n),
                "equity_curve": curve[-600:], "equity_source": "ledger"}

    def get_watchlist(self, md: Optional[Dict[str, Any]] = None,
                      existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Live quotes + %change + sparkline for watched symbols (config + local systems)."""
        now = self.clock()
        cache = self._watchlist_cache.get("data")
        if (md is None and existing is None and cache
                and (now - float(self._watchlist_cache.get("ts") or 0.0)) < 2.5):
            return copy.deepcopy(cache)
        tf = self.watched["timeframe"]
        active = self.watched["symbol"]
        symbols: List[str] = []
        cfg_list = self.cfg.get("watchlist")
        if isinstance(cfg_list, list) and cfg_list:
            symbols.extend(str(s) for s in cfg_list)
        else:
            symbols.extend(str(s["symbol"]) for s in self.cfg.get("symbols", []))
        try:
            dca_syms = ((existing or {}).get("dca_bot") or {}).get("symbols") or {}
            for sym in dca_syms.keys():
                if sym not in symbols and sym in self.symbols:
                    symbols.append(str(sym))
        except Exception:  # noqa: BLE001
            pass
        symbols = [s for s in symbols if s in self.symbols]
        if active in self.symbols:
            symbols = [active]   # gold-only SuperChart: the watchlist shows the Agent's instrument only
        if md is None:
            try:
                md = self.market.get_market(active, tf, 120, source="auto")
            except Exception:  # noqa: BLE001
                md = None
        other_quotes = (md or {}).get("other_quotes") or {}
        items: List[Dict[str, Any]] = []
        for sym in symbols:
            scfg = self.symbols.get(sym) or {}
            digits = int(scfg.get("digits") or 2)
            data: Optional[Dict[str, Any]] = None
            if md and md.get("symbol") == sym:
                data = md
            else:
                try:
                    data = self.market.get_market(sym, tf, 60, source="auto")
                except Exception:  # noqa: BLE001
                    data = None
            item: Dict[str, Any] = {
                "symbol": sym, "label": scfg.get("label", sym), "timeframe": tf,
                "active": sym == active, "digits": digits,
                "bid": None, "ask": None, "spread": None, "spread_points": None,
                "change_pct": None, "source": None, "source_label": None,
                "is_live": False, "is_demo": False, "stale": False, "sparkline": [],
            }
            if data:
                closes = [float(b["c"]) for b in (data.get("bars") or [])[-30:]]
                item.update({
                    "digits": int(data.get("digits") or digits),
                    "bid": data.get("bid"), "ask": data.get("ask"), "spread": data.get("spread"),
                    "spread_points": data.get("spread_points"), "change_pct": data.get("change_pct"),
                    "source": data.get("source"), "source_label": data.get("source_label"),
                    "is_live": bool(data.get("is_live")), "is_demo": bool(data.get("is_demo")),
                    "stale": bool(data.get("stale")), "sparkline": closes,
                    "mid": data.get("mid"), "note": data.get("note"),
                })
            elif sym in other_quotes:
                q = other_quotes[sym] or {}
                item.update({
                    "bid": q.get("bid"), "ask": q.get("ask"), "mid": q.get("mid"),
                    "spread_points": q.get("spread_points"),
                    "spread": (round(float(q.get("ask") or 0) - float(q.get("bid") or 0), digits + 2)
                               if q.get("bid") and q.get("ask") else None),
                    "source": q.get("source"), "source_label": "MT5 LIVE",
                    "is_live": bool(q.get("is_live")), "is_demo": False, "stale": False,
                })
            items.append(item)
        out = {"ok": True, "items": items, "count": len(items), "active": active,
               "timeframe": tf, "updated_at": _iso(now)}
        self._watchlist_cache = {"ts": now, "data": copy.deepcopy(out)}
        return out

    def get_journal(self, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        params = params or {}
        md = None
        try:
            md = self.market.get_market(self.watched["symbol"], self.watched["timeframe"], 120, source="auto")
        except Exception:  # noqa: BLE001
            pass
        quotes = self._paper_quotes(md)
        pv = self.paper.view(quotes)
        try:
            existing = self.existing.collect()
        except Exception:  # noqa: BLE001
            existing = {}
        base = self._journal(pv, existing)
        try:
            perf = self._performance_block()
        except Exception:  # noqa: BLE001
            perf = {}
        try:
            page = max(1, int(params.get("page") or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            limit = max(1, min(200, int(params.get("limit") or 50)))
        except (TypeError, ValueError):
            limit = 50
        f_symbol = str(params.get("symbol") or "").strip()
        f_action = str(params.get("action") or "").strip().upper()
        f_outcome = str(params.get("outcome") or "").strip().upper()
        q = str(params.get("q") or params.get("search") or "").strip().lower()
        rows = self._filter_decisions(f_symbol, f_action, f_outcome, q)
        total = len(rows)
        pages = max(1, int(math.ceil(total / limit))) if total else 1
        page = min(page, pages)
        start = (page - 1) * limit
        return {
            "ok": True, **base,
            "performance": perf,
            "decisions": rows[start:start + limit],
            "total": total, "page": page, "limit": limit, "pages": pages,
            "filters": {"symbol": f_symbol, "action": f_action, "outcome": f_outcome, "q": q},
            "lesson_count": len(base.get("memory_lessons") or []),
        }

    def _filter_decisions(self, f_symbol: str = "", f_action: str = "",
                          f_outcome: str = "", q: str = "") -> List[Dict[str, Any]]:
        rows = list(reversed(self.memory.recent_decisions(200)))
        out: List[Dict[str, Any]] = []
        for d in rows:
            if not isinstance(d, dict):
                continue
            if f_symbol and str(d.get("symbol") or "").lower() != f_symbol.lower():
                continue
            if f_action and str(d.get("action") or "").upper() != f_action:
                continue
            outcome_obj = d.get("outcome") if isinstance(d.get("outcome"), dict) else None
            outcome_val = str((outcome_obj or {}).get("outcome") or "").upper()
            if f_outcome:
                if f_outcome in ("PENDING", "NONE", "OPEN"):
                    if outcome_val:
                        continue
                elif outcome_val != f_outcome:
                    continue
            if q:
                ex = d.get("execution") if isinstance(d.get("execution"), dict) else {}
                hay = " ".join(str(x or "") for x in (
                    d.get("id"), d.get("symbol"), d.get("timeframe"), d.get("action"), d.get("side"),
                    d.get("regime"), d.get("rationale"), d.get("summary_vi"), d.get("model_used"),
                    ex.get("note"), (outcome_obj or {}).get("exit_reason"), outcome_val,
                )).lower()
                if q not in hay:
                    continue
            out.append(d)
        return out

    def journal_csv(self, params: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
        """Build CSV text for filtered decisions (GET /api/journal.csv)."""
        params = params or {}
        rows = self._filter_decisions(
            str(params.get("symbol") or "").strip(), str(params.get("action") or "").strip().upper(),
            str(params.get("outcome") or "").strip().upper(),
            str(params.get("q") or params.get("search") or "").strip().lower())
        buf = io.StringIO()
        cols = ["id", "ts", "created_at", "symbol", "timeframe", "action", "side", "entry", "sl", "tp", "lot",
                "confidence", "uncertainty", "regime", "veto", "veto_reasons", "auto_cycle", "model_used",
                "outcome", "pnl", "pnl_r", "exit_reason", "closed_at", "execution_note", "rationale", "summary_vi"]
        writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for d in rows:
            oc = d.get("outcome") if isinstance(d.get("outcome"), dict) else {}
            risk = d.get("risk") if isinstance(d.get("risk"), dict) else {}
            ex = d.get("execution") if isinstance(d.get("execution"), dict) else {}
            fcc = d.get("fcc") if isinstance(d.get("fcc"), dict) else {}
            writer.writerow({
                "id": d.get("id"), "ts": d.get("ts"), "created_at": d.get("created_at"),
                "symbol": d.get("symbol"), "timeframe": d.get("timeframe"),
                "action": d.get("action"), "side": d.get("side"),
                "entry": d.get("entry"), "sl": d.get("sl"), "tp": d.get("tp"), "lot": d.get("lot"),
                "confidence": d.get("confidence"), "uncertainty": d.get("uncertainty"),
                "regime": d.get("regime"), "veto": risk.get("veto"),
                "veto_reasons": "; ".join(str(x) for x in (d.get("veto_reasons") or risk.get("veto_reasons") or [])),
                "auto_cycle": bool(d.get("auto_cycle")), "model_used": d.get("model_used") or fcc.get("model_used"),
                "outcome": oc.get("outcome"), "pnl": oc.get("pnl"), "pnl_r": oc.get("pnl_r"),
                "exit_reason": oc.get("exit_reason"), "closed_at": oc.get("closed_at"),
                "execution_note": ex.get("note"), "rationale": d.get("rationale"),
                "summary_vi": d.get("summary_vi"),
            })
        filename = "journal_decisions.csv"
        return filename, "\ufeff" + buf.getvalue()

    def get_systems(self) -> Dict[str, Any]:
        try:
            existing = self.existing.collect()
        except Exception as exc:  # noqa: BLE001
            existing = {"collected_at": None, "read_only": True, "errors": [f"{type(exc).__name__}: {exc}"[:200]],
                        "dca_bot": {"available": False, "symbols": {}}, "gold_daemon": {"available": False},
                        "services": {}}
        md = None
        try:
            md = self.market.get_market(self.watched["symbol"], self.watched["timeframe"], 120, source="auto")
        except Exception:  # noqa: BLE001
            md = None
        quotes = self._paper_quotes(md)
        pv = self.paper.view(quotes)
        fcc = self._refresh_fcc_health(force=False)
        live_positions = (md.get("live_positions") or []) if md else []
        live_account = md.get("live_account") if md else None
        mt5_info = {
            "python": self.market.find_mt5_python() if hasattr(self.market, "find_mt5_python") else None,
            "available": bool(md and md.get("quote_source") == "MT5_LIVE"),
            "source": md.get("source") if md else None,
            "error": getattr(self.market, "_last_error", None),
            "read_only": True,
            "orders": (md.get("live_orders") or []) if md else [],
        }
        now = self.clock()
        return systems_view.aggregate_systems(
            existing, paper=pv, fcc=fcc, mt5=mt5_info, live_account=live_account,
            live_positions=live_positions, auto=self._auto_view(now), now_ts=now, now_iso=_iso(now))

    # ------------------------------------------------------------- ask AGI
    def _build_ask_snapshot(self, symbol: str, tf: str, md: Dict[str, Any]) -> Dict[str, Any]:
        """Read-only snapshot for the advisor (does NOT mark/close paper positions)."""
        quotes = self._paper_quotes(md)
        quotes.setdefault(symbol, md)
        pv = self.paper.view(quotes)
        try:
            existing = self.existing.collect()
        except Exception:  # noqa: BLE001
            existing = {}
        with self._lock:
            latest = self._latest.get(self._key(symbol, tf))
        now = self.clock()
        st = structure.compute_structure(structure.closed_bars_from_market(md),
                                         float(md.get("point") or 0.01), int(md.get("digits") or 2))
        return {
            "server_time": _iso(time.time()), "mode": self.mode,
            "watched": {"symbol": symbol, "timeframe": tf},
            "market": {k: md.get(k) for k in (
                "symbol", "timeframe", "source", "source_label", "is_live", "is_demo", "stale", "age_sec",
                "bid", "ask", "mid", "spread", "spread_points", "change_pct", "note", "digits", "point")},
            "indicators": md.get("indicators") or {},
            "structure": st,
            "council": {"latest": latest},
            "account": {
                "currency": pv["currency"], "balance": pv["balance"], "equity": pv["equity"],
                "floating_pnl": pv["floating_pnl"], "initial_balance": pv["initial_balance"],
                "live_positions": (md.get("live_positions") or []),
            },
            "positions": pv["positions"],
            "paper_stats": pv["stats"],
            "risk": self._risk_block(pv, md, latest, symbol),
            "auto": self._auto_view(now),
            "systems": {"mt5": {"available": bool(md.get("quote_source") == "MT5_LIVE")}},
            "journal": {"memory_lessons": self.memory.lessons(5) if hasattr(self.memory, "lessons") else []},
        }

    def ask_async(self, payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
        """POST /api/ask — async read-only advisory question (never trades)."""
        payload = payload or {}
        question = str(payload.get("question") or "").strip()
        if not question:
            return 400, {"ok": False, "error": "thiếu câu hỏi (question)"}
        if len(question) > 2000:
            question = question[:2000]
        symbol = str(payload.get("symbol") or self.watched["symbol"]).strip()
        tf = str(payload.get("timeframe") or payload.get("tf") or self.watched["timeframe"]).strip().upper()
        err = self._validate_symbol_tf(symbol, tf)
        if err:
            return 400, {"ok": False, "error": err}
        acfg = self._ask_cfg()
        min_interval = float(acfg.get("min_interval_sec", 10.0) or 0.0)
        now = self.clock()
        with self._lock:
            if min_interval > 0 and self._last_ask_at and (now - self._last_ask_at) < min_interval:
                retry = max(1, int(math.ceil(min_interval - (now - self._last_ask_at))))
                return 429, {
                    "ok": False, "error": f"Vui lòng chờ {retry}s trước khi hỏi AGI tiếp (giới hạn 1 câu / {int(min_interval)}s).",
                    "rate_limited": True, "retry_after_sec": retry,
                }
            self._last_ask_at = now
            self._seq += 1
            job_id = "ask_" + uuid.uuid4().hex[:10]
            job = {
                "job_id": job_id, "status": "running", "question": question,
                "symbol": symbol, "timeframe": tf, "created_at": _iso(time.time()),
                "started_ts": now, "finished_ts": None, "finished_at": None,
                "answer": None, "model": None, "latency_ms": 0, "error": None,
                "read_only": True, "seq": self._seq,
            }
            self._ask_jobs[job_id] = job
            self._ask_order.append(job_id)
            while len(self._ask_order) > 30:
                old = self._ask_order.pop(0)
                self._ask_jobs.pop(old, None)
        try:
            self.memory.record_event("info", f"Hỏi AGI ({symbol} {tf}): {question[:100]}", symbol)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._ask_executor.submit(self._run_ask_job, job_id, symbol, tf, question)
        except RuntimeError as exc:
            with self._lock:
                job.update({"status": "error", "error": f"executor unavailable: {exc}",
                            "finished_ts": self.clock(), "finished_at": _iso(time.time())})
            return 503, {"ok": False, "error": f"ask executor unavailable: {exc}"}
        return 202, {"ok": True, "accepted": True, "job_id": job_id, "status": "running",
                     "running": True, "symbol": symbol, "timeframe": tf,
                     "read_only": True, "note": "Tư vấn read-only — hệ thống không đặt lệnh."}

    def _ask_complete(self, system: str, user: str) -> Tuple[str, str, int]:
        """Call FCC via the existing client. Returns (answer, model, latency_ms) or raises RuntimeError."""
        acfg = self._ask_cfg()
        max_tokens = int(acfg.get("max_tokens", 1200) or 1200)
        timeout = float(acfg.get("timeout_sec", 30.0) or 30.0)
        try:
            health = self.client.health() if hasattr(self.client, "health") else {"healthy": True}
        except Exception as exc:  # noqa: BLE001
            health = {"healthy": False, "error": f"{type(exc).__name__}: {exc}"}
        if not health.get("healthy"):
            raise RuntimeError(f"FCC không khả dụng: {health.get('error') or 'offline'}")
        models_cfg = self.cfg.get("models") or {}
        models: List[str] = []
        for bucket in ("judge", "analyst", "risk"):
            for m in models_cfg.get(bucket) or []:
                if m and m not in models:
                    models.append(str(m))
        if not models:
            models = ["anthropic/opencode_zen/deepseek-v4.1-flash-free"]
        last_err = "no model available"
        for model in models[:6]:
            try:
                if hasattr(self.client, "complete"):
                    text, latency_ms = self.client.complete(model, system, user, max_tokens=max_tokens,
                                                            temperature=0.2, timeout=timeout)
                    if text and str(text).strip():
                        return str(text).strip(), model, int(latency_ms or 0)
                    last_err = "empty completion"
                    continue
                res = self.client.complete_json([model], system, user, max_tokens=max_tokens, timeout=timeout)
                if res and res.get("ok"):
                    data = res.get("data") if isinstance(res.get("data"), dict) else {}
                    txt = data.get("answer") or data.get("text") or data.get("response")
                    if txt and str(txt).strip():
                        return str(txt).strip(), str(res.get("model_used") or model), int(res.get("latency_ms") or 0)
                    last_err = "empty completion"
                else:
                    last_err = str((res or {}).get("error") or "unknown error")
            except Exception as exc:  # noqa: BLE001
                last_err = f"{type(exc).__name__}: {exc}"[:240]
        raise RuntimeError(last_err)

    def _run_ask_job(self, job_id: str, symbol: str, tf: str, question: str) -> None:
        t0 = time.time()
        answer: Optional[str] = None
        model = ""
        latency_ms = 0
        error: Optional[str] = None
        try:
            try:
                md = self.market.get_market(symbol, tf, 300, source="auto", force=True)
                snap = self._build_ask_snapshot(symbol, tf, md)
                lessons = self.memory.lessons(5) if hasattr(self.memory, "lessons") else []
                system, user = advisor.build_ask_prompt(snap, question, lessons)
                answer, model, latency_ms = self._ask_complete(system, user)
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"[:300]
                friendly = ("Không thể hỏi AGI lúc này — FCC/nguồn dữ liệu không khả dụng "
                            f"({error}). Đây là tư vấn read-only, hệ thống không thực hiện lệnh nào.")
                with self._lock:
                    job = self._ask_jobs.get(job_id)
                    if job is not None:
                        job.update({"status": "error", "error": friendly, "answer": None,
                                    "finished_ts": self.clock(), "finished_at": _iso(time.time()),
                                    "latency_ms": int((time.time() - t0) * 1000)})
                self._append_ask_history({
                    "id": job_id, "ts": _iso(time.time()), "question": question, "symbol": symbol,
                    "timeframe": tf, "answer": None, "model": model or None,
                    "latency_ms": int((time.time() - t0) * 1000), "ok": False, "error": friendly,
                })
                self._log("warn", f"ask error {symbol} {tf}: {error}")
                return
            total_ms = int((time.time() - t0) * 1000)
            with self._lock:
                job = self._ask_jobs.get(job_id)
                if job is not None:
                    job.update({"status": "done", "answer": answer, "model": model,
                                "latency_ms": latency_ms or total_ms, "error": None,
                                "finished_ts": self.clock(), "finished_at": _iso(time.time()),
                                "elapsed_ms": total_ms})
            self._append_ask_history({
                "id": job_id, "ts": _iso(time.time()), "question": question, "symbol": symbol,
                "timeframe": tf, "answer": answer, "model": model,
                "latency_ms": latency_ms or total_ms, "ok": True, "error": None,
                "read_only": True,
            })
            try:
                self.memory.record_event("info", f"AGI đã trả lời câu hỏi về {symbol}: {answer[:120]}", symbol)
            except Exception:  # noqa: BLE001
                pass
            self._log("info", f"ask done {symbol} {tf} model={model} latency_ms={latency_ms}")
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            with self._lock:
                job = self._ask_jobs.get(job_id)
                if job is not None:
                    job.update({"status": "error", "error": f"LỖI HỆ THỐNG: {exc}"[:300],
                                "finished_ts": self.clock(), "finished_at": _iso(time.time())})

    def _append_ask_history(self, row: Dict[str, Any]) -> None:
        limit = int(self._ask_cfg().get("history_limit", 100) or 100)
        with self._lock:
            self._ask_history.append(row)
            self._ask_history = self._ask_history[-limit:]
            self._save_ask_history()

    def ask_status(self, job_id: str) -> Tuple[int, Dict[str, Any]]:
        with self._lock:
            job = self._ask_jobs.get(job_id)
            if job is None:
                return 404, {"ok": False, "error": f"job không tồn tại: {job_id}"}
            out = dict(job)
            now = self.clock()
            out["elapsed_ms"] = int(out.get("elapsed_ms") or ((out.get("finished_ts") or now) - float(out.get("started_ts") or now)) * 1000)
            return 200, {"ok": True, **out}

    def ask_history(self, limit: int = 20) -> Dict[str, Any]:
        limit = max(1, min(100, int(limit or 20)))
        with self._lock:
            rows = list(reversed(self._ask_history[-limit:]))
        return {"ok": True, "items": rows, "count": len(rows), "read_only": True}

    # ---------------------------------------------- SuperChart read-only views
    def get_chart_objects(self, symbol: Optional[str] = None, timeframe: Optional[str] = None,
                          state: Optional[str] = None, kind: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
        sym = str(symbol).strip() if symbol else None
        tf = str(timeframe).strip().upper() if timeframe else None
        st = str(state).strip().lower() if state else None
        kd = str(kind).strip().lower() if kind else None
        if st and st not in CHART_VALID_STATES:
            return 400, {"ok": False, "error": f"invalid state: {st}"}
        if kd and kd not in CHART_VALID_KINDS:
            return 400, {"ok": False, "error": f"invalid kind: {kd}"}
        objs = self.chart_registry.list_objects(symbol=sym, timeframe=tf, state=st, kind=kd)
        return 200, {
            "ok": True,
            "only_view": True,
            "objects": objs,
            "count": len(objs),
            "filters": {"symbol": sym, "timeframe": tf, "state": st, "kind": kd},
        }

    def get_chart_activity(self, limit: int = 50, since_seq: Optional[int] = None,
                           symbol: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
        events = self.chart_controller.activity.list_events(
            limit=max(1, min(int(limit or 50), 200)),
            since_seq=since_seq,
            symbol=str(symbol).strip() if symbol else None,
        )
        return 200, {
            "ok": True,
            "only_view": True,
            "events": events,
            "count": len(events),
            "latest_seq": self.chart_controller.activity.latest_seq(),
        }

    def get_chart_viewport(self) -> Tuple[int, Dict[str, Any]]:
        vp = self.chart_controller.viewport.to_dict()
        return 200, {
            "ok": True,
            "only_view": True,
            "viewport": vp,
            "ai_cursor": vp["ai_cursor"],
        }

    # -------------------------------------------------------------- shutdown
    def shutdown(self) -> None:
        self._stop.set()
        # An in-flight council job writes decisions/activity into state_dir; wait for it before the
        # caller deletes its temp state (wait=False left the job writing into a removed directory).
        try:
            self._executor.shutdown(wait=True, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._ask_executor.shutdown(wait=True, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            if getattr(self, "evolution", None) is not None:
                self.evolution.shutdown()
        except Exception:  # noqa: BLE001
            pass
