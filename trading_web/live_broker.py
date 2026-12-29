"""Gated LIVE execution adapter for MetaTrader 5 — built in, DISABLED by default.

Layers of protection (all must pass before a real order can be sent):

1. ``safety.live_execution_enabled`` in config **or** env
   ``TRADING_WEB_LIVE_EXECUTION_ENABLED=1`` (default ``false``).
2. Explicit session arm token minted by ``POST /api/live/arm`` with the typed
   phrase (default ``XAC NHAN LIVE``) and two confirm flags, valid for a short
   TTL; the UI must also be in LIVE (read-only confirmation) mode.
3. Deterministic risk gates (:func:`evaluate_live_order`): symbol whitelist,
   volume cap, spread filter, max open positions, daily loss stop, max risk %
   with mandatory SL, SL/TP geometry, positive equity.
4. Every attempt (arm, reject, approve, broker result, close) is appended to
   ``<state_dir>/live_audit.jsonl``.

The actual broker call is delegated to ``mt5_trade.py`` executed with the
interpreter that has the ``MetaTrader5`` package installed.  Tests inject a
mock runner / mock broker and never send real orders.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

SENTINEL = "__TW_JSON__"


def _iso(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, tz=timezone.utc).isoformat(timespec="seconds")


def _f(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def resolve_sizing_equity(account: Dict[str, Any], live_cfg: Optional[Dict[str, Any]] = None) -> float:
    """Resolve capital basis used for lot sizing and risk-% gates.

    Preserves explicit 0 or negative equity values instead of masking them with
    a positive balance.  When ``live.sizing_equity_basis == "min_balance_equity"``
    returns ``min(balance, equity)`` so other EAs' floating profit never inflates
    lot size while their floating loss still shrinks available capital.
    """
    acct = account or {}
    basis = str((live_cfg or {}).get("sizing_equity_basis") or "equity").strip().lower()
    has_eq = acct.get("equity") is not None
    has_bal = acct.get("balance") is not None
    equity = _f(acct.get("equity"), _f(acct.get("balance"), 0.0)) if has_eq else _f(acct.get("balance"), 0.0)
    balance = _f(acct.get("balance"), equity) if has_bal else equity
    if basis == "min_balance_equity":
        return min(balance, equity)
    return equity


class LiveAuditLog:
    """Append-only JSONL audit trail for every live execution event."""

    def __init__(self, path: str, max_rows: int = 1000):
        self.path = path
        self.max_rows = max_rows
        self._lock = threading.RLock()

    def append(self, event: str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        row = {"id": "au_" + uuid.uuid4().hex[:10], "ts": _iso(), "event": str(event), "data": data or {}}
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                rows: List[Dict[str, Any]] = []
                if os.path.exists(self.path):
                    try:
                        with open(self.path, "r", encoding="utf-8") as fh:
                            for line in fh:
                                line = line.strip()
                                if not line:
                                    continue
                                try:
                                    obj = json.loads(line)
                                    if isinstance(obj, dict):
                                        rows.append(obj)
                                except ValueError:
                                    continue
                    except OSError:
                        rows = []
                rows.append(row)
                rows = rows[-self.max_rows:]
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    for r in rows:
                        fh.write(json.dumps(r, ensure_ascii=False, default=str, separators=(",", ":")) + "\n")
                os.replace(tmp, self.path)
            except OSError:
                pass
        return row

    def tail(self, n: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    rows = []
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                            if isinstance(obj, dict):
                                rows.append(obj)
                        except ValueError:
                            continue
                    return rows[-n:]
            except OSError:
                return []


def evaluate_live_order(
    order: Dict[str, Any],
    *,
    account: Dict[str, Any],
    positions: List[Dict[str, Any]],
    quote: Dict[str, Any],
    day_state: Dict[str, Any],
    live_cfg: Dict[str, Any],
    symbol_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Deterministic risk gates for a real order.  Pure function, no I/O."""
    symbol_cfg = symbol_cfg or {}
    checks: List[Dict[str, Any]] = []
    reasons: List[str] = []

    def check(name: str, passed: bool, detail: str) -> bool:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})
        if not passed:
            reasons.append(f"{name}: {detail}" if detail else name)
        return bool(passed)

    symbol = str(order.get("symbol") or "").strip()
    side = str(order.get("side") or "").strip().upper()
    volume = _f(order.get("volume"))
    sl = _f(order.get("sl"))
    tp = _f(order.get("tp"))
    whitelist = [str(s) for s in (live_cfg.get("symbol_whitelist") or [])]
    check("symbol_whitelist", bool(whitelist) and symbol in whitelist,
          f"symbol={symbol or '-'} whitelist={','.join(whitelist) or '(empty)'}")
    check("side_valid", side in ("BUY", "SELL"), f"side={side or '-'}")

    equity = _f(account.get("equity"), _f(account.get("balance")))
    balance = _f(account.get("balance"), equity)
    check("equity_positive", equity > 0, f"equity={equity:.2f} balance={balance:.2f}")
    min_eq_floor = _f(live_cfg.get("min_account_equity_usc"), 0.0)
    if min_eq_floor > 0:
        check("account_equity_below_floor", equity >= min_eq_floor,
              f"equity={equity:.2f} floor={min_eq_floor:.2f}")

    # --- volume cap / broker lot metadata ---
    max_volume = _f(live_cfg.get("max_volume"), _f(symbol_cfg.get("lot_max"), 1.0) or 1.0)
    min_target_lot = _f(live_cfg.get("min_target_lot"), 0.0)
    lot_min = _f(quote.get("lot_min"), _f(symbol_cfg.get("lot_min"), 0.01)) or 0.01
    lot_step = _f(quote.get("lot_step"), _f(symbol_cfg.get("lot_step"), 0.01)) or 0.01
    vol_ok = volume > 0 and volume >= lot_min - 1e-9 and volume <= max_volume + 1e-9
    if vol_ok and min_target_lot > 0:
        vol_ok = volume >= min_target_lot - 1e-9
    if vol_ok and lot_step > 0:
        steps = volume / lot_step
        vol_ok = abs(steps - round(steps)) < 1e-6
    check("volume_cap", vol_ok,
          f"volume={volume:g} min={lot_min:g} min_target={min_target_lot:g} max={max_volume:g} step={lot_step:g}")

    # --- spread filter ---
    spread_points = _f(quote.get("spread_points"))
    per_symbol_spread = (live_cfg.get("max_spread_points_by_symbol") or {}).get(symbol)
    max_spread = _f(per_symbol_spread, _f(live_cfg.get("max_spread_points"), 350.0))
    check("spread_filter", _f(quote.get("bid")) > 0 and _f(quote.get("ask")) > 0 and spread_points <= max_spread,
          f"spread={spread_points:.1f}pts limit={max_spread:.1f}pts")

    # --- max positions ---
    max_positions = int(_f(live_cfg.get("max_positions"), 2))
    open_count = len([p for p in (positions or []) if isinstance(p, dict)])
    check("max_positions", open_count < max_positions, f"open={open_count} limit={max_positions}")

    # --- daily loss stop ---
    daily_loss_stop_pct = _f(live_cfg.get("daily_loss_stop_pct"), 3.0)
    start_eq = _f(day_state.get("start_equity"), equity)
    if day_state.get("isolated_magic_pnl") is True or "own_day_pl" in day_state:
        own_day_pl = _f(day_state.get("own_day_pl"), 0.0)
        daily_loss_pct = max(0.0, (-own_day_pl) / start_eq * 100.0) if start_eq > 0 else 0.0
    else:
        daily_loss_pct = max(0.0, (start_eq - equity) / start_eq * 100.0) if start_eq > 0 else 0.0
    check("daily_loss_stop", daily_loss_pct < daily_loss_stop_pct,
          f"daily_loss_pct={daily_loss_pct:.2f}% limit={daily_loss_stop_pct:.2f}%")

    # --- SL required + geometry + max risk % ---
    bid = _f(quote.get("bid"))
    ask = _f(quote.get("ask"))
    entry = ask if side == "BUY" else bid
    check("sl_required", sl > 0, f"sl={sl:g}")
    geom_ok = False
    if side == "BUY":
        geom_ok = sl > 0 and entry > 0 and sl < entry
        if tp > 0:
            geom_ok = geom_ok and tp > entry
    elif side == "SELL":
        geom_ok = sl > 0 and entry > 0 and sl > entry
        if tp > 0:
            geom_ok = geom_ok and tp < entry
    check("sl_tp_geometry", geom_ok, f"side={side} entry={entry:g} sl={sl:g} tp={tp:g}")

    tick_size = _f(quote.get("tick_size"), _f(symbol_cfg.get("tick_size")))
    tick_value = _f(quote.get("tick_value"), _f(symbol_cfg.get("tick_value")))
    contract_size = _f(quote.get("contract_size"), _f(symbol_cfg.get("contract_size"), 1.0))
    if tick_size > 0 and tick_value > 0:
        vpp = tick_value / tick_size
    else:
        vpp = contract_size or 1.0
    sizing_equity_basis = str((live_cfg or {}).get("sizing_equity_basis") or "equity").strip().lower()
    sizing_equity = resolve_sizing_equity(account, live_cfg)
    risk_amount = abs(entry - sl) * volume * vpp if (entry > 0 and sl > 0 and volume > 0) else 0.0
    risk_pct = (risk_amount / sizing_equity * 100.0) if sizing_equity > 0 else 999.0
    hard_max_risk_pct = max(0.01, min(100.0, _f(live_cfg.get("hard_max_risk_pct"), 1.0) or 1.0))
    max_risk_pct = min(_f(live_cfg.get("max_risk_pct"), 0.5), hard_max_risk_pct)
    # When min_target_lot promotes a trade above max_risk_pct, permit up to hard_max_risk_pct strictly at min_target_lot.
    effective_limit = (
        hard_max_risk_pct
        if (min_target_lot > 0 and abs(volume - min_target_lot) <= 1e-9)
        else max_risk_pct
    )
    check("max_risk_pct", entry > 0 and sl > 0 and volume > 0 and sizing_equity > 0 and risk_pct <= effective_limit + 1e-9,
          f"risk_pct={risk_pct:.3f}% limit={effective_limit:.3f}% hard_cap={hard_max_risk_pct:.3f}% "
          f"basis={sizing_equity_basis} sizing_equity={sizing_equity:.2f}")
    rr = (abs(tp - entry) / abs(entry - sl)) if (tp > 0 and entry > 0 and sl > 0 and abs(entry - sl) > 0) else 0.0

    return {
        "approved": not reasons,
        "reasons": reasons,
        "checks": checks,
        "entry": round(entry, 8), "risk_amount": round(risk_amount, 4), "risk_pct": round(risk_pct, 4),
        "rr": round(rr, 3), "vpp": vpp,
        "sizing_equity": round(sizing_equity, 4),
        "sizing_equity_basis": sizing_equity_basis,
    }


class LiveBroker:
    """Adapter to ``mt5_trade.py`` (or an injected runner in tests)."""

    def __init__(self, cfg: Dict[str, Any], runner: Optional[Callable[[Dict[str, Any], float], Dict[str, Any]]] = None,
                 python_finder: Optional[Callable[[], Optional[str]]] = None, clock: Callable[[], float] = time.time):
        self.cfg = cfg or {}
        lcfg = self.cfg.get("live") or {}
        self._runner = runner
        self._python_finder = python_finder
        self.clock = clock
        self._script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mt5_trade.py")
        self._timeout = float(lcfg.get("timeout_sec", 12.0))
        self._ttl = float(lcfg.get("snapshot_cache_ttl_sec", 3.0))
        self._lock = threading.RLock()
        self._cache: Optional[Dict[str, Any]] = None
        self._cache_ts = 0.0
        self._last_error: Optional[str] = None

    # ------------------------------------------------------------ transport
    def _default_runner(self, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        py = self._python_finder() if self._python_finder else None
        if not py:
            return {"ok": False, "error": "no python interpreter with MetaTrader5 found"}
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            r = subprocess.run([py, self._script], input=json.dumps(payload).encode("utf-8"),
                               capture_output=True, timeout=timeout, env=env,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"mt5 trade subprocess timeout after {timeout}s"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"mt5 trade subprocess failed: {type(exc).__name__}: {exc}"[:200]}
        out = (r.stdout or b"").decode("utf-8", errors="replace")
        for line in reversed(out.splitlines()):
            if line.startswith(SENTINEL):
                try:
                    return json.loads(line[len(SENTINEL):])
                except ValueError as exc:
                    return {"ok": False, "error": f"bad trade json: {exc}"}
        err = (r.stderr or b"").decode("utf-8", errors="replace")[:200]
        return {"ok": False, "error": f"no trade output (rc={r.returncode}) {err}"}

    def _call(self, payload: Dict[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
        runner = self._runner or self._default_runner
        try:
            res = runner(payload, float(timeout or self._timeout))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"runner raised: {type(exc).__name__}: {exc}"[:200]}
        if not isinstance(res, dict):
            return {"ok": False, "error": "runner returned non-dict"}
        return res

    # ------------------------------------------------------------ read-only
    def snapshot(self, force: bool = False) -> Dict[str, Any]:
        now = self.clock()
        with self._lock:
            if not force and self._cache is not None and (now - self._cache_ts) < self._ttl:
                return json.loads(json.dumps(self._cache))
        symbols = [s.get("symbol") for s in (self.cfg.get("symbols") or []) if isinstance(s, dict) and s.get("symbol")]
        res = self._call({"action": "snapshot", "symbols": symbols})
        if not res.get("ok"):
            self._last_error = str(res.get("error") or "snapshot failed")[:200]
        else:
            self._last_error = None
        snap = {
            "ok": bool(res.get("ok")), "read_only": True, "error": res.get("error"),
            "account": res.get("account"), "positions": res.get("positions") or [],
            "orders": res.get("orders") or [], "quotes": res.get("quotes") or {},
            "terminal": res.get("terminal"), "ts": _iso(now),
        }
        with self._lock:
            self._cache = snap
            self._cache_ts = now
        return json.loads(json.dumps(snap))

    def read_snapshot(self) -> Dict[str, Any]:
        return self.snapshot(force=False)

    def account_info(self, force: bool = False) -> Optional[Dict[str, Any]]:
        snap = self.snapshot(force=force)
        return snap.get("account") if snap.get("ok") else None

    def positions(self, force: bool = False) -> List[Dict[str, Any]]:
        snap = self.snapshot(force=force)
        return snap.get("positions") or [] if snap.get("ok") else []

    def orders(self, force: bool = False) -> List[Dict[str, Any]]:
        snap = self.snapshot(force=force)
        return snap.get("orders") or [] if snap.get("ok") else []

    def quote(self, symbol: str) -> Dict[str, Any]:
        snap = self.snapshot(force=False)
        q = (snap.get("quotes") or {}).get(symbol)
        if isinstance(q, dict) and not q.get("error"):
            return dict(q)
        # Refresh once if cache is stale for this symbol.
        snap = self.snapshot(force=True)
        q = (snap.get("quotes") or {}).get(symbol) or {}
        return dict(q) if isinstance(q, dict) else {}

    # ------------------------------------------------------------ execution
    def place_order(self, symbol: str, side: str, volume: float, sl: float = 0.0, tp: float = 0.0,
                    comment: str = "agi-webapp", magic: int = 0) -> Dict[str, Any]:
        payload = {"action": "place_order", "symbol": symbol, "side": side, "volume": float(volume),
                   "sl": float(sl), "tp": float(tp), "comment": comment, "magic": int(magic),
                   "deviation": int((self.cfg.get("live") or {}).get("deviation", 20))}
        res = self._call(payload)
        self._invalidate()
        return res

    def modify_position_sltp(self, ticket: int, *, sl: float, tp: float, symbol: str = "",
                             magic: int = 0) -> Dict[str, Any]:
        payload = {
            "action": "modify_position_sltp",
            "ticket": int(ticket),
            "symbol": str(symbol or ""),
            "sl": float(sl),
            "tp": float(tp),
            "magic": int(magic),
        }
        res = self._call(payload)
        self._invalidate()
        return res

    def close_position(self, ticket: int, magic: int = 0, comment: str = "agi-webapp close") -> Dict[str, Any]:
        res = self._call({"action": "close_position", "ticket": int(ticket), "magic": int(magic),
                          "comment": comment})
        self._invalidate()
        return res

    def close_all(self, symbol: str = "", magic: int = 0) -> Dict[str, Any]:
        res = self._call({"action": "close_all", "symbol": str(symbol or ""), "magic": int(magic)})
        self._invalidate()
        return res

    def history(self, since_ts: float, magic: int = 0) -> Dict[str, Any]:
        """Read-only MT5 deal history (closed positions) when supported by the runner."""
        res = self._call({"action": "history", "since": float(since_ts), "magic": int(magic)})
        if not isinstance(res, dict):
            return {"ok": False, "deals": [], "error": "runner returned non-dict"}
        if res.get("ok"):
            deals = res.get("deals") if isinstance(res.get("deals"), list) else []
            return {"ok": True, "deals": deals, "error": None}
        return {"ok": False, "deals": [], "error": res.get("error") or "history unavailable"}

    def _invalidate(self) -> None:
        with self._lock:
            self._cache = None
            self._cache_ts = 0.0
