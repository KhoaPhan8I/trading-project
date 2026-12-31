"""Grounded prompt builder for the read-only "Hỏi AGI" chat advisor.

Pure functions: no network, no trading side effects. The caller passes a
snapshot built from the current market/indicators/verdict/positions/risk/memory
and gets back (system_prompt, user_prompt) for the FCC client.
"""
from __future__ import annotations

from typing import Any, Dict, List

from .structure import structure_summary_text

ASK_SYSTEM_PROMPT = (
    "Bạn là cố vấn AGI của AGI Trading Terminal (chế độ PAPER mặc định, dữ liệu read-only). "
    "Chỉ trả lời dựa trên SNAPSHOT được cung cấp; nếu thiếu dữ liệu hãy nói rõ là thiếu. "
    "Không hứa hẹn lợi nhuận, không bịa giá/tin tức ngoài snapshot. "
    "Bạn KHÔNG thực hiện lệnh: mọi câu trả lời chỉ là tư vấn/phân tích. "
    "Trả lời bằng tiếng Việt, ngắn gọn, có cấu trúc (nhận định → lý do → rủi ro cần chú ý → gợi ý theo dõi)."
)


def _f(v: Any) -> Any:
    try:
        x = float(v)
        if x != x:
            return None
        return round(x, 6)
    except (TypeError, ValueError):
        return None


def build_ask_prompt(snapshot: Dict[str, Any], question: str,
                     lessons: List[Dict[str, Any]] | None = None) -> tuple[str, str]:
    """Build grounded (system, user) prompts from an app snapshot."""
    snap = snapshot or {}
    market = snap.get("market") or {}
    indicators = snap.get("indicators") or {}
    structure = snap.get("structure") or {}
    council = snap.get("council") or {}
    latest = council.get("latest") or {}
    account = snap.get("account") or {}
    risk = snap.get("risk") or {}
    positions = snap.get("positions") or []
    paper_stats = snap.get("paper_stats") or {}
    systems = snap.get("systems") or {}
    mt5 = systems.get("mt5") or {}
    auto = snap.get("auto") or {}
    lines: List[str] = [
        f"THỜI ĐIỂM (UTC): {snap.get('server_time') or '—'} · CHẾ ĐỘ: {snap.get('mode') or 'PAPER'}",
        f"SYMBOL: {snap.get('watched', {}).get('symbol') if isinstance(snap.get('watched'), dict) else (market.get('symbol') or '—')} "
        f"· KHUNG: {snap.get('watched', {}).get('timeframe') if isinstance(snap.get('watched'), dict) else (market.get('timeframe') or '—')}",
        f"NGUỒN DỮ LIỆU: {market.get('source')} ({market.get('source_label')}) · is_live={market.get('is_live')} · "
        f"is_demo={market.get('is_demo')} · stale={market.get('stale')} · age_sec={market.get('age_sec')} · note={market.get('note')}",
        f"GIÁ: bid={_f(market.get('bid'))} ask={_f(market.get('ask'))} mid={_f(market.get('mid'))} "
        f"spread={_f(market.get('spread'))} spread_points={_f(market.get('spread_points'))} change_pct={_f(market.get('change_pct'))}",
        f"CHỈ BÁO: ema20={_f(indicators.get('ema20_last'))} ema50={_f(indicators.get('ema50_last'))} "
        f"rsi14={_f(indicators.get('rsi14'))} atr14={_f(indicators.get('atr14'))} adx14={_f(indicators.get('adx14'))} "
        f"trend={indicators.get('trend')}",
        f"CẤU TRÚC THỊ TRƯỜNG (closed candles, no lookahead): {structure_summary_text(structure)}",
    ]
    zones = structure.get("zones") or []
    if zones:
        ztxt = "; ".join(f"{z.get('kind')} {z.get('bottom')}–{z.get('top')} (touches {z.get('touches')}, active={z.get('active')})"
                         for z in zones[:5])
        lines.append(f"VÙNG CUNG/CẦU: {ztxt}")
    ev = (structure.get("events") or [])[-4:]
    if ev:
        etxt = "; ".join(f"{e.get('kind')} {e.get('dir')} break {e.get('price')} tại bar {e.get('idx')}" for e in ev)
        lines.append(f"BOS/CHoCH GẦN NHẤT: {etxt}")

    if latest:
        r = latest.get("risk") or {}
        agents = []
        for a in (latest.get("council") or [])[:5]:
            if isinstance(a, dict):
                agents.append(f"{a.get('role')}={a.get('stance')}({_f(a.get('confidence'))})")
        lines += [
            f"QUYẾT ĐỊNH HỘI ĐỒNG MỚI NHẤT: action={latest.get('action')} side={latest.get('side')} "
            f"entry={_f(latest.get('entry'))} sl={_f(latest.get('sl'))} tp={_f(latest.get('tp'))} lot={_f(latest.get('lot'))} "
            f"confidence={_f(latest.get('confidence'))} uncertainty={_f(latest.get('uncertainty'))} regime={latest.get('regime')} "
            f"created_at={latest.get('created_at')}",
            f"RISK VETO: veto={r.get('veto')} approved={r.get('approved')} reasons={r.get('veto_reasons')} "
            f"caps={r.get('caps_applied')} rr={_f(r.get('rr'))}",
            f"AGENTS: {', '.join(agents) if agents else '—'}",
            f"LÝ DO HỘI ĐỒNG: {str(latest.get('rationale') or '')[:700]}",
            f"TÓM TẮT VI: {latest.get('summary_vi') or '—'}",
        ]
    else:
        lines.append("QUYẾT ĐỊNH HỘI ĐỒNG: chưa có (chưa chạy hội đồng hoặc đã reset) — không được bịa tín hiệu.")

    lines += [
        f"TÀI KHOẢN PAPER: equity={_f(account.get('equity'))} balance={_f(account.get('balance'))} "
        f"floating_pnl={_f(account.get('floating_pnl'))} currency={account.get('currency')}",
        f"VỊ THẾ PAPER ĐANG MỞ ({len(positions)}): " + (
            "; ".join(f"{p.get('symbol')} {p.get('side')} {p.get('lot')} lot entry={_f(p.get('entry'))} "
                      f"sl={_f(p.get('sl'))} tp={_f(p.get('tp'))} pnl={_f(p.get('pnl'))}" for p in positions[:5])
            if positions else "không có"),
        f"VỊ THẾ LIVE MT5 (read-only): {len((account.get('live_positions') or []))} · nguồn MT5={mt5.get('available')}",
        f"THỐNG KÊ PAPER: closed={paper_stats.get('total_closed')} wins={paper_stats.get('wins')} losses={paper_stats.get('losses')} "
        f"winrate={_f(paper_stats.get('winrate'))} total_pnl={_f(paper_stats.get('total_pnl'))} total_pnl_r={_f(paper_stats.get('total_pnl_r'))}",
        f"AUTO-CYCLE: enabled={auto.get('enabled')} interval_sec={auto.get('interval_sec')} "
        f"effective_symbols={auto.get('effective_symbols')} backing_off={auto.get('backing_off')} last_error={auto.get('last_error')}",
        f"RISK HIỆN TẠI: {risk.get('current')}",
        f"RISK LIMITS: {risk.get('limits')}",
    ]
    lessons = lessons or (snap.get("journal") or {}).get("memory_lessons") or []
    if lessons:
        lines.append("BÀI HỌC GẦN ĐÂY (từ PAPER đã đóng):")
        for l in lessons[:5]:
            if isinstance(l, dict):
                lines.append(f"  - {l.get('symbol')} {l.get('side')} {l.get('outcome')} {_f(l.get('pnl_r'))}R: {str(l.get('lesson') or '')[:200]}")
    lines.append("GHI CHÚ AN TOÀN: LIVE execution mặc định TẮT; app chỉ tư vấn, không gửi lệnh thật.")
    context = "\n".join(lines)
    q = str(question or "").strip()[:2000]
    user = (
        "SNAPSHOT HIỆN TẠI (dữ liệu thực từ hệ thống local, read-only):\n"
        f"{context}\n\n"
        f"CÂU HỎI CỦA NGƯỜI DÙNG: {q}\n\n"
        "Hãy trả lời trực tiếp câu hỏi trên dựa đúng vào snapshot; nêu rõ nếu dữ liệu là DEMO hoặc thiếu."
    )
    return ASK_SYSTEM_PROMPT, user
