"""Ephemeral Playwright Owner Acceptance Harness for SuperChart AGI v3.2.1.

Strictly isolated:
- Free ephemeral port >= 30000 (never 8788 / 8789).
- Isolated temp TRADING_WEB_STATE_DIR with pre-seeded magic 20261224 + magic 0 closed records
  to verify idempotent order_marker backfill & magic 0 exclusion end-to-end.
- PAPER mode, --source demo, --no-scheduler.
- ZERO requests to 127.0.0.1:8788.
- Clean teardown with port_closed verification.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SCRATCH = ROOT / ".scratch"
OUT_DIR = ROOT / "docs" / "evidence" / "acceptance_v320"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
MAGIC = 20261224


def pick_free_port() -> int:
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port >= 30000 and port not in (8788, 8789):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.2)
                if s.connect_ex(("127.0.0.1", port)) != 0:
                    return port
    for port in range(36000, 36500):
        if port in (8788, 8789):
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("No free port >= 30000")


def port_is_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def http_req(
    base_url: str,
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    raw: bool = False,
    timeout: float = 20.0,
) -> Tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(base_url + path, data=data, method=method, headers=hdrs)
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            txt = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        with exc:
            txt = exc.read().decode("utf-8", errors="replace")
            status = exc.code
    if raw:
        return status, txt
    try:
        return status, json.loads(txt)
    except Exception:
        return status, txt


def parse_ohlc(text: str) -> Dict[str, Optional[float]]:
    out: Dict[str, Optional[float]] = {}
    for k in ("O", "H", "L", "C"):
        m = re.search(rf"\b{k}\s*(-?\d+(?:\.\d+)?)", text or "")
        out[k.lower()] = float(m.group(1)) if m else None
    return out


def capture_viewport(browser, base_url: str, width: int, height: int, save_path: Path,
                     wait_sec: float = 5.8) -> Dict[str, Any]:
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    console_errors: List[str] = []
    console_warnings: List[str] = []
    page_errors: List[str] = []
    http_errors: List[Dict[str, Any]] = []
    request_failed: List[Dict[str, Any]] = []
    req_counts: Dict[str, int] = {}

    def on_console(msg):
        if msg.type == "error":
            console_errors.append(msg.text)
        elif msg.type == "warning":
            console_warnings.append(msg.text)

    page.on("console", on_console)
    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    page.on("request", lambda req: req_counts.__setitem__(
        f"{req.method} {re.sub(r'^https?://[^/]+', '', req.url).split('?')[0]}",
        req_counts.get(f"{req.method} {re.sub(r'^https?://[^/]+', '', req.url).split('?')[0]}", 0) + 1
    ))
    page.on("response", lambda resp: http_errors.append({
        "status": resp.status, "method": resp.request.method,
        "path": re.sub(r"^https?://[^/]+", "", resp.url)
    }) if resp.status >= 400 else None)
    page.on("requestfailed", lambda req: request_failed.append({
        "method": req.method, "url": re.sub(r"^https?://[^/]+", "", req.url), "failure": req.failure
    }))

    try:
        page.goto(base_url + "/", wait_until="load", timeout=30000)
        time.sleep(wait_sec)

        st_c, cdata = http_req(base_url, "GET", "/api/candles?symbol=XAUUSDc&timeframe=M5&limit=300&source=auto")
        assert st_c == 200 and isinstance(cdata, dict) and cdata.get("bars")

        dom = page.evaluate("""() => {
          const txt = (id) => { const el = document.getElementById(id); return el ? el.textContent.trim() : null; };
          const vis = (id) => {
            const el = document.getElementById(id);
            if (!el) return { exists: false };
            const cs = window.getComputedStyle(el);
            const b = el.getBoundingClientRect();
            return {
              exists: true, hiddenClass: el.classList.contains('hidden'),
              display: cs.display, visibility: cs.visibility,
              text: el.textContent.trim().slice(0, 300),
              rect: { l: Math.round(b.left), t: Math.round(b.top), r: Math.round(b.right), b: Math.round(b.bottom), w: Math.round(b.width), h: Math.round(b.height) }
            };
          };
          const feedRows = Array.from(document.querySelectorAll('#sc-feed .sc-feed-row')).map(e => e.textContent.trim());
          return {
            layout: window.SuperChart.layout(),
            stats: window.SuperChart.stats(),
            ws_symbol: txt('ws-symbol'),
            ws_timeframe: txt('ws-timeframe'),
            sc_loop: txt('sc-loop'),
            chart_source_chip: txt('chart-source-chip'),
            sc_ohlc: txt('sc-ohlc'),
            sc_status: txt('sc-status'),
            chart_fallback: vis('chart-fallback'),
            sc_ai: vis('sc-ai'),
            sc_activity: vis('sc-activity'),
            sc_feed_count: feedRows.length,
            sc_feed_rows: feedRows.slice(0, 10),
            footer_version: txt('footer-version'),
            footer_text: (document.querySelector('footer.footer') || {}).textContent?.trim() || null,
            forms_count: document.querySelectorAll('form').length,
          };
        }""")
        lb = cdata["bars"][-1]
        ohlc = parse_ohlc(dom["sc_ohlc"] or "")
        dom["ohlc_parsed"] = ohlc
        dom["api_last_bar"] = lb
        dom["bar_match"] = {
            "o": ohlc["o"] is not None and abs(ohlc["o"] - float(lb["o"])) < 1e-3,
            "h": ohlc["h"] is not None and abs(ohlc["h"] - float(lb["h"])) < 1e-3,
            "l": ohlc["l"] is not None and abs(ohlc["l"] - float(lb["l"])) < 1e-3,
            "c": ohlc["c"] is not None and abs(ohlc["c"] - float(lb["c"])) < 1e-3,
        }
        page.screenshot(path=str(save_path), full_page=False)
        non_get = {k: v for k, v in req_counts.items() if not k.startswith("GET ")}
        return {
            "viewport": f"{width}x{height}",
            "screenshot": str(save_path),
            "bytes": save_path.stat().st_size,
            "console_error_count": len(console_errors),
            "console_errors": console_errors,
            "console_warning_count": len(console_warnings),
            "page_error_count": len(page_errors),
            "page_errors": page_errors,
            "http_error_count": len(http_errors),
            "http_errors": http_errors,
            "request_failed_count": len(request_failed),
            "request_counts": req_counts,
            "non_get_requests": non_get,
            "dom": dom,
        }
    finally:
        page.close()
        context.close()


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    SCRATCH.mkdir(parents=True, exist_ok=True)

    port = pick_free_port()
    assert port >= 30000 and port not in (8788, 8789)
    ts_tag = time.strftime("%Y%m%d_%H%M%S")
    state_dir = SCRATCH / f"accept_v321_state_{ts_tag}"
    state_dir.mkdir(parents=True, exist_ok=True)

    # Pre-seed persisted live_performance.json with 1 magic 20261224 closed trade + 1 magic 0 trade
    now_s = time.time()
    seeded_perf = {
        "currency": "",
        "open": [],
        "closed": [
            {
                "id": "lt_seed_20261224",
                "ticket": 90020261,
                "symbol": "XAUUSDc",
                "timeframe": "M5",
                "side": "BUY",
                "lot": 0.15,
                "entry": 3598.5,
                "exit": 3604.2,
                "sl": 3593.0,
                "tp": 3610.0,
                "pnl": 85.5,
                "pnl_r": 1.0364,
                "outcome": "WIN",
                "exit_reason": "TP_HIT",
                "magic": MAGIC,
                "source": "LIVE_AUTO",
                "opened_ts": now_s - 1800,
                "closed_ts": now_s - 900,
            },
            {
                "id": "lt_seed_magic0",
                "ticket": 90000001,
                "symbol": "XAUUSDc",
                "timeframe": "M5",
                "side": "SELL",
                "lot": 1.0,
                "entry": 3590.0,
                "exit": 3595.0,
                "sl": 3600.0,
                "tp": 3580.0,
                "pnl": -500.0,
                "pnl_r": -0.5,
                "outcome": "LOSS",
                "exit_reason": "MANUAL",
                "magic": 0,
                "source": "OTHER_EA",
                "opened_ts": now_s - 1800,
                "closed_ts": now_s - 900,
            },
        ],
        "day": {"date": time.strftime("%Y-%m-%d", time.gmtime(now_s)), "trades": 1, "realized_pnl": 85.5,
                "consecutive_losses": 0, "errors": 0},
    }
    (state_dir / "live_performance.json").write_text(json.dumps(seeded_perf, indent=2), encoding="utf-8")

    server_log = SCRATCH / "accept_v321_server.log"
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["TRADING_WEB_STATE_DIR"] = str(state_dir)
    env["TRADING_WEB_SOURCE"] = "demo"
    env.pop("TRADING_WEB_PROFILE", None)

    results: Dict[str, Any] = {
        "ephemeral_port": port,
        "state_dir": str(state_dir),
        "http_probes": {},
        "lifecycle": {},
        "screenshots": {},
        "assertions": {},
        "teardown": {},
    }

    log_fh = open(server_log, "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "run_server.py"), "--host", "127.0.0.1", "--port", str(port),
         "--source", "demo", "--no-scheduler", "--state-dir", str(state_dir)],
        cwd=str(ROOT), env=env, stdout=log_fh, stderr=subprocess.STDOUT,
    )

    try:
        health = None
        for _ in range(60):
            if proc.poll() is not None:
                raise RuntimeError(f"Server exited early: {proc.returncode}")
            try:
                st, data = http_req(base_url, "GET", "/api/health", timeout=2.0)
                if st == 200 and isinstance(data, dict) and data.get("ok"):
                    health = data
                    break
            except Exception:
                pass
            time.sleep(0.25)
        assert health is not None, "Server health timeout"
        assert health["version"] == "3.2.1", health["version"]
        assert health["mode"] == "PAPER"
        assert health["paper_only"] is True
        assert health["live_execution_enabled"] is False
        assert (health.get("market") or {}).get("source") == "DEMO"
        assert (health.get("live_auto") or {}).get("performance", {}).get("currency") == "USC"
        results["health_summary"] = {
            "version": health["version"],
            "mode": health["mode"],
            "paper_only": health["paper_only"],
            "source": health["market"]["source"],
            "live_perf_currency": health["live_auto"]["performance"]["currency"],
        }

        # Verify magic 20261224 backfill & magic 0 exclusion immediately on startup
        st_mk, mk_data = http_req(base_url, "GET", "/api/chart/objects?symbol=XAUUSDc&kind=order_marker")
        assert st_mk == 200
        mk_tickets = sorted(int(o["meta"]["ticket"]) for o in (mk_data.get("objects") or []))
        assert mk_tickets == [90020261], f"Unexpected order_marker tickets: {mk_tickets}"
        results["lifecycle"]["backfilled_order_marker_tickets"] = mk_tickets

        # Viewer GET routes
        viewer_gets = [
            "/", "/favicon.ico", "/api/health", "/api/state",
            "/api/candles?symbol=XAUUSDc&timeframe=M5&limit=300&source=auto",
            "/api/chart/objects", "/api/chart/activity?since_seq=0&limit=50",
            "/api/chart/viewport", "/api/control/status", "/api/control/risk_limits",
            "/api/control/audit", "/api/systems", "/api/journal",
            "/api/evolution", "/api/live/auto", "/api/stream?once=1",
        ]
        results["http_probes"]["viewer_gets"] = {p: http_req(base_url, "GET", p, raw=True)[0] for p in viewer_gets}
        for p, st in results["http_probes"]["viewer_gets"].items():
            assert st == (204 if p == "/favicon.ico" else 200), f"GET {p} -> {st}"

        # Only-View enforcement
        st_qs, b_qs = http_req(base_url, "GET", "/api/state?symbol=XAUUSDc")
        assert st_qs == 403 and b_qs.get("error") == "viewer_read_only"
        legacy_posts = ["/api/mode", "/api/config", "/api/auto", "/api/council/run",
                        "/api/ask", "/api/paper/order", "/api/paper/close",
                        "/api/live/arm", "/api/live/auto/arm"]
        legacy_res = {}
        for p in legacy_posts:
            st, d = http_req(base_url, "POST", p, body={})
            assert st == 403 and d.get("error") == "viewer_read_only", (p, st, d)
            legacy_res[p] = {"status": st, "error": d.get("error")}
        chart_mut = {}
        for m in ("POST", "PUT", "PATCH", "DELETE"):
            st, d = http_req(base_url, m, "/api/chart/objects", body={})
            assert st == 403 and d.get("error") == "only_view_enforced", (m, st, d)
            chart_mut[m] = {"status": st, "error": d.get("error")}
        results["http_probes"]["only_view"] = {
            "get_state_with_symbol": {"status": st_qs, "error": b_qs.get("error")},
            "legacy_posts": legacy_res,
            "chart_mutations": chart_mut,
        }

        # Control plane gating
        ctl_res = {}
        st, d = http_req(base_url, "POST", "/api/control/pause", body={"confirm": "PAUSE"})
        assert st == 400 and d.get("error") == "who_required"
        ctl_res["no_who"] = {"status": st, "error": d.get("error")}
        st, d = http_req(base_url, "POST", "/api/control/pause", body={"confirm": "WRONG"}, headers={"X-Control-Who": "accept-v321"})
        assert st == 403 and d.get("error") == "confirmation_required"
        ctl_res["wrong_confirm"] = {"status": st, "error": d.get("error")}
        st, d = http_req(base_url, "POST", "/api/control/pause", body={"confirm": "PAUSE"},
                         headers={"X-Control-Who": "accept-v321", "Host": f"evil.example:{port}"})
        assert st == 403
        ctl_res["non_loopback_host"] = {"status": st, "error": d.get("error")}
        st, d = http_req(base_url, "POST", "/api/control/pause", body={"confirm": "PAUSE", "reason": "v321"},
                         headers={"X-Control-Who": "accept-v321"})
        assert st == 200 and d["loop_state"]["state"] == "PAUSED"
        ctl_res["pause_ok"] = {"status": st, "state": d["loop_state"]["state"]}
        st, d = http_req(base_url, "POST", "/api/control/resume", body={"confirm": "RESUME"},
                         headers={"X-Control-Who": "accept-v321"})
        assert st == 200 and d["loop_state"]["state"] == "RUNNING"
        ctl_res["resume_ok"] = {"status": st, "state": d["loop_state"]["state"]}
        st, d = http_req(base_url, "POST", "/api/control/emergency_stop", body={"confirm": "EMERGENCY_STOP", "reason": "v321"},
                         headers={"X-Control-Who": "accept-v321"})
        assert st == 200 and d["loop_state"]["state"] == "EMERGENCY_STOP"
        ctl_res["emergency_stop_ok"] = {"status": st, "state": d["loop_state"]["state"]}
        st_b, d_b = http_req(base_url, "POST", "/api/control/paper/order",
                             body={"confirm": "PAPER_ORDER", "symbol": "XAUUSDc", "side": "BUY", "lot": 0.01,
                                   "entry": 3600.0, "sl": 3594.0, "tp": 3612.0},
                             headers={"X-Control-Who": "accept-v321"})
        assert st_b == 400 and not d_b.get("ok")
        ctl_res["paper_order_during_estop"] = {"status": st_b, "error": d_b.get("error")}
        st, d = http_req(base_url, "POST", "/api/control/emergency_release", body={"confirm": "EMERGENCY_RELEASE"},
                         headers={"X-Control-Who": "accept-v321"})
        assert st == 200 and d["loop_state"]["state"] == "RUNNING"
        ctl_res["emergency_release_ok"] = {"status": st, "state": d["loop_state"]["state"]}
        st_a, d_a = http_req(base_url, "GET", "/api/control/audit?limit=50")
        ev_a = d_a.get("events") or []
        confirm_leaked = any(isinstance((e.get("data") or {}).get("request"), dict) and "confirm" in e["data"]["request"] for e in ev_a)
        assert not confirm_leaked
        ctl_res["audit"] = {"status": st_a, "count": len(ev_a), "confirm_redacted": not confirm_leaked}
        results["http_probes"]["control_plane"] = ctl_res

        # Council run (async)
        st_c, d_c = http_req(base_url, "POST", "/api/control/council/run",
                             body={"confirm": "RUN_COUNCIL", "symbol": "XAUUSDc", "timeframe": "M5", "source": "demo"},
                             headers={"X-Control-Who": "accept-v321"})
        job_id = d_c.get("job_id") or (d_c.get("job") or {}).get("job_id")
        # Wait briefly (up to 15s) so council populates SMC registry objects + activity events
        council_done = None
        for _ in range(30):
            _, d_j = http_req(base_url, "GET", f"/api/council/status?job_id={job_id}")
            if not d_j.get("running"):
                council_done = d_j
                break
            time.sleep(0.5)
        results["lifecycle"]["council_run"] = {
            "start_status": st_c, "job_id": job_id,
            "final_status": (council_done or {}).get("status"),
            "action": ((council_done or {}).get("result") or {}).get("action"),
        }

        # Release SAFE_LOCK if classic FCC error triggered it
        _, ctl_now = http_req(base_url, "GET", "/api/control/status")
        if (ctl_now.get("loop_state") or {}).get("state") in ("SAFE_LOCK", "EMERGENCY_STOP"):
            http_req(base_url, "POST", "/api/control/emergency_release",
                     body={"confirm": "EMERGENCY_RELEASE"}, headers={"X-Control-Who": "accept-v321"})

        # Inspect registry objects & activity
        _, objs_res = http_req(base_url, "GET", "/api/chart/objects?symbol=XAUUSDc")
        obj_list = objs_res.get("objects") or []
        results["lifecycle"]["objects_after_council"] = {
            "only_view": objs_res.get("only_view"),
            "count": len(obj_list),
            "unique_ids": len({o.get("id") for o in obj_list}),
            "order_markers": len([o for o in obj_list if o.get("kind") == "order_marker"]),
        }
        _, act_res = http_req(base_url, "GET", "/api/chart/activity?since_seq=0&limit=100")
        results["lifecycle"]["activity_after_council"] = {
            "count": len(act_res.get("events") or []),
            "latest_seq": act_res.get("latest_seq"),
        }

        # Open PAPER position using last bar close
        _, cdata = http_req(base_url, "GET", "/api/candles?symbol=XAUUSDc&timeframe=M5&limit=300&source=auto")
        last_c = float(cdata["bars"][-1]["c"])
        st_o, d_o = http_req(base_url, "POST", "/api/control/paper/order",
                             body={"confirm": "PAPER_ORDER", "symbol": "XAUUSDc", "side": "BUY",
                                   "lot": 0.01, "entry": last_c, "sl": round(last_c - 6.0, 3),
                                   "tp": round(last_c + 12.0, 3)},
                             headers={"X-Control-Who": "accept-v321"})
        assert st_o == 200 and d_o.get("ok"), (st_o, d_o)
        pos_id = (d_o.get("position") or {}).get("id")
        results["lifecycle"]["paper_order"] = {
            "status": st_o, "position_id": pos_id, "ticket": (d_o.get("position") or {}).get("ticket"),
            "entry": last_c, "sl": round(last_c - 6.0, 3), "tp": round(last_c + 12.0, 3),
        }

        # Playwright captures on both 1600x900 and 1366x768 (>= 5.8s open across >= 2 2s polls)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                for label, (w, h), fname in (
                    ("demo_1600x900", (1600, 900), "superchart_1600x900.png"),
                    ("demo_1366x768", (1366, 768), "superchart_1366x768.png"),
                ):
                    cap = capture_viewport(browser, base_url, w, h, OUT_DIR / fname, wait_sec=5.8)
                    results["screenshots"][label] = cap
                    dom = cap["dom"]
                    checks = {
                        "console_errors_zero": cap["console_error_count"] == 0,
                        "page_errors_zero": cap["page_error_count"] == 0,
                        "http_errors_zero": cap["http_error_count"] == 0,
                        "non_get_zero": cap["non_get_requests"] == {},
                        "fallback_hidden": dom["chart_fallback"]["hiddenClass"] is True,
                        "feed_gt_zero": dom["stats"]["feed"] > 0 and dom["sc_feed_count"] > 0 and "Chưa có hành động nào." not in (dom["sc_feed_rows"][0] if dom["sc_feed_rows"] else ""),
                        "activity_gt_zero": dom["stats"]["activity"] > 0,
                        "order_markers_ge_1": dom["stats"]["orderMarkers"] >= 1,
                        "bar_match_all": dom["bar_match"] == {"o": True, "h": True, "l": True, "c": True},
                        "legend_logo_no_overlap": dom["layout"]["overlap"] is False,
                        "panels_no_overlap": dom["layout"]["panelOverlaps"]["hasOverlap"] is False,
                        "sc_activity_hidden": dom["sc_activity"]["display"] == "none",
                        "footer_v321": dom["footer_version"] == "v3.2.1",
                    }
                    results["assertions"][label] = {
                        "checks": checks,
                        "panel_overlap_pairs": dom["layout"]["panelOverlaps"]["pairs"],
                    }
            finally:
                browser.close()

        # Close PAPER position (Test 6)
        st_cl, d_cl = http_req(base_url, "POST", "/api/control/paper/close",
                               body={"confirm": "PAPER_CLOSE", "position_id": pos_id},
                               headers={"X-Control-Who": "accept-v321"})
        assert st_cl == 200 and d_cl.get("ok")
        _, st_after = http_req(base_url, "GET", "/api/state")
        _, act_after = http_req(base_url, "GET", "/api/chart/activity?since_seq=0&limit=200")
        closing_evs = [e.get("type") for e in (act_after.get("events") or []) if "CLOS" in str(e.get("type") or "").upper()]
        assert len(st_after.get("positions") or []) == 0
        assert len(st_after.get("closed_trades") or []) == 1
        assert "CLOSING_POSITION" in closing_evs
        results["lifecycle"]["paper_close"] = {
            "status": st_cl, "open_positions_after": 0,
            "closed_trades_after": 1, "closing_events": closing_evs,
        }
    finally:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        finally:
            log_fh.close()
        time.sleep(0.5)
        results["teardown"] = {"returncode": proc.returncode, "port_closed": not port_is_open(port)}

    out_path = SCRATCH / "accept_v321_results.json"
    out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")

    # Summary print
    all_ok = True
    for label, a in results["assertions"].items():
        failed = [k for k, v in a["checks"].items() if not v]
        print(f"{label}: failed={failed} overlap_pairs={a['panel_overlap_pairs']} stats={results['screenshots'][label]['dom']['stats']}")
        if failed:
            all_ok = False
    print(f"ACCEPT_V321_DONE port={port} port_closed={results['teardown']['port_closed']} all_ok={all_ok} out={out_path}")
    return 0 if (all_ok and results["teardown"]["port_closed"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
