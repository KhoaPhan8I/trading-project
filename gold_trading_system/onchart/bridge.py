"""Localhost companion bridge for the MT5 on-chart AGI EA.

Serves the versioned ``onchart_state`` JSON and accepts on-chart actions over
loopback HTTP (default ``http://127.0.0.1:8787``) and/or file IPC inside the
MT5 ``MQL5\\Files`` sandbox (for terminals whose WebRequest whitelist is not
configured).

HTTP endpoints
--------------
``GET  /health``  -> ``{"status":"ok","service":"agi-onchart-bridge",...}``
``GET  /state``   -> full ``onchart_state`` v1 document (schema-validated)
``GET  /skills``  -> council roles loaded from ``skills/<role>/SKILL.md``
``POST /action``  -> ``{"action": ...}``; returns ``{"ok":true,"state":{...}}``
                     or ``{"ok":false,"error":"CODE","message":"..."}``
``POST /cycle``   -> alias for ``{"action":"run_council"}``

File IPC (when ``--ipc-dir`` points at the terminal's ``MQL5\\Files`` folder)
---------------------------------------------------------------------------
- bridge writes ``agi_onchart_state.json`` after each state change/poll
- EA writes ``agi_onchart_cmd.json``; the bridge polls, executes and deletes it

Run
---
    python -m gold_trading_system.onchart.bridge --mock --port 8787
    python -m gold_trading_system.onchart.bridge --port 8787 --ipc-dir "C:\\...\\MQL5\\Files"

No live orders are placed: the default engine is PAPER-only and has no live
executor attached.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from gold_trading_system.onchart import ONCHART_PACKAGE_VERSION
from gold_trading_system.onchart.engine import OnChartEngine

log = logging.getLogger("onchart.bridge")

BRIDGE_VERSION = ONCHART_PACKAGE_VERSION
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
STATE_FILE_NAME = "agi_onchart_state.json"
CMD_FILE_NAME = "agi_onchart_cmd.json"
MAX_BODY_BYTES = 64 * 1024


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class OnChartBridge:
    """Thread-safe HTTP + file IPC facade around :class:`OnChartEngine`."""

    def __init__(
        self,
        engine: OnChartEngine,
        *,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        ipc_dir: Optional[Path | str] = None,
        tick_sec: float = 1.0,
        verbose: bool = False,
    ) -> None:
        self.engine = engine
        self.host = str(host)
        self.port = int(port)
        self.ipc_dir: Optional[Path] = Path(ipc_dir) if ipc_dir else None
        self.tick_sec = max(0.05, float(tick_sec))
        self.verbose = bool(verbose)
        self.started_at = time.time()
        self.server: Optional[BridgeHTTPServer] = None
        self._serve_thread: Optional[threading.Thread] = None
        self._tick_thread: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()
        if self.ipc_dir is not None:
            self.ipc_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ payloads
    def health_payload(self) -> Dict[str, Any]:
        state = self.engine.get_state()
        return {
            "status": "ok",
            "service": "agi-onchart-bridge",
            "version": BRIDGE_VERSION,
            "schema": "onchart_state",
            "schema_version": state.get("schema_version"),
            "uptime_sec": round(time.time() - self.started_at, 1),
            "mock": bool(self.engine.mock),
            "mode": state.get("mode"),
            "agi_mode": state.get("agi_mode"),
            "seq": state.get("seq"),
            "ipc_dir": str(self.ipc_dir) if self.ipc_dir else None,
        }

    def state_payload(self) -> Dict[str, Any]:
        return self.engine.get_state()

    def dispatch(self, payload: Any) -> Dict[str, Any]:
        result = self.engine.handle_action(payload)
        self.write_state_file()
        return result

    # ------------------------------------------------------------ file IPC
    @property
    def state_file(self) -> Optional[Path]:
        return (self.ipc_dir / STATE_FILE_NAME) if self.ipc_dir else None

    @property
    def cmd_file(self) -> Optional[Path]:
        return (self.ipc_dir / CMD_FILE_NAME) if self.ipc_dir else None

    def write_state_file(self, state: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        if self.state_file is None:
            return state
        st = state if state is not None else self.engine.get_state()
        try:
            _atomic_write_json(self.state_file, st)
        except OSError as exc:  # pragma: no cover - disk issues
            log.warning("failed writing state file %s: %s", self.state_file, exc)
        return st

    def poll_ipc_once(self) -> Optional[Dict[str, Any]]:
        """Process one pending command file, if present.  Returns the result."""
        cmd_file = self.cmd_file
        if cmd_file is None or not cmd_file.exists():
            return None
        try:
            raw = cmd_file.read_text(encoding="utf-8-sig").strip()
        except OSError:
            return None
        try:
            cmd_file.unlink()
        except OSError:
            pass
        if not raw:
            return None
        try:
            payload = json.loads(raw)
        except ValueError:
            result = {"ok": False, "error": "INVALID_JSON", "message": "command file is not valid JSON"}
        else:
            result = self.engine.handle_action(payload)
        self.write_state_file()
        return result

    # ------------------------------------------------------------- servers
    def create_server(self) -> "BridgeHTTPServer":
        server = BridgeHTTPServer((self.host, self.port), self)
        self.server = server
        self.port = int(server.server_address[1])
        return server

    def start_tick_thread(self) -> None:
        if self._tick_thread is not None and self._tick_thread.is_alive():
            return

        def _loop() -> None:
            while not self._stop_evt.wait(self.tick_sec):
                try:
                    self.engine.tick()
                    self.poll_ipc_once()
                    self.write_state_file()
                except Exception as exc:  # pragma: no cover - keep loop alive
                    log.exception("tick loop error: %s", exc)

        self._tick_thread = threading.Thread(target=_loop, name="onchart-tick", daemon=True)
        self._tick_thread.start()

    def start(self) -> "OnChartBridge":
        """Create the HTTP server, start tick thread + serve thread."""
        if self.server is None:
            self.create_server()
        self._stop_evt.clear()
        self.start_tick_thread()
        assert self.server is not None

        def _serve() -> None:
            try:
                self.server.serve_forever(poll_interval=0.2)
            except Exception:  # pragma: no cover
                log.exception("bridge server stopped with error")

        self._serve_thread = threading.Thread(target=_serve, name="onchart-http", daemon=True)
        self._serve_thread.start()
        return self

    def serve_forever(self) -> None:
        if self.server is None:
            self.create_server()
        self._stop_evt.clear()
        self.start_tick_thread()
        assert self.server is not None
        self.server.serve_forever(poll_interval=0.2)

    def stop(self) -> None:
        self._stop_evt.set()
        if self.server is not None:
            try:
                self.server.shutdown()
            except Exception:
                pass
            try:
                self.server.server_close()
            except Exception:
                pass
            self.server = None
        for th in (self._serve_thread, self._tick_thread):
            if th is not None and th.is_alive() and th is not threading.current_thread():
                th.join(timeout=2.0)
        self._serve_thread = None
        self._tick_thread = None

    def url(self, path: str = "/state") -> str:
        return f"http://{self.host}:{self.port}{path}"


class BridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], bridge: OnChartBridge) -> None:
        self.bridge = bridge
        super().__init__(addr, BridgeRequestHandler)


class BridgeRequestHandler(BaseHTTPRequestHandler):
    server_version = "AGIOnChartBridge/" + BRIDGE_VERSION
    protocol_version = "HTTP/1.1"

    # BridgeHTTPServer guarantees .bridge exists.
    @property
    def bridge(self) -> OnChartBridge:
        return self.server.bridge  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        if self.bridge.verbose:
            log.info("%s - %s", self.address_string(), fmt % args)

    # ----------------------------------------------------------- responses
    def _send_json(self, status: int, payload: Any) -> None:
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            status = 500
            body = json.dumps({"ok": False, "error": "SERIALIZATION_ERROR", "message": str(exc)}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_json_body(self) -> Any:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            raise ValueError("invalid Content-Length") from None
        if length <= 0:
            raise ValueError("empty body")
        if length > MAX_BODY_BYTES:
            raise ValueError("body too large")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f"invalid JSON body: {exc}") from None

    # -------------------------------------------------------------- verbs
    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = (self.path or "/").split("?", 1)[0].rstrip("/") or "/"
        try:
            if path in ("/", "/health"):
                self._send_json(200, self.bridge.health_payload())
            elif path == "/state":
                self._send_json(200, self.bridge.state_payload())
            elif path == "/skills":
                self._send_json(200, {"ok": True, **self.bridge.engine.skills_summary()})
            else:
                self._send_json(404, {"ok": False, "error": "NOT_FOUND", "message": f"unknown path {path}"})
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("GET %s failed", path)
            self._send_json(500, {"ok": False, "error": "INTERNAL_ERROR", "message": str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        path = (self.path or "/").split("?", 1)[0].rstrip("/") or "/"
        if path not in ("/action", "/cycle"):
            self._send_json(404, {"ok": False, "error": "NOT_FOUND", "message": f"unknown path {path}"})
            return
        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": "BAD_REQUEST", "message": str(exc)})
            return
        try:
            if path == "/cycle":
                if not isinstance(body, dict):
                    self._send_json(400, {"ok": False, "error": "BAD_REQUEST", "message": "body must be an object"})
                    return
                payload = {"action": "run_council"}
            else:
                payload = body
            result = self.bridge.dispatch(payload)
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("POST %s failed", path)
            self._send_json(500, {"ok": False, "error": "INTERNAL_ERROR", "message": str(exc)})
            return
        status = 200 if result.get("ok") else 400
        self._send_json(status, result)


# ------------------------------------------------------------------ CLI
def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m gold_trading_system.onchart.bridge",
        description="AGI On-Chart companion bridge (localhost state + actions for AGI_OnChart.mq5)",
    )
    p.add_argument("--host", default=DEFAULT_HOST, help="bind address (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="bind port (default 8787)")
    p.add_argument("--mock", action="store_true", help="mock FCC + synthetic bars (complete chart demo, no MT5/FCC)")
    p.add_argument("--symbol", default=None, help="trading symbol (default from config, e.g. XAUUSDc)")
    p.add_argument("--timeframe", default="M15", help="timeframe label (default M15)")
    p.add_argument("--cycle-sec", type=float, default=60.0, help="council timer interval in seconds (default 60)")
    p.add_argument("--tick-sec", type=float, default=1.0, help="bridge tick/poll interval in seconds (default 1.0)")
    p.add_argument("--ipc-dir", default=None,
                   help="directory for file IPC fallback (point to MT5 MQL5\\Files)")
    p.add_argument("--state-file", default=None, help="override runtime state JSON path")
    p.add_argument("--memory-file", default=None, help="override memory JSON path")
    p.add_argument("--config", default=None, help="system_config.json path override")
    p.add_argument("--once", action="store_true", help="run one council cycle, print state JSON and exit")
    p.add_argument("--verbose", action="store_true", help="verbose HTTP access logging")
    return p


def create_engine_from_args(args: argparse.Namespace) -> OnChartEngine:
    kwargs: Dict[str, Any] = {
        "mock": bool(args.mock),
        "symbol": args.symbol,
        "timeframe": args.timeframe,
        "cycle_interval_sec": float(args.cycle_sec),
        "state_path": args.state_file,
        "memory_path": args.memory_file,
    }
    if args.config:
        kwargs["config_path"] = args.config
    if args.state_file is None:
        # create() passes kwargs directly into OnChartEngine; state_path=None
        # keeps default data/onchart location.
        kwargs.pop("state_path")
    if args.memory_file is None:
        kwargs.pop("memory_path")
    return OnChartEngine.create(**kwargs)


def main(argv: Optional[list[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        engine = create_engine_from_args(args)
    except Exception as exc:
        print(f"failed to create engine: {exc}", file=sys.stderr)
        return 1

    if args.once:
        state = engine.run_cycle(trigger="once")
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0

    bridge = OnChartBridge(
        engine,
        host=args.host,
        port=args.port,
        ipc_dir=args.ipc_dir,
        tick_sec=args.tick_sec,
        verbose=args.verbose,
    )
    if engine.mock:
        engine.run_cycle(trigger="startup")
    try:
        server = bridge.create_server()
    except OSError as exc:
        print(f"cannot bind {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 2
    bridge.write_state_file()
    bridge.start_tick_thread()
    print(f"AGI On-Chart bridge listening on http://{args.host}:{args.port} "
          f"(mock={engine.mock}, ipc_dir={args.ipc_dir})", flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("stopping bridge...", flush=True)
    finally:
        bridge.stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
