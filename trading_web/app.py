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

from . import advisor, performance, structure, systems_view
from .existing_systems import ExistingSystems
from .live_broker import LiveAuditLog, LiveBroker, evaluate_live_order
from .market import MarketService, TF_SECONDS
from .onchart_bridge import council, schema
from .onchart_bridge.fcc_client import FCCClient
from .onchart_bridge.memory import MemoryStore
from .onchart_bridge.skills_loader import SkillLoader
from .paper import PaperBroker

APP_NAME = "AGI Trading Terminal"
APP_VERSION = "2.1.0"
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


def load_config(path: Optional[str] = None, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg_path = path or os.environ.get("TRADING_WEB_CONFIG") or os.path.join(_MODULE_DIR, "config.json")
    with open(cfg_path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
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
            request_timeout=float(cfg.get("fcc_request_timeout_sec", 25.0)),
            cooldown_sec=float(cfg.get("model_cooldown_sec", 60.0)),
        )
        self.paper = PaperBroker(os.path.join(self.state_dir, "paper.json"), cfg, clock=clock)

        safety = cfg.get("safety") or {}
        self.live_execution_enabled = bool(safety.get("live_execution_enabled", False))
        self.live_confirm_phrase = str(safety.get("live_confirm_phrase", "LIVE READ-ONLY"))
        self.live_execution_phrase = str(safety.get("live_execution_confirm_phrase", "XAC NHAN LIVE"))
        self.live_cfg = dict(cfg.get("live") or {})
        self.mode = "PAPER"  # PAPER is always the default; LIVE requires double confirm.
        self.live_broker = broker if broker is not None else LiveBroker(
            cfg, python_finder=(self.market.find_mt5_python if hasattr(self.market, "find_mt5_python") else None),
            clock=clock)
        self.live_audit = LiveAuditLog(os.path.join(self.state_dir, "live_audit.jsonl"))
        self._live_token: Optional[str] = None
        self._live_token_expires = 0.0
        self._live_armed_at = 0.0
        self._live_day_path = os.path.join(self.state_dir, "live_day_state.json")

        acfg = cfg.get("auto_cycle") or {}
        self.auto_cycle = {
            "enabled": bool(acfg.get("enabled", False)),
            "interval_sec": max(AUTO_MIN_INTERVAL, min(AUTO_MAX_INTERVAL, int(acfg.get("interval_sec", 60) or 60))),
            "symbols": [str(s) for s in (acfg.get("symbols") or []) if str(s) in self.symbols],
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
        self._scheduler: Optional[threading.Thread] = None
        if start_scheduler:
            self._scheduler = threading.Thread(target=self._scheduler_loop, name="tw-auto-cycle", daemon=True)
            self._scheduler.start()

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

    def _auto_view(self, now: float) -> Dict[str, Any]:
        with self._lock:
            ac = dict(self.auto_cycle)
        nxt = ac.get("next_cycle_at")
        cool = ac.get("cooldown_until")
        return {
            "enabled": bool(ac["enabled"]), "interval_sec": int(ac["interval_sec"]),
            "symbols": list(ac.get("symbols") or []), "effective_symbols": self._auto_symbols(),
            "auto_execute": bool(ac.get("auto_execute", True)),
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

    def risk_limits(self, symbol: str) -> Dict[str, Any]:
        out = dict(self.cfg.get("risk") or {})
        overrides = (self.cfg.get("risk_by_symbol") or {}).get(symbol) or {}
        out.update(overrides)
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

    def _paper_quotes(self, md: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
        if md is None:
            try:
                md = self.market.get_market(self.watched["symbol"], self.watched["timeframe"], 120, source="auto")
            except Exception:  # noqa: BLE001
                md = None
        quotes: Dict[str, Dict[str, Any]] = {}
        if md:
            quotes[md["symbol"]] = md
            for sym, q in (md.get("other_quotes") or {}).items():
                if isinstance(q, dict):
                    quotes[sym] = q
        return quotes

    def _record_paper_trade(self, trade: Dict[str, Any]) -> None:
        try:
            self.memory.record_outcome({
                "symbol": trade.get("symbol"), "side": trade.get("side"), "action": "PAPER",
                "regime": trade.get("regime") or "",
                "outcome": trade.get("outcome"), "pnl": trade.get("pnl"),
                "pnl_r": trade.get("pnl_r"), "exit_reason": trade.get("exit_reason"),
                "decision_id": trade.get("decision_id"),
                "note": f"PAPER {trade.get('id')} entry={trade.get('entry')} exit={trade.get('exit')} lot={trade.get('lot')}",
            })
        except Exception:  # noqa: BLE001
            pass
        did = trade.get("decision_id")
        if did and hasattr(self.memory, "update_decision_outcome"):
            try:
                self.memory.update_decision_outcome(str(did), trade)
            except Exception:  # noqa: BLE001
                pass
        self._log("outcome", f"PAPER {trade.get('symbol')} {trade.get('side')} {trade.get('outcome')} "
                             f"pnl={trade.get('pnl')} R={trade.get('pnl_r')} reason={trade.get('exit_reason')}")

    # --------------------------------------------------------------- health
    def health(self) -> Dict[str, Any]:
        fcc = self._refresh_fcc_health(force=False)
        try:
            md = self.market.get_market(self.watched["symbol"], self.watched["timeframe"], 120, source="auto")
            market_info = {"symbol": md["symbol"], "source": md["source"], "source_label": md["source_label"],
                           "is_live": md["is_live"], "is_demo": md["is_demo"], "stale": md["stale"],
                           "age_sec": md["age_sec"], "bid": md["bid"], "ask": md["ask"]}
        except Exception as exc:  # noqa: BLE001
            market_info = {"error": f"{type(exc).__name__}: {exc}"[:160]}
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
            "mt5_python": self.market.find_mt5_python() if hasattr(self.market, "find_mt5_python") else None,
            "pending_jobs": len(running), "last_seq": last_seq,
            "skills": self.skills.names() if hasattr(self.skills, "names") else [],
            "memory": self.memory.stats() if hasattr(self.memory, "stats") else {},
            "auto": self._auto_view(self.clock()),
            "live_session_armed": self._live_session_armed(),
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
        self.paper.mark(quotes)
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
        verdict: Optional[Dict[str, Any]] = None
        try:
            md = self.market.get_market(symbol, tf, 300, source="auto" if source in ("", "auto") else source, force=True)
            snap = self.build_council_snapshot(symbol, tf, md)
            ccfg = copy.deepcopy(self.cfg)
            ccfg["risk"] = self.risk_limits(symbol)
            verdict = council.run_council(snap, ccfg, self.client, self.skills, self.memory)
            schema.validate_verdict(verdict)
            verdict["market_source"] = md.get("source")
            verdict["market_source_label"] = md.get("source_label")
            verdict["is_demo_data"] = bool(md.get("is_demo"))
            verdict["is_live_data"] = bool(md.get("is_live"))
            verdict["auto_cycle"] = bool(auto_run)
            verdict["job_id"] = job_id
            with self._lock:
                job = self._jobs.get(job_id)
                verdict["seq"] = job.get("seq") if job else None
            # Phase 2: AUTO cycles execute the verdict on the PAPER broker.
            execution = self._process_verdict(verdict, auto_run=auto_run, md=md)
            verdict["execution"] = execution
            if hasattr(self.memory, "update_decision"):
                self.memory.update_decision(str(verdict.get("id")), {
                    "execution": execution, "auto_cycle": bool(auto_run),
                    "summary_vi": verdict.get("summary_vi"), "proposed": verdict.get("proposed"),
                    "votes": verdict.get("votes"),
                })
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.update({"status": "done", "finished_at": _iso(self.clock()), "finished_ts": self.clock(),
                                "result": verdict, "market_source": md.get("source"), "error": None})
                self._latest[self._key(symbol, tf)] = verdict
            self._save_latest()
            self.memory.record_event("info", f"Hội đồng xong {symbol} {tf}: {verdict.get('summary_vi', '')[:140]}"
                                             + (f" · AUTO: {execution.get('note', '')}" if auto_run else ""), symbol)
            self._log("info", f"council done {symbol} {tf} action={verdict.get('action')} auto={auto_run} exec={execution.get('note')}")
            if auto_run:
                fcc_ok = bool((verdict.get("fcc") or {}).get("healthy"))
                self._note_fcc_result(ok=fcc_ok, error=None if fcc_ok else str((verdict.get("fcc") or {}).get("error") or "FCC OFFLINE"))
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"[:240]
            traceback.print_exc()
            verdict = self._safe_wait_verdict(symbol, tf, f"LỖI HỆ THỐNG — fallback WAIT ({err})")
            verdict["job_id"] = job_id
            verdict["auto_cycle"] = bool(auto_run)
            verdict["execution"] = {"opened": False, "closed": [], "note": "LỖI HỆ THỐNG — fail-closed WAIT"}
            try:
                schema.validate_verdict(verdict)
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.update({"status": "error", "finished_at": _iso(self.clock()), "finished_ts": self.clock(),
                                "error": err, "result": verdict})
                verdict["seq"] = job.get("seq") if job else None
                self._latest[self._key(symbol, tf)] = verdict
            self._save_latest()
            try:
                self.memory.record_decision(verdict)
                self.memory.record_event("error", f"Hội đồng lỗi {symbol} {tf}: {err}", symbol)
            except Exception:  # noqa: BLE001
                pass
            self._log("error", f"council error {symbol} {tf}: {err}")
            if auto_run:
                self._note_fcc_result(ok=False, error=err)

    def _process_verdict(self, verdict: Dict[str, Any], auto_run: bool, md: Dict[str, Any]) -> Dict[str, Any]:
        """Execute an AUTO verdict on the PAPER broker (open on BUY/SELL, close on CLOSE/HOLD)."""
        action = str(verdict.get("action") or "WAIT").upper()
        symbol = str(verdict.get("symbol") or "")
        out: Dict[str, Any] = {"auto": bool(auto_run), "opened": False, "closed": [], "note": ""}
        if not auto_run:
            out["note"] = "thủ công — không tự động vào lệnh"
            return out
        if not bool(self.auto_cycle.get("auto_execute", True)):
            out["note"] = "auto_execute đang tắt"
            return out
        if self.mode != "PAPER":
            out["note"] = "không ở chế độ PAPER — bỏ qua thực thi"
            return out
        quotes = self._paper_quotes(md)
        if md and md.get("symbol"):
            quotes.setdefault(md["symbol"], md)
        # Mark to market + process SL/TP before deciding on new actions.
        for t in self.paper.mark(quotes):
            self._record_paper_trade(t)
            self.memory.record_event("outcome", f"PAPER tự động đóng {t['symbol']} {t['exit_reason']}: {t['outcome']} {t['pnl']:+.2f} ({t['pnl_r']:+.2f}R)", t["symbol"])
        risk = verdict.get("risk") or {}
        if action in ("BUY", "SELL"):
            if risk.get("veto") or not risk.get("approved", False):
                out["note"] = "RISK VETO — không vào lệnh"
                return out
            lot = float(verdict.get("lot") or 0.0)
            entry = float(verdict.get("entry") or 0.0)
            sl = float(verdict.get("sl") or 0.0)
            tp = float(verdict.get("tp") or 0.0)
            if lot <= 0 or entry <= 0 or sl <= 0 or tp <= 0:
                out["note"] = "kế hoạch vào lệnh không hợp lệ (lot/entry/sl/tp)"
                return out
            limits = self.risk_limits(symbol)
            pv = self.paper.view(quotes)
            max_pos = int(limits.get("max_positions", 2))
            if len(pv["positions"]) >= max_pos:
                out["note"] = f"đã đủ max_positions ({len(pv['positions'])}/{max_pos}) — bỏ qua vào lệnh"
                return out
            res, perr = self.paper.open_position({
                "symbol": symbol, "side": action, "lot": lot, "entry": entry, "sl": sl, "tp": tp,
                "source": "AUTO", "decision_id": verdict.get("id"),
                "note": f"AUTO {verdict.get('id')}",
            }, quotes, decision=verdict)
            if perr:
                out["note"] = f"không mở được lệnh PAPER: {perr}"
                return out
            pos = res["position"]
            out.update({"opened": True, "position_id": pos.get("id"), "order_id": res["order"].get("id"),
                        "side": action, "lot": pos.get("lot"), "entry": pos.get("entry"),
                        "sl": pos.get("sl"), "tp": pos.get("tp"),
                        "note": f"đã tự động mở PAPER {action} {pos.get('lot')} lot {symbol} @ {pos.get('entry')}"})
            self.memory.record_event("info", f"AUTO mở lệnh PAPER {action} {pos['lot']} {symbol} @ {pos['entry']} (SL {pos['sl']}, TP {pos['tp']})", symbol)
            self._log("trade", f"AUTO OPEN {symbol} {action} lot={pos['lot']} entry={pos['entry']} sl={pos['sl']} tp={pos['tp']} decision={verdict.get('id')}")
            return out
        if action in ("CLOSE", "HOLD"):
            reason = "COUNCIL_CLOSE" if action == "CLOSE" else "COUNCIL_HOLD"
            trades = self.paper.close_symbol(symbol, quotes, reason=reason)
            for t in trades:
                self._record_paper_trade(t)
                self.memory.record_event("outcome", f"Hội đồng {action} → đóng PAPER {t['symbol']} {t['outcome']} {t['pnl']:+.2f} ({t['pnl_r']:+.2f}R)", t["symbol"])
            out["closed"] = [t.get("id") for t in trades]
            if trades:
                out["note"] = f"hội đồng {action} — đã đóng {len(trades)} vị thế PAPER"
                self._log("trade", f"AUTO CLOSE {symbol} reason={reason} trades={out['closed']}")
            else:
                out["note"] = f"hội đồng {action} — không có vị thế PAPER nào để đóng"
            return out
        out["note"] = f"{action} — không có hành động PAPER"
        return out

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
                "daily_loss_stop_pct": float(self.live_cfg.get("daily_loss_stop_pct", 3.0)),
                "max_positions": int(self.live_cfg.get("max_positions", 2)),
                "max_spread_points": float(self.live_cfg.get("max_spread_points", 350.0)),
                "max_volume": float(self.live_cfg.get("max_volume", 1.0)),
            },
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
        # Manual PAPER orders must still respect the deterministic hard risk cap when SL is given.
        if decision is None and float(data.get("sl") or 0.0) > 0:
            side_u = str(data.get("side") or "").strip().upper()
            sl = float(data.get("sl") or 0.0)
            lot = float(data.get("lot") or 0.0)
            entry_px = float(data.get("entry") or 0.0) or float(md.get("ask") if side_u == "BUY" else md.get("bid") or 0.0)
            rcfg = self.risk_limits(symbol)
            scfg = self.symbols[symbol]
            vpp = (float(scfg.get("tick_value") or 0.0) / float(scfg.get("tick_size") or 1.0)) if float(scfg.get("tick_size") or 0) > 0 else float(scfg.get("contract_size") or 1.0)
            pv = self.paper.view(quotes)
            risk_amt = abs(entry_px - sl) * lot * vpp
            if pv["equity"] > 0 and risk_amt / pv["equity"] * 100.0 > float(rcfg.get("hard_max_risk_pct", 1.0)) + 1e-9:
                return 400, {"ok": False, "error": f"risk_above_hard_cap: rủi ro {risk_amt / pv['equity'] * 100:.2f}% > {rcfg.get('hard_max_risk_pct')}%"}
        res, perr = self.paper.open_position(data, quotes, decision=decision)
        if perr:
            return 400, {"ok": False, "error": perr}
        o = res["order"]
        self.memory.record_event("info", f"PAPER mở lệnh {o['side']} {o['lot']} {o['symbol']} @ {o['entry']} (SL {o['sl']}, TP {o['tp']})", o["symbol"])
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
        self._record_paper_trade(trade)
        self.memory.record_event("info", f"PAPER đóng {trade['symbol']} {trade['side']} {trade['lot']} @ {trade['exit']} → {trade['outcome']} {trade['pnl']:+.2f} ({trade['exit_reason']})", trade["symbol"])
        return 200, {"ok": True, "trade": trade}

    def reset_paper(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        if (payload or {}).get("confirm") is not True:
            return 400, {"ok": False, "error": "reset yêu cầu confirm=true"}
        res = self.paper.reset()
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
        quotes = self._paper_quotes(md)
        auto_closed: List[Dict[str, Any]] = []
        if quotes:
            auto_closed = self.paper.mark(quotes)
            for t in auto_closed:
                self._record_paper_trade(t)
                self.memory.record_event("outcome", f"PAPER tự động đóng {t['symbol']} {t['exit_reason']}: {t['outcome']} {t['pnl']:+.2f} ({t['pnl_r']:+.2f}R)", t["symbol"])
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
        safety = {
            "paper_default": True, "live_requires_double_confirm": True,
            "live_confirm_phrase": self.live_confirm_phrase,
            "live_execution_confirm_phrase": self.live_execution_phrase,
            "live_execution_enabled": self.live_execution_enabled,
            "live_execution_active": armed,
            "live_session_armed": armed,
            "live_armed_until": _iso(self._live_token_expires) if armed else None,
            "live_armed_remaining_sec": max(0, int(self._live_token_expires - now)) if armed else 0,
            "live_read_only": not armed,
            "live_note": ("LIVE EXECUTION đang BẬT (do cấu hình) — mọi lệnh thật yêu cầu chế độ LIVE + arm + mật mã + risk gate."
                          if self.live_execution_enabled else
                          "LIVE EXECUTION đang tắt để an toàn. Chế độ LIVE chỉ hiển thị dữ liệu MT5 read-only."),
            "live_risk_gates": live_info.get("risk_gates"),
        }
        mt5_info = {
            "python": self.market.find_mt5_python() if hasattr(self.market, "find_mt5_python") else None,
            "available": bool(md and md.get("quote_source") == "MT5_LIVE"),
            "source": md.get("source") if md else None,
            "error": getattr(self.market, "_last_error", None),
            "read_only": True,
            "orders": (md.get("live_orders") or []) if md else [],
        }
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
            "auto": auto_block,
            "watched": {"symbol": symbol, "timeframe": tf},
            "symbols": [{"symbol": s["symbol"], "label": s.get("label", s["symbol"])} for s in self.cfg.get("symbols", [])],
            "timeframes": self.timeframes,
            "market": market_view,
            "indicators": indicators,
            "structure": structure_block,
            "watchlist": watch,
            "account": {
                "mode": self.mode, "currency": pv["currency"], "balance": pv["balance"], "equity": pv["equity"],
                "floating_pnl": pv["floating_pnl"], "initial_balance": pv["initial_balance"],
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
        try:
            closed = self.paper.all_closed()
            curve = self.paper.all_equity_curve()
            init = float(getattr(self.paper, "initial_balance", 0.0) or 0.0)
            decisions_n = int((self.memory.stats() or {}).get("decisions") or 0)
            return performance.compute_performance(closed, curve, init, decisions_n)
        except Exception:  # noqa: BLE001
            return performance.compute_performance([], [], 0.0, 0)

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
        if active in self.symbols and active not in symbols:
            symbols.insert(0, active)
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

    # -------------------------------------------------------------- shutdown
    def shutdown(self) -> None:
        self._stop.set()
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._ask_executor.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass
