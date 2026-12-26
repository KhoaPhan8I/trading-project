"""Market data adapter with an honest source chain.

Priority:
1. ``MT5_LIVE``     — read-only MetaTrader5 terminal via ``mt5_probe.py`` subprocess.
2. ``FEED_SNAPSHOT+DEMO_BARS`` — real existing feed snapshot (gold daemon heartbeat /
   dca-bot telemetry) + generated deterministic DEMO candles anchored to that price.
3. ``DEMO``         — deterministic demo series (explicit ``source=demo`` or no data).

Every payload carries ``source``, ``source_label``, ``is_live``, ``is_demo``,
``quote_source``, ``stale`` and ``note`` so the UI can never show demo candles as
if they were live market data.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from .onchart_bridge import indicators

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
SENTINEL = "__TW_JSON__"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _parse_iso_ts(value: Any) -> Optional[float]:
    if not value:
        return None
    s = str(value).strip()
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:  # noqa: BLE001
        return None


def generate_demo_bars(symbol_cfg: Dict[str, Any], timeframe: str, limit: int,
                       anchor_price: float, now: float) -> List[Dict[str, float]]:
    """Deterministic, clearly-DEMO OHLCV series whose last close == anchor_price."""
    symbol = str(symbol_cfg.get("symbol") or "DEMO")
    digits = int(symbol_cfg.get("digits") or 2)
    base = float(symbol_cfg.get("base_price") or anchor_price or 100.0)
    step = TF_SECONDS.get(timeframe, 300)
    limit = max(20, int(limit))
    end = int(now // step * step)
    # Stable within the same bar so polling does not reshuffle history.
    seed_src = f"trading_web-demo|{symbol}|{timeframe}|{end // max(step, 60)}"
    seed = int(hashlib.sha256(seed_src.encode()).hexdigest()[:16], 16)
    rng = random.Random(seed)
    vol = max(0.0003, float(symbol_cfg.get("demo_vol_atr") or 0.0012)) * math.sqrt(step / 300.0)
    price = base
    bars: List[Dict[str, float]] = []
    drift = rng.uniform(-0.15, 0.15) * vol
    for i in range(limit):
        t = end - (limit - 1 - i) * step
        o = price
        ret = drift + rng.gauss(0.0, vol)
        c = max(base * 0.2, o * (1.0 + ret))
        wick_up = abs(rng.gauss(0.0, vol * 0.6))
        wick_dn = abs(rng.gauss(0.0, vol * 0.6))
        h = max(o, c) * (1.0 + wick_up)
        l = min(o, c) * (1.0 - wick_dn)
        v = round(rng.uniform(400, 2400) * (1.0 + abs(ret) / max(vol, 1e-9)), 2)
        bars.append({"t": t, "o": o, "h": h, "l": l, "c": c, "v": v})
        price = c
    if anchor_price and anchor_price > 0 and bars[-1]["c"] > 0:
        factor = anchor_price / bars[-1]["c"]
        for b in bars:
            for k in ("o", "h", "l", "c"):
                b[k] = round(b[k] * factor, digits)
        bars[-1]["c"] = round(anchor_price, digits)
    else:
        for b in bars:
            for k in ("o", "h", "l", "c"):
                b[k] = round(b[k], digits)
    return bars


class MarketService:
    def __init__(self, cfg: Dict[str, Any], snapshot_provider: Optional[Callable[[], Dict[str, Any]]] = None,
                 clock: Callable[[], float] = time.time, probe_runner: Optional[Callable[[Dict[str, Any], float], Dict[str, Any]]] = None):
        self.cfg = cfg
        self.symbols = {s["symbol"]: s for s in cfg.get("symbols", [])}
        self.timeframes = list(cfg.get("timeframes", list(TF_SECONDS.keys())))
        self.snapshot_provider = snapshot_provider
        self.clock = clock
        self._probe_runner = probe_runner
        self._lock = threading.RLock()
        self._cache: Dict[tuple, Dict[str, Any]] = {}
        self._mt5_python: Optional[str] = None
        self._mt5_python_checked = False
        self._mt5_disabled_until = 0.0
        self._last_error: Optional[str] = None
        self._last_probe_ms = 0
        self._probe_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mt5_probe.py")
        self._ttl = float((cfg.get("mt5") or {}).get("cache_ttl_sec", 2.0))
        self._forced_source = os.environ.get("TRADING_WEB_SOURCE", "").strip().lower()

    def status(self) -> Dict[str, Any]:
        """Cheap status snapshot (no probe) for /api/health."""
        return {
            "mt5_python": self._mt5_python,
            "last_probe_ms": self._last_probe_ms,
            "last_error": self._last_error,
            "source_mode": self._forced_source or "auto",
            "configured": bool((self.cfg.get("mt5") or {}).get("enabled", True)),
        }

    # ------------------------------------------------------------------ MT5
    def _candidates(self) -> List[str]:
        mt5cfg = self.cfg.get("mt5") or {}
        out: List[str] = []
        env_py = os.environ.get("TRADING_WEB_MT5_PYTHON", "").strip()
        if env_py:
            out.append(env_py)
        for p in mt5cfg.get("python_candidates", []) or []:
            if p:
                out.append(str(p))
        out.append(sys.executable)
        w = shutil.which("python")
        if w:
            out.append(w)
        # de-dup preserving order
        seen = set()
        return [p for p in out if p and not (p.lower() in seen or seen.add(p.lower()))]

    def find_mt5_python(self) -> Optional[str]:
        with self._lock:
            if self._mt5_python_checked:
                return self._mt5_python
            self._mt5_python_checked = True
            for py in self._candidates():
                if not os.path.exists(py):
                    continue
                try:
                    r = subprocess.run([py, "-c", "import MetaTrader5"], capture_output=True, timeout=15,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    if r.returncode == 0:
                        self._mt5_python = py
                        break
                except Exception:  # noqa: BLE001
                    continue
            return self._mt5_python

    def _run_probe(self, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        py = self.find_mt5_python()
        if not py:
            return {"ok": False, "error": "no python interpreter with MetaTrader5 found"}
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            r = subprocess.run([py, self._probe_path], input=json.dumps(payload).encode("utf-8"),
                               capture_output=True, timeout=timeout, env=env,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"mt5 probe timeout after {timeout}s"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"mt5 probe failed: {type(exc).__name__}: {exc}"[:200]}
        out = (r.stdout or b"").decode("utf-8", errors="replace")
        for line in reversed(out.splitlines()):
            if line.startswith(SENTINEL):
                try:
                    return json.loads(line[len(SENTINEL):])
                except ValueError as exc:
                    return {"ok": False, "error": f"bad probe json: {exc}"}
        err = (r.stderr or b"").decode("utf-8", errors="replace")[:200]
        return {"ok": False, "error": f"no probe output (rc={r.returncode}) {err}"}

    # ------------------------------------------------------------- public API
    def get_market(self, symbol: str, timeframe: str = "M5", limit: int = 300,
                   source: str = "auto", force: bool = False) -> Dict[str, Any]:
        if symbol not in self.symbols:
            raise ValueError(f"unknown symbol: {symbol}")
        if timeframe not in TF_SECONDS:
            raise ValueError(f"unknown timeframe: {timeframe}")
        limit = max(60, min(int(limit or 300), 1000))
        forced = (source or "auto").strip().lower()
        if self._forced_source in ("demo", "mock"):
            forced = "demo"
        key = (symbol, timeframe, limit, forced)
        now = self.clock()
        with self._lock:
            hit = self._cache.get(key)
            if hit and not force and (now - hit["ts"]) < self._ttl:
                data = dict(hit["data"])
                data["cache_age_sec"] = round(now - hit["ts"], 2)
                return data

        if forced == "demo":
            data = self._demo_payload(symbol, timeframe, limit, anchor=None,
                                      source="DEMO", note="Chuỗi nến DEMO được tạo cục bộ (không phải giá thị trường).")
        else:
            data = None
            mt5cfg = self.cfg.get("mt5") or {}
            mt5_enabled = bool(mt5cfg.get("enabled", True)) and forced in ("auto", "mt5")
            if mt5_enabled and now >= self._mt5_disabled_until:
                data, err = self._try_mt5(symbol, timeframe, limit)
                if data is None:
                    self._last_error = err
                    # Back off briefly if the terminal/probe is down to avoid spawning every poll.
                    self._mt5_disabled_until = self.clock() + 8.0
            if data is None:
                data = self._feed_fallback(symbol, timeframe, limit)
        with self._lock:
            self._cache[key] = {"ts": self.clock(), "data": data}
        return data

    # ------------------------------------------------------------------ MT5 path
    def _try_mt5(self, symbol: str, timeframe: str, limit: int):
        timeout = float((self.cfg.get("mt5") or {}).get("probe_timeout_sec", 10.0))
        payload = {"action": "snapshot", "symbols": list(self.symbols.keys()),
                   "bars": [{"symbol": symbol, "timeframe": timeframe, "limit": limit}],
                   "include_positions": True}
        t0 = time.time()
        runner = self._probe_runner or self._run_probe
        try:
            res = runner(payload, timeout)
        except Exception as exc:  # noqa: BLE001
            return None, f"probe raised: {type(exc).__name__}: {exc}"[:200]
        self._last_probe_ms = int((time.time() - t0) * 1000)
        if not res or not res.get("ok"):
            return None, str((res or {}).get("error") or "probe not ok")[:200]
        quote = (res.get("quotes") or {}).get(symbol) or {}
        if quote.get("error") or not quote.get("bid") or not quote.get("ask"):
            return None, f"quote unavailable: {quote.get('error') or 'bid/ask missing'}"
        bkey = f"{symbol}|{timeframe}|{limit}"
        bars_obj = (res.get("bars") or {}).get(bkey) or {}
        bars = bars_obj.get("bars") or []
        if bars_obj.get("error") or len(bars) < 20:
            return None, f"bars unavailable: {bars_obj.get('error') or len(bars)}"
        meta = quote.get("meta") or {}
        scfg = dict(self.symbols[symbol])
        point = float(quote.get("point") or scfg.get("point") or 0.01)
        digits = int(quote.get("digits") or scfg.get("digits") or 2)
        acct = res.get("account") or {}
        server = acct.get("server") or "MT5"
        other_quotes: Dict[str, Any] = {}
        for osym, oq in (res.get("quotes") or {}).items():
            if osym == symbol or not isinstance(oq, dict) or oq.get("error"):
                continue
            if not oq.get("bid") or not oq.get("ask"):
                continue
            other_quotes[osym] = {
                "symbol": osym, "bid": float(oq["bid"]), "ask": float(oq["ask"]),
                "mid": round((float(oq["bid"]) + float(oq["ask"])) / 2.0, int(oq.get("digits") or 2)),
                "spread_points": float(oq.get("spread_points") or 0.0),
                "point": float(oq.get("point") or 0.01), "digits": int(oq.get("digits") or 2),
                "source": "MT5_LIVE", "quote_source": "MT5_LIVE", "is_live": True, "is_demo": False,
            }
        data = self._assemble(
            symbol=symbol, timeframe=timeframe, bars=bars, scfg=scfg,
            bid=float(quote["bid"]), ask=float(quote["ask"]),
            spread_points=float(quote.get("spread_points") or 0.0),
            point=point, digits=digits,
            source="MT5_LIVE", source_label=f"MT5 LIVE · {server}",
            quote_source="MT5_LIVE", is_live=True, is_demo=False,
            as_of_epoch=self.clock(), age_sec=0, stale=False,
            note="Giá và nến thật đọc trực tiếp từ terminal MetaTrader 5 (read-only).",
            meta={**meta, **{k: v for k, v in scfg.items() if k in ("tick_size", "tick_value", "contract_size", "lot_min", "lot_step", "lot_max")}},
            live_account=acct, live_positions=res.get("positions") or [],
            latency_ms=self._last_probe_ms, forming_last=True,
            extra={"terminal": res.get("terminal"), "account_server": server, "other_quotes": other_quotes,
                   "live_orders": res.get("orders") or []},
        )
        return data, None

    # --------------------------------------------------- existing feed fallback
    def _feed_fallback(self, symbol: str, timeframe: str, limit: int) -> Dict[str, Any]:
        snap: Dict[str, Any] = {}
        if self.snapshot_provider is not None:
            try:
                snap = self.snapshot_provider() or {}
            except Exception:  # noqa: BLE001
                snap = {}
        q = extract_feed_quote(snap, symbol)
        if q and q.get("last"):
            data = self._demo_payload(
                symbol, timeframe, limit, anchor=float(q["last"]),
                source="FEED_SNAPSHOT+DEMO_BARS",
                note=("MT5 không khả dụng — giá snapshot lấy từ feed hệ thống có sẵn (read-only); "
                      "nến là dữ liệu DEMO mô phỏng neo theo giá snapshot đó."),
                quote_source="EXISTING_FEED", bid=q.get("bid"), ask=q.get("ask"),
                spread_points=q.get("spread_points"), as_of_epoch=q.get("ts"),
                feed_detail=q.get("detail"))
            return data
        return self._demo_payload(
            symbol, timeframe, limit, anchor=None, source="DEMO",
            note="Không có MT5 lẫn feed snapshot — hiển thị dữ liệu DEMO mô phỏng.",
            quote_source="DEMO")

    # ------------------------------------------------------------------ builders
    def _demo_payload(self, symbol: str, timeframe: str, limit: int, anchor: Optional[float],
                      source: str, note: str, quote_source: str = "DEMO",
                      bid: Optional[float] = None, ask: Optional[float] = None,
                      spread_points: Optional[float] = None, as_of_epoch: Optional[float] = None,
                      feed_detail: Optional[str] = None) -> Dict[str, Any]:
        scfg = self.symbols[symbol]
        digits = int(scfg.get("digits") or 2)
        point = float(scfg.get("point") or 0.01)
        now = self.clock()
        anchor_price = float(anchor or scfg.get("base_price") or 100.0)
        bars = generate_demo_bars(scfg, timeframe, limit, anchor_price, now)
        last = bars[-1]["c"]
        bid_v = float(bid) if bid else last
        ask_v = float(ask) if ask else last
        sp = float(spread_points) if spread_points is not None else (ask_v - bid_v) / point if point > 0 else 0.0
        as_of = float(as_of_epoch) if as_of_epoch else now
        age = max(0, int(now - as_of))
        meta = {k: scfg.get(k) for k in ("tick_size", "tick_value", "contract_size", "lot_min", "lot_step", "lot_max")}
        return self._assemble(
            symbol=symbol, timeframe=timeframe, bars=bars, scfg=scfg,
            bid=round(bid_v, digits), ask=round(ask_v, digits),
            spread_points=float(sp), point=point, digits=digits,
            source=source, source_label=self._label_for(source),
            quote_source=quote_source, is_live=False, is_demo=True,
            as_of_epoch=as_of, age_sec=age, stale=age > 120,
            note=note, meta=meta, live_account=None, live_positions=[],
            latency_ms=0, forming_last=False,
            extra={"feed_detail": feed_detail, "anchor_price": anchor_price, "live_orders": []},
        )

    @staticmethod
    def _label_for(source: str) -> str:
        return {
            "MT5_LIVE": "MT5 LIVE",
            "FEED_SNAPSHOT+DEMO_BARS": "FEED SNAPSHOT + NẾN DEMO",
            "DEMO": "DEMO (mô phỏng)",
        }.get(source, source)

    def _assemble(self, *, symbol: str, timeframe: str, bars: List[Dict[str, float]], scfg: Dict[str, Any],
                  bid: float, ask: float, spread_points: float, point: float, digits: int,
                  source: str, source_label: str, quote_source: str,
                  is_live: bool, is_demo: bool, as_of_epoch: float, age_sec: int, stale: bool,
                  note: str, meta: Dict[str, Any], live_account: Optional[Dict[str, Any]],
                  live_positions: List[Dict[str, Any]], latency_ms: int, forming_last: bool,
                  extra: Dict[str, Any]) -> Dict[str, Any]:
        now = self.clock()
        closed = bars[:-1] if (forming_last and len(bars) > 60) else list(bars)
        features = indicators.compute_features(closed, point, digits)
        closes = [float(b["c"]) for b in bars]
        ema20 = [round(x, digits + 3) for x in indicators.ema_series(closes, 20)]
        ema50 = [round(x, digits + 3) for x in indicators.ema_series(closes, 50)]
        mid = round((bid + ask) / 2.0, digits) if bid and ask else round(closes[-1], digits)
        first_c = closes[0] if closes else mid
        change_pct = round((mid - first_c) / first_c * 100.0, 4) if first_c else 0.0
        ind = {
            "ema20": ema20,
            "ema50": ema50,
            "ema20_last": round(ema20[-1], digits + 2) if ema20 else None,
            "ema50_last": round(ema50[-1], digits + 2) if ema50 else None,
            "rsi14": round(features["rsi14"], 2) if features.get("rsi14") is not None else None,
            "atr14": round(features["atr14"], digits + 2) if features.get("atr14") is not None else None,
            "adx14": round(features["adx14"], 2) if features.get("adx14") is not None else None,
            "rsi14_series": [None if x is None else round(x, 2) for x in indicators.rsi_series(closes, 14)],
            "atr14_series": [None if x is None else round(x, digits + 2) for x in indicators.atr_series(bars, 14)],
            "trend": features.get("trend"),
            "ready": bool(features.get("ready")),
            "features": features,
        }
        return {
            "symbol": symbol,
            "symbol_label": scfg.get("label", symbol),
            "timeframe": timeframe,
            "source": source,
            "source_label": source_label,
            "quote_source": quote_source,
            "is_live": bool(is_live),
            "is_demo": bool(is_demo),
            "bid": round(bid, digits),
            "ask": round(ask, digits),
            "mid": mid,
            "last": mid,
            "spread": round(max(0.0, ask - bid), digits + 2),
            "spread_points": round(float(spread_points), 1),
            "point": point,
            "digits": digits,
            "change_pct": change_pct,
            "bars": bars,
            "bars_count": len(bars),
            "forming_last": bool(forming_last),
            "indicators": ind,
            "as_of": _iso(as_of_epoch),
            "as_of_epoch": as_of_epoch,
            "age_sec": int(age_sec),
            "stale": bool(stale),
            "note": note,
            "fetched_at": _iso(now),
            "latency_ms": int(latency_ms),
            "meta": meta,
            "live_account": live_account,
            "live_positions": live_positions,
            "cache_age_sec": 0.0,
            **extra,
        }


def extract_feed_quote(snap: Dict[str, Any], symbol: str) -> Optional[Dict[str, Any]]:
    """Extract a real quote snapshot from existing systems (read-only)."""
    if not isinstance(snap, dict):
        return None
    best: Optional[Dict[str, Any]] = None
    gd = ((snap.get("gold_daemon") or {}).get("heartbeat") or {}) if isinstance(snap.get("gold_daemon"), dict) else {}
    gq = gd.get("live_gold_quote") or {}
    if isinstance(gq, dict) and gq.get("symbol") == symbol and gq.get("bid") and gq.get("ask"):
        ts = _parse_iso_ts(gd.get("last_heartbeat_utc")) or _parse_iso_ts(gd.get("last_cycle_summary", {}).get("timestamp_utc"))
        best = {
            "last": (float(gq["bid"]) + float(gq["ask"])) / 2.0,
            "bid": float(gq["bid"]), "ask": float(gq["ask"]),
            "spread_points": gq.get("spread_points"),
            "ts": ts, "detail": "gold_daemon.heartbeat.live_gold_quote",
        }
    dca = ((snap.get("dca_bot") or {}).get("symbols") or {}).get(symbol) if isinstance(snap.get("dca_bot"), dict) else None
    if dca:
        # Adapter output shape (existing_systems._collect_dca_bot) OR raw telemetry fixture shape.
        tel = dca.get("telemetry") if isinstance(dca.get("telemetry"), dict) else dca
        sig = (tel.get("signal") or {}) if isinstance(tel, dict) else {}
        close = sig.get("m5_close") or sig.get("m15_close")
        if close:
            ts = _parse_iso_ts(tel.get("ts"))
            if best is None or (ts and (best.get("ts") or 0) < ts):
                best = {"last": float(close), "bid": None, "ask": None, "spread_points": None,
                        "ts": ts, "detail": f"dca_bot.{symbol}.signal.m5_close"}
    return best
