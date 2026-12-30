"""Read-only adapters for the existing trading systems on this machine.

Everything here is defensive: a missing file, bad JSON, locked sqlite DB or
offline service returns ``None`` / ``available: False`` — never an exception.

Sources:
- dca-bot (``C:\\Users\\khoa phan\\orca\\dca-bot``): scalper telemetry/state,
  ``agi_council_cache.json``, ``agi_council_feed.jsonl``, ``agi_memory.jsonl``,
  log tails.
- gold_trading_system daemon runtime (heartbeat json + ``gold_trading_state.db``)
  discovered from sibling workspace folders or ``GOLD_WORKSPACE_ROOT``.
- local service health: FCC (:8082), Laya (:8090), onchart bridge (:8099).
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

_LOCK = threading.RLock()
_FILE_CACHE: Dict[str, Dict[str, Any]] = {}
_HEALTH_CACHE: Dict[str, Dict[str, Any]] = {}
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _parse_iso(value: Any) -> Optional[float]:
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


def _stat_key(path: str) -> Optional[tuple]:
    try:
        st = os.stat(path)
        return (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def read_json_cached(path: str, ttl: float = 5.0) -> Optional[Any]:
    """Parse a JSON file with an mtime+size guarded cache; None on any failure."""
    key = _stat_key(path)
    if key is None:
        return None
    now = time.time()
    with _LOCK:
        c = _FILE_CACHE.get(path)
        if c and c.get("key") == key and (now - c.get("ts", 0)) < ttl:
            return c.get("value")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            val = json.load(fh)
    except Exception:  # noqa: BLE001
        val = None
    with _LOCK:
        _FILE_CACHE[path] = {"key": key, "ts": now, "value": val}
    return val


def _read_tail_lines(path: str, max_bytes: int = 12000, n: int = 6) -> List[str]:
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
        text = raw.decode("utf-8", errors="replace")
        lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
        return [ln[:240] for ln in lines[-n:]]
    except Exception:  # noqa: BLE001
        return []


def read_jsonl_last(path: str, n: int = 5, max_bytes: int = 96000) -> List[Dict[str, Any]]:
    """Read the last ``n`` valid JSON object lines from a JSONL file (tail only)."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                raw = fh.read()
                raw = raw.split(b"\n", 1)[-1]  # drop partial first line
            else:
                raw = fh.read()
        out: List[Dict[str, Any]] = []
        for ln in raw.decode("utf-8", errors="replace").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    out.append(obj)
            except ValueError:
                continue
        return out[-n:]
    except Exception:  # noqa: BLE001
        return []


def _count_lines_cached(path: str, ttl: float = 5.0) -> Optional[int]:
    """Total line count of a text/JSONL file (cached by mtime+size; None if missing)."""
    key = _stat_key(path)
    if key is None:
        return None
    now = time.time()
    cache_key = "lines:" + path
    with _LOCK:
        c = _FILE_CACHE.get(cache_key)
        if c and c.get("key") == key and (now - c.get("ts", 0)) < ttl:
            return c.get("value")
    try:
        n = 0
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                n += chunk.count(b"\n")
        if n == 0 and os.path.getsize(path) > 0:
            n = 1
    except Exception:  # noqa: BLE001
        n = None
    with _LOCK:
        _FILE_CACHE[cache_key] = {"key": key, "ts": now, "value": n}
    return n


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------- dca-bot
def _collect_dca_bot(cfg: Dict[str, Any], now: float) -> Dict[str, Any]:
    src_cfg = cfg.get("sources") or {}
    dca_dir = os.environ.get("TRADING_WEB_DCA_BOT_DIR") or src_cfg.get("dca_bot_dir") or r"C:\Users\khoa phan\orca\dca-bot"
    ttl = float(src_cfg.get("dca_cache_ttl_sec", 5.0))
    out: Dict[str, Any] = {"dir": dca_dir, "available": os.path.isdir(dca_dir),
                           "symbols": {}, "council_feed": None, "memory": None, "logs": {}, "errors": []}
    if not out["available"]:
        out["errors"].append("dca-bot directory not found")
        return out

    lanes = [("XAUUSDc", "xau_scalper"), ("BTCUSDc", "btc_scalper")]
    for symbol, prefix in lanes:
        tel = read_json_cached(os.path.join(dca_dir, f"{prefix}_telemetry.json"), ttl) or {}
        state = read_json_cached(os.path.join(dca_dir, f"{prefix}_state.json"), ttl) or {}
        if not isinstance(tel, dict):
            tel = {}
        if not isinstance(state, dict):
            state = {}
        ts_iso = tel.get("ts")
        ts = _parse_iso(ts_iso)
        age = int(now - ts) if ts else None
        sig = tel.get("signal") if isinstance(tel.get("signal"), dict) else {}
        agi = tel.get("agi") if isinstance(tel.get("agi"), dict) else {}
        council = agi.get("council") if isinstance(agi.get("council"), dict) else {}
        ml_meta = agi.get("ml_meta") if isinstance(agi.get("ml_meta"), dict) else {}
        out["symbols"][symbol] = {
            "lane": prefix,
            "telemetry_present": bool(tel),
            "state_present": bool(state),
            "fresh": bool(age is not None and age <= 600),
            "age_sec": age,
            "ts": ts_iso,
            "version": tel.get("version"),
            "equity": _num(tel.get("equity")),
            "effective_lot": _num(tel.get("effective_lot")),
            "open_slots": tel.get("open_slots"),
            "pending_slots": tel.get("pending_slots"),
            "entry_block": tel.get("entry_block"),
            "lane_realized_today": _num(tel.get("lane_realized_today")),
            "lane_floating": _num(tel.get("lane_floating")),
            "signal": {
                "side": sig.get("side"),
                "reason": (str(sig.get("reason") or ""))[:280] or None,
                "m5_close": _num(sig.get("m5_close")),
                "atr14": _num(sig.get("atr14")),
                "ema20": _num(sig.get("ema20")),
                "ema50": _num(sig.get("ema50")),
                "mom_atr": _num(sig.get("mom_atr")),
                "m15_close": _num(sig.get("m15_close")),
                "m15_ema200": _num(sig.get("m15_ema200")),
            } if sig else None,
            "regime": agi.get("regime"),
            "htf_bias": agi.get("htf_bias"),
            "council": {
                "judge_decision": council.get("judge_decision"),
                "side": council.get("side"),
                "confidence": _num(council.get("confidence")),
                "model_used": council.get("model_used"),
                "judge_rationale": (str(council.get("judge_rationale") or ""))[:280] or None,
                "fallback": council.get("fallback"),
                "ts": council.get("ts"),
                "regime": council.get("regime"),
            } if council else None,
            "ml": {
                "p_win_long": _num(ml_meta.get("p_win_long")),
                "p_win_short": _num(ml_meta.get("p_win_short")),
                "edge": _num(ml_meta.get("edge")),
                "model_loaded": ml_meta.get("model_loaded"),
            } if ml_meta else None,
            "state": {
                "date": state.get("date"),
                "trades": state.get("trades"),
                "realized": _num(state.get("realized")),
                "day_peak_realized": _num(state.get("day_peak_realized")),
                "blocked_until": _num(state.get("blocked_until")),
            } if state else None,
        }

    # Council cache: pick newest entry per symbol (file ~200KB; cached by mtime).
    cache = read_json_cached(os.path.join(dca_dir, "agi_council_cache.json"), ttl)
    cache_summary: Dict[str, Any] = {}
    if isinstance(cache, dict):
        newest: Dict[str, Dict[str, Any]] = {}
        for _k, v in cache.items():
            if not isinstance(v, dict):
                continue
            sym = str(v.get("symbol") or "")
            ev = _num(v.get("evaluated_ts")) or 0.0
            cur = newest.get(sym)
            if cur is None or ev > (_num(cur.get("evaluated_ts")) or 0.0):
                newest[sym] = v
        for sym, v in newest.items():
            cache_summary[sym] = {
                "ts": v.get("ts"),
                "judge_decision": v.get("judge_decision"),
                "side": v.get("side"),
                "confidence": _num(v.get("confidence")),
                "model_used": v.get("model_used"),
                "fallback": v.get("fallback"),
                "regime": v.get("regime"),
                "judge_rationale": (str(v.get("judge_rationale") or ""))[:240] or None,
                "bull_thesis": (str(v.get("bull_thesis") or ""))[:240] or None,
                "bear_thesis": (str(v.get("bear_thesis") or ""))[:240] or None,
            }
        out["council_cache_entries"] = len(cache)
    else:
        out["council_cache_entries"] = None
    out["council_latest_by_symbol"] = cache_summary or None

    feed_path = os.path.join(dca_dir, "agi_council_feed.jsonl")
    feed_count = _count_lines_cached(feed_path, ttl)
    feed = read_jsonl_last(feed_path, n=10)

    def _feed_row(row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ts": row.get("ts"),
            "symbol": row.get("symbol"),
            "judge_decision": row.get("judge_decision"),
            "side": row.get("side"),
            "confidence": _num(row.get("confidence")),
            "model_used": row.get("model_used"),
            "fallback": row.get("fallback"),
            "regime": row.get("regime"),
            "judge_rationale": (str(row.get("judge_rationale") or ""))[:240] or None,
        }

    out["council_feed_lines"] = feed_count
    out["council_feed_recent"] = [_feed_row(r) for r in feed]
    if feed:
        last = feed[-1]
        out["council_feed"] = {
            "count_last_read": len(feed),
            "total_lines": feed_count,
            "last": _feed_row(last),
        }
    else:
        out["council_feed"] = None

    mem_path = os.path.join(dca_dir, "agi_memory.jsonl")
    mem_count = _count_lines_cached(mem_path, ttl)
    mem = read_jsonl_last(mem_path, n=10)
    if mem:
        lessons = []
        for m in reversed(mem):
            lessons.append({
                "ts": m.get("ts"),
                "symbol": m.get("symbol"),
                "side": m.get("side"),
                "playbook": m.get("playbook"),
                "pnl_usc": _num(m.get("pnl_usc")),
                "lesson": (str(m.get("lesson") or ""))[:260],
                "root_cause": (str(m.get("root_cause") or ""))[:200] or None,
                "source": "dca-bot/agi_memory.jsonl",
            })
        out["memory"] = {"recent": lessons, "count_last_read": len(mem), "count": mem_count}
    else:
        out["memory"] = {"recent": [], "count_last_read": 0, "count": mem_count} if mem_count else None

    for key, fname in (("xau", "xau_scalper.log"), ("btc", "btc_scalper.log")):
        p = os.path.join(dca_dir, fname)
        if os.path.isfile(p):
            st = _stat_key(p)
            mtime = (st[1] / 1e9) if st else None
            out["logs"][key] = {
                "file": fname,
                "size": st[2] if st else None,
                "age_sec": int(now - mtime) if mtime else None,
                "tail": _read_tail_lines(p, n=5),
            }
    return out


# -------------------------------------------------------------- gold daemon
def locate_gold_runtime_dir(cfg: Dict[str, Any]) -> Optional[str]:
    src_cfg = cfg.get("sources") or {}
    explicit = os.environ.get("GOLD_WORKSPACE_ROOT") or src_cfg.get("gold_runtime_dir") or ""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parent = os.path.dirname(here)
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    candidates.extend([here, parent])
    try:
        for name in sorted(os.listdir(parent)):
            p = os.path.join(parent, name)
            if os.path.isdir(p) and os.path.realpath(p) != os.path.realpath(here):
                candidates.append(p)
    except OSError:
        pass
    best: Optional[tuple] = None
    for c in candidates:
        hb = os.path.join(c, "data", "autonomous_daemon_heartbeat.json")
        st = os.path.join(c, "_status.json")
        marker = hb if os.path.isfile(hb) else (st if os.path.isfile(st) else None)
        if not marker:
            continue
        try:
            mtime = os.path.getmtime(marker)
        except OSError:
            continue
        if best is None or mtime > best[0]:
            best = (mtime, c)
    return best[1] if best else None


def _read_gold_db(runtime_dir: str, now: float) -> Dict[str, Any]:
    data_dir = os.path.join(runtime_dir, "data")
    out: Dict[str, Any] = {"available": False, "path": None, "live_executions": [], "audit_events": [], "error": None}
    if not os.path.isdir(data_dir):
        out["error"] = "data dir missing"
        return out
    candidates: List[str] = []
    try:
        for f in sorted(os.listdir(data_dir)):
            if f.endswith(".db") and not f.endswith(("-wal", "-shm")):
                candidates.append(os.path.join(data_dir, f))
    except OSError as exc:
        out["error"] = str(exc)[:120]
        return out
    if not candidates:
        out["error"] = "no .db file"
        return out
    candidates.sort(key=lambda p: (0 if os.path.basename(p) == "gold_trading_state.db" else 1, p))
    db_path = candidates[0]
    out["path"] = db_path
    # Avoid re-parsing a 200KB+ WAL db on every poll: cache for 3s by mtime.
    key = f"{db_path}|{os.path.getmtime(db_path) if os.path.exists(db_path) else 0}"
    now_cached = time.time()
    with _LOCK:
        c = _FILE_CACHE.get("sqlite:" + db_path)
        if c and c.get("key") == key and (now_cached - c.get("ts", 0)) < 3.0:
            return c.get("value")
    con = None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
        cur = con.cursor()
        tables = {r[0] for r in cur.execute("select name from sqlite_master where type='table'")}
        if "live_executions" in tables:
            for row in cur.execute(
                "select symbol, action, lot, executed_price, stop_loss, take_profit, retcode, executed_at "
                "from live_executions order by id desc limit 5"
            ):
                out["live_executions"].append({
                    "symbol": row[0], "action": row[1], "lot": _num(row[2]), "price": _num(row[3]),
                    "sl": _num(row[4]), "tp": _num(row[5]), "retcode": row[6], "executed_at": row[7],
                })
        if "audit_events" in tables:
            for row in cur.execute(
                "select created_at, event_type, symbol, action, approved, venue, payload_json "
                "from audit_events order by id desc limit 8"
            ):
                payload_summary = ""
                try:
                    pj = json.loads(row[6] or "{}")
                    if isinstance(pj, dict):
                        bits = []
                        if pj.get("strategy_id"):
                            bits.append(str(pj["strategy_id"]))
                        if pj.get("risk_rejected_reasons"):
                            bits.append("; ".join(str(x) for x in pj["risk_rejected_reasons"])[:200])
                        if pj.get("lot") is not None:
                            bits.append(f"lot={pj.get('lot')}")
                        payload_summary = " | ".join(bits)[:280]
                except Exception:  # noqa: BLE001
                    payload_summary = str(row[6] or "")[:200]
                out["audit_events"].append({
                    "created_at": row[0], "event_type": row[1], "symbol": row[2], "action": row[3],
                    "approved": bool(row[4]), "venue": row[5], "summary": payload_summary,
                })
        if "shadow_positions" in tables:
            n = cur.execute("select count(*) from shadow_positions where status='OPEN'").fetchone()[0]
            out["shadow_open"] = int(n)
        out["available"] = True
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"[:160]
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:  # noqa: BLE001
                pass
    with _LOCK:
        _FILE_CACHE["sqlite:" + db_path] = {"key": key, "ts": time.time(), "value": out}
    return out


def _collect_gold_daemon(cfg: Dict[str, Any], now: float) -> Dict[str, Any]:
    ttl = float((cfg.get("sources") or {}).get("dca_cache_ttl_sec", 5.0))
    runtime = locate_gold_runtime_dir(cfg)
    out: Dict[str, Any] = {"available": False, "runtime_dir": runtime, "heartbeat": None,
                           "status_file": None, "db": None, "errors": []}
    if not runtime:
        out["errors"].append("gold daemon runtime dir not found")
        return out
    out["available"] = True
    hb = read_json_cached(os.path.join(runtime, "data", "autonomous_daemon_heartbeat.json"), ttl)
    if isinstance(hb, dict):
        hb_ts = _parse_iso(hb.get("last_heartbeat_utc"))
        metrics = hb.get("metrics") if isinstance(hb.get("metrics"), dict) else {}
        acct = hb.get("mt5_account") if isinstance(hb.get("mt5_account"), dict) else {}
        cyc = hb.get("last_cycle_summary") if isinstance(hb.get("last_cycle_summary"), dict) else {}
        quote = hb.get("live_gold_quote") if isinstance(hb.get("live_gold_quote"), dict) else {}
        acts = hb.get("last_guardian_actions") if isinstance(hb.get("last_guardian_actions"), list) else []
        out["heartbeat"] = {
            "status": hb.get("status"),
            "pid": hb.get("pid"),
            "execution_mode": hb.get("execution_mode"),
            "magic_number": hb.get("magic_number"),
            "last_heartbeat_utc": hb.get("last_heartbeat_utc"),
            "age_sec": int(now - hb_ts) if hb_ts else None,
            "fresh": bool(hb_ts is not None and (now - hb_ts) <= 300),
            "metrics": {
                "cycles_completed": metrics.get("cycles_completed"),
                "guardian_checks_completed": metrics.get("guardian_checks_completed"),
                "live_orders_placed": metrics.get("live_orders_placed"),
                "live_positions_modified": metrics.get("live_positions_modified"),
                "last_error": metrics.get("last_error"),
            },
            "mt5_account": {
                "connected": acct.get("connected"),
                "login": acct.get("login"),
                "server": acct.get("server"),
                "currency": acct.get("currency"),
                "balance": _num(acct.get("broker_balance")),
                "equity": _num(acct.get("broker_equity")),
                "margin_free": _num(acct.get("broker_margin_free")),
                "open_positions_count": acct.get("open_positions_count"),
                "open_positions": (acct.get("open_positions") or [])[:5] if isinstance(acct.get("open_positions"), list) else [],
            } if acct else None,
            "live_gold_quote": {
                "symbol": quote.get("symbol"), "bid": _num(quote.get("bid")), "ask": _num(quote.get("ask")),
                "spread_points": _num(quote.get("spread_points")),
            } if quote else None,
            "last_cycle_summary": {
                "timestamp_utc": cyc.get("timestamp_utc"),
                "symbol": cyc.get("symbol"),
                "bid": _num(cyc.get("bid")), "ask": _num(cyc.get("ask")),
                "spread_points": _num(cyc.get("spread_points")),
                "detected_regime": cyc.get("detected_regime"),
                "m15_rsi14": _num(cyc.get("m15_rsi14")),
                "m15_atr14": _num(cyc.get("m15_atr14")),
                "candidate_strategy": cyc.get("candidate_strategy"),
                "candidate_action": cyc.get("candidate_action"),
                "candidate_confidence": _num(cyc.get("candidate_confidence")),
                "risk_approved": cyc.get("risk_approved"),
                "risk_venue": cyc.get("risk_venue"),
                "risk_rejected_reasons": cyc.get("risk_rejected_reasons") or [],
                "executed_ticket": cyc.get("executed_ticket"),
            } if cyc else None,
            "last_guardian_actions": acts[:3],
        }
    st = read_json_cached(os.path.join(runtime, "_status.json"), ttl)
    if isinstance(st, dict):
        out["status_file"] = {
            "timestamp_utc": st.get("timestamp_utc"),
            "execution_mode": st.get("execution_mode"),
            "portfolio_risk_state": st.get("portfolio_risk_state"),
        }
    out["db"] = _read_gold_db(runtime, now)
    return out


# ------------------------------------------------------------------ health
def probe_http(name: str, url: str, timeout: float = 1.2, ttl: float = 5.0) -> Dict[str, Any]:
    now = time.time()
    with _LOCK:
        c = _HEALTH_CACHE.get(name)
        if c and (now - c["ts"]) < ttl:
            return dict(c["data"])
    t0 = time.time()
    data: Dict[str, Any] = {"name": name, "url": url, "healthy": False, "latency_ms": 0, "error": None, "detail": None}
    try:
        req = urllib.request.Request(url, headers={"Authorization": "Bearer test"})
        with _OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data["latency_ms"] = int((time.time() - t0) * 1000)
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {}
            data["healthy"] = 200 <= resp.status < 300
            data["http_status"] = resp.status
            if isinstance(payload, dict):
                data["detail"] = {
                    "status": payload.get("status") or ("ok" if payload.get("ok") else None),
                    "service": payload.get("service"),
                    "models": len(payload.get("models") or []) if isinstance(payload.get("models"), list) else None,
                    "pending_jobs": payload.get("pending_jobs"),
                    "fcc_healthy": (payload.get("fcc") or {}).get("healthy") if isinstance(payload.get("fcc"), dict) else None,
                }
    except Exception as exc:  # noqa: BLE001
        data["latency_ms"] = int((time.time() - t0) * 1000)
        data["error"] = f"{type(exc).__name__}: {exc}"[:160]
    with _LOCK:
        _HEALTH_CACHE[name] = {"ts": time.time(), "data": data}
    return dict(data)


def collect_services(cfg: Dict[str, Any]) -> Dict[str, Any]:
    src_cfg = cfg.get("sources") or {}
    ttl = float(src_cfg.get("health_ttl_sec", 5.0))
    urls = src_cfg.get("services") or {}
    out = {}
    for name in ("fcc", "laya", "bridge"):
        url = urls.get(name)
        if url:
            out[name] = probe_http(name, url, timeout=1.2, ttl=ttl)
        else:
            out[name] = {"name": name, "healthy": False, "error": "not configured", "latency_ms": 0}
    return out


def collect_existing_systems(cfg: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    out: Dict[str, Any] = {"collected_at": _iso(now), "read_only": True, "errors": []}
    try:
        out["dca_bot"] = _collect_dca_bot(cfg, now)
    except Exception as exc:  # noqa: BLE001
        out["dca_bot"] = {"available": False, "error": f"{type(exc).__name__}: {exc}"[:160], "symbols": {}}
        out["errors"].append("dca_bot")
    try:
        out["gold_daemon"] = _collect_gold_daemon(cfg, now)
    except Exception as exc:  # noqa: BLE001
        out["gold_daemon"] = {"available": False, "error": f"{type(exc).__name__}: {exc}"[:160]}
        out["errors"].append("gold_daemon")
    try:
        out["services"] = collect_services(cfg)
    except Exception as exc:  # noqa: BLE001
        out["services"] = {"error": f"{type(exc).__name__}: {exc}"[:160]}
        out["errors"].append("services")
    return out


class ExistingSystems:
    """Class facade over the read-only collectors (used by TradingWebApp)."""

    read_only = True

    def __init__(self, cfg: Dict[str, Any], clock=time.time, repo_root: Optional[str] = None):
        self.cfg = cfg
        self.clock = clock
        self.repo_root = repo_root

    def collect(self, force: bool = False) -> Dict[str, Any]:
        return collect_existing_systems(self.cfg, now=self.clock())

    def health_only(self) -> Dict[str, Any]:
        return collect_services(self.cfg)
