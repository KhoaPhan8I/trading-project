"""Aggregate read-only status of every local trading system into one view.

Defensive: any missing key / bad type becomes an "offline/unknown" card rather
than an exception. Never writes to or controls any external system.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .existing_systems import _parse_iso, _iso  # local helpers


def _f(v: Any) -> Optional[float]:
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def _age(now_ts: float, iso_value: Any) -> Optional[int]:
    ts = _parse_iso(iso_value)
    if ts is None:
        return None
    return max(0, int(now_ts - ts))


def _card(cid: str, name: str, status: str, status_label: str, last_updated: Optional[str],
          age_sec: Optional[int], summary: str, metrics: Dict[str, Any],
          errors: Optional[List[str]] = None, warnings: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "id": cid, "name": name, "status": status, "status_label": status_label,
        "dot": status, "last_updated": last_updated, "age_sec": age_sec,
        "summary": summary, "metrics": metrics,
        "errors": list(errors or []), "warnings": list(warnings or []),
    }


def _normalize_real_positions(live_positions: List[Dict[str, Any]], gold_positions: List[Dict[str, Any]],
                              source: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for p in live_positions or []:
        if not isinstance(p, dict):
            continue
        out.append({
            "source": source, "ticket": p.get("ticket"), "symbol": p.get("symbol"),
            "side": str(p.get("side") or p.get("type") or "?").upper(),
            "volume": _f(p.get("volume")) or _f(p.get("lot")) or _f(p.get("volume_current")) or 0.0,
            "profit": _f(p.get("profit")) or _f(p.get("pnl")) or 0.0,
            "entry": _f(p.get("entry")) or _f(p.get("price_open")),
        })
    if out:
        return out
    for p in gold_positions or []:
        if not isinstance(p, dict):
            continue
        out.append({
            "source": "gold_daemon.mt5_account", "ticket": p.get("ticket"), "symbol": p.get("symbol"),
            "side": str(p.get("type") or p.get("side") or "?").upper(),
            "volume": _f(p.get("volume")) or _f(p.get("lot")) or 0.0,
            "profit": _f(p.get("profit")) or _f(p.get("pnl")) or 0.0,
            "entry": _f(p.get("price_open")) or _f(p.get("entry")),
        })
    return out


def aggregate_systems(existing: Optional[Dict[str, Any]], paper: Optional[Dict[str, Any]] = None,
                      fcc: Optional[Dict[str, Any]] = None, mt5: Optional[Dict[str, Any]] = None,
                      live_account: Optional[Dict[str, Any]] = None,
                      live_positions: Optional[List[Dict[str, Any]]] = None,
                      auto: Optional[Dict[str, Any]] = None,
                      now_ts: Optional[float] = None,
                      now_iso: Optional[str] = None) -> Dict[str, Any]:
    existing = existing or {}
    paper = paper or {}
    fcc = fcc or {}
    mt5 = mt5 or {}
    dca = existing.get("dca_bot") or {}
    gold = existing.get("gold_daemon") or {}
    svc = existing.get("services") or {}
    now_ts = float(now_ts) if now_ts is not None else None
    generated = now_iso or (_iso(now_ts) if now_ts is not None else None)
    cards: List[Dict[str, Any]] = []
    errors: List[str] = list(existing.get("errors") or [])
    warnings: List[str] = []

    # 1. trading_web PAPER
    stats = paper.get("stats") or {}
    positions = paper.get("positions") or []
    paper_pos_volume = round(sum(_f(p.get("lot")) or 0.0 for p in positions), 4)
    paper_pos_pnl = round(sum(_f(p.get("pnl")) or 0.0 for p in positions), 4)
    auto = auto or {}
    cards.append(_card(
        "paper", "trading_web · PAPER", "ok" if paper else "bad",
        "ĐANG CHẠY" if paper else "KHÔNG CÓ DỮ LIỆU",
        generated, 0,
        f"{len(positions)} vị thế mở · PnL đóng {_f(stats.get('total_pnl')) or 0.0:+.2f}",
        {
            "equity": paper.get("equity"), "balance": paper.get("balance"),
            "floating_pnl": paper.get("floating_pnl"),
            "positions_open": len(positions), "volume_open": paper_pos_volume,
            "floating_positions_pnl": paper_pos_pnl,
            "closed_trades": stats.get("total_closed"), "winrate": stats.get("winrate"),
            "total_pnl": stats.get("total_pnl"), "total_pnl_r": stats.get("total_pnl_r"),
            "streak": stats.get("streak"),
            "auto_enabled": auto.get("enabled"), "auto_interval_sec": auto.get("interval_sec"),
            "auto_next_cycle_at": auto.get("next_cycle_at_iso"),
            "auto_last_cycle_at": auto.get("last_cycle_at_iso"),
            "auto_last_error": auto.get("last_error"),
        },
        [], [] if paper else ["paper view unavailable"],
    ))

    # 2. dca-bot lanes
    dca_syms = dca.get("symbols") or {}
    for sym, lane in (("XAUUSDc", "xau_scalper"), ("BTCUSDc", "btc_scalper")):
        d = dca_syms.get(sym) or {}
        if not isinstance(d, dict) or not d.get("telemetry_present"):
            err = f"telemetry {lane}_telemetry.json thiếu hoặc dca-bot chưa chạy"
            cards.append(_card(
                f"dca_{sym}", f"dca-bot · {sym}", "bad", "KHÔNG CÓ DỮ LIỆU",
                None, None, "Không đọc được telemetry lane này.",
                {"lane": lane, "running": False, "positions": 0, "floating_pnl": None, "last_update": None},
                [err], [],
            ))
            if not dca.get("available"):
                warnings.append("dca-bot directory not found")
            continue
        fresh = bool(d.get("fresh"))
        c = d.get("council") or {}
        sig = d.get("signal") or {}
        stt = d.get("state") or {}
        status = "ok" if fresh else "warn"
        label = "ĐANG CHẠY" if fresh else "DỮ LIỆU CŨ"
        errs: List[str] = []
        wrns: List[str] = []
        if not fresh:
            wrns.append(f"telemetry cũ {d.get('age_sec')}s")
        if d.get("entry_block"):
            wrns.append(f"entry_block: {d.get('entry_block')}")
        open_slots = d.get("open_slots")
        pending = d.get("pending_slots")
        floating = _f(d.get("lane_floating"))
        realized = _f(d.get("lane_realized_today"))
        decision = c.get("judge_decision") or sig.get("side") or "—"
        cards.append(_card(
            f"dca_{sym}", f"dca-bot · {sym}", status, label,
            d.get("ts"), d.get("age_sec"),
            f"{decision} · {d.get('regime') or '—'} · float {floating if floating is not None else '—'}",
            {
                "lane": lane, "running": fresh, "last_update": d.get("ts"),
                "positions": open_slots if open_slots is not None else 0,
                "pending_slots": pending, "volume_open": None,
                "floating_pnl": floating, "realized_today": realized,
                "equity": d.get("equity"), "effective_lot": d.get("effective_lot"),
                "trades_today": stt.get("trades"), "state_realized": stt.get("realized"),
                "decision": decision, "side": c.get("side") or sig.get("side"),
                "regime": d.get("regime"), "htf_bias": d.get("htf_bias"),
                "confidence": c.get("confidence"), "model": c.get("model_used"),
                "entry_block": d.get("entry_block"),
                "rationale": c.get("judge_rationale") or sig.get("reason"),
            },
            errs, wrns,
        ))

    # 3. gold_trading_system daemon
    hb = gold.get("heartbeat") if isinstance(gold, dict) else None
    if not hb:
        cards.append(_card(
            "gold_daemon", "gold_trading_system daemon", "bad", "KHÔNG TÌM THẤY RUNTIME",
            None, None, "Không thấy autonomous_daemon_heartbeat.json.",
            {"available": False}, list(gold.get("errors") or ["daemon runtime not found"]) if isinstance(gold, dict) else [], [],
        ))
        warnings.append("gold_trading_system runtime not found")
    else:
        acct = hb.get("mt5_account") or {}
        metrics = hb.get("metrics") or {}
        cyc = hb.get("last_cycle_summary") or {}
        quote = hb.get("live_gold_quote") or {}
        is_running = bool(hb.get("fresh")) and "RUNNING" in str(hb.get("status") or "").upper()
        status = "ok" if is_running else "warn"
        errs = [str(metrics.get("last_error"))] if metrics.get("last_error") else []
        wrns = []
        if not hb.get("fresh"):
            wrns.append(f"heartbeat cũ {hb.get('age_sec')}s")
        if cyc.get("risk_rejected_reasons"):
            wrns.append("risk reject: " + "; ".join(str(x) for x in cyc.get("risk_rejected_reasons")[:3]))
        cards.append(_card(
            "gold_daemon", "gold_trading_system daemon", status, "ĐANG CHẠY" if is_running else "CẢNH BÁO",
            hb.get("last_heartbeat_utc"), hb.get("age_sec"),
            f"{hb.get('status') or 'UNKNOWN'} · {hb.get('execution_mode') or '—'}",
            {
                "status": hb.get("status"), "execution_mode": hb.get("execution_mode"),
                "pid": hb.get("pid"), "last_update": hb.get("last_heartbeat_utc"),
                "cycles_completed": metrics.get("cycles_completed"),
                "live_orders_placed": metrics.get("live_orders_placed"),
                "account_login": acct.get("login"), "account_server": acct.get("server"),
                "balance": acct.get("balance"), "equity": acct.get("equity"),
                "currency": acct.get("currency"),
                "open_positions_count": acct.get("open_positions_count"),
                "quote": (f"{quote.get('bid')}/{quote.get('ask')}" if quote else None),
                "spread_points": quote.get("spread_points"),
                "regime": cyc.get("detected_regime"),
                "candidate_action": cyc.get("candidate_action"),
                "live_executions": len((gold.get("db") or {}).get("live_executions") or []),
            },
            errs, wrns,
        ))

    # 4. local services (FCC, Laya, onchart bridge)
    svc_meta = {
        "fcc": ("fcc", "FCC gateway · :8082"),
        "laya": ("laya", "Laya · :8090"),
        "bridge": ("onchart", "Onchart bridge · :8099"),
    }
    for key, (cid, title) in svc_meta.items():
        s = svc.get(key) or {}
        healthy = bool(s.get("healthy"))
        detail = s.get("detail") if isinstance(s.get("detail"), dict) else {}
        metrics = {
            "url": s.get("url"), "latency_ms": s.get("latency_ms"),
            "http_status": s.get("http_status"),
            "service": detail.get("service"), "status": detail.get("status"),
            "models": detail.get("models"),
        }
        errs = []
        if key == "fcc":
            metrics.update({"model": fcc.get("model") or "", "healthy_app_side": bool(fcc.get("healthy")),
                            "latency_app_side_ms": fcc.get("latency_ms")})
            if fcc.get("error"):
                errs.append(str(fcc.get("error")))
            elif s.get("error"):
                errs.append(str(s.get("error")))
        elif s.get("error"):
            errs.append(str(s.get("error")))
        cards.append(_card(
            cid, title, "ok" if healthy else "bad", "ONLINE" if healthy else "OFFLINE",
            existing.get("collected_at"), None,
            f"{s.get('latency_ms') or 0}ms" + (f" · {detail.get('service')}" if detail.get("service") else ""),
            metrics, errs, [],
        ))

    # 5. MT5 read-only adapter
    mt5_ok = bool(mt5.get("available"))
    cards.append(_card(
        "mt5", "MT5 read-only bridge", "ok" if mt5_ok else "warn", "LIVE READ-ONLY" if mt5_ok else "KHÔNG KHẢ DỤNG",
        generated, 0,
        f"python {mt5.get('python') or '—'}" if mt5_ok else (mt5.get("error") or "fallback feed/DEMO"),
        {"available": mt5_ok, "python": mt5.get("python"), "source": mt5.get("source"),
         "read_only": True, "orders": len(mt5.get("orders") or [])},
        [], [] if mt5_ok else ["MT5 không khả dụng — dùng feed snapshot/DEMO"],
    ))

    # ------------------------------------------------------------- exposure
    paper_exposure = {
        "positions_count": len(positions),
        "volume": paper_pos_volume,
        "floating_pnl": paper_pos_pnl,
        "balance": _f(paper.get("balance")),
        "equity": _f(paper.get("equity")),
        "realized_pnl": _f((paper.get("stats") or {}).get("total_pnl")),
    }
    gold_positions = ((hb or {}).get("mt5_account") or {}).get("open_positions") if hb else []
    real_pos = _normalize_real_positions(live_positions or [], gold_positions or [],
                                         "mt5_live" if live_positions else "gold_daemon")
    real_exposure = {
        "positions_count": len(real_pos),
        "volume": round(sum(p["volume"] for p in real_pos), 4),
        "floating_pnl": round(sum(p["profit"] for p in real_pos), 4),
        "positions": real_pos,
        "source": "MT5_LIVE (read-only)" if live_positions else ("gold_daemon heartbeat" if real_pos else "none"),
        "available": bool(live_positions) or bool(mt5_ok) or bool(hb),
    }
    accounts: List[Dict[str, Any]] = []
    gold_acct = (hb or {}).get("mt5_account") if hb else None
    if isinstance(gold_acct, dict) and gold_acct.get("login"):
        accounts.append({
            "source": "gold_daemon", "login": gold_acct.get("login"), "server": gold_acct.get("server"),
            "currency": gold_acct.get("currency"), "balance": gold_acct.get("balance"),
            "equity": gold_acct.get("equity"), "open_positions_count": gold_acct.get("open_positions_count"),
        })
    if isinstance(live_account, dict) and live_account:
        accounts.append({
            "source": "mt5_live", "login": live_account.get("login"), "server": live_account.get("server"),
            "currency": live_account.get("currency"), "balance": live_account.get("balance"),
            "equity": live_account.get("equity"), "open_positions_count": len(real_pos),
        })
    by_symbol: Dict[str, Dict[str, Any]] = {}
    for p in positions:
        sym = str(p.get("symbol") or "?")
        row = by_symbol.setdefault(sym, {"symbol": sym, "paper_positions": 0, "real_positions": 0,
                                         "paper_volume": 0.0, "real_volume": 0.0,
                                         "paper_pnl": 0.0, "real_pnl": 0.0})
        row["paper_positions"] += 1
        row["paper_volume"] = round(row["paper_volume"] + (_f(p.get("lot")) or 0.0), 4)
        row["paper_pnl"] = round(row["paper_pnl"] + (_f(p.get("pnl")) or 0.0), 4)
    for p in real_pos:
        sym = str(p.get("symbol") or "?")
        row = by_symbol.setdefault(sym, {"symbol": sym, "paper_positions": 0, "real_positions": 0,
                                         "paper_volume": 0.0, "real_volume": 0.0,
                                         "paper_pnl": 0.0, "real_pnl": 0.0})
        row["real_positions"] += 1
        row["real_volume"] = round(row["real_volume"] + (p.get("volume") or 0.0), 4)
        row["real_pnl"] = round(row["real_pnl"] + (p.get("profit") or 0.0), 4)
    exposure = {
        "paper": paper_exposure,
        "real": real_exposure,
        "combined": {
            "positions_count": paper_exposure["positions_count"] + real_exposure["positions_count"],
            "paper_positions_count": paper_exposure["positions_count"],
            "real_positions_count": real_exposure["positions_count"],
            "volume": round(paper_pos_volume + real_exposure["volume"], 4),
            "floating_pnl": round(paper_pos_pnl + real_exposure["floating_pnl"], 4),
        },
        "accounts": accounts,
        "by_symbol": sorted(by_symbol.values(), key=lambda r: r["symbol"]),
        "note": "PAPER là mô phỏng; real là vị thế đọc read-only từ MT5/gold daemon. Không hệ thống nào bị điều khiển từ đây.",
    }

    # ----------------------------------------------------------------- feeds
    feed_recent = dca.get("council_feed_recent")
    if not isinstance(feed_recent, list):
        last = (dca.get("council_feed") or {}).get("last")
        feed_recent = [last] if last else []
    mem_recent = ((dca.get("memory") or {}).get("recent") or [])
    feeds = {
        "council_feed": {
            "path": "agi_council_feed.jsonl", "count": dca.get("council_feed_lines"),
            "latest": list(reversed(feed_recent))[:12],
        },
        "memory": {
            "path": "agi_memory.jsonl", "count": (dca.get("memory") or {}).get("count"),
            "latest": list(mem_recent)[:12],
        },
    }

    # errors/warnings enriched from cards
    for c in cards:
        for e in c.get("errors") or []:
            if e and e not in errors and c["status"] == "bad":
                errors.append(f"{c['id']}: {e}")
        for w in c.get("warnings") or []:
            if w and w not in warnings:
                warnings.append(f"{c['id']}: {w}")

    return {
        "ok": True, "read_only": True,
        "collected_at": existing.get("collected_at"),
        "generated_at": generated,
        "cards": cards,
        "exposure": exposure,
        "feeds": feeds,
        "errors": errors,
        "warnings": warnings,
        # backward-compatible raw blocks
        "dca_bot": dca,
        "gold_daemon": gold,
        "services": svc,
        "mt5": mt5,
        "fcc": fcc,
    }
