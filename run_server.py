#!/usr/bin/env python3
"""Start the AGI Trading Terminal web app (stdlib only).

Works from any checkout/workspace copy: the repo root is derived from this
file's location, config is read from ``trading_web/config.json`` relative to
the package and runtime state/logs go to ``<repo>/data/trading_web``.

Examples:
    python run_server.py                          # 127.0.0.1:8788, PAPER default
    python run_server.py --port 8789 --source demo
    python run_server.py --open
    python run_server.py --no-scheduler
"""
from __future__ import annotations

import os
import sys


def _bootstrap() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    # Make stdout/stderr UTF-8 safe on Windows consoles.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    _bootstrap()
    from trading_web.server import main as server_main
    return server_main()


if __name__ == "__main__":
    raise SystemExit(main())
