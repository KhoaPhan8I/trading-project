"""MetaTrader 5 subprocess executor (ONLY used by the gated LIVE execution module).

Executed with the interpreter that has the ``MetaTrader5`` package installed
(``C:\\Python314\\python.exe`` on this machine).  It speaks the same
stdin JSON -> ``__TW_JSON__`` stdout protocol as ``mt5_probe.py``.

SAFETY: this script is never imported or executed by the web app unless
``safety.live_execution_enabled`` is true AND the user armed a live session
with the confirmation phrase AND every deterministic risk gate passed.
Reading actions (``snapshot``) are safe and read-only; the ``place_order``,
``close_position`` and ``close_all`` actions send REAL orders to the broker.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta

SENTINEL = "__TW_JSON__"


def emit(obj):
    sys.stdout.write(SENTINEL + json.dumps(obj, ensure_ascii=False, default=float) + "\n")
    sys.stdout.flush()


def _f(v, default=0.0):
    try:
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _position_dict(p):
    d = p._asdict()
    return {
        "ticket": d.get("ticket"),
        "symbol": d.get("symbol"),
        "side": "BUY" if int(d.get("type") or 0) == 0 else "SELL",
        "lot": _f(d.get("volume")),
        "volume": _f(d.get("volume")),
        "entry": _f(d.get("price_open")),
        "price_open": _f(d.get("price_open")),
        "price": _f(d.get("price_current")),
        "price_current": _f(d.get("price_current")),
        "sl": _f(d.get("sl")),
        "tp": _f(d.get("tp")),
        "profit": _f(d.get("profit")),
        "swap": _f(d.get("swap")),
        "time": int(d.get("time") or 0),
        "magic": d.get("magic"),
        "comment": str(d.get("comment") or "")[:60],
    }


def _order_dict(o):
    d = o._asdict()
    return {
        "ticket": d.get("ticket"),
        "symbol": d.get("symbol"),
        "side": "BUY" if int(d.get("type") or 0) in (0, 2, 4) else "SELL",
        "type": int(d.get("type") or 0),
        "volume_current": _f(d.get("volume_current")),
        "volume_initial": _f(d.get("volume_initial")),
        "price_open": _f(d.get("price_open")),
        "sl": _f(d.get("sl")),
        "tp": _f(d.get("tp")),
        "time_setup": int(d.get("time_setup") or 0),
        "magic": d.get("magic"),
        "comment": str(d.get("comment") or "")[:60],
    }


def _account_dict(mt5):
    ai = mt5.account_info()
    if ai is None:
        return None
    d = ai._asdict()
    return {
        "login": d.get("login"),
        "server": d.get("server"),
        "currency": d.get("currency"),
        "balance": _f(d.get("balance")),
        "equity": _f(d.get("equity")),
        "margin_free": _f(d.get("margin_free")),
        "margin": _f(d.get("margin")),
        "leverage": d.get("leverage"),
        "is_demo": bool(d.get("trade_mode") == getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", 0)),
    }


def _quote_dict(mt5, symbol):
    info = mt5.symbol_info(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if info is None or tick is None:
        return {"error": "symbol_or_tick_unavailable"}
    bid = _f(getattr(tick, "bid", 0.0))
    ask = _f(getattr(tick, "ask", 0.0))
    point = _f(info.point, 0.01) or 0.01
    spread_points = (ask - bid) / point if point > 0 and bid > 0 and ask > 0 else _f(info.spread)
    return {
        "symbol": symbol, "bid": bid, "ask": ask, "point": point,
        "digits": int(info.digits), "spread_points": spread_points,
        "tick_size": _f(info.trade_tick_size), "tick_value": _f(info.trade_tick_value),
        "contract_size": _f(info.trade_contract_size),
        "lot_min": _f(info.volume_min), "lot_step": _f(info.volume_step), "lot_max": _f(info.volume_max),
        "stops_level": int(getattr(info, "trade_stops_level", 0) or 0),
        "filling_mode": int(getattr(info, "filling_mode", 0) or 0),
        "trade_mode": int(getattr(info, "trade_mode", 0) or 0),
    }


def _filling_type(mt5, quote):
    # SYMBOL_FILLING_FOK=1, SYMBOL_FILLING_IOC=2
    flags = int(quote.get("filling_mode") or 0)
    if flags & 2:
        return mt5.ORDER_FILLING_IOC
    if flags & 1:
        return mt5.ORDER_FILLING_FOK
    return mt5.ORDER_FILLING_RETURN


def _place(mt5, payload):
    symbol = str(payload.get("symbol") or "")
    side = str(payload.get("side") or "").upper()
    volume = _f(payload.get("volume"))
    sl = _f(payload.get("sl"))
    tp = _f(payload.get("tp"))
    comment = str(payload.get("comment") or "agi-webapp")[:31]
    magic = int(payload.get("magic") or 0)
    if side not in ("BUY", "SELL") or volume <= 0:
        return {"ok": False, "error": "invalid_order_params"}
    quote = _quote_dict(mt5, symbol)
    if quote.get("error"):
        return {"ok": False, "error": quote["error"]}
    price = quote["ask"] if side == "BUY" else quote["bid"]
    if price <= 0:
        return {"ok": False, "error": "no_price"}
    order_type = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": float(volume),
        "type": order_type,
        "price": float(price),
        "sl": float(sl),
        "tp": float(tp),
        "deviation": int(payload.get("deviation") or 20),
        "magic": magic,
        "comment": comment,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": _filling_type(mt5, quote),
    }
    res = mt5.order_send(req)
    if res is None:
        return {"ok": False, "error": f"order_send returned None: {mt5.last_error()}"}
    d = res._asdict()
    retcode = int(d.get("retcode") or 0)
    ok = retcode in (
        getattr(mt5, "TRADE_RETCODE_DONE", 10009),
        getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", 10010),
        getattr(mt5, "TRADE_RETCODE_PLACED", 10008),
    )
    return {
        "ok": bool(ok), "retcode": retcode, "ticket": d.get("order") or d.get("deal"),
        "deal": d.get("deal"), "order": d.get("order"), "volume": _f(d.get("volume")),
        "price": _f(d.get("price")), "comment": str(d.get("comment") or "")[:120],
        "request_price": float(price), "error": None if ok else f"retcode={retcode} {d.get('comment') or ''}".strip(),
    }


def _close_one(mt5, pos, payload):
    side = "SELL" if pos.get("side") == "BUY" else "BUY"
    quote = _quote_dict(mt5, pos["symbol"])
    if quote.get("error"):
        return {"ok": False, "ticket": pos.get("ticket"), "error": quote["error"]}
    price = quote["bid"] if side == "SELL" else quote["ask"]
    order_type = mt5.ORDER_TYPE_SELL if side == "SELL" else mt5.ORDER_TYPE_BUY
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": pos["symbol"],
        "volume": float(pos.get("lot") or pos.get("volume") or 0.0),
        "type": order_type,
        "position": int(pos["ticket"]),
        "price": float(price),
        "deviation": int(payload.get("deviation") or 20),
        "magic": int(payload.get("magic") or pos.get("magic") or 0),
        "comment": str(payload.get("comment") or "agi-webapp close")[:31],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": _filling_type(mt5, quote),
    }
    res = mt5.order_send(req)
    if res is None:
        return {"ok": False, "ticket": pos.get("ticket"), "error": f"order_send returned None: {mt5.last_error()}"}
    d = res._asdict()
    retcode = int(d.get("retcode") or 0)
    ok = retcode in (
        getattr(mt5, "TRADE_RETCODE_DONE", 10009),
        getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", 10010),
    )
    return {
        "ok": bool(ok), "ticket": pos.get("ticket"), "retcode": retcode, "deal": d.get("deal"),
        "price": _f(d.get("price")), "error": None if ok else f"retcode={retcode} {d.get('comment') or ''}".strip(),
    }


def _deal_dict(d):
    x = d._asdict() if hasattr(d, "_asdict") else dict(d)
    return {
        "ticket": x.get("ticket"),
        "order": x.get("order"),
        "position_id": x.get("position_id"),
        "symbol": x.get("symbol"),
        "type": int(x.get("type") or 0),
        "entry": int(x.get("entry") or 0),
        "volume": _f(x.get("volume")),
        "price": _f(x.get("price")),
        "profit": _f(x.get("profit")),
        "swap": _f(x.get("swap")),
        "commission": _f(x.get("commission")),
        "fee": _f(x.get("fee")),
        "time": int(x.get("time") or 0),
        "magic": x.get("magic"),
        "comment": str(x.get("comment") or "")[:80],
        "reason": int(x.get("reason") or 0),
    }


def _history(mt5, payload):
    """Read-only deal history for our magic (used to sync closed live trades)."""
    since = _f(payload.get("since"), 0.0)
    magic = int(payload.get("magic") or 0)
    start = datetime.fromtimestamp(since if since > 0 else time.time() - 30 * 86400)
    end = datetime.now() + timedelta(days=1)
    try:
        deals = mt5.history_deals_get(start, end) or []
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "deals": [], "error": f"{type(exc).__name__}: {exc}"[:200]}
    rows = []
    for d in deals:
        row = _deal_dict(d)
        if magic and int(row.get("magic") or 0) != magic:
            continue
        rows.append(row)
    return {"ok": True, "deals": rows, "count": len(rows), "read_only": True}


def _modify_sltp(mt5, payload):
    """Modify SL/TP of an open position using TRADE_ACTION_SLTP with strict magic & symbol check."""
    ticket = int(payload.get("ticket") or 0)
    if ticket <= 0:
        return {"ok": False, "error": "invalid_ticket"}
    found = mt5.positions_get(ticket=ticket) or []
    if not found:
        return {"ok": False, "error": f"position not found: {ticket}", "ticket": ticket}
    pd = _position_dict(found[0])
    req_magic = int(payload.get("magic") or 0)
    if req_magic <= 0 or int(pd.get("magic") or 0) != req_magic:
        return {
            "ok": False,
            "error": f"magic_mismatch: position magic={pd.get('magic')} requested={req_magic}",
            "ticket": ticket,
        }
    req_symbol = str(payload.get("symbol") or "").strip()
    if req_symbol and str(pd.get("symbol") or "") != req_symbol:
        return {
            "ok": False,
            "error": f"symbol_mismatch: position symbol={pd.get('symbol')} requested={req_symbol}",
            "ticket": ticket,
        }
    info = mt5.symbol_info(pd["symbol"])
    digits = int(getattr(info, "digits", 3) or 3) if info is not None else 3
    new_sl = round(_f(payload.get("sl"), _f(pd.get("sl"))), digits) if payload.get("sl") is not None else round(_f(pd.get("sl")), digits)
    new_tp = round(_f(payload.get("tp"), _f(pd.get("tp"))), digits) if payload.get("tp") is not None else round(_f(pd.get("tp")), digits)
    req = {
        "action": mt5.TRADE_ACTION_SLTP,
        "symbol": pd["symbol"],
        "position": ticket,
        "sl": float(new_sl),
        "tp": float(new_tp),
        "magic": int(pd.get("magic") or req_magic),
    }
    res = mt5.order_send(req)
    if res is None:
        return {"ok": False, "ticket": ticket, "error": f"order_send returned None: {mt5.last_error()}"}
    d = res._asdict()
    retcode = int(d.get("retcode") or 0)
    ok = retcode in (
        getattr(mt5, "TRADE_RETCODE_DONE", 10009),
        getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", 10010),
        getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025),
    )
    return {
        "ok": bool(ok), "ticket": ticket, "symbol": pd["symbol"], "magic": req_magic,
        "retcode": retcode, "sl": float(new_sl), "tp": float(new_tp),
        "comment": str(d.get("comment") or "")[:120],
        "error": None if ok else f"retcode={retcode} {d.get('comment') or ''}".strip(),
    }


def handle(mt5, payload):
    action = str(payload.get("action") or "snapshot")
    if action == "snapshot":
        out = {"ok": True, "read_only": True, "account": _account_dict(mt5),
               "positions": [], "orders": [], "quotes": {}}
        try:
            out["positions"] = [_position_dict(p) for p in (mt5.positions_get() or [])]
        except Exception as exc:  # noqa: BLE001
            out["positions_error"] = f"{type(exc).__name__}: {exc}"[:160]
        try:
            out["orders"] = [_order_dict(o) for o in (mt5.orders_get() or [])]
        except Exception as exc:  # noqa: BLE001
            out["orders_error"] = f"{type(exc).__name__}: {exc}"[:160]
        for sym in payload.get("symbols", []) or []:
            try:
                out["quotes"][str(sym)] = _quote_dict(mt5, str(sym))
            except Exception as exc:  # noqa: BLE001
                out["quotes"][str(sym)] = {"error": f"{type(exc).__name__}: {exc}"[:160]}
        ti = mt5.terminal_info()
        if ti is not None:
            td = ti._asdict()
            out["terminal"] = {"connected": bool(td.get("connected")), "trade_allowed": bool(td.get("trade_allowed")),
                               "name": td.get("name"), "company": td.get("company")}
        return out
    if action == "place_order":
        return _place(mt5, payload)
    if action == "modify_position_sltp":
        return _modify_sltp(mt5, payload)
    if action == "history":
        return _history(mt5, payload)
    if action == "close_position":
        ticket = int(payload.get("ticket") or 0)
        if ticket <= 0:
            return {"ok": False, "error": "invalid_ticket"}
        found = mt5.positions_get(ticket=ticket) or []
        if not found:
            return {"ok": False, "error": f"position not found: {ticket}"}
        pd = _position_dict(found[0])
        req_magic = int(payload.get("magic") or 0)
        # Guard: never close another EA's position when a magic scope is given.
        if req_magic and int(pd.get("magic") or 0) != req_magic:
            return {"ok": False, "error": f"magic_mismatch: position magic={pd.get('magic')} requested={req_magic}",
                    "ticket": ticket}
        return _close_one(mt5, pd, payload)
    if action == "close_all":
        symbol = str(payload.get("symbol") or "")
        magic = payload.get("magic")
        closed, errors = [], []
        for p in (mt5.positions_get() or []):
            pd = _position_dict(p)
            if symbol and pd.get("symbol") != symbol:
                continue
            if magic not in (None, "", 0) and int(pd.get("magic") or 0) != int(magic):
                continue
            res = _close_one(mt5, pd, payload)
            (closed if res.get("ok") else errors).append(res)
        return {"ok": not errors, "closed": closed, "errors": errors, "count": len(closed)}
    return {"ok": False, "error": f"unknown action: {action}"}


def main():
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception as exc:  # noqa: BLE001
        emit({"ok": False, "error": f"bad payload: {exc}"})
        return
    result = {"ok": False, "error": None, "ts": time.time()}
    try:
        import MetaTrader5 as mt5  # type: ignore
    except Exception as exc:  # noqa: BLE001
        emit({"ok": False, "error": f"MetaTrader5 import failed: {exc}"})
        return
    try:
        if not mt5.initialize():
            emit({"ok": False, "error": f"initialize failed: {mt5.last_error()}"})
            return
    except Exception as exc:  # noqa: BLE001
        emit({"ok": False, "error": f"initialize raised: {exc}"})
        return
    try:
        result = handle(mt5, payload)
        result.setdefault("ts", time.time())
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300], "ts": time.time()}
    finally:
        try:
            mt5.shutdown()
        except Exception:  # noqa: BLE001
            pass
    emit(result)


if __name__ == "__main__":
    main()
