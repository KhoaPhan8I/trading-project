"""Global offline test isolation for the Gold Trading System test suite."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from gold_trading_system.config import SystemConfig


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "live_mt5: opt-in marker allowing real MetaTrader5 import when GTS_ALLOW_REAL_MT5=1",
    )
    if os.environ.get("GTS_ALLOW_REAL_MT5") != "1":
        sys.modules["MetaTrader5"] = None  # type: ignore[assignment]


@pytest.fixture(autouse=True)
def isolate_offline_test_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Path:
    """Block live MetaTrader5 and isolate default workspace_root / cwd / GOLD_* env vars per test."""
    allow_live_mt5 = (
        os.environ.get("GTS_ALLOW_REAL_MT5") == "1"
        or request.node.get_closest_marker("live_mt5") is not None
    )
    if not allow_live_mt5:
        monkeypatch.setitem(sys.modules, "MetaTrader5", None)

    for key in [k for k in os.environ if k.startswith("GOLD_")]:
        monkeypatch.delenv(key, raising=False)

    # Prevent system proxy variables from hijacking local loopback test servers
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")

    iso_root = tmp_path / "isolated_workspace"
    (iso_root / "data").mkdir(parents=True, exist_ok=True)
    (iso_root / "logs").mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(iso_root)

    orig_init = SystemConfig.__init__

    def _isolated_system_config_init(self: SystemConfig, *args: Any, **kwargs: Any) -> None:
        orig_init(self, *args, **kwargs)
        if not args and "workspace_root" not in kwargs:
            self.workspace_root = str(iso_root)

    monkeypatch.setattr(SystemConfig, "__init__", _isolated_system_config_init)

    # Legacy tests (e.g., test_rejected_top_opportunity_falls_through_to_the_next_symbol and
    # test_pipeline_cycle_integrates_order_flow_and_debate) subclass MT5GoldBridge and override
    # get_account_snapshot() without overriding trailing_system_loss_times() / system_entry_pace(),
    # which previously fell through to live MT5. When MetaTrader5 is blocked, provide empty
    # history ONLY for such test-local mock subclasses that override get_account_snapshot.
    if not allow_live_mt5:
        from gold_trading_system.mt5_bridge import MT5GoldBridge

        orig_loss_times = MT5GoldBridge.trailing_system_loss_times
        orig_entry_pace = MT5GoldBridge.system_entry_pace

        def _offline_mock_loss_times(self: MT5GoldBridge, symbol: Any = None) -> Any:
            if (
                type(self) is not MT5GoldBridge
                and type(self).get_account_snapshot is not MT5GoldBridge.get_account_snapshot
                and getattr(self, "_mt5", None) is None
            ):
                return []
            return orig_loss_times(self, symbol=symbol)

        def _offline_mock_entry_pace(self: MT5GoldBridge, symbol: Any = None) -> Any:
            if (
                type(self) is not MT5GoldBridge
                and type(self).get_account_snapshot is not MT5GoldBridge.get_account_snapshot
                and getattr(self, "_mt5", None) is None
            ):
                return (0, None)
            return orig_entry_pace(self, symbol=symbol)

        monkeypatch.setattr(MT5GoldBridge, "trailing_system_loss_times", _offline_mock_loss_times)
        monkeypatch.setattr(MT5GoldBridge, "system_entry_pace", _offline_mock_entry_pace)

    return iso_root
