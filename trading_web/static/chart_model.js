/* Pure data -> chart mapping for the Superchart. No DOM, loadable in Node for the mapping check:
   node -e "const m=require('./trading_web/static/chart_model.js'); const c=require('./candles.json'); console.log(m.candles(c).at(-1), c.bars.at(-1))" */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.ChartModel = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const C = {
    ema20: "#22d3ee", ema50: "#f59e0b", rsi: "#c084fc", band: "#a78bfa",
    volUp: "rgba(22,199,132,0.38)", volDown: "rgba(244,63,94,0.38)",
    swingHigh: "#fca5a5", swingLow: "#86efac",
    bosBull: "#34d399", chochBull: "#c4b5fd", bosBear: "#fb7185", chochBear: "#f0abfc",
    entry: "#60a5fa", sl: "#fb7185", tp: "#34d399", paper: "#38bdf8", live: "#f472b6",
    win: "#34d399", loss: "#fb7185", flat: "#94a3b8",
  };
  const ORDER_KIND = { 2: "BUY LIMIT", 3: "SELL LIMIT", 4: "BUY STOP", 5: "SELL STOP" };

  const pos = (v) => { const x = Number(v); return isFinite(x) && x > 0 ? x : null; };

  // Lightweight Charts draws Unix times as UTC; adding the local offset shows local wall-clock time.
  const shift = (c) => { const b = (c.bars || [])[(c.bars || []).length - 1]; return b ? -new Date(b.t * 1000).getTimezoneOffset() * 60 : 0; };
  const time = (c, t) => t + shift(c);

  function candles(c) {
    const s = shift(c);
    return (c.bars || []).map((b) => ({ time: b.t + s, open: b.o, high: b.h, low: b.l, close: b.c }));
  }

  function volume(c) {
    const s = shift(c);
    return (c.bars || []).map((b) => ({ time: b.t + s, value: b.v, color: b.c >= b.o ? C.volUp : C.volDown }));
  }

  // Plots a per-bar array (None values skipped), e.g. indicators.rsi14_series.
  function line(c, values) {
    const s = shift(c), bars = c.bars || [], out = [];
    (values || []).forEach((v, i) => { if (v != null && bars[i]) out.push({ time: bars[i].t + s, value: v }); });
    return out;
  }

  function atrBand(c, k) {
    const ind = c.indicators || {}, s = shift(c), out = [], width = k || 2;
    (c.bars || []).forEach((b, i) => {
      const mid = ind.ema20 && ind.ema20[i], atr = ind.atr14_series && ind.atr14_series[i];
      if (mid != null && atr != null) out.push({ i, time: b.t + s, upper: mid + width * atr, lower: mid - width * atr });
    });
    return out;
  }

  // Index of the bar that contains epoch ``ts`` (last bar with t <= ts); null when before the loaded window.
  function barIndexAt(c, ts) {
    const bars = c.bars || [], t = pos(ts);
    if (!bars.length || t == null || t < bars[0].t) return null;
    let lo = 0, hi = bars.length - 1;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (bars[mid].t <= t) lo = mid; else hi = mid - 1; }
    return lo;
  }
  const barTimeAt = (c, ts) => { const i = barIndexAt(c, ts); return i === null ? null : c.bars[i].t + shift(c); };

  const appMagic = (st) => Number((st && st.live_auto && st.live_auto.magic) || (st && st.safety && st.safety.live_auto_magic));

  // Open positions of the app on this symbol: paper, plus live positions carrying the app magic.
  function positions(c, st) {
    const st1 = st || {}, sym = c.symbol, magic = appMagic(st1), out = [];
    const currency = (st1.account && st1.account.currency) || "USD";
    (st1.positions || []).forEach((p) => {
      if (p.symbol !== sym) return;
      out.push({ id: "paper:" + p.id, source: "PAPER", side: p.side, lot: p.lot, entry: pos(p.entry), sl: pos(p.sl), tp: pos(p.tp),
        profit: Number(p.pnl) || 0, currency, ts: pos(p.opened_ts) });
    });
    ((st1.account && st1.account.live_positions) || []).forEach((p) => {
      if (p.symbol !== sym || Number(p.magic) !== magic) return;
      out.push({ id: "live:" + p.ticket, source: "LIVE", side: p.side, lot: p.lot, entry: pos(p.entry), sl: pos(p.sl), tp: pos(p.tp),
        profit: Number(p.profit) || 0, currency: (st1.live_performance && st1.live_performance.currency) || currency, ts: pos(p.time) });
    });
    return out;
  }

  // Pending orders of the app on this symbol (live only: the paper broker fills at market, it has no pending orders).
  function pendingOrders(c, st) {
    const st1 = st || {}, magic = appMagic(st1);
    return (((st1.account && st1.account.live_orders) || [])).filter((o) => o.symbol === c.symbol && Number(o.magic) === magic)
      .map((o) => ({ side: o.side, kind: ORDER_KIND[o.type] || "LỆNH CHỜ", lot: o.volume_current, price: pos(o.price_open) }));
  }

  // The current plan = the latest council BUY/SELL decision for this symbol; null when vetoed or already traded.
  function plan(c, st) {
    const lv = c.levels, st1 = st || {};
    if (!lv || lv.from !== "COUNCIL" || lv.veto || !(lv.entry > 0)) return null;
    const traded = (p) => lv.id && p.decision_id === lv.id;
    if ((st1.positions || []).some(traded) || (st1.closed_trades || []).some(traded)) return null;
    return { side: lv.action || lv.side, entry: pos(lv.entry), sl: pos(lv.sl), tp: pos(lv.tp), lot: lv.lot, confidence: lv.confidence };
  }

  // Closed paper trades: BUY/SELL arrow at the entry bar, result marker at the exit bar.
  function tradeMarkers(c, st) {
    const out = [];
    (((st || {}).closed_trades) || []).forEach((t) => {
      if (t.symbol !== c.symbol) return;
      const tIn = barTimeAt(c, t.opened_ts), tOut = barTimeAt(c, t.closed_ts), buy = t.side === "BUY", r = Number(t.pnl_r) || 0;
      if (tIn != null) out.push({ time: tIn, position: buy ? "belowBar" : "aboveBar", shape: buy ? "arrowUp" : "arrowDown", color: buy ? C.tp : C.sl, text: (buy ? "MUA " : "BÁN ") + t.lot, size: 1 });
      if (tOut != null) out.push({ time: tOut, position: "inBar", shape: "circle", color: t.pnl > 0.01 ? C.win : t.pnl < -0.01 ? C.loss : C.flat, text: (r >= 0 ? "+" : "") + r.toFixed(2) + "R", size: 0.8 });
    });
    return out.sort((a, b) => a.time - b.time);
  }

  return { C, shift, time, candles, volume, line, atrBand, barIndexAt, barTimeAt, positions, pendingOrders, plan, tradeMarkers, appMagic };
});
