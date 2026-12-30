"""Read-only MT5 probe, executed as a short-lived subprocess.

Why a subprocess: the MetaTrader5 Python package is only importable from a
specific interpreter on this machine (``C:\\Python314\\python.exe``) while the
web app itself is stdlib-only and may run under any Python 3.  This probe is
strictly READ-ONLY: it calls ``initialize``, ``terminal_info``,
``account_info``, ``symbol_info``, ``symbol_info_tick``,
``copy_rates_from_pos`` and ``positions_get``.  It NEVER calls ``order_send``,
``order_check`` or any trading function.

Protocol: JSON payload on stdin -> one line prefixed with ``__TW_JSON__`` on
stdout containing the JSON result.
"""
from __future__ import annotations

import json
import sys
import time

SENTINEL = "__TW_JSON__"
TF_MAP = {
    "M1": "TIMEFRAME_M1",
    "M5": "TIMEFRAME_M5",
    "M15": "TIMEFRAME_M15",
    "M30": "TIMEFRAME_M30",
    "H1": "TIMEFRAME_H1",
    "H4": "TIMEFRAME_H4",
    "D1": "TIMEFRAME_D1",
}


def emit(obj):
    sys.stdout.write(SENTINEL + json.dumps(obj, ensure_ascii=False, default=float) + "\n")
    sys.stdout.flush()


def main():
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception as exc:  # noqa: BLE001
        emit({"ok": False, "error": f"bad payload: {exc}"})
        return
    result = {"ok": False, "error": None, "ts": time.time(), "read_only": True}
    try:
        import MetaTrader5 as mt5  # type: ignore
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"MetaTrader5 import failed: {exc}"
        emit(result)
        return
    try:
        if not mt5.initialize():
            result["error"] = f"initialize failed: {mt5.last_error()}"
            emit(result)
            return
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"initialize raised: {exc}"
        emit(result)
        return

    try:
        ti = mt5.terminal_info()
        if ti is not None:
            d = ti._asdict()
            result["terminal"] = {
                "connected": bool(d.get("connected")),
                "trade_allowed": bool(d.get("trade_allowed")),
                "build": d.get("build"),
                "name": d.get("name"),
                "company": d.get("company"),
            }
        ai = mt5.account_info()
        if ai is not None:
            d = ai._asdict()
            result["account"] = {
                "_available": True,
                "login": d.get("login"),
                "server": d.get("server"),
                "currency": d.get("currency"),
                "balance": float(d.get("balance") or 0.0),
                "equity": float(d.get("equity") or 0.0),
                "margin_free": float(d.get("margin_free") or 0.0),
                "margin": float(d.get("margin") or 0.0),
                "leverage": d.get("leverage"),
                "is_demo": bool(d.get("trade_mode") == getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", 0)),
            }
        else:
            result["account"] = {"_available": False, "login": None, "server": None,
                                 "currency": "", "balance": 0.0, "equity": 0.0,
                                 "margin_free": 0.0, "margin": 0.0, "leverage": None,
                                 "is_demo": False}

        quotes = {}
        for sym in payload.get("symbols", []) or []:
            try:
                info = mt5.symbol_info(sym)
                if info is None:
                    quotes[sym] = {"error": "symbol_not_found"}
                    continue
                tick = mt5.symbol_info_tick(sym)
                bid = float(getattr(tick, "bid", 0.0) or 0.0) if tick is not None else 0.0
                ask = float(getattr(tick, "ask", 0.0) or 0.0) if tick is not None else 0.0
                point = float(info.point or 0.01)
                spread_points = round((ask - bid) / point, 1) if point > 0 and ask > 0 and bid > 0 else float(info.spread or 0)
                quotes[sym] = {
                    "symbol": sym,
                    "bid": bid,
                    "ask": ask,
                    "spread": round(max(0.0, ask - bid), 8),
                    "spread_points": spread_points,
                    "point": point,
                    "digits": int(info.digits),
                    "time": int(getattr(tick, "time", 0) or 0),
                    "time_msc": int(getattr(tick, "time_msc", 0) or 0),
                    "last": float(getattr(tick, "last", 0.0) or 0.0),
                    "tick_volume": int(getattr(tick, "volume", 0) or 0),
                    "digits_ok": True,
                    "meta": {
                        "tick_size": float(info.trade_tick_size or 0.0),
                        "tick_value": float(info.trade_tick_value or 0.0),
                        "contract_size": float(info.trade_contract_size or 0.0),
                        "lot_min": float(info.volume_min or 0.0),
                        "lot_step": float(info.volume_step or 0.0),
                        "lot_max": float(info.volume_max or 0.0),
                        "currency_profit": str(info.currency_profit or ""),
                        "visible": bool(info.visible),
                    },
                }
            except Exception as exc:  # noqa: BLE001
                quotes[sym] = {"error": f"{type(exc).__name__}: {exc}"[:160]}
        result["quotes"] = quotes

        bars_out = {}
        for req in payload.get("bars", []) or []:
            sym = str(req.get("symbol") or "")
            tf_name = str(req.get("timeframe") or "M5").upper()
            limit = max(10, min(int(req.get("limit") or 300), 2000))
            key = f"{sym}|{tf_name}|{limit}"
            try:
                tf_const = getattr(mt5, TF_MAP.get(tf_name, "TIMEFRAME_M5"))
                rates = mt5.copy_rates_from_pos(sym, tf_const, 0, limit)
                if rates is None:
                    bars_out[key] = {"error": f"copy_rates failed: {mt5.last_error()}"}
                    continue
                out = []
                for r in rates:
                    out.append({
                        "t": int(r["time"]),
                        "o": float(r["open"]),
                        "h": float(r["high"]),
                        "l": float(r["low"]),
                        "c": float(r["close"]),
                        "v": float(r["tick_volume"]),
                    })
                bars_out[key] = {"bars": out}
            except Exception as exc:  # noqa: BLE001
                bars_out[key] = {"error": f"{type(exc).__name__}: {exc}"[:160]}
        result["bars"] = bars_out

        if payload.get("include_positions"):
            positions = []
            try:
                for p in (mt5.positions_get() or []):
                    d = p._asdict()
                    positions.append({
                        "ticket": d.get("ticket"),
                        "symbol": d.get("symbol"),
                        "side": "BUY" if int(d.get("type") or 0) == 0 else "SELL",
                        "lot": float(d.get("volume") or 0.0),
                        "entry": float(d.get("price_open") or 0.0),
                        "price": float(d.get("price_current") or 0.0),
                        "sl": float(d.get("sl") or 0.0),
                        "tp": float(d.get("tp") or 0.0),
                        "profit": float(d.get("profit") or 0.0),
                        "swap": float(d.get("swap") or 0.0),
                        "time": int(d.get("time") or 0),
                        "magic": d.get("magic"),
                        "comment": str(d.get("comment") or "")[:60],
                    })
            except Exception as exc:  # noqa: BLE001
                result["positions_error"] = f"{type(exc).__name__}: {exc}"[:160]
            result["positions"] = positions
            # Pending orders (read-only) so the UI can show the live order book.
            orders = []
            try:
                for o in (mt5.orders_get() or []):
                    d = o._asdict()
                    orders.append({
                        "ticket": d.get("ticket"),
                        "symbol": d.get("symbol"),
                        "side": "BUY" if int(d.get("type") or 0) in (0, 2, 4) else "SELL",
                        "type": int(d.get("type") or 0),
                        "volume_current": float(d.get("volume_current") or 0.0),
                        "volume_initial": float(d.get("volume_initial") or 0.0),
                        "price_open": float(d.get("price_open") or 0.0),
                        "sl": float(d.get("sl") or 0.0),
                        "tp": float(d.get("tp") or 0.0),
                        "time_setup": int(d.get("time_setup") or 0),
                        "magic": d.get("magic"),
                        "comment": str(d.get("comment") or "")[:60],
                    })
            except Exception as exc:  # noqa: BLE001
                result["orders_error"] = f"{type(exc).__name__}: {exc}"[:160]
            result["orders"] = orders

        result["ok"] = True
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"[:240]
    finally:
        try:
            mt5.shutdown()
        except Exception:  # noqa: BLE001
            pass
    emit(result)


if __name__ == "__main__":
    main()
