#!/usr/bin/env python3
'''Orchestrator to launch and verify both Real (Cent) and Demo (Trial) Autonomous Gold Daemons concurrently.'''

import json
import sys
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from scripts.start_autonomous_daemon import start_detached_daemon


DAEMON_PROFILES = [
    {
        'name': 'real_cent',
        'config_path': WORKSPACE_ROOT / 'config' / 'system_config.json',
    },
    {
        'name': 'demo_trial',
        'config_path': WORKSPACE_ROOT / 'config' / 'trial_config.json',
    },
]


def start_all_daemons():
    results = {}
    for profile in DAEMON_PROFILES:
        cfg_path = profile['config_path']
        if not cfg_path.exists():
            results[profile['name']] = {'error': f'Config not found: {cfg_path}'}
            continue

        raw = json.loads(cfg_path.read_text(encoding='utf-8'))
        login = str(raw.get('expected_account_login', '')).strip()
        port = int(raw.get('tradingview', {}).get('port', 8788))
        ledger_db = str(WORKSPACE_ROOT / 'data' / f'gold_trading_state_{login}.db') if login else None

        status = start_detached_daemon(
            config_path=cfg_path,
            port=port,
            pid_suffix=login or profile['name'],
            ledger_db=ledger_db,
        )
        results[profile['name']] = {
            'account_login': login,
            'server': raw.get('expected_server'),
            'port': port,
            'config': str(cfg_path),
            'ledger_db': ledger_db,
            'daemon_status': status,
        }
    return results


if __name__ == '__main__':
    summary = start_all_daemons()
    print(json.dumps(summary, indent=2, default=str))
