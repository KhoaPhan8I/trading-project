"""4-layer 100% offline E2E test harness for `gold_trading_system` (`XAUUSDm` & `BTCUSDm`).

Layers:
1. Autouse R2 Isolation: `MetaTrader5=None`, `GOLD_*` env scrub, `chdir(tmp_path)`,
   `SystemConfig` default path redirection into `tmp_path`, outbound TCP port/host guard.
2. `StatefulFakeMT5`: Multi-symbol stateful broker simulator (NO `.sent` attribute).
3. `MockAIGateway`: Real HTTP `ThreadingHTTPServer` on `127.0.0.1:0` for Laya + FCC.
4. Synthetic MTF bundle & cache fixtures (`generate_mtf_bundle`, `write_offline_caches`).
"""
from __future__ import annotations

import functools
import http.server
import inspect
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
import pytest

from gold_trading_system.config import ExecutionMode, RiskGovernorConfig, SystemConfig
from gold_trading_system.fcc_agents import FCCAgentHub
from gold_trading_system.mt5_bridge import MT5GoldBridge
from gold_trading_system.pipeline import GoldTradingSystem
from tests.e2e.helpers import (
    MT5_TF_CODES,
    SyntheticMTFBundle,
    generate_mtf_bundle,
    write_offline_caches,
)

FORBIDDEN_LIVE_PORTS: Set[int] = {8082, 8090, 8788, 8789}


# ---------------------------------------------------------------------------
# Layer 1: Autouse R2 Offline & Live-Environment Isolation
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _e2e_r2_isolation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Enforce 100% offline R2 isolation across MT5, env, filesystem, and network."""
    # 1. Block real MetaTrader5 C-extension import
    monkeypatch.setitem(sys.modules, "MetaTrader5", None)

    # 2. Scrub all GOLD_* environment variables
    for key in list(os.environ.keys()):
        if key.upper().startswith("GOLD_"):
            monkeypatch.delenv(key, raising=False)

    # 3. Redirect CWD and SystemConfig default paths into tmp_path
    ws = tmp_path / "workspace"
    (ws / "data").mkdir(parents=True, exist_ok=True)
    (ws / "config").mkdir(parents=True, exist_ok=True)
    (ws / "logs").mkdir(parents=True, exist_ok=True)
    (ws / ".arena").mkdir(parents=True, exist_ok=True)
    npz_dir = tmp_path / "npz_cache"
    npz_dir.mkdir(parents=True, exist_ok=True)
    fake_term = tmp_path / "isolated_missing_terminal64.exe"
    fake_sandbox = tmp_path / "bt_sandbox"
    default_db = ws / "data" / "e2e_state.db"

    monkeypatch.chdir(ws)

    orig_init = SystemConfig.__init__
    field_names = list(SystemConfig.__dataclass_fields__.keys())

    @functools.wraps(orig_init)
    def _isolated_system_config_init(self: SystemConfig, *args: Any, **kwargs: Any) -> None:
        passed_names = set(kwargs.keys()) | set(field_names[: len(args)])
        if "workspace_root" not in passed_names:
            kwargs["workspace_root"] = str(ws)
        if "historical_npz_dir" not in passed_names:
            kwargs["historical_npz_dir"] = str(npz_dir)
        if "mt5_terminal_path" not in passed_names:
            kwargs["mt5_terminal_path"] = str(fake_term)
        if "mt5_sandbox_path" not in passed_names:
            kwargs["mt5_sandbox_path"] = str(fake_sandbox)
        if "custom_state_db_path" not in passed_names:
            kwargs["custom_state_db_path"] = str(default_db)
        orig_init(self, *args, **kwargs)
        # Ensure tests/conftest.py post-init override doesn't overwrite explicit tmp_path ws
        if "workspace_root" not in passed_names:
            self.workspace_root = str(ws)

    monkeypatch.setattr(SystemConfig, "__init__", _isolated_system_config_init)

    # Patch dataclass field defaults for any inspect-based callers
    fields_map = getattr(SystemConfig, "__dataclass_fields__", {})
    if "workspace_root" in fields_map:
        monkeypatch.setattr(fields_map["workspace_root"], "default_factory", lambda: str(ws))
    if "historical_npz_dir" in fields_map:
        monkeypatch.setattr(fields_map["historical_npz_dir"], "default", str(npz_dir))
    if "mt5_terminal_path" in fields_map:
        monkeypatch.setattr(fields_map["mt5_terminal_path"], "default", str(fake_term))
    if "custom_state_db_path" in fields_map:
        monkeypatch.setattr(fields_map["custom_state_db_path"], "default", str(default_db))

    # 4. Outbound network guard: forbid live ports {8082, 8090, 8788, 8789} & non-loopback hosts;
    # permit only ephemeral loopback ports registered in allowed_loopback_ports.
    allowed_loopback_ports: Set[int] = set()
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex
    orig_bind = socket.socket.bind
    orig_urlopen = urllib.request.urlopen

    def _is_loopback_host(host: Any) -> bool:
        return str(host).strip().lower() in ("127.0.0.1", "::1", "localhost")

    def _validate_target(sock: socket.socket, address: Any) -> None:
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            return
        if not isinstance(address, tuple) or len(address) < 2:
            return
        host, port = address[0], int(address[1])
        if port in FORBIDDEN_LIVE_PORTS:
            raise ConnectionRefusedError(f"E2E R2 isolation blocked forbidden live port {host}:{port}")
        if not _is_loopback_host(host):
            raise ConnectionRefusedError(f"E2E R2 isolation blocked outbound host {host}:{port}")
        if port not in allowed_loopback_ports:
            raise ConnectionRefusedError(
                f"E2E R2 isolation blocked unregistered loopback port {host}:{port}"
            )

    def _guarded_bind(self_sock: socket.socket, address: Any) -> Any:
        res = orig_bind(self_sock, address)
        try:
            if self_sock.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple) and len(address) >= 2:
                host = address[0]
                bound_port = int(self_sock.getsockname()[1])
                if _is_loopback_host(host) and bound_port not in FORBIDDEN_LIVE_PORTS and bound_port > 0:
                    allowed_loopback_ports.add(bound_port)
        except Exception:
            pass
        return res

    def _guarded_connect(self_sock: socket.socket, address: Any) -> Any:
        _validate_target(self_sock, address)
        return orig_connect(self_sock, address)

    def _guarded_connect_ex(self_sock: socket.socket, address: Any) -> Any:
        _validate_target(self_sock, address)
        return orig_connect_ex(self_sock, address)

    def _guarded_urlopen(url: Any, *args: Any, **kwargs: Any) -> Any:
        raw_url = url.full_url if hasattr(url, "full_url") else str(url)
        parsed = urllib.parse.urlparse(raw_url)
        host = parsed.hostname or ""
        port = parsed.port
        if port is None:
            port = 443 if parsed.scheme == "https" else 80
        if port in FORBIDDEN_LIVE_PORTS:
            raise ConnectionRefusedError(f"E2E R2 isolation blocked forbidden live URL {raw_url}")
        if not _is_loopback_host(host):
            raise ConnectionRefusedError(f"E2E R2 isolation blocked external URL {raw_url}")
        if port not in allowed_loopback_ports:
            raise ConnectionRefusedError(f"E2E R2 isolation blocked unregistered local URL {raw_url}")
        return orig_urlopen(url, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "bind", _guarded_bind)
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded_connect_ex)
    monkeypatch.setattr(urllib.request, "urlopen", _guarded_urlopen)

    yield {
        "workspace_root": ws,
        "npz_dir": npz_dir,
        "state_db_path": default_db,
        "allowed_loopback_ports": allowed_loopback_ports,
    }


@pytest.fixture
def e2e_workspace(tmp_path: Path) -> Dict[str, Path]:
    """Expose isolated workspace paths inside tmp_path."""
    ws = tmp_path / "workspace"
    return {
        "workspace_root": ws,
        "data_dir": ws / "data",
        "config_dir": ws / "config",
        "logs_dir": ws / "logs",
        "npz_dir": tmp_path / "npz_cache",
        "state_db_path": ws / "data" / "e2e_state.db",
        "research_gate_path": ws / "data" / "research_gate.json",
        "bayesian_weights_path": ws / "data" / "bayesian_weights.json",
        "trade_memory_path": ws / "data" / "trade_memory.json",
        "incubator_db_path": ws / "data" / "incubator.sqlite",
    }


@pytest.fixture
def get_free_port(_e2e_r2_isolation: Dict[str, Any]):
    """Allocate an ephemeral loopback port and register it with the R2 socket guard."""
    allowed = _e2e_r2_isolation["allowed_loopback_ports"]

    def _alloc() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = int(s.getsockname()[1])
        allowed.add(port)
        return port

    return _alloc


# ---------------------------------------------------------------------------
# Layer 2: Stateful Multi-Symbol Fake MT5 (NO `.sent` attribute)
# ---------------------------------------------------------------------------


class StatefulFakeMT5:
    """In-memory multi-symbol MT5 simulator supporting full order/position/deal lifecycle.

    Deliberately omits `.sent` so `MT5GoldBridge.is_market_open()` executes full checks.
    """

    # Timeframes
    TIMEFRAME_M1 = 1
    TIMEFRAME_M5 = 5
    TIMEFRAME_M15 = 15
    TIMEFRAME_M30 = 30
    TIMEFRAME_H1 = 16385
    TIMEFRAME_H4 = 16388
    TIMEFRAME_D1 = 16408

    # Trade actions
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_PENDING = 5
    TRADE_ACTION_SLTP = 6
    TRADE_ACTION_MODIFY = 7
    TRADE_ACTION_REMOVE = 8

    # Order types
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TYPE_BUY_LIMIT = 2
    ORDER_TYPE_SELL_LIMIT = 3
    ORDER_TYPE_BUY_STOP = 4
    ORDER_TYPE_SELL_STOP = 5
    ORDER_TYPE_BUY_STOP_LIMIT = 6
    ORDER_TYPE_SELL_STOP_LIMIT = 7

    # Filling & time
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2
    ORDER_TIME_GTC = 0
    ORDER_TIME_DAY = 1
    ORDER_TIME_SPECIFIED = 2

    # Retcodes
    TRADE_RETCODE_REQUOTE = 10004
    TRADE_RETCODE_REJECT = 10006
    TRADE_RETCODE_PLACED = 10008
    TRADE_RETCODE_DONE = 10009
    TRADE_RETCODE_INVALID_VOLUME = 10014
    TRADE_RETCODE_INVALID_PRICE = 10015
    TRADE_RETCODE_INVALID_STOPS = 10016
    TRADE_RETCODE_MARKET_CLOSED = 10018
    TRADE_RETCODE_NO_MONEY = 10019
    TRADE_RETCODE_PRICE_CHANGED = 10020
    TRADE_RETCODE_PRICE_OFF = 10021
    TRADE_RETCODE_NO_CHANGES = 10025
    TRADE_RETCODE_TRADE_DISABLED = 10027
    TRADE_RETCODE_FROZEN = 10029
    TRADE_RETCODE_INVALID_FILL = 10030

    # Deals & modes
    DEAL_ENTRY_IN = 0
    DEAL_ENTRY_OUT = 1
    DEAL_ENTRY_INOUT = 2
    DEAL_TYPE_BUY = 0
    DEAL_TYPE_SELL = 1
    DEAL_TYPE_BALANCE = 2
    SYMBOL_TRADE_MODE_DISABLED = 0
    SYMBOL_TRADE_MODE_FULL = 4
    ACCOUNT_TRADE_MODE_DEMO = 0
    ACCOUNT_TRADE_MODE_CONTEST = 1
    ACCOUNT_TRADE_MODE_REAL = 2

    def __init__(self, login: int = 434464878, server: str = "Exness-MT5Trial7", currency: str = "USD") -> None:
        self._lock = threading.RLock()
        self.fail_initialize: bool = False
        self.allow_login_switch: bool = True
        self.terminal_down: bool = False
        self.account_down: bool = False
        self.simulate_api_none: bool = False
        self.simulate_deals_none: bool = False
        self.account = SimpleNamespace(
            login=int(login),
            server=str(server),
            currency=str(currency),
            balance=10000.0,
            equity=10000.0,
            margin=0.0,
            margin_free=10000.0,
            leverage=200,
            trade_allowed=True,
            trade_mode=0,  # Demo by default
        )
        self.terminal = SimpleNamespace(trade_allowed=True, connected=True)
        now_ts = int(datetime.now(timezone.utc).timestamp())

        self.symbols: Dict[str, SimpleNamespace] = {
            "XAUUSDm": SimpleNamespace(
                name="XAUUSDm",
                visible=True,
                trade_mode=4,
                digits=3,
                point=0.001,
                bid=4150.0,
                ask=4150.24,
                volume_min=0.01,
                volume_max=200.0,
                volume_step=0.01,
                trade_contract_size=100.0,
                trade_tick_value=0.0,
                filling_mode=7,  # FOK|IOC|RETURN bitmask
                swap_long=-516.5,
                swap_short=0.0,
                swap_rollover3days=2,
                trade_stops_level=200,
                trade_freeze_level=100,
            ),
            "BTCUSDm": SimpleNamespace(
                name="BTCUSDm",
                visible=True,
                trade_mode=4,
                digits=2,
                point=0.01,
                bid=85000.0,
                ask=85011.50,
                volume_min=0.01,
                volume_max=200.0,
                volume_step=0.01,
                trade_contract_size=1.0,
                trade_tick_value=0.0,
                filling_mode=7,
                swap_long=-20.0,
                swap_short=-20.0,
                swap_rollover3days=2,
                trade_stops_level=2500,
                trade_freeze_level=1000,
            ),
            "XAUUSDc": SimpleNamespace(
                name="XAUUSDc",
                visible=True,
                trade_mode=4,
                digits=3,
                point=0.001,
                bid=4150.0,
                ask=4150.24,
                volume_min=0.01,
                volume_max=200.0,
                volume_step=0.01,
                trade_contract_size=1.0,
                trade_tick_value=0.0,
                filling_mode=7,
                swap_long=-516.5,
                swap_short=0.0,
                swap_rollover3days=2,
                trade_stops_level=200,
                trade_freeze_level=100,
            ),
            "BTCUSDc": SimpleNamespace(
                name="BTCUSDc",
                visible=True,
                trade_mode=4,
                digits=2,
                point=0.01,
                bid=85000.0,
                ask=85011.50,
                volume_min=0.01,
                volume_max=100.0,
                volume_step=0.01,
                trade_contract_size=0.01,
                trade_tick_value=0.0,
                filling_mode=7,
                swap_long=-20.0,
                swap_short=-20.0,
                swap_rollover3days=2,
                trade_stops_level=2500,
                trade_freeze_level=1000,
            ),
        }
        self._value_per_dollar_per_lot: Dict[str, float] = {
            "XAUUSDm": 100.0,
            "XAUUSDc": 100.0,
            "BTCUSDm": 1.0,
            "BTCUSDc": 1.0,
        }
        self.ticks: Dict[str, SimpleNamespace] = {
            sym: SimpleNamespace(bid=info.bid, ask=info.ask, last=info.bid, time=now_ts)
            for sym, info in self.symbols.items()
        }
        self.rates: Dict[Tuple[str, int], np.ndarray] = {}
        self._positions: List[SimpleNamespace] = []
        self._orders: List[SimpleNamespace] = []
        self._deals: List[SimpleNamespace] = []
        self.sent_requests: List[Dict[str, Any]] = []
        self.retcode_queue: List[Optional[int]] = []
        self.allowed_fill_modes: Dict[str, Set[int]] = {
            sym: {0, 1, 2} for sym in self.symbols
        }
        self._next_ticket: int = 100001
        self._last_error: Tuple[int, str] = (1, "Success")

    def _alloc_ticket(self) -> int:
        t = self._next_ticket
        self._next_ticket += 1
        return t

    def set_allowed_fill_modes(self, symbol: str, modes: Set[int]) -> None:
        self.allowed_fill_modes[symbol] = set(modes)
        if symbol in self.symbols:
            mask = 0
            if 0 in modes:
                mask |= 1
            if 1 in modes:
                mask |= 2
            if 2 in modes:
                mask |= 4
            self.symbols[symbol].filling_mode = mask

    def inject_retcode(self, retcode: Optional[int]) -> None:
        self.retcode_queue.append(retcode)

    def load_bundle(self, bundle: SyntheticMTFBundle, tick_time_epoch: Optional[int] = None) -> None:
        with self._lock:
            for tf_code, arr in bundle.rates_by_tf.items():
                self.rates[(bundle.symbol, tf_code)] = arr
            t_epoch = int(tick_time_epoch if tick_time_epoch is not None else datetime.now(timezone.utc).timestamp())
            self.ticks[bundle.symbol] = SimpleNamespace(
                bid=bundle.quote.bid,
                ask=bundle.quote.ask,
                last=bundle.quote.bid,
                time=t_epoch,
            )
            if bundle.symbol in self.symbols:
                self.symbols[bundle.symbol].bid = bundle.quote.bid
                self.symbols[bundle.symbol].ask = bundle.quote.ask

    # --- MT5 API Methods ---

    def initialize(self, *args: Any, **kwargs: Any) -> bool:
        return not self.fail_initialize

    def shutdown(self) -> bool:
        return True

    def login(self, login_id: int, password: Optional[str] = None, server: Optional[str] = None) -> bool:
        if not self.allow_login_switch:
            return False
        self.account.login = int(login_id)
        if server:
            self.account.server = str(server)
        return True

    def last_error(self) -> Tuple[int, str]:
        return self._last_error

    def terminal_info(self) -> Optional[SimpleNamespace]:
        return None if self.terminal_down else self.terminal

    def account_info(self) -> Optional[SimpleNamespace]:
        return None if self.account_down else self.account

    def symbols_get(self) -> List[SimpleNamespace]:
        return list(self.symbols.values())

    def symbol_select(self, symbol: str, enable: bool = True) -> bool:
        if symbol in self.symbols:
            self.symbols[symbol].visible = bool(enable)
            return True
        return False

    def symbol_info(self, symbol: str) -> Optional[SimpleNamespace]:
        return self.symbols.get(symbol)

    def symbol_info_tick(self, symbol: str) -> Optional[SimpleNamespace]:
        return self.ticks.get(symbol)

    def copy_rates_from_pos(
        self, symbol: str, timeframe: int, start_pos: int, count: int
    ) -> Optional[np.ndarray]:
        arr = self.rates.get((symbol, int(timeframe)))
        if arr is None or len(arr) == 0:
            return None
        if start_pos == 0:
            return arr[-int(count) :]
        end = len(arr) - int(start_pos)
        start = max(0, end - int(count))
        return arr[start:end]

    def positions_get(
        self, symbol: Optional[str] = None, ticket: Optional[int] = None
    ) -> Optional[Tuple[SimpleNamespace, ...]]:
        if self.simulate_api_none:
            return None
        with self._lock:
            out = list(self._positions)
            if symbol is not None:
                out = [p for p in out if p.symbol == symbol]
            if ticket is not None:
                out = [p for p in out if int(p.ticket) == int(ticket)]
            return tuple(out)

    def orders_get(
        self, symbol: Optional[str] = None, ticket: Optional[int] = None
    ) -> Optional[Tuple[SimpleNamespace, ...]]:
        if self.simulate_api_none:
            return None
        with self._lock:
            out = list(self._orders)
            if symbol is not None:
                out = [o for o in out if o.symbol == symbol]
            if ticket is not None:
                out = [o for o in out if int(o.ticket) == int(ticket)]
            return tuple(out)

    def history_deals_get(
        self, date_from: Any, date_to: Any, **kwargs: Any
    ) -> Optional[Tuple[SimpleNamespace, ...]]:
        if self.simulate_api_none or self.simulate_deals_none:
            return None
        from_ts = int(date_from.timestamp()) if hasattr(date_from, "timestamp") else int(date_from)
        to_ts = int(date_to.timestamp()) if hasattr(date_to, "timestamp") else int(date_to)
        with self._lock:
            return tuple(d for d in self._deals if from_ts <= int(d.time) <= to_ts)

    def order_calc_margin(
        self, action: int, symbol: str, volume: float, price: float
    ) -> Optional[float]:
        info = self.symbols.get(symbol)
        if info is None or volume <= 0 or price <= 0:
            return None
        lev = max(float(getattr(self.account, "leverage", 200) or 200), 1.0)
        return round((float(volume) * float(info.trade_contract_size) * float(price)) / lev, 4)

    def order_calc_profit(
        self, action: int, symbol: str, volume: float, price_open: float, price_close: float
    ) -> Optional[float]:
        val = self._value_per_dollar_per_lot.get(symbol, 100.0)
        delta = (
            (float(price_close) - float(price_open))
            if int(action) == 0
            else (float(price_open) - float(price_close))
        )
        return round(float(volume) * val * delta, 4)

    def _recompute_account(self) -> None:
        floating = 0.0
        used_margin = 0.0
        for p in self._positions:
            tick = self.ticks.get(p.symbol)
            if tick is not None:
                cur_px = float(tick.bid if int(p.type) == 0 else tick.ask)
                p.price_current = cur_px
                prof = self.order_calc_profit(int(p.type), p.symbol, p.volume, p.price_open, cur_px) or 0.0
                p.profit = float(prof)
            floating += float(p.profit) + float(getattr(p, "swap", 0.0))
            m = self.order_calc_margin(int(p.type), p.symbol, p.volume, p.price_open) or 0.0
            used_margin += float(m)
        self.account.margin = round(used_margin, 2)
        self.account.equity = round(float(self.account.balance) + floating, 2)
        self.account.margin_free = round(max(0.0, self.account.equity - used_margin), 2)

    def _check_stops_level(
        self, info: SimpleNamespace, tick: SimpleNamespace, is_buy: bool, ref_price: float, sl: float, tp: float
    ) -> bool:
        min_dist = float(getattr(info, "trade_stops_level", 0) or 0) * float(info.point)
        if min_dist <= 0.0:
            return True
        if sl > 0.0:
            if is_buy and (ref_price - sl) < min_dist - 1e-9:
                return False
            if (not is_buy) and (sl - ref_price) < min_dist - 1e-9:
                return False
        if tp > 0.0:
            if is_buy and (tp - ref_price) < min_dist - 1e-9:
                return False
            if (not is_buy) and (ref_price - tp) < min_dist - 1e-9:
                return False
        return True

    def order_send(self, req: Dict[str, Any]) -> Optional[SimpleNamespace]:
        with self._lock:
            self.sent_requests.append(dict(req))

            if self.retcode_queue:
                rc = self.retcode_queue.pop(0)
                if rc is None:
                    self._last_error = (-10001, "Simulated order_send None")
                    return None
                return SimpleNamespace(
                    retcode=int(rc),
                    comment=f"INJECTED_{rc}",
                    order=0,
                    deal=0,
                    volume=0.0,
                    price=0.0,
                )

            if not self.terminal.trade_allowed or not self.account.trade_allowed:
                return SimpleNamespace(retcode=self.TRADE_RETCODE_TRADE_DISABLED, comment="AutoTrading disabled", order=0, deal=0, volume=0.0, price=0.0)

            action = int(req.get("action", 0))
            sym = str(req.get("symbol", ""))

            # --- TRADE_ACTION_DEAL ---
            if action == self.TRADE_ACTION_DEAL:
                info = self.symbols.get(sym)
                tick = self.ticks.get(sym)
                if info is None or tick is None:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_REJECT, comment="Unknown symbol", order=0, deal=0, volume=0.0, price=0.0)
                if int(getattr(info, "trade_mode", 0)) == 0:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_MARKET_CLOSED, comment="Market closed", order=0, deal=0, volume=0.0, price=0.0)

                fill_mode = int(req.get("type_filling", 0))
                if fill_mode not in self.allowed_fill_modes.get(sym, {0, 1, 2}):
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_INVALID_FILL, comment="Unsupported filling mode", order=0, deal=0, volume=0.0, price=0.0)

                vol = float(req.get("volume", 0.0))
                if vol < info.volume_min - 1e-9 or vol > info.volume_max + 1e-9:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_INVALID_VOLUME, comment="Invalid volume", order=0, deal=0, volume=0.0, price=0.0)

                now_ts = int(getattr(tick, "time", 0) or datetime.now(timezone.utc).timestamp())

                # Close or partial-close existing position
                if "position" in req:
                    pos_ticket = int(req["position"])
                    pos = next((p for p in self._positions if int(p.ticket) == pos_ticket), None)
                    if pos is None:
                        return SimpleNamespace(retcode=self.TRADE_RETCODE_REJECT, comment="Position not found", order=0, deal=0, volume=0.0, price=0.0)
                    if vol > pos.volume + 1e-9:
                        return SimpleNamespace(retcode=self.TRADE_RETCODE_INVALID_VOLUME, comment="Close volume > position volume", order=0, deal=0, volume=0.0, price=0.0)
                    is_pos_buy = int(pos.type) == 0
                    exec_px = round(float(tick.bid if is_pos_buy else tick.ask), info.digits)
                    profit = float(self.order_calc_profit(int(pos.type), pos.symbol, vol, pos.price_open, exec_px) or 0.0)
                    order_t = self._alloc_ticket()
                    deal_t = self._alloc_ticket()
                    self._deals.append(
                        SimpleNamespace(
                            ticket=deal_t,
                            order=order_t,
                            position_id=pos_ticket,
                            symbol=pos.symbol,
                            type=int(req.get("type", 1 if is_pos_buy else 0)),
                            entry=self.DEAL_ENTRY_OUT,
                            volume=vol,
                            price=exec_px,
                            profit=profit,
                            swap=0.0,
                            commission=0.0,
                            fee=0.0,
                            magic=int(pos.magic),
                            time=now_ts,
                            comment=str(req.get("comment", "")),
                        )
                    )
                    self.account.balance = round(float(self.account.balance) + profit, 2)
                    rem = round(pos.volume - vol, 4)
                    if rem <= 1e-9:
                        self._positions.remove(pos)
                    else:
                        pos.volume = rem
                    self._recompute_account()
                    return SimpleNamespace(
                        retcode=self.TRADE_RETCODE_DONE,
                        comment="Done",
                        order=order_t,
                        deal=deal_t,
                        volume=vol,
                        price=exec_px,
                    )

                # New market entry
                o_type = int(req.get("type", 0))
                is_buy = o_type == self.ORDER_TYPE_BUY
                exec_px = round(float(tick.ask if is_buy else tick.bid), info.digits)
                sl = round(float(req.get("sl", 0.0) or 0.0), info.digits)
                tp = round(float(req.get("tp", 0.0) or 0.0), info.digits)
                if not self._check_stops_level(info, tick, is_buy, exec_px, sl, tp):
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_INVALID_STOPS, comment="Invalid stops level", order=0, deal=0, volume=0.0, price=0.0)

                req_margin = float(self.order_calc_margin(o_type, sym, vol, exec_px) or 0.0)
                if req_margin > self.account.margin_free + 1e-6:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_NO_MONEY, comment="Not enough money", order=0, deal=0, volume=0.0, price=0.0)

                pos_t = self._alloc_ticket()
                deal_t = self._alloc_ticket()
                self._positions.append(
                    SimpleNamespace(
                        ticket=pos_t,
                        symbol=sym,
                        type=o_type,
                        volume=vol,
                        price_open=exec_px,
                        price_current=exec_px,
                        sl=sl,
                        tp=tp,
                        profit=0.0,
                        swap=0.0,
                        magic=int(req.get("magic", 0)),
                        comment=str(req.get("comment", "")),
                        time=now_ts,
                    )
                )
                self._deals.append(
                    SimpleNamespace(
                        ticket=deal_t,
                        order=pos_t,
                        position_id=pos_t,
                        symbol=sym,
                        type=o_type,
                        entry=self.DEAL_ENTRY_IN,
                        volume=vol,
                        price=exec_px,
                        profit=0.0,
                        swap=0.0,
                        commission=0.0,
                        fee=0.0,
                        magic=int(req.get("magic", 0)),
                        time=now_ts,
                        comment=str(req.get("comment", "")),
                    )
                )
                self._recompute_account()
                return SimpleNamespace(
                    retcode=self.TRADE_RETCODE_DONE,
                    comment="Done",
                    order=pos_t,
                    deal=deal_t,
                    volume=vol,
                    price=exec_px,
                )

            # --- TRADE_ACTION_PENDING ---
            if action == self.TRADE_ACTION_PENDING:
                info = self.symbols.get(sym)
                tick = self.ticks.get(sym)
                if info is None or tick is None:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_REJECT, comment="Unknown symbol", order=0, deal=0, volume=0.0, price=0.0)
                fill_mode = int(req.get("type_filling", 0))
                if fill_mode not in self.allowed_fill_modes.get(sym, {0, 1, 2}):
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_INVALID_FILL, comment="Unsupported filling mode", order=0, deal=0, volume=0.0, price=0.0)

                vol = float(req.get("volume", 0.0))
                if vol < info.volume_min - 1e-9 or vol > info.volume_max + 1e-9:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_INVALID_VOLUME, comment="Invalid volume", order=0, deal=0, volume=0.0, price=0.0)

                o_type = int(req.get("type", 2))
                is_buy = o_type in (self.ORDER_TYPE_BUY_LIMIT, self.ORDER_TYPE_BUY_STOP, self.ORDER_TYPE_BUY_STOP_LIMIT)
                px = round(float(req.get("price", 0.0)), info.digits)
                sl = round(float(req.get("sl", 0.0) or 0.0), info.digits)
                tp = round(float(req.get("tp", 0.0) or 0.0), info.digits)
                if not self._check_stops_level(info, tick, is_buy, px, sl, tp):
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_INVALID_STOPS, comment="Invalid stops on pending", order=0, deal=0, volume=0.0, price=0.0)

                now_ts = int(getattr(tick, "time", 0) or datetime.now(timezone.utc).timestamp())
                ord_t = self._alloc_ticket()
                self._orders.append(
                    SimpleNamespace(
                        ticket=ord_t,
                        symbol=sym,
                        type=o_type,
                        volume_initial=vol,
                        volume_current=vol,
                        price_open=px,
                        sl=sl,
                        tp=tp,
                        magic=int(req.get("magic", 0)),
                        comment=str(req.get("comment", "")),
                        time_setup=now_ts,
                        time_expiration=int(req.get("expiration", 0) or 0),
                    )
                )
                return SimpleNamespace(
                    retcode=self.TRADE_RETCODE_PLACED,
                    comment="Placed",
                    order=ord_t,
                    deal=0,
                    volume=vol,
                    price=px,
                )

            # --- TRADE_ACTION_SLTP ---
            if action == self.TRADE_ACTION_SLTP:
                pos_ticket = int(req.get("position", 0))
                pos = next((p for p in self._positions if int(p.ticket) == pos_ticket), None)
                if pos is None:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_REJECT, comment="Position not found", order=0, deal=0, volume=0.0, price=0.0)
                info = self.symbols.get(pos.symbol)
                tick = self.ticks.get(pos.symbol)
                if info is None or tick is None:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_REJECT, comment="Symbol unavailable", order=0, deal=0, volume=0.0, price=0.0)
                is_buy = int(pos.type) == 0
                ref_px = float(tick.bid if is_buy else tick.ask)
                new_sl = round(float(req.get("sl", 0.0) or 0.0), info.digits)
                new_tp = round(float(req.get("tp", 0.0) or 0.0), info.digits)

                freeze_dist = float(getattr(info, "trade_freeze_level", 0) or 0) * float(info.point)
                if freeze_dist > 0:
                    if new_sl > 0 and abs(ref_px - new_sl) < freeze_dist - 1e-9:
                        return SimpleNamespace(retcode=self.TRADE_RETCODE_FROZEN, comment="Frozen level", order=0, deal=0, volume=0.0, price=0.0)
                    if new_tp > 0 and abs(new_tp - ref_px) < freeze_dist - 1e-9:
                        return SimpleNamespace(retcode=self.TRADE_RETCODE_FROZEN, comment="Frozen level", order=0, deal=0, volume=0.0, price=0.0)

                if not self._check_stops_level(info, tick, is_buy, ref_px, new_sl, new_tp):
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_INVALID_STOPS, comment="Invalid stops level", order=0, deal=0, volume=0.0, price=0.0)

                if abs(new_sl - pos.sl) < 1e-9 and abs(new_tp - pos.tp) < 1e-9:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_NO_CHANGES, comment="No changes", order=0, deal=0, volume=0.0, price=0.0)

                pos.sl = new_sl
                pos.tp = new_tp
                return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, comment="Modified", order=pos_ticket, deal=0, volume=pos.volume, price=ref_px)

            # --- TRADE_ACTION_MODIFY ---
            if action == self.TRADE_ACTION_MODIFY:
                ord_ticket = int(req.get("order", 0))
                ord_obj = next((o for o in self._orders if int(o.ticket) == ord_ticket), None)
                if ord_obj is None:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_REJECT, comment="Order not found", order=0, deal=0, volume=0.0, price=0.0)
                info = self.symbols.get(ord_obj.symbol)
                digits = info.digits if info else 3
                ord_obj.price_open = round(float(req.get("price", ord_obj.price_open)), digits)
                ord_obj.sl = round(float(req.get("sl", ord_obj.sl) or 0.0), digits)
                ord_obj.tp = round(float(req.get("tp", ord_obj.tp) or 0.0), digits)
                return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, comment="Order modified", order=ord_ticket, deal=0, volume=ord_obj.volume_current, price=ord_obj.price_open)

            # --- TRADE_ACTION_REMOVE ---
            if action == self.TRADE_ACTION_REMOVE:
                ord_ticket = int(req.get("order", 0))
                ord_obj = next((o for o in self._orders if int(o.ticket) == ord_ticket), None)
                if ord_obj is None:
                    return SimpleNamespace(retcode=self.TRADE_RETCODE_REJECT, comment="Order not found", order=0, deal=0, volume=0.0, price=0.0)
                self._orders.remove(ord_obj)
                return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, comment="Order removed", order=ord_ticket, deal=0, volume=0.0, price=0.0)

            return SimpleNamespace(retcode=self.TRADE_RETCODE_REJECT, comment="Unsupported action", order=0, deal=0, volume=0.0, price=0.0)

    def advance_tick(
        self,
        symbol: str,
        bid: float,
        ask: Optional[float] = None,
        ts: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Advance simulated quote, fill triggered pending orders, and settle SL/TP exits."""
        events: List[Dict[str, Any]] = []
        with self._lock:
            info = self.symbols.get(symbol)
            if info is None:
                return events
            if ask is None:
                prev_tick = self.ticks.get(symbol)
                prev_spread = (prev_tick.ask - prev_tick.bid) if prev_tick else (200 * info.point)
                ask = round(float(bid) + prev_spread, info.digits)
            bid_r = round(float(bid), info.digits)
            ask_r = round(float(ask), info.digits)
            now_ts = int(ts if ts is not None else datetime.now(timezone.utc).timestamp())

            self.ticks[symbol] = SimpleNamespace(bid=bid_r, ask=ask_r, last=bid_r, time=now_ts)
            info.bid = bid_r
            info.ask = ask_r

            # 1. Check pending order triggers
            remaining_orders: List[SimpleNamespace] = []
            for o in self._orders:
                if o.symbol != symbol:
                    remaining_orders.append(o)
                    continue
                triggered = False
                is_buy = o.type in (self.ORDER_TYPE_BUY_LIMIT, self.ORDER_TYPE_BUY_STOP)
                if o.type == self.ORDER_TYPE_BUY_LIMIT and ask_r <= o.price_open:
                    triggered = True
                elif o.type == self.ORDER_TYPE_BUY_STOP and ask_r >= o.price_open:
                    triggered = True
                elif o.type == self.ORDER_TYPE_SELL_LIMIT and bid_r >= o.price_open:
                    triggered = True
                elif o.type == self.ORDER_TYPE_SELL_STOP and bid_r <= o.price_open:
                    triggered = True

                if triggered:
                    pos_t = self._alloc_ticket()
                    deal_t = self._alloc_ticket()
                    fill_px = o.price_open
                    p_type = self.ORDER_TYPE_BUY if is_buy else self.ORDER_TYPE_SELL
                    self._positions.append(
                        SimpleNamespace(
                            ticket=pos_t,
                            symbol=symbol,
                            type=p_type,
                            volume=o.volume_current,
                            price_open=fill_px,
                            price_current=bid_r if is_buy else ask_r,
                            sl=o.sl,
                            tp=o.tp,
                            profit=0.0,
                            swap=0.0,
                            magic=o.magic,
                            comment=o.comment,
                            time=now_ts,
                        )
                    )
                    self._deals.append(
                        SimpleNamespace(
                            ticket=deal_t,
                            order=o.ticket,
                            position_id=pos_t,
                            symbol=symbol,
                            type=p_type,
                            entry=self.DEAL_ENTRY_IN,
                            volume=o.volume_current,
                            price=fill_px,
                            profit=0.0,
                            swap=0.0,
                            commission=0.0,
                            fee=0.0,
                            magic=o.magic,
                            time=now_ts,
                            comment=o.comment,
                        )
                    )
                    events.append({"event": "PENDING_FILLED", "order_ticket": o.ticket, "position_ticket": pos_t, "price": fill_px})
                else:
                    remaining_orders.append(o)
            self._orders = remaining_orders

            # 2. Check SL/TP hits on open positions
            remaining_pos: List[SimpleNamespace] = []
            for p in self._positions:
                if p.symbol != symbol:
                    remaining_pos.append(p)
                    continue
                is_buy = int(p.type) == 0
                exit_px: Optional[float] = None
                exit_reason = ""
                if is_buy:
                    if p.sl > 0 and bid_r <= p.sl:
                        exit_px = p.sl
                        exit_reason = "SL"
                    elif p.tp > 0 and bid_r >= p.tp:
                        exit_px = p.tp
                        exit_reason = "TP"
                else:
                    if p.sl > 0 and ask_r >= p.sl:
                        exit_px = p.sl
                        exit_reason = "SL"
                    elif p.tp > 0 and ask_r <= p.tp:
                        exit_px = p.tp
                        exit_reason = "TP"

                if exit_px is not None:
                    profit = float(self.order_calc_profit(int(p.type), symbol, p.volume, p.price_open, exit_px) or 0.0)
                    deal_t = self._alloc_ticket()
                    ord_t = self._alloc_ticket()
                    self._deals.append(
                        SimpleNamespace(
                            ticket=deal_t,
                            order=ord_t,
                            position_id=p.ticket,
                            symbol=symbol,
                            type=self.DEAL_TYPE_SELL if is_buy else self.DEAL_TYPE_BUY,
                            entry=self.DEAL_ENTRY_OUT,
                            volume=p.volume,
                            price=exit_px,
                            profit=profit,
                            swap=0.0,
                            commission=0.0,
                            fee=0.0,
                            magic=p.magic,
                            time=now_ts,
                            comment=f"GTS:{exit_reason}",
                        )
                    )
                    self.account.balance = round(float(self.account.balance) + profit, 2)
                    events.append({"event": f"CLOSED_{exit_reason}", "position_ticket": p.ticket, "deal_ticket": deal_t, "price": exit_px, "profit": profit})
                else:
                    remaining_pos.append(p)
            self._positions = remaining_pos
            self._recompute_account()

        return events


# ---------------------------------------------------------------------------
# Layer 3: Real-HTTP MockAIGateway (Laya System-1 + FCC System-2)
# ---------------------------------------------------------------------------


class MockAIGateway:
    """Real HTTP ThreadingHTTPServer on 127.0.0.1:0 mocking Laya & FCC endpoints."""

    def __init__(self, allowed_ports: Set[int], api_key: str = "e2e-test-key") -> None:
        self.allowed_ports = allowed_ports
        self.api_key = api_key
        self.laya_requests: List[Dict[str, Any]] = []
        self.fcc_requests: List[Dict[str, Any]] = []
        self.laya_mode: str = "high_conviction"  # high_conviction | marginal | reject_trap | http_500
        self.laya_regime: str = "trending_up"
        self.fcc_mode: str = "confirm"  # confirm | caution | veto | hallucinated_price | negated_confirm_prose | malformed_json | debate_low_conviction | debate_suggested_lot
        self.suggested_lot_override: Optional[float] = None
        self.latency_sec: float = 0.0
        self.available_models: List[str] = [
            "anthropic/antigravity/gemini-3.8-flash-medium",
            "anthropic/kilo/nvidia/nemotron-3.5-lightning:free",
        ]
        self.model_behaviors: Dict[str, str] = {}

        gateway = self

        class _LayaHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, code: int, payload: Dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/health":
                    self._send(200, {"status": "healthy"})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
                body = json.loads(raw)
                gateway.laya_requests.append({"path": self.path, "body": body})
                if gateway.latency_sec > 0:
                    time.sleep(gateway.latency_sec)
                if gateway.laya_mode == "http_500":
                    self._send(500, {"error": "simulated Laya 500"})
                    return
                if gateway.laya_mode == "reject_trap":
                    qual = {"choice": "reject_trap", "confidence": 0.91}
                elif gateway.laya_mode == "marginal":
                    qual = {"choice": "marginal", "confidence": 0.61}
                else:
                    qual = {"choice": "high_conviction", "confidence": 0.86}
                self._send(
                    200,
                    {
                        "answers": {
                            "regime": {
                                "choice": gateway.laya_regime,
                                "confidence": 0.84,
                                "probabilities": {gateway.laya_regime: 0.84, "ranging": 0.16},
                            },
                            "setup_quality": qual,
                        },
                        "routing": {"backend": "mock_laya_http"},
                    },
                )

        class _FCCHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, code: int, payload: Dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/health":
                    self._send(200, {"status": "healthy"})
                elif self.path == "/v1/models":
                    self._send(200, {"data": [{"id": m} for m in gateway.available_models]})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                if self.path != "/v1/messages":
                    self._send(404, {"error": "not found"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
                body = json.loads(raw)
                model_id = str(body.get("model", ""))
                messages = body.get("messages", [])
                prompt = str(messages[0].get("content", "")) if messages else ""
                is_debate = "BULL RESEARCHER" in prompt
                gateway.fcc_requests.append(
                    {
                        "model": model_id,
                        "prompt": prompt,
                        "is_debate": is_debate,
                        "headers": dict(self.headers),
                    }
                )
                if gateway.latency_sec > 0:
                    time.sleep(gateway.latency_sec)

                behavior = gateway.model_behaviors.get(model_id, gateway.fcc_mode)
                if behavior == "http_429":
                    self._send(429, {"error": "rate limit"})
                    return
                if behavior == "http_500":
                    self._send(500, {"error": "internal server error"})
                    return
                if behavior == "empty_content":
                    self._send(200, {"content": []})
                    return
                if behavior == "compaction_artifact":
                    self._send(200, {"content": [{"type": "text", "text": "[Context Compaction Summary: omitted]"}]})
                    return

                # Extract observed entry price from prompt so grounded replies match exact market level
                m_entry = re.search(r"entry=(\d+(?:\.\d+)?)", prompt)
                obs_price = m_entry.group(1) if m_entry else "4150.00"

                if behavior == "negated_confirm_prose":
                    text_out = f"I cannot CONFIRM this setup at {obs_price} because momentum is weak."
                elif behavior == "malformed_json":
                    text_out = "{broken json without closing brace and no stance"
                elif behavior == "hallucinated_price":
                    fake_px = "99999.00" if float(obs_price) > 10000 else "5499.00"
                    if is_debate:
                        text_out = json.dumps({
                            "bull_thesis": f"Price breaks {fake_px} resistance cleanly.",
                            "bear_critique": f"Stop near {obs_price} may be tight.",
                            "arbitrator_stance": "CONFIRM",
                            "conviction_score": 0.85,
                            "sizing_multiplier": 1.0,
                            "suggested_lot": None,
                            "key_arguments": [f"Target {fake_px}"],
                            "risk_warnings": [],
                        })
                    else:
                        text_out = json.dumps({
                            "stance": "CONFIRM",
                            "summary": f"Breakout above {fake_px} looks strong.",
                            "risk_notes": ["Watch spread"],
                        })
                elif behavior == "veto":
                    if is_debate:
                        text_out = json.dumps({
                            "bull_thesis": f"Entry at {obs_price} has minor bounce.",
                            "bear_critique": f"Resistance at {obs_price} triggers rejection.",
                            "arbitrator_stance": "VETO",
                            "conviction_score": 0.35,
                            "sizing_multiplier": 0.5,
                            "suggested_lot": None,
                            "key_arguments": ["Adverse HTF"],
                            "risk_warnings": ["Vetoed by committee"],
                        })
                    else:
                        text_out = json.dumps({
                            "stance": "VETO",
                            "summary": f"Entry at {obs_price} faces heavy resistance; vetoing.",
                            "risk_notes": ["Counter-trend risk"],
                        })
                elif behavior == "caution":
                    if is_debate:
                        text_out = json.dumps({
                            "bull_thesis": f"Entry at {obs_price} aligns with MTF bias.",
                            "bear_critique": f"Volatility around {obs_price} requires reduced sizing.",
                            "arbitrator_stance": "CAUTION",
                            "conviction_score": 0.65,
                            "sizing_multiplier": 0.75,
                            "suggested_lot": gateway.suggested_lot_override,
                            "key_arguments": ["Reduced size"],
                            "risk_warnings": ["Moderate spread"],
                        })
                    else:
                        text_out = json.dumps({
                            "stance": "CAUTION",
                            "summary": f"Setup near {obs_price} is acceptable with reduced size.",
                            "risk_notes": ["Moderate volatility"],
                        })
                elif behavior == "debate_low_conviction" and is_debate:
                    text_out = json.dumps({
                        "bull_thesis": f"Setup at {obs_price} shows mild edge.",
                        "bear_critique": f"Low follow-through near {obs_price}.",
                        "arbitrator_stance": "CONFIRM",
                        "conviction_score": 0.40,
                        "sizing_multiplier": 0.75,
                        "suggested_lot": None,
                        "key_arguments": ["Low conviction"],
                        "risk_warnings": ["Below threshold"],
                    })
                else:
                    if is_debate:
                        text_out = json.dumps({
                            "bull_thesis": f"Strong MTF trend alignment at observed level {obs_price}.",
                            "bear_critique": f"Monitor spread friction near {obs_price}.",
                            "arbitrator_stance": "CONFIRM",
                            "conviction_score": 0.85,
                            "sizing_multiplier": 1.0,
                            "suggested_lot": gateway.suggested_lot_override,
                            "key_arguments": [f"Grounded entry {obs_price}", "Favorable R:R"],
                            "risk_warnings": [],
                        })
                    else:
                        text_out = json.dumps({
                            "stance": "CONFIRM",
                            "summary": f"Grounded confirmation at observed entry {obs_price}.",
                            "risk_notes": ["Risk within governor bounds"],
                        })

                self._send(200, {"content": [{"type": "text", "text": text_out}]})

        self._laya_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LayaHandler)
        self._fcc_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FCCHandler)
        self.laya_port = int(self._laya_server.server_address[1])
        self.fcc_port = int(self._fcc_server.server_address[1])
        self.allowed_ports.add(self.laya_port)
        self.allowed_ports.add(self.fcc_port)

        self._laya_thread = threading.Thread(
            target=self._laya_server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._fcc_thread = threading.Thread(
            target=self._fcc_server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._laya_thread.start()
        self._fcc_thread.start()

    @property
    def laya_base_url(self) -> str:
        return f"http://127.0.0.1:{self.laya_port}"

    @property
    def fcc_base_url(self) -> str:
        return f"http://127.0.0.1:{self.fcc_port}"

    def make_fcc_config(self, **overrides: Any):
        from gold_trading_system.config import FCCAgentConfig

        kwargs = {
            "fcc_base_url": self.fcc_base_url,
            "fcc_api_key": self.api_key,
            "laya_base_url": self.laya_base_url,
            "request_timeout_sec": 5.0,
            "fast_analyst_models": list(self.available_models),
            "deep_reviewer_models": list(self.available_models),
            "blacklisted_models": [],
        }
        kwargs.update(overrides)
        return FCCAgentConfig(**kwargs)

    def stop(self) -> None:
        for srv in (self._laya_server, self._fcc_server):
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass


@pytest.fixture
def mock_ai_servers(_e2e_r2_isolation: Dict[str, Any]):
    """Start isolated ephemeral Laya + FCC HTTP servers on 127.0.0.1:0."""
    gw = MockAIGateway(allowed_ports=_e2e_r2_isolation["allowed_loopback_ports"])
    try:
        yield gw
    finally:
        gw.stop()


@pytest.fixture
def fake_mt5() -> StatefulFakeMT5:
    """Return a clean StatefulFakeMT5 instance."""
    return StatefulFakeMT5()


@pytest.fixture
def e2e_config(tmp_path: Path, mock_ai_servers: MockAIGateway):
    """Factory creating isolated SystemConfig objects inside tmp_path."""

    def _build(
        symbol: str = "XAUUSDm",
        execution_mode: ExecutionMode = ExecutionMode.DEMO_ONLY,
        login: int = 434464878,
        server: str = "Exness-MT5Trial7",
        currency: str = "USD",
        preset: str = "balanced",
        with_research_gate: bool = True,
    ) -> SystemConfig:
        ws = tmp_path / "workspace"
        cfg = SystemConfig(
            workspace_root=str(ws),
            historical_npz_dir=str(tmp_path / "npz_cache"),
            mt5_terminal_path=str(tmp_path / "isolated_missing_terminal64.exe"),
            expected_account_login=login,
            expected_server=server,
            execution_mode=execution_mode,
            active_symbols=[symbol],
            allowed_symbols=[symbol],
            required_account_currency=currency,
            fcc=mock_ai_servers.make_fcc_config(),
        )
        cfg.risk.apply_preset(preset)
        if with_research_gate:
            gate_file = ws / "data" / "research_gate.json"
            gate_file.parent.mkdir(parents=True, exist_ok=True)
            gate_file.write_text(
                json.dumps(
                    {
                        "strategy_id": "live_consensus",
                        "verdict": "PASS_INSTITUTIONAL_GRADE",
                        "profit_factor": 1.65,
                        "in_sample_pf": 1.72,
                        "out_of_sample_pf": 1.48,
                        "out_of_sample_trades": 12,
                        "total_trades": 40,
                        "max_drawdown_pct": 6.5,
                    }
                ),
                encoding="utf-8",
            )
        return cfg

    return _build


@pytest.fixture
def mtf_bundle_factory():
    """Expose deterministic synthetic MTF bar generator."""
    return generate_mtf_bundle


@pytest.fixture
def offline_cache_writer():
    """Expose synthetic offline .npz / .json cache writer."""
    return write_offline_caches


@pytest.fixture
def weekday_bar_open_clock(monkeypatch: pytest.MonkeyPatch):
    """Freeze module datetime.now(timezone.utc) to a deterministic weekday bar-open UTC time."""

    def _freeze(dt: Optional[datetime] = None) -> datetime:
        fixed = dt or datetime(2026, 10, 13, 14, 0, 10, tzinfo=timezone.utc)

        class _FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                if tz is None:
                    return fixed.replace(tzinfo=None)
                return fixed.astimezone(tz)

        import gold_trading_system.mt5_bridge as mod_mt5
        import gold_trading_system.pipeline as mod_pipe
        import gold_trading_system.risk_governor as mod_risk
        import gold_trading_system.tradingview_bridge as mod_tv

        for mod in (mod_mt5, mod_pipe, mod_risk, mod_tv):
            monkeypatch.setattr(mod, "datetime", _FrozenDateTime)
        return fixed

    return _freeze
