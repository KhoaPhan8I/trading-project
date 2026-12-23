"""Local localhost bridge API between MT5 EA (OnChartAGI.mq5) and the FCC brain.

Run from the repository root:
    python -m onchart_agi.bridge.server --port 8099

Endpoints (JSON, 127.0.0.1 only):
    GET  /health
    POST /api/v1/context   -> {"snapshot": {...}} or raw snapshot; schedules council cycle
    GET  /api/v1/poll      -> latest decision + running flag + feed + memory + fcc status
    GET  /api/v1/feed      -> recent on-chart feed events
    POST /api/v1/outcome   -> record a closed (paper/live) trade outcome -> memory lesson
    POST /api/v1/event     -> record an arbitrary chart event (errors, close-all, mode...)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

if __package__ in (None, ""):  # allow `python onchart_agi/bridge/server.py`
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from onchart_agi import __version__
from onchart_agi.bridge import council, schema
from onchart_agi.bridge.config import DEFAULT_STATE_DIR, load_config, resolve_skills_dir
from onchart_agi.bridge.fcc_client import FCCClient
from onchart_agi.bridge.memory import MemoryStore
from onchart_agi.bridge.skills_loader import SkillLoader

MAX_BODY_BYTES = 2 * 1024 * 1024


class BridgeApp:
    def __init__(
        self,
        cfg: Dict[str, Any],
        state_dir: Optional[str] = None,
        client: Optional[Any] = None,
        skills: Optional[SkillLoader] = None,
        memory: Optional[MemoryStore] = None,
        config_path: Optional[str] = None,
    ) -> None:
        self.cfg = cfg
        self.client = client or FCCClient(
            base_url=cfg.get("fcc_base_url", "http://127.0.0.1:8082"),
            api_key=cfg.get("fcc_api_key", "test"),
            health_timeout=float(cfg.get("fcc_health_timeout_sec", 3.0)),
            request_timeout=float(cfg.get("fcc_request_timeout_sec", 25.0)),
            cooldown_sec=float(cfg.get("model_cooldown_sec", 180.0)),
        )
        self.skills = skills or SkillLoader(resolve_skills_dir(cfg, config_path))
        self.memory = memory or MemoryStore(state_dir or DEFAULT_STATE_DIR, cfg)
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="agi-council")
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._latest: Dict[str, Dict[str, Any]] = {}
        self._last_context: Dict[str, Dict[str, Any]] = {}
        self._seq = 0
        self._started_at = time.time()
        self._fcc_health: Dict[str, Any] = {"healthy": False, "latency_ms": 0, "error": "not checked", "model": ""}
        self._fcc_health_at = 0.0

    # ------------------------- helpers -------------------------
    @staticmethod
    def _key(symbol: str, tf: str) -> str:
        return f"{symbol or 'UNKNOWN'}|{tf or 'M5'}"

    def _refresh_health(self, force: bool = False) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            fresh = (now - self._fcc_health_at) < 5.0
            if fresh and not force:
                return dict(self._fcc_health)
        try:
            h = self.client.health()
        except Exception as exc:  # noqa: BLE001
            h = {"healthy": False, "latency_ms": 0, "error": f"{type(exc).__name__}: {exc}"[:200], "model": ""}
        with self._lock:
            self._fcc_health = h
            self._fcc_health_at = time.time()
        return dict(h)

    # ------------------------- API methods -------------------------
    def health(self, query: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        fcc = self._refresh_health(force=True)
        with self._lock:
            running = [k for k, j in self._jobs.items() if j.get("status") == "running"]
        return {
            "ok": True,
            "service": "onchart-agi-bridge",
            "version": __version__,
            "uptime_sec": int(time.time() - self._started_at),
            "fcc": fcc,
            "pending_jobs": len(running),
            "memory": self.memory.stats(),
            "skills": self.skills.names(),
        }

    def submit_context(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        if not isinstance(payload, dict):
            return 400, {"ok": False, "error": "snapshot must be a JSON object"}
        snap = payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else payload
        symbol = str(snap.get("symbol") or "").strip()
        if not symbol:
            return 400, {"ok": False, "error": "missing symbol"}
        bars = snap.get("bars")
        if not isinstance(bars, list) or len(bars) == 0:
            return 400, {"ok": False, "error": "missing bars[] (closed OHLC snapshot)"}
        tf = str(snap.get("timeframe") or "M5")
        key = self._key(symbol, tf)
        request_cycle = bool(snap.get("request_cycle", True))
        if "mode" not in snap:
            snap = dict(snap)
            snap["mode"] = "PAPER"
        with self._lock:
            self._last_context[key] = snap
            job = self._jobs.get(key)
            if not request_cycle:
                return 200, {"ok": True, "accepted": True, "job_id": job.get("job_id") if job else None,
                             "running": bool(job and job.get("status") == "running"),
                             "dedup": False}
            if job and job.get("status") == "running":
                return 200, {"ok": True, "accepted": True, "job_id": job.get("job_id"),
                             "running": True, "dedup": True}
            job_id = "job_" + uuid.uuid4().hex[:10]
            self._jobs[key] = {"job_id": job_id, "status": "running", "started_at": time.time(),
                               "finished_at": None, "error": None}
        try:
            self._executor.submit(self._run_job, key, job_id, snap)
        except RuntimeError as exc:  # executor shut down
            with self._lock:
                if self._jobs.get(key, {}).get("job_id") == job_id:
                    self._jobs[key]["status"] = "error"
                    self._jobs[key]["error"] = str(exc)
            return 503, {"ok": False, "error": f"executor unavailable: {exc}"}
        return 202, {"ok": True, "accepted": True, "job_id": job_id, "running": True, "dedup": False}

    def _run_job(self, key: str, job_id: str, snap: Dict[str, Any]) -> None:
        symbol = str(snap.get("symbol") or "")
        tf = str(snap.get("timeframe") or "M5")
        try:
            verdict = council.run_council(snap, self.cfg, self.client, self.skills, self.memory)
            schema.validate_verdict(verdict)
            with self._lock:
                self._seq += 1
                verdict["seq"] = self._seq
                self._latest[key] = verdict
                if self._jobs.get(key, {}).get("job_id") == job_id:
                    self._jobs[key].update({"status": "done", "finished_at": time.time()})
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"[:300]
            traceback.print_exc()
            # safe fallback: WAIT verdict, never crash the EA poll loop
            verdict = {
                "schema_version": schema.SCHEMA_VERSION,
                "id": schema.new_decision_id(),
                "symbol": symbol, "timeframe": tf,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "action": "WAIT", "side": "NONE",
                "entry": 0.0, "sl": 0.0, "tp": 0.0, "lot": 0.0, "risk_pct": 0.0,
                "confidence": 0.0, "uncertainty": 1.0, "abstain": True,
                "regime": "UNCERTAIN",
                "votes": {"bull": 0.0, "bear": 0.0, "neutral": 0.0, "bull_count": 0, "bear_count": 0, "neutral_count": 0},
                "council": [],
                "risk": {"approved": False, "veto": True, "veto_reasons": [f"bridge_error: {err}"],
                         "checks": [], "caps_applied": [], "risk_pct": 0.0, "lot": 0.0, "rr": 0.0,
                         "risk_amount": 0.0, "effective_risk_pct": 0.0,
                         "llm_veto": False, "llm_reasons": [], "llm_notes": ""},
                "rationale": f"BRIDGE ERROR — fallback WAIT ({err})",
                "summary_vi": f"WAIT — lỗi bridge: {err[:80]}",
                "latency_ms": 0,
                "fcc": {"healthy": False, "model_used": "", "latency_ms": 0, "degraded": True,
                        "error": err, "attempts": []},
            }
            with self._lock:
                self._seq += 1
                verdict["seq"] = self._seq
                self._latest[key] = verdict
                if self._jobs.get(key, {}).get("job_id") == job_id:
                    self._jobs[key].update({"status": "error", "finished_at": time.time(), "error": err})
            self.memory.record_event("error", f"Bridge lỗi chu kỳ {symbol} {tf}: {err}", symbol)

    def poll(self, symbol: str, tf: str) -> Dict[str, Any]:
        key = self._key(symbol, tf)
        with self._lock:
            decision = dict(self._latest[key]) if key in self._latest else None
            job = dict(self._jobs.get(key) or {})
            seq = self._seq
        fcc = self._refresh_health()
        return {
            "ok": True,
            "seq": seq,
            "running": job.get("status") == "running",
            "job_status": job.get("status", "idle"),
            "job_error": job.get("error"),
            "fcc": {"healthy": bool(fcc.get("healthy")), "model": fcc.get("model") or
                    ((decision or {}).get("fcc") or {}).get("model_used", ""),
                    "latency_ms": fcc.get("latency_ms", 0), "error": fcc.get("error")},
            "decision": decision,
            "feed": self.memory.recent_feed(limit=8, symbol=symbol),
            "memory": self.memory.stats(),
        }

    def feed(self, query: Dict[str, Any]) -> Dict[str, Any]:
        try:
            limit = max(1, min(100, int((query.get("limit") or ["20"])[0])))
        except ValueError:
            limit = 20
        symbol = (query.get("symbol") or [""])[0]
        return {"ok": True, "feed": self.memory.recent_feed(limit=limit, symbol=symbol)}

    def outcome(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        if not isinstance(payload, dict):
            return 400, {"ok": False, "error": "outcome must be a JSON object"}
        row = self.memory.record_outcome(payload)
        return 200, {"ok": True, "recorded": row, "memory": self.memory.stats()}

    def event(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        if not isinstance(payload, dict) or not str(payload.get("text") or "").strip():
            return 400, {"ok": False, "error": "event requires text"}
        row = self.memory.record_event(str(payload.get("level", "info")), str(payload.get("text")),
                                       str(payload.get("symbol", "")))
        return 200, {"ok": True, "event": row}

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


class _Handler(BaseHTTPRequestHandler):
    server_version = "OnChartAGIBridge/" + __version__
    protocol_version = "HTTP/1.1"
    app: BridgeApp  # set on subclass

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
        if os.environ.get("ONCHART_BRIDGE_VERBOSE"):
            sys.stderr.write("[bridge] " + (fmt % args) + "\n")

    def _client_allowed(self) -> bool:
        host = str(self.client_address[0]) if self.client_address else ""
        return host in ("127.0.0.1", "::1", "localhost")

    def _send(self, code: int, obj: Dict[str, Any]) -> None:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def _read_json(self) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            return None, "invalid Content-Length"
        if length <= 0:
            return {}, None
        if length > MAX_BODY_BYTES:
            return None, "body too large"
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            return None, f"invalid JSON: {exc}"
        if not isinstance(obj, dict):
            return None, "JSON body must be an object"
        return obj, None

    def do_GET(self) -> None:  # noqa: N802
        if not self._client_allowed():
            self._send(403, {"ok": False, "error": "loopback clients only"})
            return
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        app = self.app
        try:
            if parsed.path in ("/health", "/api/v1/health"):
                self._send(200, app.health(query))
            elif parsed.path == "/api/v1/poll":
                symbol = (query.get("symbol") or [""])[0]
                tf = (query.get("tf") or query.get("timeframe") or ["M5"])[0]
                self._send(200, app.poll(symbol, tf))
            elif parsed.path == "/api/v1/feed":
                self._send(200, app.feed(query))
            elif parsed.path == "/api/v1/decision":
                symbol = (query.get("symbol") or [""])[0]
                tf = (query.get("tf") or query.get("timeframe") or ["M5"])[0]
                p = app.poll(symbol, tf)
                self._send(200, {"ok": True, "seq": p["seq"], "running": p["running"], "decision": p["decision"]})
            elif parsed.path == "/api/v1/skills":
                self._send(200, {"ok": True, "skills": app.skills.names()})
            elif parsed.path == "/":
                self._send(200, {"ok": True, "service": "onchart-agi-bridge", "version": __version__,
                                 "hint": "GET /health, POST /api/v1/context, GET /api/v1/poll"})
            else:
                self._send(404, {"ok": False, "error": f"not found: {parsed.path}"})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})

    def do_POST(self) -> None:  # noqa: N802
        if not self._client_allowed():
            self._send(403, {"ok": False, "error": "loopback clients only"})
            return
        parsed = urlparse(self.path)
        body, err = self._read_json()
        if err is not None:
            self._send(400, {"ok": False, "error": err})
            return
        app = self.app
        try:
            if parsed.path == "/api/v1/context":
                code, obj = app.submit_context(body or {})
                self._send(code, obj)
            elif parsed.path == "/api/v1/outcome":
                code, obj = app.outcome(body or {})
                self._send(code, obj)
            elif parsed.path == "/api/v1/event":
                code, obj = app.event(body or {})
                self._send(code, obj)
            else:
                self._send(404, {"ok": False, "error": f"not found: {parsed.path}"})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})


def make_server(cfg: Dict[str, Any], state_dir: Optional[str] = None, port: Optional[int] = None,
                client: Optional[Any] = None, config_path: Optional[str] = None) -> Tuple[ThreadingHTTPServer, BridgeApp]:
    app = BridgeApp(cfg, state_dir=state_dir, client=client, config_path=config_path)

    class Handler(_Handler):
        pass

    Handler.app = app
    host = cfg.get("host", "127.0.0.1")
    bind_port = int(port if port is not None else cfg.get("port", 8099))
    httpd = ThreadingHTTPServer((host, bind_port), Handler)
    httpd.daemon_threads = True
    return httpd, app


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="ON-CHART AGI bridge (MT5 EA <-> FCC brain)")
    parser.add_argument("--config", default=None, help="path to config.json")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--state-dir", default=None)
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    if args.host:
        cfg["host"] = args.host
    if args.port:
        cfg["port"] = args.port
    httpd, app = make_server(cfg, state_dir=args.state_dir, port=cfg.get("port"), config_path=args.config)
    host, port = httpd.server_address[0], httpd.server_address[1]
    h = app._refresh_health(force=True)
    print(f"[onchart-agi] bridge listening on http://{host}:{port}", flush=True)
    print(f"[onchart-agi] skills: {', '.join(app.skills.names())}", flush=True)
    print(f"[onchart-agi] FCC {cfg.get('fcc_base_url')} healthy={h.get('healthy')} error={h.get('error')}", flush=True)
    print("[onchart-agi] add http://%s:%s to MT5: Tools > Options > Expert Advisors > Allow WebRequest" % (host, port),
          flush=True)
    try:
        httpd.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n[onchart-agi] shutting down...", flush=True)
    finally:
        httpd.shutdown()
        httpd.server_close()
        app.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
