"""Live smoke test: send a synthetic MT5 snapshot through the bridge to the real FCC brain.

Usage (with bridge already running on :8099):
    python onchart_agi/scripts/live_smoke.py
or start bridge inline on a temporary port:
    python onchart_agi/scripts/live_smoke.py --inline

No orders are placed — this only verifies the full context -> council -> verdict path.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request

try:  # Windows consoles/pipes default to cp1252; Vietnamese output needs UTF-8
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from onchart_agi.bridge.config import load_config  # noqa: E402
from onchart_agi.bridge.schema import validate_verdict  # noqa: E402
from onchart_agi.bridge.server import make_server  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def make_snapshot():
    bars = []
    c = 2300.0
    for i in range(120):
        o = c
        c = c + ((i % 9) - 3) * 0.35
        bars.append({"t": 1766500000 + i * 300, "o": round(o, 2), "h": round(max(o, c) + 0.9, 2),
                     "l": round(min(o, c) - 0.7, 2), "c": round(c, 2), "v": 120 + (i % 5) * 15})
    last = bars[-1]["c"]
    return {
        "symbol": "XAUUSDc", "timeframe": "M5", "digits": 2, "point": 0.01,
        "market": {"bid": last, "ask": round(last + 0.2, 2), "spread_points": 20, "point": 0.01, "digits": 2},
        "bars": bars, "tick": {"time": 1766535800, "bid": last, "ask": round(last + 0.2, 2)},
        "account": {"balance": 2500.0, "equity": 2500.0, "margin_free": 2400.0, "currency": "USC", "leverage": 500,
                    "tick_value": 1.0, "tick_size": 0.01, "contract_size": 100.0,
                    "lot_min": 0.01, "lot_step": 0.01, "lot_max": 100.0},
        "positions": [],
        "risk": {"daily_loss_pct": 0.0, "spread_points": 20, "open_positions": 0, "trades_today": 0},
        "mode": "PAPER", "request_cycle": True, "bar_time": bars[-1]["t"], "news": "",
    }


def request(method, url, body=None, timeout=10):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    with _OPENER.open(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8099")
    ap.add_argument("--inline", action="store_true", help="start an ephemeral bridge instead of using --url")
    ap.add_argument("--timeout", type=float, default=90.0)
    args = ap.parse_args()

    httpd = None
    thread = None
    tmpdir = None
    url = args.url
    if args.inline:
        tmpdir = tempfile.mkdtemp(prefix="onchart_smoke_")
        cfg = load_config()
        httpd, app = make_server(cfg, state_dir=tmpdir, port=0)
        url = f"http://127.0.0.1:{httpd.server_address[1]}"
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
    try:
        code, health = request("GET", url + "/health", timeout=8)
        print(f"[health] http={code} service={health.get('service')} fcc={health.get('fcc')}")
        snap = make_snapshot()
        t0 = time.time()
        code, resp = request("POST", url + "/api/v1/context", snap, timeout=10)
        print(f"[context] http={code} resp={resp}")
        decision = None
        while time.time() - t0 < args.timeout:
            code, poll = request("GET", f"{url}/api/v1/poll?symbol=XAUUSDc&tf=M5", timeout=8)
            if poll.get("decision") and not poll.get("running"):
                decision = poll["decision"]
                break
            time.sleep(0.5)
        if not decision:
            print("TIMEOUT waiting for decision")
            return 2
        validate_verdict(decision)
        elapsed = time.time() - t0
        print(f"[verdict] elapsed={elapsed:.1f}s action={decision['action']} side={decision['side']} "
              f"regime={decision['regime']} conf={decision['confidence']} unc={decision['uncertainty']} "
              f"entry={decision['entry']} sl={decision['sl']} tp={decision['tp']} lot={decision['lot']} "
              f"risk={decision['risk_pct']}% veto={decision['risk']['veto']} reasons={decision['risk']['veto_reasons']}")
        print(f"[votes] {decision['votes']}")
        print(f"[fcc] model={decision['fcc'].get('model_used')} healthy={decision['fcc'].get('healthy')} "
              f"degraded={decision['fcc'].get('degraded')} attempts={decision['fcc'].get('attempts')}")
        for c in decision["council"]:
            print(f"  - {c['role']:9s} {c['stance']:8s} conf={c['confidence']:.2f} unc={c['uncertainty']:.2f} "
                  f"ok={c['ok']} :: {str(c['rationale'])[:110]}")
        print(f"[rationale] {decision['rationale']}")
        print(f"[summary_vi] {decision.get('summary_vi')}")
        print(f"[feed] {[e['text'][:90] for e in poll.get('feed', [])][-4:]}")
        out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "evidence", "live_smoke_verdict.json")
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(decision, fh, ensure_ascii=False, indent=2)
        print(f"[saved] {os.path.normpath(out_path)}")
        return 0
    finally:
        if httpd:
            httpd.shutdown()
            httpd.server_close()
            app.shutdown()
        if tmpdir:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
