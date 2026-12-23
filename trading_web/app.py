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

from .existing_systems import ExistingSystems
from .market import MarketService, TF_SECONDS
from .onchart_bridge import council, schema
from .onchart_bridge.fcc_client import FCCClient
from .onchart_bridge.memory import MemoryStore
from .onchart_bridge.skills_loader import SkillLoader
from .paper import PaperBroker

APP_NAME = "AGI Trading Terminal"
APP_VERSION = "1.0.0"
_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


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
    if overrides:
        cfg = _deep_merge(cfg, overrides)
    cfg["_config_path"] = cfg_path
    return cfg


class TradingWebApp:
    def __init__(self, cfg: Dict[str, Any], state_dir: Optional[str] = None,
                 market: Optional[Any] = None, existing: Optional[Any] = None,
                 client: Optional[Any] = None, memory: Optional[MemoryStore] = None,
                 skills: Optional[SkillLoader] = None, clock=time.time,
                 start_scheduler: bool = True):
        self.cfg = cfg
        self.clock = clock
        self.state_dir = state_dir or os.environ.get("TRADING_WEB_STATE_DIR") or os.path.join(
            os.path.dirname(_MODULE_DIR), "data", "trading_web")
        os.makedirs(self.state_dir, exist_ok=True)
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
        self.mode = "PAPER"  # PAPER is always the default; LIVE is read-only and requires double confirm.

        acfg = cfg.get("auto_cycle") or {}
        self.auto_cycle = {
            "enabled": bool(acfg.get("enabled", False)),
            "interval_sec": max(15, min(3600, int(acfg.get("interval_sec", 60) or 60))),
            "next_cycle_at": None,
        }
        if self.auto_cycle["enabled"]:
            self.auto_cycle["next_cycle_at"] = self.clock() + self.auto_cycle["interval_sec"]

        self._lock = threading.RLock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._job_order: List[str] = []
        self._latest: Dict[str, Dict[str, Any]] = {}
        self._seq = 0
        self._fcc_health: Dict[str, Any] = {"healthy": False, "latency_ms": 0, "error": "not checked", "model": ""}
        self._fcc_health_at = 0.0
        self._offline_events: Dict[str, float] = {}
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tw-council")
        self._scheduler: Optional[threading.Thread] = None
        if start_scheduler:
            self._scheduler = threading.Thread(target=self._scheduler_loop, name="tw-auto-cycle", daemon=True)
            self._scheduler.start()

    # ---------------------------------------------------------------- helpers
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
                "note": f"PAPER {trade.get('id')} entry={trade.get('entry')} exit={trade.get('exit')} lot={trade.get('lot')}",
            })
        except Exception:  # noqa: BLE001
            pass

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
            "mode": self.mode, "paper_only": True,
            "live_execution_enabled": self.live_execution_enabled, "live_execution_active": False,
            "fcc": fcc, "market": market_info,
            "mt5_python": self.market.find_mt5_python() if hasattr(self.market, "find_mt5_python") else None,
            "pending_jobs": len(running), "last_seq": last_seq,
            "skills": self.skills.names() if hasattr(self.skills, "names") else [],
            "memory": self.memory.stats() if hasattr(self.memory, "stats") else {},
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
        return 200, {
            "ok": True, "symbol": md["symbol"], "timeframe": md["timeframe"],
            "source": md["source"], "source_label": md["source_label"], "quote_source": md["quote_source"],
            "is_live": md["is_live"], "is_demo": md["is_demo"], "stale": md["stale"],
            "age_sec": md["age_sec"], "as_of": md["as_of"], "note": md["note"],
            "bid": md["bid"], "ask": md["ask"], "mid": md.get("mid"), "last": md.get("mid"),
            "spread": md["spread"], "spread_points": md["spread_points"],
            "digits": md["digits"], "point": md["point"], "bars": md["bars"],
            "indicators": md["indicators"], "levels": levels, "markers": markers,
            "fetched_at": md["fetched_at"], "latency_ms": md["latency_ms"],
            "forming_last": md["forming_last"],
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
                          source: str = "auto") -> Tuple[int, Dict[str, Any]]:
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
                "market_source": None, "dedup": False,
            }
            self._jobs[job_id] = job
            self._job_order.append(job_id)
            while len(self._job_order) > 40:
                old = self._job_order[0]
                if self._jobs.get(old, {}).get("status") == "running":
                    break
                self._job_order.pop(0)
                self._jobs.pop(old, None)
        self.memory.record_event("info", f"Bắt đầu chạy hội đồng AGI {symbol} {tf}", symbol)
        try:
            self._executor.submit(self._run_council_job, job_id, symbol, tf, source or "auto")
        except RuntimeError as exc:
            with self._lock:
                job.update({"status": "error", "error": str(exc), "finished_at": _iso(self.clock()), "finished_ts": self.clock()})
            return 503, {"ok": False, "error": f"executor unavailable: {exc}"}
        return 202, {"ok": True, "accepted": True, "job_id": job_id, "status": "running",
                     "running": True, "dedup": False, "symbol": symbol, "timeframe": tf, "seq": self._seq}

    def _run_council_job(self, job_id: str, symbol: str, tf: str, source: str) -> None:
        now = self.clock()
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
            verdict["auto_cycle"] = False
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.update({"status": "done", "finished_at": _iso(self.clock()), "finished_ts": self.clock(),
                                "result": verdict, "market_source": md.get("source"), "error": None})
                verdict["job_id"] = job_id
                verdict["seq"] = job.get("seq") if job else None
                self._latest[self._key(symbol, tf)] = verdict
            self.memory.record_event("info", f"Hội đồng xong {symbol} {tf}: {verdict.get('summary_vi', '')[:140]}", symbol)
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"[:240]
            traceback.print_exc()
            verdict = self._safe_wait_verdict(symbol, tf, f"LỖI HỆ THỐNG — fallback WAIT ({err})")
            verdict["job_id"] = job_id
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
            try:
                self.memory.record_decision(verdict)
                self.memory.record_event("error", f"Hội đồng lỗi {symbol} {tf}: {err}", symbol)
            except Exception:  # noqa: BLE001
                pass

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
        if mode != prev:
            self.memory.record_event("warn" if mode == "LIVE" else "info",
                                     f"Chuyển chế độ {prev} → {mode}" + (" (LIVE READ-ONLY, không gửi lệnh thật)" if mode == "LIVE" else ""))
        return 200, {"ok": True, "mode": self.mode, "live_execution_enabled": self.live_execution_enabled,
                     "live_execution_active": False, "live_read_only": True}

    def update_config(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        now = self.clock()
        with self._lock:
            symbol = str(payload.get("symbol") or self.watched["symbol"]).strip()
            tf = str(payload.get("timeframe") or self.watched["timeframe"]).strip().upper()
            err = self._validate_symbol_tf(symbol, tf)
            if err:
                return 400, {"ok": False, "error": err}
            self.watched["symbol"] = symbol
            self.watched["timeframe"] = tf
            ac = payload.get("auto_cycle")
            interval = payload.get("interval_sec")
            if isinstance(ac, dict):
                if "enabled" in ac:
                    self.auto_cycle["enabled"] = bool(ac["enabled"])
                if "interval_sec" in ac:
                    interval = ac["interval_sec"]
            elif ac is not None:
                self.auto_cycle["enabled"] = bool(ac)
            if interval is not None:
                try:
                    iv = int(interval)
                except (TypeError, ValueError):
                    return 400, {"ok": False, "error": "interval_sec không hợp lệ"}
                if iv < 15 or iv > 3600:
                    return 400, {"ok": False, "error": "interval_sec phải trong khoảng 15..3600"}
                self.auto_cycle["interval_sec"] = iv
            if self.auto_cycle["enabled"]:
                if not self.auto_cycle.get("next_cycle_at"):
                    self.auto_cycle["next_cycle_at"] = now + self.auto_cycle["interval_sec"]
            else:
                self.auto_cycle["next_cycle_at"] = None
            ac_state = dict(self.auto_cycle)
        if ac is not None or interval is not None:
            self.memory.record_event("info", f"Cấu hình auto-cycle: {'BẬT' if ac_state['enabled'] else 'TẮT'} mỗi {ac_state['interval_sec']}s")
        return 200, {"ok": True, "symbol": symbol, "timeframe": tf,
                     "auto_cycle": {**ac_state, "remaining_sec": max(0, int(ac_state["next_cycle_at"] - now)) if ac_state.get("next_cycle_at") else None}}

    def _scheduler_loop(self) -> None:
        offline_noted_at = 0.0
        while not self._stop.wait(0.3):
            try:
                now = self.clock()
                with self._lock:
                    enabled = self.auto_cycle["enabled"]
                    due = self.auto_cycle.get("next_cycle_at")
                    symbol = self.watched["symbol"]
                    tf = self.watched["timeframe"]
                if not enabled or not due:
                    continue
                if now < due:
                    continue
                running = any(j.get("status") == "running" and j.get("symbol") == symbol and j.get("timeframe") == tf
                              for j in list(self._jobs.values()))
                if running:
                    with self._lock:
                        self.auto_cycle["next_cycle_at"] = now + 2
                    continue
                fcc = self._refresh_fcc_health(force=False)
                if not fcc.get("healthy"):
                    if now - offline_noted_at > 30:
                        offline_noted_at = now
                        self.memory.record_event("warn", "Auto-cycle: FCC OFFLINE — bỏ qua chu kỳ, chờ FCC trở lại", symbol)
                    with self._lock:
                        self.auto_cycle["next_cycle_at"] = now + min(10, self.auto_cycle["interval_sec"])
                    continue
                with self._lock:
                    self.auto_cycle["next_cycle_at"] = now + self.auto_cycle["interval_sec"]
                self.run_council_async(symbol, tf, source="auto")
            except Exception:  # noqa: BLE001
                traceback.print_exc()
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
        memory_outcomes = list(reversed(self.memory.recent_outcomes(15)))
        dca_lessons = []
        try:
            dca_lessons = ((existing.get("dca_bot") or {}).get("memory") or {}).get("recent") or []
        except Exception:  # noqa: BLE001
            dca_lessons = []
        return {
            "paper_trades": pv.get("closed", [])[:20],
            "memory_outcomes": memory_outcomes,
            "lessons": dca_lessons[:10],
            "stats": self.memory.stats(),
        }

    def _council_block(self, existing: Dict[str, Any], fcc: Dict[str, Any], now: float) -> Dict[str, Any]:
        symbol = self.watched["symbol"]
        tf = self.watched["timeframe"]
        key = self._key(symbol, tf)
        with self._lock:
            latest = self._latest.get(key)
            running = next((j for j in self._jobs.values() if j.get("status") == "running" and j.get("symbol") == symbol and j.get("timeframe") == tf), None)
            last_job = None
            for jid in reversed(self._job_order):
                j = self._jobs.get(jid)
                if j and j.get("symbol") == symbol and j.get("timeframe") == tf:
                    last_job = j
                    break
            ac = dict(self.auto_cycle)
            running_count = sum(1 for j in self._jobs.values() if j.get("status") == "running")
        hist = list(reversed(self.memory.recent_decisions(15)))
        events = list(reversed(self.memory.recent_feed(18, symbol)))
        ac_out = {
            "enabled": ac["enabled"], "interval_sec": ac["interval_sec"],
            "next_cycle_at": ac.get("next_cycle_at"),
            "next_cycle_at_iso": _iso(ac["next_cycle_at"]) if ac.get("next_cycle_at") else None,
            "remaining_sec": max(0, int(round(ac["next_cycle_at"] - now))) if (ac["enabled"] and ac.get("next_cycle_at")) else None,
        }
        return {
            "status": "running" if running else ("done" if latest else "idle"),
            "running": bool(running),
            "job_id": running["job_id"] if running else (last_job["job_id"] if last_job else None),
            "latest": latest,
            "history": hist,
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
        safety = {
            "paper_default": True, "live_requires_double_confirm": True,
            "live_confirm_phrase": self.live_confirm_phrase,
            "live_execution_enabled": self.live_execution_enabled,
            "live_execution_active": False, "live_read_only": True,
            "live_note": "Chế độ LIVE chỉ hiển thị dữ liệu broker ở dạng read-only (MT5). Không có lệnh thật nào được gửi từ app này.",
        }
        mt5_info = {
            "python": self.market.find_mt5_python() if hasattr(self.market, "find_mt5_python") else None,
            "available": bool(md and md.get("quote_source") == "MT5_LIVE"),
            "source": md.get("source") if md else None,
            "error": getattr(self.market, "_last_error", None),
            "read_only": True,
        }
        council_block = self._council_block(existing, fcc, now)
        latest = council_block.get("latest")
        return {
            "ok": True, "app": {"name": APP_NAME, "version": APP_VERSION},
            "server_time": _iso(time.time()), "server_epoch": time.time(),
            "uptime_sec": int(time.time() - self._started_at),
            "mode": self.mode,
            "safety": safety,
            "watched": {"symbol": symbol, "timeframe": tf},
            "symbols": [{"symbol": s["symbol"], "label": s.get("label", s["symbol"])} for s in self.cfg.get("symbols", [])],
            "timeframes": self.timeframes,
            "market": market_view,
            "indicators": indicators,
            "account": {
                "mode": self.mode, "currency": pv["currency"], "balance": pv["balance"], "equity": pv["equity"],
                "floating_pnl": pv["floating_pnl"], "initial_balance": pv["initial_balance"],
                "live_readonly": md.get("live_account") if md else None,
                "live_positions": (md.get("live_positions") or []) if md else [],
            },
            "positions": pv["positions"],
            "orders": pv["orders"],
            "closed_trades": pv["closed"],
            "equity_curve": pv["equity_curve"],
            "paper_stats": pv["stats"],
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

    def get_journal(self) -> Dict[str, Any]:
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
        return {"ok": True, **self._journal(pv, existing)}

    def get_systems(self) -> Dict[str, Any]:
        try:
            existing = self.existing.collect()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        return {"ok": True, **existing}

    # -------------------------------------------------------------- shutdown
    def shutdown(self) -> None:
        self._stop.set()
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass
