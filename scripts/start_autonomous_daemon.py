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


def _daemon_pids(filter_match: str | None = None) -> list:
    """Find running python/pythonw processes executing gold_trading_system.cli daemon.

    If filter_match is given, only return processes whose command line contains it.
    """
    pids: list[int] = []
    my_pid = os.getpid()
    try:
        import psutil

        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                pid = int(proc.info.get("pid") or 0)
                if pid <= 0 or pid == my_pid:
                    continue
                name = (proc.info.get("name") or "").lower()
                if "python" not in name:
                    continue
                line = " ".join(proc.info.get("cmdline") or [])
                if "gold_trading_system.cli" in line and "daemon" in line and "daemon-status" not in line:
                    if filter_match and filter_match not in line:
                        continue
                    pids.append(pid)
            except Exception:
                continue
        return pids
    except Exception:
        pass

    if os.name != "nt":
        return []
    try:
        out = subprocess.run(
            ["wmic", "process", "where", "name='pythonw.exe'", "get", "ProcessId,CommandLine", "/format:csv"],
            capture_output=True, text=True, timeout=20,
        ).stdout
    except Exception:
        return []
    for line in out.splitlines():
        if "gold_trading_system.cli" in line and "daemon" in line:
            if filter_match and filter_match not in line:
                continue
            tail = line.rstrip().rsplit(",", 1)
            if len(tail) == 2 and tail[1].strip().isdigit():
                pids.append(int(tail[1].strip()))
    return pids


def stop_existing_daemon(pid_suffix: str | None = None, filter_match: str | None = None) -> None:
    targets = set()
    suffix_str = f"_{pid_suffix}" if pid_suffix else ""
    target_pid_file = WORKSPACE_ROOT / "data" / f"autonomous_daemon{suffix_str}.pid"

    if target_pid_file.exists():
        try:
            old_pid = int(target_pid_file.read_text(encoding="utf-8").strip())
            if old_pid > 0:
                targets.add(old_pid)
        except Exception:
            pass

    if filter_match:
        targets.update(_daemon_pids(filter_match=filter_match))
    elif not pid_suffix:
        # If no specific target given, find all daemons
        targets.update(_daemon_pids())

    for pid in targets:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=20)
        except Exception:
            pass
    if targets:
        time.sleep(2.0)


def start_detached_daemon(
    config_path: str | Path | None = None,
    port: int | None = None,
    pid_suffix: str | None = None,
    ledger_db: str | None = None,
) -> dict:
    resolved_config = Path(config_path) if config_path else (WORKSPACE_ROOT / "config" / "system_config.json")
    cfg_data = {}
    if resolved_config.exists():
        try:
            cfg_data = json.loads(resolved_config.read_text(encoding="utf-8"))
        except Exception:
            pass

    target_login = cfg_data.get("expected_account_login")
    effective_suffix = (
        str(pid_suffix).strip()
        if pid_suffix
        else (str(target_login) if target_login else "")
    )
    effective_port = (
        int(port)
        if port is not None
        else int(cfg_data.get("tradingview", {}).get("port", 8788))
    )

    filter_match = str(resolved_config.name) if resolved_config.exists() else None
    stop_existing_daemon(pid_suffix=effective_suffix, filter_match=filter_match)

    suffix_str = f"_{effective_suffix}" if effective_suffix else ""
    target_hb = WORKSPACE_ROOT / "data" / f"autonomous_daemon_heartbeat{suffix_str}.json"
    if target_hb.is_file():
        try:
            raw_old = target_hb.read_text(encoding="utf-8", errors="replace")
            if not raw_old.strip() or "\x00" in raw_old:
                target_hb.unlink(missing_ok=True)
            else:
                json.loads(raw_old)
        except Exception:
            try:
                target_hb.unlink(missing_ok=True)
            except OSError:
                pass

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
    ]
    if config_path:
        cmd.extend(["--config", str(config_path)])
    cmd.extend([
        "daemon",
        "--scan-interval",
        "25",
        "--guardian-interval",
        "4",
    ])
    if port is not None:
        cmd.extend(["--port", str(port)])
    if pid_suffix is not None:
        cmd.extend(["--pid-suffix", str(pid_suffix)])
    if ledger_db is not None:
        cmd.extend(["--ledger-db", str(ledger_db)])

    proc = subprocess.Popen(
        cmd,
        cwd=str(WORKSPACE_ROOT),
        creationflags=creationflags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )

    status_url = f"http://127.0.0.1:{effective_port}/status"
    for _ in range(25):
        time.sleep(1.0)
        try:
            with urllib.request.urlopen(status_url, timeout=3.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("pid") == proc.pid:
                    return data
        except Exception:
            continue

    suffix_str = f"_{effective_suffix}" if effective_suffix else ""
    target_hb = WORKSPACE_ROOT / "data" / f"autonomous_daemon_heartbeat{suffix_str}.json"
    if target_hb.exists():
        try:
            data = json.loads(target_hb.read_text(encoding="utf-8"))
            if data.get("pid") == proc.pid:
                return data
        except Exception:
            pass
    return {"launched_pid": proc.pid, "status": "STARTING", "port": effective_port}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Launch detached 24/7 Autonomous Trading Daemon")
    parser.add_argument("--config", "-c", default=None, help="Path to config JSON (e.g. config/trial_config.json)")
    parser.add_argument("--port", "-p", type=int, default=None, help="Webhook port override")
    parser.add_argument("--pid-suffix", type=str, default=None, help="PID/Heartbeat suffix")
    parser.add_argument("--ledger-db", type=str, default=None, help="Custom SQLite ledger DB path")
    args = parser.parse_args()

    result = start_detached_daemon(
        config_path=args.config,
        port=args.port,
        pid_suffix=args.pid_suffix,
        ledger_db=args.ledger_db,
    )
    print(json.dumps(result, indent=2, default=str))
