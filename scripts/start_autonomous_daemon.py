#!/usr/bin/env python3
"""Detached 24/7 Launcher & Watchdog for the Autonomous Gold Trading Daemon (`scripts/start_autonomous_daemon.py`).

Spawns `gold_trading_system.cli daemon` as an independent Windows background process
(`pythonw.exe` with `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`) so it continues
operating 100% autonomously even after any terminal or IDE session closes.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
PID_FILE = WORKSPACE_ROOT / "data" / "autonomous_daemon.pid"
HEARTBEAT_FILE = WORKSPACE_ROOT / "data" / "autonomous_daemon_heartbeat.json"


def stop_existing_daemon() -> None:
    if not PID_FILE.exists():
        return
    try:
        old_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        if old_pid > 0:
            os.kill(old_pid, signal.SIGTERM)
            time.sleep(1.5)
    except Exception:
        pass


def start_detached_daemon() -> dict:
    stop_existing_daemon()

    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pythonw if pythonw.exists() else Path(sys.executable))

    creationflags = 0
    if os.name == "nt":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        creationflags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

    cmd = [
        exe,
        "-X",
        "utf8",
        "-m",
        "gold_trading_system.cli",
        "daemon",
        "--scan-interval",
        "25",
        "--guardian-interval",
        "4",
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(WORKSPACE_ROOT),
        creationflags=creationflags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )

    # Wait for live HTTP status endpoint and heartbeat file to come online
    status_url = "http://127.0.0.1:8788/status"
    for _ in range(25):
        time.sleep(1.0)
        try:
            with urllib.request.urlopen(status_url, timeout=3.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("pid") == proc.pid or data.get("status") == "RUNNING_AUTONOMOUS_LIVE_100PCT":
                    return data
        except Exception:
            continue

    if HEARTBEAT_FILE.exists():
        return json.loads(HEARTBEAT_FILE.read_text(encoding="utf-8"))
    return {"launched_pid": proc.pid, "status": "STARTING"}


if __name__ == "__main__":
    result = start_detached_daemon()
    print(json.dumps(result, indent=2, default=str))
