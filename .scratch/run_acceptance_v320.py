"""Acceptance harness for SuperChart AGI v3.2.0 (0429893).

Runs an isolated ephemeral PAPER/DEMO server on a free port > 30000, probes
viewer GETs, Only-View 403 enforcement, loopback /api/control/* confirmation
gating, council/order/close lifecycle, reproduces Bug 2 API probe, captures
Playwright screenshots at 1600x900 and 1366x768, shuts down the ephemeral
server cleanly, and takes a strictly read-only masked screenshot of 127.0.0.1:8788.

Does NOT mutate 127.0.0.1:8788, port 8789, or any file under trading_web/.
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
MASK_JS_PATH = Path(r"C:\Users\khoa phan\.orca\bots\trading-3\skills\trading-web-ops\mask_account.js")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

PII_RE = re.compile(r"Exness-[A-Za-z0-9_-]*|MT5(?:Real|T|Demo)\d*|\d{5,}@[A-Za-z0-9_.-]+", re.IGNORECASE)


def scrub(val: Any) -> Any:
    if isinstance(val, str):
        return PII_RE.sub("[masked]", val)
    if isinstance(val, list):
        return [scrub(x) for x in val]
    if isinstance(val, dict):
        return {k: scrub(v) for k, v in val.items()}
    return val


def pick_free_port() -> int:
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port > 30000 and port not in (8788, 8789):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.2)
                if s.connect_ex(("127.0.0.1", port)) != 0:
                    return port
    # Explicit fallback search above 35000
    for port in range(35000, 35500):
        if port in (8788, 8789):
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("Could not find free port > 30000")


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


def collect_page_metrics(page, base_url: str, expected_candles: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    dom = page.evaluate("""() => {
      const txt = (id) => { const el = document.getElementById(id); return el ? el.textContent.trim() : null; };
      const rect = (id) => {
        const el = document.getElementById(id);
        if (!el) return null;
        const b = el.getBoundingClientRect();
        return { l: Math.round(b.left), t: Math.round(b.top), r: Math.round(b.right), b: Math.round(b.bottom), w: Math.round(b.width), h: Math.round(b.height) };
      };
      const vis = (id) => {
        const el = document.getElementById(id);
        if (!el) return { exists: false };
        const cs = window.getComputedStyle(el);
        return {
          exists: true,
          hiddenClass: el.classList.contains('hidden'),
          display: cs.display,
          visibility: cs.visibility,
          text: el.textContent.trim().slice(0, 300),
          rect: rect(id),
        };
      };
      const feedRows = Array.from(document.querySelectorAll('#sc-feed .sc-feed-row')).map(e => e.textContent.trim());
      const actItems = Array.from(document.querySelectorAll('#sc-activity-list li')).map(e => e.textContent.trim());
      const superButtons = Array.from(document.querySelectorAll('#superchart button, #sc-activity button')).map(b => ({
        id: b.id, action: b.getAttribute('data-action'), text: b.textContent.trim(), label: b.getAttribute('aria-label') || ''
      }));
      const forms = document.querySelectorAll('form').length;
      const tradingInputs = Array.from(document.querySelectorAll('input, textarea, select')).map(el => ({
        tag: el.tagName, id: el.id, type: el.type || '', inDrawer: !!el.closest('#drawer')
      }));
      const footer = document.querySelector('footer.footer');
      return {
        title: document.title,
        layout: window.SuperChart && window.SuperChart.layout ? window.SuperChart.layout() : null,
        stats: window.SuperChart && window.SuperChart.stats ? window.SuperChart.stats() : null,
        ws_symbol: txt('ws-symbol'),
        ws_timeframe: txt('ws-timeframe'),
        sc_loop: txt('sc-loop'),
        chart_source_chip: txt('chart-source-chip'),
        chart_updated: txt('chart-updated'),
        sc_ohlc: txt('sc-ohlc'),
        sc_status: txt('sc-status'),
        sc_demo: vis('sc-demo'),
        chart_fallback: vis('chart-fallback'),
        sc_ai: vis('sc-ai'),
        sc_feed_count: feedRows.length,
        sc_feed_rows: feedRows.slice(0, 10),
        sc_activity_count_text: txt('sc-activity-count'),
        sc_activity_li_count: actItems.length,
        sc_activity_items: actItems.slice(0, 10),
        super_buttons: superButtons,
        forms_count: forms,
        inputs: tradingInputs,
        footer_text: footer ? footer.textContent.trim() : null,
      };
    }""")
    ohlc_parsed = parse_ohlc(dom.get("sc_ohlc") or "")
    dom["ohlc_parsed"] = ohlc_parsed
    if expected_candles and expected_candles.get("bars"):
        lb = expected_candles["bars"][-1]
        dom["api_last_bar"] = lb
        dom["bar_match"] = {
            "o": ohlc_parsed["o"] is not None and abs(ohlc_parsed["o"] - float(lb["o"])) < 1e-3,
            "h": ohlc_parsed["h"] is not None and abs(ohlc_parsed["h"] - float(lb["h"])) < 1e-3,
            "l": ohlc_parsed["l"] is not None and abs(ohlc_parsed["l"] - float(lb["l"])) < 1e-3,
            "c": ohlc_parsed["c"] is not None and abs(ohlc_parsed["c"] - float(lb["c"])) < 1e-3,
        }
    return dom


def capture_viewport(browser, base_url: str, width: int, height: int, save_path: Path,
                     wait_sec: float = 5.5, mask_js: Optional[str] = None,
                     fetch_candles: bool = True) -> Dict[str, Any]:
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    console_errors: List[str] = []
    console_warnings: List[str] = []
    page_errors: List[str] = []
    http_4xx_5xx: List[Dict[str, Any]] = []
    request_failed: List[Dict[str, Any]] = []
    req_counts: Dict[str, int] = {}

    def on_console(msg):
        if msg.type == "error":
            console_errors.append(msg.text)
        elif msg.type == "warning":
            console_warnings.append(msg.text)

    def on_pageerror(exc):
        page_errors.append(str(exc))

    def on_request(req):
        key = f"{req.method} {re.sub(r'^https?://[^/]+', '', req.url).split('?')[0]}"
        req_counts[key] = req_counts.get(key, 0) + 1

    def on_response(resp):
        if resp.status >= 400:
            path = re.sub(r"^https?://[^/]+", "", resp.url)
            http_4xx_5xx.append({"status": resp.status, "method": resp.request.method, "path": path})

    def on_reqfail(req):
        request_failed.append({"method": req.method, "url": re.sub(r"^https?://[^/]+", "", req.url), "failure": req.failure})

    page.on("console", on_console)
    page.on("pageerror", on_pageerror)
    page.on("request", on_request)
    page.on("response", on_response)
    page.on("requestfailed", on_reqfail)

    try:
        page.goto(base_url + "/", wait_until="load", timeout=30000)
        time.sleep(wait_sec)

        mask_result = None
        secondary_pii_matches = None
        if mask_js:
            mask_result = page.evaluate(mask_js)
            time.sleep(0.35)
            matches = page.evaluate("""() => {
              const m = document.body.innerText.match(/Exness-|MT5(Real|T|Demo)\\d*|\\d{5,}@/gi) || [];
              return m.length;
            }""")
            secondary_pii_matches = int(matches)
            if "leftover=0" not in str(mask_result) or secondary_pii_matches != 0:
                raise RuntimeError(f"Mask check failed: mask_result={mask_result!r}, secondary={secondary_pii_matches}")

        candles_snap = None
        if fetch_candles:
            ws_sym = page.evaluate("() => (document.getElementById('ws-symbol')||{}).textContent") or "XAUUSDc"
            ws_tf = page.evaluate("() => (document.getElementById('ws-timeframe')||{}).textContent") or "M5"
            ws_sym = ws_sym.strip() if ws_sym and ws_sym.strip() != "—" else "XAUUSDc"
            ws_tf = ws_tf.strip() if ws_tf and ws_tf.strip() != "—" else "M5"
            st, cdata = http_req(base_url, "GET", f"/api/candles?symbol={ws_sym}&timeframe={ws_tf}&limit=300&source=auto")
            if st == 200 and isinstance(cdata, dict):
                candles_snap = cdata

        dom = collect_page_metrics(page, base_url, candles_snap)
        # Ensure mask stayed clean right before screenshot
        if mask_js:
            post_matches = page.evaluate("""() => {
              const m = document.body.innerText.match(/Exness-|MT5(Real|T|Demo)\\d*|\\d{5,}@/gi) || [];
              return m.length;
            }""")
            if int(post_matches) != 0:
                raise RuntimeError(f"PII reappeared before screenshot: {post_matches}")

        page.screenshot(path=str(save_path), full_page=False)
        non_get = {k: v for k, v in req_counts.items() if not k.startswith("GET ")}
        return scrub({
            "viewport": f"{width}x{height}",
            "screenshot": str(save_path),
            "bytes": save_path.stat().st_size,
            "mask_result": mask_result,
            "secondary_pii_matches": secondary_pii_matches,
            "console_error_count": len(console_errors),
            "console_errors": console_errors,
            "console_warning_count": len(console_warnings),
            "console_warnings": console_warnings,
            "page_error_count": len(page_errors),
            "page_errors": page_errors,
            "http_error_count": len(http_4xx_5xx),
            "http_errors": http_4xx_5xx,
            "request_failed_count": len(request_failed),
            "request_failed": request_failed,
            "request_counts": req_counts,
            "non_get_requests": non_get,
            "dom": dom,
        })
    finally:
        page.close()
        context.close()


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    SCRATCH.mkdir(parents=True, exist_ok=True)

    port = pick_free_port()
    assert port > 30000 and port not in (8788, 8789), f"Bad port: {port}"
    ts_tag = time.strftime("%Y%m%d_%H%M%S")
    state_dir = SCRATCH / f"accept_v320_state_{ts_tag}"
    state_dir.mkdir(parents=True, exist_ok=True)
    server_log_path = SCRATCH / "accept_v320_server.log"
    base_url = f"http://127.0.0.1:{port}"

    env = os.environ.copy()
    env["TRADING_WEB_STATE_DIR"] = str(state_dir)
    env["TRADING_WEB_SOURCE"] = "demo"
    env.pop("TRADING_WEB_PROFILE", None)

    results: Dict[str, Any] = {
        "ephemeral_port": port,
        "state_dir": str(state_dir),
        "server_log": str(server_log_path),
        "http_probes": {},
        "lifecycle": {},
        "screenshots": {},
        "teardown": {},
    }

    log_fh = open(server_log_path, "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "run_server.py"),
            "--host", "127.0.0.1",
            "--port", str(port),
            "--source", "demo",
            "--no-scheduler",
            "--state-dir", str(state_dir),
        ],
        cwd=str(ROOT),
        env=env,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
    )

    try:
        # Wait for health
        health = None
        for _ in range(60):
            if proc.poll() is not None:
                raise RuntimeError(f"Ephemeral server exited early with code {proc.returncode}")
            try:
                st, data = http_req(base_url, "GET", "/api/health", timeout=2.0)
                if st == 200 and isinstance(data, dict) and data.get("ok"):
                    health = data
                    break
            except Exception:
                pass
            time.sleep(0.25)
        if health is None:
            raise RuntimeError("Ephemeral server did not become healthy within 15s")

        assert health["version"] == "3.2.0", f"Unexpected version: {health.get('version')}"
        assert health["mode"] == "PAPER", f"Unexpected mode: {health.get('mode')}"
        assert health["paper_only"] is True
        assert health["live_execution_enabled"] is False
        assert (health.get("market") or {}).get("source") == "DEMO", f"Unexpected source: {health.get('market')}"
        results["health"] = health

        # 2B.1 Viewer GET routes
        viewer_gets = [
            "/", "/favicon.ico", "/api/health", "/api/state",
            "/api/candles?symbol=XAUUSDc&timeframe=M5&limit=300&source=auto",
            "/api/chart/objects", "/api/chart/activity?since_seq=0&limit=50",
            "/api/chart/viewport", "/api/control/status", "/api/control/risk_limits",
            "/api/control/audit", "/api/systems", "/api/journal",
            "/api/evolution", "/api/live/auto", "/api/stream?once=1",
        ]
        get_res = {}
        for p in viewer_gets:
            st, _ = http_req(base_url, "GET", p, raw=True)
            get_res[p] = st
        results["http_probes"]["viewer_gets"] = get_res

        # 2B.2 Only-View write enforcement
        st_qs, body_qs = http_req(base_url, "GET", "/api/state?symbol=XAUUSDc")
        legacy_posts = [
            "/api/mode", "/api/config", "/api/auto", "/api/council/run",
            "/api/ask", "/api/paper/order", "/api/paper/close",
            "/api/live/arm", "/api/live/auto/arm",
        ]
        legacy_res = {}
        for p in legacy_posts:
            st, d = http_req(base_url, "POST", p, body={})
            legacy_res[p] = {"status": st, "error": d.get("error") if isinstance(d, dict) else str(d)[:100]}
        chart_mut = {}
        for m in ("POST", "PUT", "PATCH", "DELETE"):
            st, d = http_req(base_url, m, "/api/chart/objects", body={})
            chart_mut[m] = {"status": st, "error": d.get("error") if isinstance(d, dict) else str(d)[:100]}
        results["http_probes"]["only_view"] = {
            "get_state_with_symbol": {"status": st_qs, "error": body_qs.get("error") if isinstance(body_qs, dict) else body_qs},
            "legacy_posts": legacy_res,
            "chart_mutations": chart_mut,
        }

        # 2B.3 Loopback control plane confirmation gating
        ctl_res = {}
        st, d = http_req(base_url, "POST", "/api/control/pause", body={"confirm": "PAUSE"})
        ctl_res["no_who"] = {"status": st, "error": d.get("error")}
        st, d = http_req(base_url, "POST", "/api/control/pause", body={"confirm": "WRONG"}, headers={"X-Control-Who": "accept-v320"})
        ctl_res["wrong_confirm"] = {"status": st, "error": d.get("error")}
        st, d = http_req(base_url, "POST", "/api/control/pause", body={"confirm": "PAUSE"},
                         headers={"X-Control-Who": "accept-v320", "Host": f"evil.example:{port}"})
        ctl_res["non_loopback_host"] = {"status": st, "error": d.get("error")}
        st, d = http_req(base_url, "POST", "/api/control/pause",
                         body={"confirm": "PAUSE", "reason": "acceptance probe"},
                         headers={"X-Control-Who": "accept-v320"})
        ctl_res["pause_ok"] = {"status": st, "state": (d.get("loop_state") or {}).get("state")}
        st, d = http_req(base_url, "POST", "/api/control/resume",
                         body={"confirm": "RESUME"}, headers={"X-Control-Who": "accept-v320"})
        ctl_res["resume_ok"] = {"status": st, "state": (d.get("loop_state") or {}).get("state")}
        st, d = http_req(base_url, "POST", "/api/control/emergency_stop",
                         body={"confirm": "EMERGENCY_STOP", "reason": "acceptance probe"},
                         headers={"X-Control-Who": "accept-v320"})
        ctl_res["emergency_stop_ok"] = {"status": st, "state": (d.get("loop_state") or {}).get("state")}
        # Try paper order while emergency stop is active
        st_blk, d_blk = http_req(base_url, "POST", "/api/control/paper/order",
                                 body={"confirm": "PAPER_ORDER", "symbol": "XAUUSDc", "side": "BUY", "lot": 0.01,
                                       "entry": 3600.0, "sl": 3594.0, "tp": 3612.0},
                                 headers={"X-Control-Who": "accept-v320"})
        ctl_res["paper_order_during_estop"] = {"status": st_blk, "ok": d_blk.get("ok"), "error": d_blk.get("error")}
        st, d = http_req(base_url, "POST", "/api/control/emergency_release",
                         body={"confirm": "EMERGENCY_RELEASE"}, headers={"X-Control-Who": "accept-v320"})
        ctl_res["emergency_release_ok"] = {"status": st, "state": (d.get("loop_state") or {}).get("state")}
        st_a, d_a = http_req(base_url, "GET", "/api/control/audit?limit=50")
        events = d_a.get("events") or []
        confirm_leaked = any(
            isinstance((e.get("data") or {}).get("request"), dict) and "confirm" in (e["data"]["request"])
            for e in events
        )
        ctl_res["audit"] = {
            "status": st_a,
            "count": len(events),
            "actions": [e.get("event") for e in events],
            "confirm_redacted": not confirm_leaked,
        }
        results["http_probes"]["control_plane"] = ctl_res

        # 2B.4 Bug 2 API probe
        st_undef, d_undef = http_req(base_url, "GET", "/api/chart/activity?since_seq=undefined")
        results["http_probes"]["bug2_since_seq_undefined"] = {"status": st_undef, "body": d_undef}

        # Council run
        st_c, d_c = http_req(base_url, "POST", "/api/control/council/run",
                             body={"confirm": "RUN_COUNCIL", "symbol": "XAUUSDc", "timeframe": "M5", "source": "demo"},
                             headers={"X-Control-Who": "accept-v320"})
        job_id = d_c.get("job_id") or (d_c.get("job") or {}).get("job_id")
        council_done = None
        if st_c == 200 and job_id:
            for _ in range(90):
                st_j, d_j = http_req(base_url, "GET", f"/api/council/status?job_id={job_id}")
                if st_j == 200 and not d_j.get("running"):
                    council_done = d_j
                    break
                time.sleep(0.5)
        results["lifecycle"]["council_run"] = {
            "start_status": st_c,
            "job_id": job_id,
            "final_status": (council_done or {}).get("status"),
            "action": ((council_done or {}).get("result") or {}).get("action"),
            "error": (council_done or {}).get("error"),
        }

        # Check loop state after council run; release SAFE_LOCK if triggered (record as Test 8 evidence)
        _, ctl_after = http_req(base_url, "GET", "/api/control/status")
        loop_state_after = ((ctl_after.get("loop_state") or {}).get("state"))
        results["lifecycle"]["loop_state_after_council"] = ctl_after.get("loop_state")
        if loop_state_after in ("SAFE_LOCK", "EMERGENCY_STOP"):
            st_rel, d_rel = http_req(base_url, "POST", "/api/control/emergency_release",
                                     body={"confirm": "EMERGENCY_RELEASE"},
                                     headers={"X-Control-Who": "accept-v320"})
            results["lifecycle"]["safe_lock_released"] = {"status": st_rel, "loop_state": d_rel.get("loop_state")}

        # Inspect objects / viewport / activity after council run
        _, objs = http_req(base_url, "GET", "/api/chart/objects?symbol=XAUUSDc")
        obj_list = objs.get("objects") or []
        ids = [o.get("id") for o in obj_list]
        kinds: Dict[str, int] = {}
        states: Dict[str, int] = {}
        sources: Dict[str, int] = {}
        for o in obj_list:
            kinds[str(o.get("kind"))] = kinds.get(str(o.get("kind")), 0) + 1
            states[str(o.get("state"))] = states.get(str(o.get("state")), 0) + 1
            sources[str(o.get("source"))] = sources.get(str(o.get("source")), 0) + 1
        results["lifecycle"]["objects_after_council"] = {
            "only_view": objs.get("only_view"),
            "count": len(obj_list),
            "unique_ids": len(set(ids)),
            "has_all_required_fields": all(all(k in o for k in ("id", "kind", "state", "source")) for o in obj_list),
            "kinds": kinds,
            "states": states,
            "sources": sources,
            "sample": obj_list[:2],
        }
        _, vp_after = http_req(base_url, "GET", "/api/chart/viewport")
        results["lifecycle"]["viewport_after_council"] = {
            "only_view": vp_after.get("only_view"),
            "ai_cursor": vp_after.get("ai_cursor") or (vp_after.get("viewport") or {}).get("ai_cursor"),
        }
        _, act_after = http_req(base_url, "GET", "/api/chart/activity?since_seq=0&limit=100")
        act_events = act_after.get("events") or []
        seqs = [e.get("seq") for e in act_events]
        results["lifecycle"]["activity_after_council"] = {
            "count": len(act_events),
            "latest_seq": act_after.get("latest_seq"),
            "strictly_ordered": seqs == sorted(seqs) and len(seqs) == len(set(seqs)),
            "event_types": sorted({str(e.get("type")) for e in act_events}),
        }

        # Open PAPER order using last bar close
        _, cdata = http_req(base_url, "GET", "/api/candles?symbol=XAUUSDc&timeframe=M5&limit=300&source=auto")
        last_bar = cdata["bars"][-1]
        last_c = float(last_bar["c"])
        sl = round(last_c - 6.0, 3)
        tp = round(last_c + 12.0, 3)
        st_o, d_o = http_req(base_url, "POST", "/api/control/paper/order",
                             body={"confirm": "PAPER_ORDER", "symbol": "XAUUSDc", "side": "BUY",
                                   "lot": 0.01, "entry": last_c, "sl": sl, "tp": tp},
                             headers={"X-Control-Who": "accept-v320"})
        pos = d_o.get("position") or {}
        pos_id = pos.get("id")
        _, st_now = http_req(base_url, "GET", "/api/state")
        _, act_ord = http_req(base_url, "GET", "/api/chart/activity?since_seq=0&limit=200")
        _, vp_ord = http_req(base_url, "GET", "/api/chart/viewport")
        results["lifecycle"]["paper_order"] = {
            "status": st_o,
            "ok": d_o.get("ok"),
            "position_id": pos_id,
            "ticket": pos.get("ticket"),
            "entry": last_c,
            "sl": sl,
            "tp": tp,
            "order_filled_in_activity": any(e.get("type") == "ORDER_FILLED" for e in (act_ord.get("events") or [])),
            "ai_cursor_after_order": vp_ord.get("ai_cursor") or (vp_ord.get("viewport") or {}).get("ai_cursor"),
            "open_positions_in_state": len(st_now.get("positions") or []),
            "raw_response": d_o,
        }

        # 2C. Playwright screenshots against ephemeral demo server (with open PAPER position!)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                results["screenshots"]["demo_1600x900"] = capture_viewport(
                    browser, base_url, 1600, 900, OUT_DIR / "superchart_1600x900.png", wait_sec=5.5
                )
                results["screenshots"]["demo_1366x768"] = capture_viewport(
                    browser, base_url, 1366, 768, OUT_DIR / "superchart_1366x768.png", wait_sec=5.5
                )
            finally:
                browser.close()

        # Close PAPER position (Test 6)
        if pos_id:
            st_cl, d_cl = http_req(base_url, "POST", "/api/control/paper/close",
                                   body={"confirm": "PAPER_CLOSE", "position_id": pos_id},
                                   headers={"X-Control-Who": "accept-v320"})
            _, st_after_cl = http_req(base_url, "GET", "/api/state")
            _, act_after_cl = http_req(base_url, "GET", "/api/chart/activity?since_seq=0&limit=200")
            results["lifecycle"]["paper_close"] = {
                "status": st_cl,
                "ok": d_cl.get("ok"),
                "open_positions_after": len(st_after_cl.get("positions") or []),
                "closed_trades_after": len(st_after_cl.get("closed_trades") or []),
                "closing_events": [e.get("type") for e in (act_after_cl.get("events") or [])
                                   if "CLOSE" in str(e.get("type") or "").upper()],
            }
        else:
            results["lifecycle"]["paper_close"] = {"skipped": True, "reason": "no position_id opened"}

    finally:
        # 2C.9 Clean shutdown of ephemeral server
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
        results["teardown"] = {
            "returncode": proc.returncode,
            "port_closed": not port_is_open(port),
        }

    # 2D. Read-only masked screenshot of live 127.0.0.1:8788 (NEVER click, NEVER POST)
    mask_js = MASK_JS_PATH.read_text(encoding="utf-8")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            results["screenshots"]["live_8788_masked_1600x900"] = capture_viewport(
                browser, "http://127.0.0.1:8788", 1600, 900,
                OUT_DIR / "superchart_live_8788_masked_1600x900.png",
                wait_sec=4.5, mask_js=mask_js, fetch_candles=True,
            )
        finally:
            browser.close()

    out_json = SCRATCH / "accept_v320_results.json"
    out_json.write_text(json.dumps(scrub(results), indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"ACCEPTANCE_DONE port={port} port_closed={results['teardown']['port_closed']} out={out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
