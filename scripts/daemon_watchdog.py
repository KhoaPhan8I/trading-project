#!/usr/bin/env python3
"""Keep the autonomous trading daemon alive.

The daemon died once at 2026-10-21 20:14 local with no "stopped cleanly" line and no
supervisor to restart it, so live protection silently stopped. This loop restarts it
when the process is gone or the heartbeat is older than the cycle interval.

Run detached:  pythonw scripts/daemon_watchdog.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = WORKSPACE_ROOT / "config" / "system_config.json"

CHECK_INTERVAL_SEC = 60.0
STALE_AFTER_SEC = 240.0  # 4x the 25s scan interval; a live daemon beats every cycle.


def _resolve_targets(
    config_path: str | None = None,
    pid_suffix: str | None = None,
    port: int | None = None,
    ledger_db: str | None = None,
) -> tuple[Path, str, int, str, Path, Path, Path]:
    cfg_file = Path(config_path) if config_path else DEFAULT_CONFIG
    cfg_data = {}
    if cfg_file.exists():
        try:
            cfg_data = json.loads(cfg_file.read_text(encoding="utf-8"))
        except Exception:
            cfg_data = {}
    eff_suffix = (
        str(pid_suffix).strip()
        if pid_suffix
        else str(cfg_data.get("expected_account_login") or "184131385")
    )
    eff_port = (
        int(port)
        if port is not None
        else int(cfg_data.get("tradingview", {}).get("port", 8788))
    )
    eff_db = ledger_db or cfg_data.get("custom_state_db_path") or f"data/gold_trading_state_{eff_suffix}.db"
    suffix_str = f"_{eff_suffix}" if eff_suffix else ""
    pid_file = WORKSPACE_ROOT / "data" / f"autonomous_daemon{suffix_str}.pid"
    hb_file = WORKSPACE_ROOT / "data" / f"autonomous_daemon_heartbeat{suffix_str}.json"
    wd_log = WORKSPACE_ROOT / "logs" / f"daemon_watchdog{suffix_str}.log"
    return cfg_file, eff_suffix, eff_port, str(eff_db), pid_file, hb_file, wd_log


def log(msg: str, log_path: Path | None = None) -> None:
    target = log_path or (WORKSPACE_ROOT / "logs" / "daemon_watchdog.log")
    target.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    with target.open("a", encoding="utf-8") as fh:
        fh.write(f"{stamp} {msg}\n")


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import psutil

        return psutil.pid_exists(pid) and not psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except Exception:
        pass
    if sys.platform == "win32":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            timeout=20,
        ).stdout
        return str(pid) in out
    try:
        import os

        os.kill(pid, 0)
        return True
    except Exception:
        return False


def heartbeat_age_sec(heartbeat_file: Path) -> float | None:
    if not heartbeat_file.is_file():
        return None
    try:
        raw = heartbeat_file.read_text(encoding="utf-8", errors="replace")
        if not raw.strip() or "\x00" in raw:
            return None
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return None
        ts = datetime.fromisoformat(str(payload.get("last_heartbeat_utc")))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts).total_seconds()
    except Exception:
        return None


def current_pid(pid_file: Path) -> int:
    try:
        return int(pid_file.read_text(encoding="utf-8").strip())
    except Exception:
        return 0


def restart(
    config_path: str | Path | None = None,
    pid_suffix: str | None = None,
    port: int | None = None,
    ledger_db: str | None = None,
    log_path: Path | None = None,
) -> None:
    log("daemon is down or stale; launching via start_autonomous_daemon.py", log_path=log_path)
    try:
        cmd = [sys.executable, str(WORKSPACE_ROOT / "scripts" / "start_autonomous_daemon.py")]
        if config_path:
            cmd.extend(["--config", str(config_path)])
        if port is not None:
            cmd.extend(["--port", str(port)])
        if pid_suffix:
            cmd.extend(["--pid-suffix", str(pid_suffix)])
        if ledger_db:
            cmd.extend(["--ledger-db", str(ledger_db)])
        res = subprocess.run(
            cmd,
            cwd=str(WORKSPACE_ROOT),
            capture_output=True,
            text=True,
            timeout=120,
        )
        log(f"start script exit={res.returncode} out={res.stdout.strip()[:400]}", log_path=log_path)
    except Exception as exc:
        log(f"restart failed: {type(exc).__name__}: {exc}", log_path=log_path)


def main(
    config_path: str | None = None,
    pid_suffix: str | None = None,
    port: int | None = None,
    ledger_db: str | None = None,
) -> None:
    cfg_file, eff_suffix, eff_port, eff_db, pid_file, hb_file, wd_log = _resolve_targets(
        config_path=config_path,
        pid_suffix=pid_suffix,
        port=port,
        ledger_db=ledger_db,
    )
    log(
        f"watchdog started pid={__import__('os').getpid()} config={cfg_file} suffix={eff_suffix} port={eff_port} db={eff_db}",
        log_path=wd_log,
    )
    while True:
        pid = current_pid(pid_file)
        alive = pid_alive(pid)
        age = heartbeat_age_sec(hb_file)
        if not alive:
            log(f"pid {pid} is not running (heartbeat age={age})", log_path=wd_log)
            restart(cfg_file, pid_suffix=eff_suffix, port=eff_port, ledger_db=eff_db, log_path=wd_log)
        elif age is None or age > STALE_AFTER_SEC:
            log(f"pid {pid} alive but heartbeat stale (age={age})", log_path=wd_log)
            restart(cfg_file, pid_suffix=eff_suffix, port=eff_port, ledger_db=eff_db, log_path=wd_log)
        time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Autonomous daemon watchdog")
    parser.add_argument(
        "--config",
        "-c",
        default=str(DEFAULT_CONFIG),
        help="Path to config JSON (default: config/system_config.json)",
    )
    parser.add_argument("--pid-suffix", type=str, default=None, help="PID/Heartbeat suffix (e.g. 184131385)")
    parser.add_argument("--port", "-p", type=int, default=None, help="Daemon webhook/status port override")
    parser.add_argument("--ledger-db", type=str, default=None, help="SQLite ledger DB override")
    args = parser.parse_args()
    main(
        config_path=args.config,
        pid_suffix=args.pid_suffix,
        port=args.port,
        ledger_db=args.ledger_db,
    )
