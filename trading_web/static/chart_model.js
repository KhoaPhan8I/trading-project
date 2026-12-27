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

  // Registry object kinds -> eye-toggle layer. The registry is the source of truth for the objects the
  // Agent drew; the legacy structure layers (zones, swings, events) are no longer drawn (one concept, one layer).
  const REGISTRY_LAYER = {
    order_block: "zones", fvg: "zones", liquidity_zone: "zones", price_zone: "zones", support_resistance: "zones", focus_region: "zones",
    bos_choch: "events", trendline: "events", horizontal_line: "events",
    entry_plan: "levels", signal_marker: "signals", liquidity_sweep: "signals", bias_marker: "signals",
  };
  const ZONE_KINDS = { order_block: 1, fvg: 1, liquidity_zone: 1, price_zone: 1, support_resistance: 1, focus_region: 1 };
  const TERMINAL = ["mitigated", "expired", "cancelled", "consumed"];

  // One drawable per registry object of the shown symbol, in registry order: {id, kind, symbol, timeframe,
  // layer, label, bias, state, terminal, coords, times}. ``coords`` keeps whichever numbers the registry
  // stored (null when absent); ``times`` is null unless the registry carries a time coordinate.
  function registryDrawables(c, objects) {
    const sym = c && c.symbol;
    return (objects || []).filter((o) => o && o.symbol === sym && REGISTRY_LAYER[o.kind]).map((o) => {
      const q = o.coords || {};
      const num = (v) => (v === null || v === undefined || v === "" || !isFinite(Number(v)) ? null : Number(v));
      const t0 = num(q.t0), t1 = num(q.t1);
      const times = t0 != null || t1 != null ? { t0: t0 == null ? null : t0 + shift(c), t1: t1 == null ? null : t1 + shift(c) } : null;
      return { id: o.id, kind: o.kind, symbol: o.symbol, timeframe: o.timeframe, layer: REGISTRY_LAYER[o.kind],
        label: o.label || "", bias: o.bias || "NEUTRAL", state: o.state || "active", terminal: TERMINAL.indexOf(o.state) >= 0,
        coords: { t0: t0, t1: t1, p0: num(q.p0), p1: num(q.p1), price: num(q.price) }, times };
    });
  }

  // Append-only activity merge: ``have`` is the seq -> event map already shown. Returns only the newer
  // events (seq > lastSeq), sorted by seq, so the feed never re-renders a node it already has.
  function activityMerge(have, events, lastSeq) {
    const floor = lastSeq == null ? 0 : Number(lastSeq), out = [];
    (events || []).forEach((e) => {
      if (!e || e.seq == null || e.seq <= floor || have[e.seq]) return;
      have[e.seq] = e;
      out.push(e);
    });
    out.sort((a, b) => a.seq - b.seq);
    return out;
  }

  // Phase 6b D5: the AI cursor from GET /api/chart/viewport
  // ({ok, only_view, viewport: {symbol, timeframe, …, ai_cursor: {t, price, action, label, updated_at}}, ai_cursor}).
  // ``payload`` is either that response or the inner viewport. Returns the bar index the Agent's current look
  // refers to plus the cursor price, or null when the cursor has no price or no bar to sit on (no viewport yet,
  // or t before the loaded window). A cursor with a price but no t sits on the last bar.
  function aiCursor(c, payload) {
    const outer = (payload && payload.viewport) || payload || {};
    const cur = (payload && payload.ai_cursor) || outer.ai_cursor || null;
    if (!cur || !c || !c.bars || !c.bars.length) return null;
    const price = Number(cur.price);
    if (cur.price === null || cur.price === undefined || !isFinite(price)) return null;
    const t = cur.t === null || cur.t === undefined || !isFinite(Number(cur.t)) ? null : Number(cur.t);
    const i = t === null ? c.bars.length - 1 : barIndexAt(c, t);
    if (i === null) return null;
    return { i, time: c.bars[i].t + shift(c), price: price, action: cur.action || "OBSERVING_ZONE", label: cur.label || "",
      updated_at: cur.updated_at || null, symbol: outer.symbol || null, timeframe: outer.timeframe || null };
  }
  // Short tag printed on the chart at the cursor: "AI · <action> · <label>", trimmed to 48 characters.
  const aiCursorText = (cur) => cur ? ("AI · " + String(cur.action || "OBSERVING_ZONE") + (cur.label ? " · " + cur.label : "")).slice(0, 48) : "";

  const findBar = (c, ts) => { const i = barIndexAt(c, ts); return i === null ? null : { i, t: c.bars[i].t + shift(c) }; };

  // Zone geometry in bar-index space, for the overlay primitive: {i0, i1, top, bottom}. ``i0`` is the first
  // bar at/after t0 (or 0 when the zone has no start time), ``i1`` is null when it runs to the right edge.
  function registryBoxes(c, drawables, layers) {
    const on = (k) => !layers || layers[k] !== false, out = [];
    (drawables || []).forEach((d) => {
      if (d.terminal || !ZONE_KINDS[d.kind] || !on(d.layer)) return;
      const q = d.coords, top = q.p1, bottom = q.p0;
      if (top == null || bottom == null || !(top > bottom)) return;
      let i0 = 0, i1 = null;
      if (d.times && d.times.t0 != null) {
        const b = findBar(c, d.times.t0 - shift(c));
        if (!b) return;
        i0 = b.i;
      }
      if (d.times && d.times.t1 != null) {
        const b = findBar(c, d.times.t1 - shift(c));
        if (b) i1 = b.i;
      }
      out.push({ id: d.id, kind: d.kind, bias: d.bias, label: d.label, i0, i1, top, bottom });
    });
    return out;
  }

  // Price-axis tags for registry horizontal lines and entry plans: [{id, price, color, text}], one per object.
  function registryTags(c, drawables, layers) {
    const on = (k) => !layers || layers[k] !== false, out = [];
    (drawables || []).forEach((d) => {
      if (d.terminal || !on(d.layer)) return;
      const q = d.coords;
      if (d.kind === "horizontal_line") {
        const px = q.price != null ? q.price : q.p0;
        if (px != null) out.push({ id: d.id, price: px, color: d.bias === "BULLISH" ? C.tp : d.bias === "BEARISH" ? C.sl : C.flat, text: d.label || "MỨC" });
      } else if (d.kind === "entry_plan") {
        const e = q.price != null ? q.price : q.p1;
        if (e == null) return;
        const side = /SELL/i.test(d.label || "") || d.bias === "BEARISH" ? "BÁN" : "MUA";
        out.push({ id: d.id, price: e, color: d.bias === "BEARISH" ? C.sl : C.tp, text: d.label || `KẾ HOẠCH ${side}` });
      }
    });
    return out;
  }

  // Series markers for the analysis marks: one per registry object with a time and a price (signal_marker is a
  // BUY/SELL arrow, entry_plan a flag, everything else a circle), colored by kind and bias. Terminal objects
  // stay listed with the flag so the chart can fade them.
  function registryMarkers(c, drawables) {
    const out = [];
    (drawables || []).forEach((d) => {
      if (ZONE_KINDS[d.kind]) return;
      const p = d.coords.price != null ? d.coords.price : d.coords.p1 != null ? d.coords.p1 : d.coords.p0;
      const t = d.times && (d.times.t1 != null ? d.times.t1 : d.times.t0);
      if (t == null || p == null) return;
      const bull = d.bias === "BULLISH", bear = d.bias === "BEARISH";
      const kindColor = d.kind === "signal_marker" ? (bear ? C.sl : C.tp)
        : d.kind === "entry_plan" ? C.entry
        : d.kind === "liquidity_sweep" ? C.band
        : d.kind === "bias_marker" ? (bull ? C.tp : bear ? C.sl : C.flat)
        : bull ? C.tp : bear ? C.sl : C.flat;
      let shape = "circle", position = "aboveBar";
      if (d.kind === "signal_marker") { shape = /SELL/i.test(d.label || "") || bear ? "arrowDown" : "arrowUp"; position = shape === "arrowUp" ? "belowBar" : "aboveBar"; }
      else if (d.kind === "entry_plan") { shape = "square"; position = "belowBar"; }
      else if (d.kind === "bos_choch" && d.times && d.times.t0 != null && d.times.t1 != null) { shape = "square"; position = "aboveBar"; }
      out.push({ time: t, position, shape, color: kindColor, text: d.label || d.kind, size: 0.8, terminal: d.terminal, id: d.id });
    });
    return out.sort((a, b) => a.time - b.time);
  }

  // Registry entry plans drawn as trade boxes: an active entry_plan is shown as a plan (entry is the arming
  // price; the registry stores a line/zone's edges in p0/p1, so the box uses the nearest edge for entry).
  function registryPlans(c, drawables, layers) {
    const on = (k) => !layers || layers[k] !== false, out = [];
    (drawables || []).forEach((d) => {
      if (d.terminal || d.kind !== "entry_plan" || !on(d.layer)) return;
      const q = d.coords, entry = q.price != null ? q.price : q.p1;
      if (entry == null) return;
      out.push({ id: d.id, side: /SELL/i.test(d.label || "") || d.bias === "BEARISH" ? "SELL" : "BUY",
        entry: Number(entry), sl: q.p0, tp: q.p1, label: d.label || "" });
    });
    return out;
  }

  return { C, shift, time, candles, volume, line, atrBand, barIndexAt, barTimeAt, positions, pendingOrders, plan, tradeMarkers, appMagic,
    REGISTRY_LAYER, registryDrawables, registryMarkers, registryBoxes, registryTags, registryPlans, activityMerge, aiCursor, aiCursorText };
});
