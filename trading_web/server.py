"""Local HTTP server for the AGI Trading Terminal (stdlib only).

Run:
    python -m trading_web.server            # http://127.0.0.1:8788
    python -m trading_web.server --port 8790 --source demo
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from .app import APP_NAME, APP_VERSION, TradingWebApp, load_config

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_STATIC_DIR = os.path.join(_MODULE_DIR, "static")
_MAX_BODY = 128 * 1024
_mimetypes = mimetypes.MimeTypes() if hasattr(mimetypes, "MimeTypes") else mimetypes
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".woff2": "font/woff2",
}


class TradingWebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: Tuple[str, int], app: TradingWebApp):
        self.app = app
        super().__init__(address, TradingWebHandler)


class TradingWebHandler(BaseHTTPRequestHandler):
    server_version = "TradingWeb/" + APP_VERSION
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------- utilities
    @property
    def app(self) -> TradingWebApp:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        if os.environ.get("TRADING_WEB_QUIET") == "1":
            return
        sys.stderr.write("[trading-web] %s %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, status: int, body: bytes, content_type: str, cache: str = "no-store",
              extra: Optional[Dict[str, str]] = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if extra:
                for k, v in extra.items():
                    self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def _json(self, status: int, obj: Any) -> None:
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"ok": False, "error": message})

    def _drain_body_safely(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= _MAX_BODY:
            try:
                self.rfile.read(length)
            except OSError:
                pass

    def _reject_chart_mutation(self) -> None:
        self._json(403, {
            "ok": False,
            "error": "only_view_enforced",
            "message": "SuperChart is strictly Only View for external HTTP clients; chart mutations are restricted to AgentChartController.",
        })

    def _read_json(self) -> Optional[Dict[str, Any]]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length < 0 or length > _MAX_BODY:
            raise ValueError("request body quá lớn")
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw.strip():
            return {}
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"JSON không hợp lệ: {exc}")
        if not isinstance(obj, dict):
            raise ValueError("body phải là JSON object")
        return obj

    def _serve_static(self, rel_path: str) -> None:
        rel = rel_path.lstrip("/") or "index.html"
        if rel == "/":
            rel = "index.html"
        base = os.path.realpath(_STATIC_DIR)
        target = os.path.realpath(os.path.join(base, rel))
        if not (target == base or target.startswith(base + os.sep)):
            self._error(403, "forbidden")
            return
        if not os.path.isfile(target):
            self._send(404, b"Not Found", "text/plain; charset=utf-8")
            return
        try:
            with open(target, "rb") as fh:
                body = fh.read()
        except OSError:
            self._send(404, b"Not Found", "text/plain; charset=utf-8")
            return
        ctype = _CONTENT_TYPES.get(os.path.splitext(target)[1].lower(), "application/octet-stream")
        self._send(200, body, ctype, cache="no-cache")

    # ------------------------------------------------------------------- GET
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        try:
            if path in ("/", "/index.html"):
                self._serve_static("index.html")
                return
            if path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
                return
            if path.startswith("/static/"):
                self._serve_static(path[len("/static/"):])
                return
            if path == "/api/health":
                self._json(200, self.app.health())
                return
            if path == "/api/stream":
                self._handle_stream(query)
                return
            if path == "/api/structure":
                symbol = query.get("symbol") or self.app.watched["symbol"]
                tf = (query.get("timeframe") or query.get("tf") or self.app.watched["timeframe"]).upper()
                try:
                    limit = int(query.get("limit") or 300)
                except ValueError:
                    limit = 300
                code, res = self.app.get_structure(symbol, tf, max(60, min(limit, 600)),
                                                   query.get("source") or "auto")
                self._json(code, res)
                return
            if path == "/api/watchlist":
                self._json(200, self.app.get_watchlist())
                return
            if path == "/api/ask/history":
                try:
                    limit = int(query.get("limit") or 20)
                except ValueError:
                    limit = 20
                self._json(200, self.app.ask_history(limit))
                return
            if path == "/api/ask/status":
                job_id = query.get("job_id") or ""
                if not job_id:
                    self._error(400, "thiếu tham số job_id")
                    return
                code, res = self.app.ask_status(job_id)
                self._json(code, res)
                return
            if path == "/api/state":
                if "symbol" in query or "timeframe" in query:
                    upd = {k: query[k] for k in ("symbol", "timeframe") if k in query}
                    code, res = self.app.update_config(upd)
                    if code != 200:
                        self._json(code, res)
                        return
                self._json(200, self.app.get_state())
                return
            if path == "/api/candles":
                symbol = query.get("symbol") or self.app.watched["symbol"]
                tf = (query.get("timeframe") or self.app.watched["timeframe"]).upper()
                try:
                    limit = int(query.get("limit") or 300)
                except ValueError:
                    limit = 300
                code, res = self.app.get_candles(symbol, tf, max(50, min(limit, 1000)), query.get("source") or "auto")
                self._json(code, res)
                return
            if path == "/api/council/latest":
                symbol = query.get("symbol") or None
                tf = (query.get("timeframe") or None)
                if symbol or tf:
                    try:
                        res = self.app.council_latest(symbol, tf)
                    except ValueError as exc:
                        self._error(400, str(exc))
                        return
                    self._json(200, res)
                    return
                self._json(200, self.app.council_latest())
                return
            if path == "/api/council/status":
                job_id = query.get("job_id") or ""
                if not job_id:
                    self._error(400, "thiếu tham số job_id")
                    return
                code, res = self.app.council_status(job_id)
                self._json(code, res)
                return
            if path == "/api/council/history":
                try:
                    limit = int(query.get("limit") or 50)
                except ValueError:
                    limit = 50
                rows = list(reversed(self.app.memory.recent_decisions(max(1, min(limit, 100)))))
                self._json(200, {"ok": True, "decisions": rows, "count": len(rows)})
                return
            if path == "/api/auto":
                view = self.app._auto_view(self.app.clock())
                self._json(200, {"ok": True, "auto": view, "auto_cycle": view})
                return
            if path == "/api/live/status":
                self._json(200, self.app.live_status())
                return
            if path == "/api/live/positions":
                self._json(200, self.app.live_readonly_positions())
                return
            if path == "/api/live/audit":
                try:
                    limit = int(query.get("limit") or 30)
                except ValueError:
                    limit = 30
                self._json(200, {"ok": True, "events": self.app.live_audit.tail(max(1, min(limit, 200)))})
                return
            if path.startswith("/api/decisions/"):
                did = path[len("/api/decisions/"):]
                row = self.app.memory.decision_by_id(did) if hasattr(self.app.memory, "decision_by_id") else None
                if row is None:
                    self._error(404, f"không tìm thấy quyết định: {did}")
                    return
                self._json(200, {"ok": True, "decision": row})
                return
            if path == "/api/journal":
                self._json(200, self.app.get_journal(query))
                return
            if path == "/api/journal.csv":
                filename, text = self.app.journal_csv(query)
                self._send(200, text.encode("utf-8"), "text/csv; charset=utf-8", cache="no-store",
                           extra={"Content-Disposition": f'attachment; filename="{filename}"'})
                return
            if path == "/api/systems":
                self._json(200, self.app.get_systems())
                return
            if path == "/api/evolution":
                self._json(200, self.app.evolution_view())
                return
            if path in ("/api/live/auto", "/api/live/auto/status", "/api/live/auto-status"):
                self._json(200, self.app.live_auto_status())
                return
            if path == "/api/chart/objects":
                code, res = self.app.get_chart_objects(
                    symbol=query.get("symbol") or None,
                    timeframe=query.get("timeframe") or query.get("tf") or None,
                    state=query.get("state") or None,
                    kind=query.get("kind") or None,
                )
                self._json(code, res)
                return
            if path == "/api/chart/activity":
                try:
                    limit = int(query.get("limit") or 50)
                except ValueError:
                    self._error(400, "invalid limit")
                    return
                since_seq: Optional[int] = None
                if "since_seq" in query and query["since_seq"] != "":
                    try:
                        since_seq = int(query["since_seq"])
                    except ValueError:
                        self._error(400, "invalid since_seq")
                        return
                code, res = self.app.get_chart_activity(
                    limit=limit, since_seq=since_seq, symbol=query.get("symbol") or None,
                )
                self._json(code, res)
                return
            if path == "/api/chart/viewport":
                code, res = self.app.get_chart_viewport()
                self._json(code, res)
                return
            if path.startswith("/api/"):
                self._error(404, f"unknown endpoint: {path}")
                return
            self._send(404, b"Not Found", "text/plain; charset=utf-8")
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(500, f"{type(exc).__name__}: {exc}"[:300])

    # ------------------------------------------------------------------ POST
    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/chart" or path.startswith("/api/chart/"):
            self._drain_body_safely()
            self._reject_chart_mutation()
            return
        try:
            body = self._read_json()
        except ValueError as exc:
            self._error(400, str(exc))
            return
        try:
            if path == "/api/council/run":
                code, res = self.app.run_council_async(
                    symbol=(body or {}).get("symbol"), timeframe=(body or {}).get("timeframe"),
                    source=(body or {}).get("source") or "auto")
                self._json(code, res)
                return
            if path == "/api/ask":
                code, res = self.app.ask_async(body or {})
                self._json(code, res)
                return
            if path == "/api/auto":
                code, res = self.app.set_auto(body or {})
                self._json(code, res)
                return
            if path == "/api/mode":
                code, res = self.app.set_mode(body or {})
                self._json(code, res)
                return
            if path == "/api/live/arm":
                code, res = self.app.arm_live_execution(body or {})
                self._json(code, res)
                return
            if path == "/api/live/disarm":
                code, res = self.app.disarm_live_execution(body or {})
                self._json(code, res)
                return
            if path in ("/api/live/order", "/api/live/close", "/api/live/close_all"):
                payload = dict(body or {})
                if not payload.get("token"):
                    hdr = self.headers.get("X-Live-Token")
                    if hdr:
                        payload["token"] = hdr
                if path == "/api/live/order":
                    code, res = self.app.live_order(payload)
                elif path == "/api/live/close":
                    code, res = self.app.live_close(payload)
                else:
                    code, res = self.app.live_close_all(payload)
                self._json(code, res)
                return
            if path == "/api/config":
                code, res = self.app.update_config(body or {})
                self._json(code, res)
                return
            if path == "/api/paper/order":
                code, res = self.app.open_paper_order(body or {})
                self._json(code, res)
                return
            if path == "/api/paper/close":
                code, res = self.app.close_paper_position(body or {})
                self._json(code, res)
                return
            if path == "/api/paper/reset":
                code, res = self.app.reset_paper(body or {})
                self._json(code, res)
                return
            if path == "/api/evolution/cycle":
                self._json(200, self.app.run_evolution_cycle())
                return
            if path == "/api/evolution/reflect":
                self._json(200, self.app.trigger_evolution_reflection())
                return
            if path in ("/api/live/auto/arm", "/api/live/auto-arm"):
                code, res = self.app.arm_live_auto(body or {})
                self._json(code, res)
                return
            if path in ("/api/live/auto/disarm", "/api/live/auto-disarm"):
                code, res = self.app.disarm_live_auto(body or {})
                self._json(code, res)
                return
            if path.startswith("/api/"):
                self._error(404, f"unknown endpoint: {path}")
                return
            self._error(405, "method not allowed")
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(500, f"{type(exc).__name__}: {exc}"[:300])

    def _handle_stream(self, query: Dict[str, str]) -> None:
        """Server-Sent Events: push compact state snapshots to the browser."""
        try:
            interval = float(query.get("interval") or 2.0)
        except ValueError:
            interval = 2.0
        interval = max(0.25, min(interval, 10.0))
        once = str(query.get("once") or "").lower() in ("1", "true", "yes")
        try:
            max_events = int(query.get("events") or 0)
        except ValueError:
            max_events = 0
        if once:
            max_events = 1
        try:
            max_seconds = float(query.get("max_seconds") or 120.0)
        except ValueError:
            max_seconds = 120.0
        max_seconds = max(0.2, min(max_seconds, 900.0))
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            return
        self.close_connection = True
        start = time.time()
        sent = 0
        try:
            self.wfile.write(b"retry: 3000\n\n")
            self.wfile.flush()
            while True:
                try:
                    state = self.app.get_state()
                    payload = {"type": "state", "ts": time.time(), "state": state}
                    data = json.dumps(payload, ensure_ascii=False, default=str)
                except Exception as exc:  # noqa: BLE001
                    data = json.dumps({"type": "error", "error": f"{type(exc).__name__}: {exc}"[:200]})
                    self.wfile.write(("event: error\ndata: " + data + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                    break
                self.wfile.write(("event: state\ndata: " + data + "\n\n").encode("utf-8"))
                self.wfile.flush()
                sent += 1
                if max_events and sent >= max_events:
                    break
                if (time.time() - start) >= max_seconds:
                    break
                remaining = max_seconds - (time.time() - start)
                time.sleep(min(interval, max(0.0, remaining)))
                if (time.time() - start) >= max_seconds:
                    break
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            pass

    def _handle_mutation_verb(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        self._drain_body_safely()
        if path == "/api/chart" or path.startswith("/api/chart/"):
            self._reject_chart_mutation()
            return
        self._error(405, "method not allowed")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle_mutation_verb()

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle_mutation_verb()

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle_mutation_verb()

    def do_HEAD(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._serve_static("index.html")
        elif parsed.path.startswith("/static/"):
            self._serve_static(parsed.path[len("/static/"):])
        else:
            self._send(404, b"", "text/plain; charset=utf-8")


def make_server(app: TradingWebApp, host: str = "127.0.0.1", port: int = 8788) -> TradingWebServer:
    return TradingWebServer((host, int(port)), app)


def _free_port_fallback(host: str, port: int) -> int:
    import socket
    for candidate in range(port + 1, port + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            if s.connect_ex((host, candidate)) != 0:
                return candidate
    return 0


def main(argv: Optional[list] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(prog="python -m trading_web.server",
                                     description="AGI Trading Terminal — web trading app (PAPER mặc định)")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--config", default=None)
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--source", choices=["auto", "demo"], default=None,
                        help="auto = MT5 nếu có, fallback feed snapshot/DEMO; demo = luôn DEMO")
    parser.add_argument("--no-scheduler", action="store_true", help="tắt auto-cycle scheduler")
    parser.add_argument("--open", action="store_true", help="mở trình duyệt sau khi server khởi động")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    if args.host:
        cfg["host"] = args.host
    if args.port:
        cfg["port"] = args.port
    if args.source == "demo":
        os.environ["TRADING_WEB_SOURCE"] = "demo"
    elif args.source == "auto":
        os.environ.pop("TRADING_WEB_SOURCE", None)

    app = TradingWebApp(cfg, state_dir=args.state_dir, start_scheduler=not args.no_scheduler)
    host = cfg.get("host", "127.0.0.1")
    port = int(cfg.get("port", 8788))
    try:
        server = make_server(app, host, port)
    except OSError as exc:
        alt = _free_port_fallback(host, port)
        if not alt:
            print(f"Không thể bind {host}:{port}: {exc}", file=sys.stderr)
            app.shutdown()
            return 1
        print(f"Cổng {port} đang bận ({exc}); dùng cổng trống {alt}.", file=sys.stderr)
        port = alt
        cfg["port"] = port
        server = make_server(app, host, port)
    url = f"http://{host}:{port}"
    print("=" * 68)
    print(f"  {APP_NAME} v{APP_VERSION}")
    print(f"  Mở trình duyệt: {url}")
    print(f"  Chế độ mặc định: PAPER (mô phỏng) · LIVE read-only cần xác nhận kép")
    print(f"  State dir: {app.state_dir}")
    print(f"  FCC: {cfg.get('fcc_base_url')} · Skills: {', '.join(app.skills.names())}")
    print("  Dừng: Ctrl+C")
    print("=" * 68, flush=True)
    if args.open:
        try:
            import webbrowser
            threading.Thread(target=lambda: (time.sleep(0.6), webbrowser.open(url)), daemon=True).start()
        except Exception:  # noqa: BLE001
            pass
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nĐang dừng server…", flush=True)
    finally:
        try:
            server.server_close()
        except Exception:  # noqa: BLE001
            pass
        app.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
