#!/usr/bin/env python3
'''Cleanly stop one or both Autonomous Gold Daemons (Real Cent and Demo Trial).'''

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from scripts.start_autonomous_daemon import _daemon_pids


def stop_daemons(pid_suffix=None):
    data_dir = WORKSPACE_ROOT / 'data'
    killed_pids = set()
    removed_pid_files = []

    if pid_suffix:
        pid_files = [data_dir / f'autonomous_daemon_{pid_suffix}.pid']
        running = _daemon_pids(filter_match=str(pid_suffix))
    else:
        pid_files = list(data_dir.glob('autonomous_daemon*.pid'))
        running = _daemon_pids()

    target_pids = set(running)
    for pf in pid_files:
        if pf.exists():
            try:
                val = int(pf.read_text(encoding='utf-8').strip())
                if val not in (0,):
                    target_pids.add(val)
            except Exception:
                pass

    for pid in target_pids:
        try:
            subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True, timeout=15)
            killed_pids.add(pid)
        except Exception:
            pass

    if killed_pids:
        time.sleep(1.5)

    for pf in pid_files:
        if pf.exists():
            try:
                pf.unlink(missing_ok=True)
                removed_pid_files.append(str(pf))
            except Exception:
                pass

    remaining = _daemon_pids(filter_match=str(pid_suffix)) if pid_suffix else _daemon_pids()
    return {
        'stopped_pids': sorted(killed_pids),
        'removed_pid_files': removed_pid_files,
        'remaining_daemon_pids': remaining,
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Stop running Autonomous Gold Daemons')
    parser.add_argument('--pid-suffix', type=str, default=None, help='Optional account login/suffix to stop only one daemon')
    args = parser.parse_args()

    res = stop_daemons(pid_suffix=args.pid_suffix)
    print(json.dumps(res, indent=2))
