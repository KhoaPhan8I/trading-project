/* Superchart: the whole app on one TradingView-style chart (Lightweight Charts v5).
   Read-only: nothing here creates, edits or deletes an order, a position or an AGI object. */
(function () {
  "use strict";
  const M = window.ChartModel, LWC = window.LightweightCharts;
  const $ = (id) => document.getElementById(id);
  const VIEW_BARS = 120, RIGHT_OFFSET = 6;
  const UP = "#16c784", DOWN = "#f43f5e", MUTED = "#8b9bb4", LINE = "rgba(148,163,184,0.14)";
  const EYE = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-6.5 10-6.5S22 12 22 12s-3.5 6.5-10 6.5S2 12 2 12z"/><circle cx="12" cy="12" r="2.8"/></svg>';
  const EYE_OFF = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-6.5 10-6.5S22 12 22 12s-3.5 6.5-10 6.5S2 12 2 12z"/><path d="M4 4l16 16"/></svg>';
  const esc = (s) => String(s).replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);

  let chart, SERIES, fmt = {}, ctx = { c: null, state: null, layers: {} }, hover = null, cur = null, keepRange = null, pending = false;

  function init(f) {
    fmt = f;
    chart = LWC.createChart($("sc-chart"), {
      layout: { background: { type: "solid", color: "#070b14" }, textColor: MUTED, fontSize: 11,
        fontFamily: "Inter, 'Segoe UI', system-ui, sans-serif",
        panes: { separatorColor: "rgba(148,163,184,0.18)", separatorHoverColor: "rgba(148,163,184,0.10)" } },
      grid: { vertLines: { color: "rgba(148,163,184,0.06)" }, horzLines: { color: "rgba(148,163,184,0.06)" } },
      rightPriceScale: { borderColor: LINE, scaleMargins: { top: 0.1, bottom: 0.2 } },
      timeScale: { borderColor: LINE, timeVisible: true, secondsVisible: false, rightOffset: RIGHT_OFFSET, barSpacing: 10, minBarSpacing: 1.5 },
      crosshair: { mode: LWC.CrosshairMode.Normal,
        vertLine: { color: "#475569", style: LWC.LineStyle.Dashed, labelBackgroundColor: "#1e293b" },
        horzLine: { color: "#475569", style: LWC.LineStyle.Dashed, labelBackgroundColor: "#1e293b" } },
    });
    const line = (color) => ({ color, lineWidth: 2, priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false });
    SERIES = {
      candles: chart.addSeries(LWC.CandlestickSeries, { upColor: UP, downColor: DOWN, borderUpColor: UP, borderDownColor: DOWN, wickUpColor: UP, wickDownColor: DOWN,
        priceLineColor: MUTED, priceLineStyle: LWC.LineStyle.Dotted }),
      ema20: chart.addSeries(LWC.LineSeries, line(M.C.ema20)),
      ema50: chart.addSeries(LWC.LineSeries, line(M.C.ema50)),
    };
    SERIES.vol = chart.addSeries(LWC.HistogramSeries, { priceFormat: { type: "volume" }, priceScaleId: "" }, 1);
    SERIES.vol.priceScale().applyOptions({ scaleMargins: { top: 0.15, bottom: 0 } });
    SERIES.rsi = chart.addSeries(LWC.LineSeries, line(M.C.rsi), 2);
    SERIES.rsi.priceScale().applyOptions({ scaleMargins: { top: 0.15, bottom: 0.1 } });
    SERIES.candles.attachPrimitive(ov);
    marks = LWC.createSeriesMarkers(SERIES.candles, []);
    [70, 30].forEach((p) => SERIES.rsi.createPriceLine({ price: p, color: "rgba(251,113,133,0.55)", lineStyle: LWC.LineStyle.Dashed, title: "" }));
    SERIES.rsi.createPriceLine({ price: 50, color: "rgba(148,163,184,0.4)", lineStyle: LWC.LineStyle.Dotted, axisLabelVisible: false, title: "" });
    chart.panes()[1].setStretchFactor(0.16);
    chart.panes()[2].setStretchFactor(0.2);
    chart.subscribeCrosshairMove((p) => {
      const d = p.seriesData.get(SERIES.candles), v = p.seriesData.get(SERIES.vol);
      hover = d ? { time: d.time, o: d.open, h: d.high, l: d.low, c: d.close, v: v ? v.value : null } : null;
      renderOhlc();
    });
    new ResizeObserver(() => requestAnimationFrame(place)).observe($("sc-chart"));
  }

  // Re-applies the range after the frame in which Lightweight Charts consumed the new data.
  function verifyRange() {
    pending = false;
    const now = keepRange && chart.timeScale().getVisibleLogicalRange();
    if (now && (Math.abs(now.from - keepRange.from) > 0.05 || Math.abs(now.to - keepRange.to) > 0.05)) chart.timeScale().setVisibleLogicalRange(keepRange);
    keepRange = null;
  }

  function render(next) {
    ctx = Object.assign(ctx, next);
    const c = ctx.c;
    if (!c || !c.bars || !c.bars.length) { $("chart-fallback").classList.remove("hidden"); return; }
    $("chart-fallback").classList.add("hidden");
    const ind = c.indicators || {}, key = c.symbol + "|" + c.timeframe, ts = chart.timeScale();
    const old = cur && cur.key === key ? cur : null;
    const before = old ? ts.getVisibleLogicalRange() : null;
    const sets = {
      candles: M.candles(c), ema20: M.line(c, ind.ema20), ema50: M.line(c, ind.ema50),
      vol: M.volume(c), rsi: M.line(c, ind.rsi14_series),
    };
    const n = sets.candles.length, first = sets.candles[0].time;
    // slide = index of the previous first bar in the new data: 0 = same window, > 0 = older bars were added,
    // -1 = the window moved forward (every bar roll, the first bar is dropped) or another symbol/timeframe.
    const slide = old ? sets.candles.findIndex((b) => b.time === old.first) : -1;
    if (old && slide === 0) {
      // Same window: only the tail can have changed; update in place so the chart is never rebuilt.
      Object.keys(SERIES).forEach((k) => sets[k].filter((p) => p.time >= old.last).forEach((p) => SERIES[k].update(p)));
    } else {
      Object.keys(SERIES).forEach((k) => SERIES[k].setData(sets[k]));
    }
    cur = { key, first, n, last: sets.candles[n - 1].time };
    if (!before) {
      keepRange = { from: n - VIEW_BARS, to: n - 1 + RIGHT_OFFSET };
    } else if (old) {
      // Follow the latest bar only when the viewer was at the right edge; otherwise keep the same bars in view.
      // After a moved window Lightweight Charts v5 does both by itself, so only an added or grown window sets a range.
      const wasRight = before.to >= old.n - 1 + RIGHT_OFFSET - 2;
      const shift = wasRight ? n - old.n : slide > 0 ? slide : 0;
      keepRange = shift ? { from: before.from + shift, to: before.to + shift } : null;
    } else {
      // Another symbol/timeframe: the workspace switch resets the view to the latest bars.
      keepRange = { from: n - VIEW_BARS, to: n - 1 + RIGHT_OFFSET };
    }
    if (keepRange) ts.setVisibleLogicalRange(keepRange);
    if (!pending) { pending = true; requestAnimationFrame(verifyRange); }

    SERIES.ema20.applyOptions({ visible: on("ema20") });
    SERIES.ema50.applyOptions({ visible: on("ema50") });
    SERIES.vol.applyOptions({ visible: on("volume") });
    SERIES.rsi.applyOptions({ visible: on("rsi") });
    const st = c.structure || {};
    ov.data = {
      band: on("atrb") ? M.atrBand(c, 2) : [],
      zones: on("zones") ? st.zones || [] : [],
      swings: on("swings") ? st.swings || [] : [],
      events: on("events") ? st.events || [] : [],
    };
    renderTrades();
    renderDrawables();
    if (ov.api) ov.api.requestUpdate();
    renderFeed();
    renderLegend();
    renderMeta();
    renderStatus();
    place();
    drawCursor(null);
  }

  function error(msg) {
    const fb = $("chart-fallback");
    fb.textContent = msg;
    fb.classList.remove("hidden");
  }

  // ------------------------------------------------------------------ overlays
  // One primitive on the candle series draws the AGI layers that are not series: ATR band, zones and the
  // risk/reward boxes under the candles, structure labels above them, and the tags on the price axis.
  // render() fills data; an eye toggle empties its layer.
  const ov = {
    api: null, draws: 0, data: { band: [], zones: [], swings: [], events: [] }, boxes: [], tags: [],
    attached(param) { this.api = param; },
    detached() { this.api = null; },
    updateAllViews() {},
    paneViews() {
      return ["bottom", "normal"].map((z) => ({ zOrder: () => z, renderer: () => ({ draw: (t) => this.draw(t, z) }) }));
    },
    priceAxisViews() {
      const s = this.api && this.api.series;
      if (!s) return [];
      return this.tags.map((t) => ({ coordinate: () => s.priceToCoordinate(t.price), text: () => t.text, textColor: () => "#06121f", backColor: () => t.back, tickVisible: () => false }));
    },
    draw(target, zOrder) {
      const api = this.api; if (!api) return;
      const d = this.data, s = api.series, ts = api.chart.timeScale(), vr = ts.getVisibleLogicalRange() || { from: 0, to: 0 };
      const x = (i) => ts.logicalToCoordinate(i), y = (v) => s.priceToCoordinate(v);
      const inView = (i, pad) => i >= vr.from - pad && i <= vr.to + pad;
      this.draws++;
      target.useMediaCoordinateSpace(({ context: g, mediaSize: { width: w, height: h } }) => {
        g.textBaseline = "middle";
        g.save(); drawDrawables(g, w, h); g.restore();
        g.textBaseline = "middle";
        if (zOrder === "bottom") {
          if (d.band.length > 1) {
            const edge = (key) => { g.beginPath(); d.band.forEach((pt, i) => { if (i) g.lineTo(x(pt.i), y(pt[key])); else g.moveTo(x(pt.i), y(pt[key])); }); };
            edge("upper");
            for (let i = d.band.length - 1; i >= 0; i--) g.lineTo(x(d.band[i].i), y(d.band[i].lower));
            g.fillStyle = "rgba(167,139,250,0.09)"; g.fill();
            g.strokeStyle = "rgba(167,139,250,0.35)"; g.lineWidth = 1;
            edge("upper"); g.stroke();
            edge("lower"); g.stroke();
          }
          const caps = [];
          g.font = "700 10px " + fmt.mono;
          d.zones.forEach((z) => {
            if (!(z.top > z.bottom)) return;
            const x0 = x(z.start_idx), yT = y(z.top), yB = y(z.bottom);
            if (x0 > w || yB < 0 || yT > h) return;
            const sup = z.kind === "SUPPLY";
            g.fillStyle = sup ? "rgba(244,63,94,0.085)" : "rgba(16,185,129,0.085)";
            g.strokeStyle = sup ? "rgba(251,113,133,0.35)" : "rgba(52,211,153,0.35)";
            g.lineWidth = 1; g.setLineDash(sup ? [4, 3] : []);
            g.fillRect(x0, yT, w - x0, yB - yT);
            g.strokeRect(Math.round(x0) + 0.5, Math.round(yT) + 0.5, Math.round(w - x0) - 1, Math.round(yB - yT) - 1);
            g.setLineDash([]);
            g.fillStyle = sup ? "rgba(253,164,175,0.9)" : "rgba(110,231,183,0.9)";
            const lbl = `${sup ? "SUPPLY" : "DEMAND"} ${fmt.price(z.top, ctx.c.digits)}–${fmt.price(z.bottom, ctx.c.digits)}${z.touches > 1 ? " ×" + z.touches : ""}`;
            const tw = g.measureText(lbl).width, tx = Math.max(4, Math.min(x0 + 4, w - tw - 4));
            let ly = sup ? yT + 9 : yB - 9;
            for (let k = 0; k < 4 && caps.some((r) => tx < r[0] + r[2] && tx + tw > r[0] && Math.abs(ly - r[1]) < 11); k++) ly += sup ? 11 : -11;
            caps.push([tx, ly, tw]);
            g.fillText(lbl, tx, ly);
          });
          this.boxes.forEach((b) => {
            const x0 = x(b.x0); if (x0 > w) return;
            const yE = y(b.entry);
            [[b.sl, "rgba(244,63,94,0.13)", "rgba(251,113,133,0.45)"], [b.tp, "rgba(16,185,129,0.13)", "rgba(52,211,153,0.45)"]].forEach(([price, fill, stroke]) => {
              if (!(price > 0)) return;
              const top = Math.min(yE, y(price)), hgt = Math.abs(y(price) - yE);
              if (hgt < 0.5) return;
              g.fillStyle = fill; g.fillRect(x0, top, w - x0, hgt);
              g.strokeStyle = stroke; g.lineWidth = 1; g.strokeRect(Math.round(x0) + 0.5, Math.round(top) + 0.5, Math.round(w - x0) - 1, Math.round(hgt) - 1);
            });
          });
          return;
        }
        g.textAlign = "center"; g.font = "700 9.5px " + fmt.mono;
        d.swings.forEach((sw) => {
          if (!inView(sw.idx, 1)) return;
          const px = x(sw.idx), py = y(sw.price);
          if (py < 12 || py > h - 12) return;
          const hi = sw.kind === "HIGH";
          g.fillStyle = hi ? M.C.swingHigh : M.C.swingLow;
          g.beginPath();
          if (hi) { g.moveTo(px, py - 3); g.lineTo(px - 4, py - 10); g.lineTo(px + 4, py - 10); }
          else { g.moveTo(px, py + 3); g.lineTo(px - 4, py + 10); g.lineTo(px + 4, py + 10); }
          g.closePath(); g.fill();
          g.fillText(sw.label || "", px, hi ? py - 17 : py + 17);
        });
        g.textAlign = "left"; g.font = "800 10px " + fmt.mono;
        d.events.forEach((ev) => {
          const x1 = x(ev.idx), x0 = x(ev.swing_idx);
          if (x1 < -60 || x0 > w) return;
          const py = y(ev.price);
          if (py < -4 || py > h + 4) return;
          const bull = ev.dir === "BULL", col = bull ? (ev.kind === "CHoCH" ? M.C.chochBull : M.C.bosBull) : (ev.kind === "CHoCH" ? M.C.chochBear : M.C.bosBear);
          g.strokeStyle = col; g.lineWidth = 1.3; g.setLineDash([3, 3]);
          g.beginPath(); g.moveTo(Math.min(x0, x1), Math.round(py) + 0.5); g.lineTo(Math.max(x0, x1), Math.round(py) + 0.5); g.stroke();
          g.setLineDash([]);
          const txt = `${ev.kind} ${bull ? "↑" : "↓"}`, tw = g.measureText(txt).width + 8, tx = Math.max(0, Math.min(x1 + 3, w - tw - 2)), ty = Math.max(1, Math.min(py - 16, h - 14));
          g.fillStyle = "rgba(8,13,22,0.88)"; g.fillRect(tx, ty, tw, 13);
          g.strokeStyle = col; g.lineWidth = 1; g.strokeRect(tx + 0.5, ty + 0.5, tw - 1, 12);
          g.fillStyle = col; g.fillText(txt, tx + 4, ty + 7);
        });
        g.font = "700 10px " + fmt.mono;
        this.tags.forEach((t) => {
          if (!t.label) return;
          const py = y(t.price);
          if (py < 16 || py > h - 2) return;
          const tw = g.measureText(t.label).width + 10, tx = w - tw - 4, ty = py - 17;
          g.fillStyle = "rgba(8,13,22,0.9)"; g.fillRect(tx, ty, tw, 14);
          g.strokeStyle = t.color; g.lineWidth = 1; g.strokeRect(tx + 0.5, ty + 0.5, tw - 1, 13);
          g.fillStyle = t.color; g.fillText(t.label, tx + 5, ty + 7);
        });
      });
    },
  };

  // ------------------------------------------------------------ trading system
  // Plan, positions, pending orders and closed trades, rebuilt from the API state on every render.
  // Entry, SL, TP and order lines are price lines on the candle series; the plan tag and the live P&L tags
  // sit on the price axis; closed trades are series markers.
  let marks, lines = [], trade = {};
  let orders = { objs: [], list: [] };
  const sideVi = (s) => (/SELL/i.test(String(s)) ? "BÁN" : "MUA");
  const pos = (v) => { const x = Number(v); return isFinite(x) && x > 0 ? x : 0; };

  function renderTrades() {
    const c = ctx.c, st = ctx.state || {};
    trade = { plan: M.plan(c, st), poss: M.positions(c, st), orders: M.pendingOrders(c, st) };
    trade.closed = (st.closed_trades || []).filter((t) => t.symbol === c.symbol).length;
    lines.forEach((l) => SERIES.candles.removePriceLine(l)); lines = [];
    ov.boxes = []; ov.tags = [];
    const line = (price, color, title, opts) => { if (price > 0) lines.push(SERIES.candles.createPriceLine(Object.assign({ price, color, title, lineWidth: 1.2, lineStyle: LWC.LineStyle.Dashed }, opts))); };
    const box = (i, entry, sl, tp) => ov.boxes.push({ x0: i === null ? Math.max(0, cur.n - 34) : i, entry, sl, tp });
    const pl = trade.plan;
    if (on("levels") && pl) {
      const name = `CHỜ ${sideVi(pl.side)} ${pl.lot}`;
      line(pl.entry, M.C.entry, "", { axisLabelVisible: false, lineStyle: LWC.LineStyle.Solid });
      line(pos(pl.sl), M.C.sl, "SL");
      line(pos(pl.tp), M.C.tp, "TP");
      box(Math.max(0, cur.n - 34), pos(pl.entry), pos(pl.sl), pos(pl.tp));
      ov.tags.push({ price: pl.entry, text: name, back: M.C.entry });
    }
    if (on("live")) {
      trade.poss.forEach((ps) => {
        const live = ps.source === "LIVE", color = live ? M.C.live : M.C.paper, name = `${sideVi(ps.side)} ${ps.lot}`;
        line(ps.entry, color, "", { axisLabelVisible: false });
        line(pos(ps.sl), M.C.sl, ps.source + " SL");
        line(pos(ps.tp), M.C.tp, ps.source + " TP");
        box(M.barIndexAt(c, ps.ts), pos(ps.entry), pos(ps.sl), pos(ps.tp));
        ov.tags.push({ price: ps.entry, text: `${ps.source} ${ps.profit >= 0 ? "+" : ""}${ps.profit.toFixed(2)} ${ps.currency}`, back: ps.profit > 0.005 ? UP : ps.profit < -0.005 ? DOWN : MUTED, label: name, color });
      });
      trade.orders.forEach((o) => line(o.price, /BUY/i.test(o.side) ? UP : DOWN, `${o.kind} ${o.lot}`));
    }
    marks.setMarkers(on("markers") ? M.tradeMarkers(c, st) : []);
    orders.objs = (ctx.objects || []).filter((o) => o && o.kind === "order_marker");
    orders.list = on("live") ? M.orderMarkers(c, orders.objs, st) : [];
    orders.list.forEach((o) => {
      const col = o.status === "rejected" ? DOWN : o.status === "closed" ? MUTED : o.side === "SELL" ? DOWN : UP;
      line(pos(o.entry), col, `${o.side || ""} #${o.ticket == null ? "?" : o.ticket}`, { lineStyle: LWC.LineStyle.Solid, axisLabelVisible: true });
      line(pos(o.sl), M.C.sl, "LIVE SL");
      line(pos(o.tp), M.C.tp, "LIVE TP");
      const txt = "LIVE " + (o.side || "") + " " + (o.lot || "") + (o.status === "closed" && o.pnl != null ? " " + (o.pnl >= 0 ? "+" : "") + Number(o.pnl).toFixed(2) : "") + " · " + o.status.toUpperCase();
      ov.tags.push({ price: pos(o.entry), text: txt, back: col, label: "" });
    });
  }

  // ------------------------------------------------------------ Phase 7: AI cursor, action feed, registry drawables
  // Everything here is display-only: it reads the read-only GET endpoints and never writes anything back.
  let drawables = [], drawableSeen = new Map();
  function drawableColor(d) {
    if (d.bias === "BEARISH") return "#fb7185";
    if (d.bias === "BULLISH") return "#34d399";
    return d.state === "active" ? M.C.entry : MUTED;
  }
  // Registry objects of the loaded symbol drawn as boxes (zones/FVG/OB), lines (trend/horizontal) or plan levels.
  function renderDrawables() {
    const c = ctx.c, dr = M.registryDrawables(c, ctx.objects || []);
    const fresh = new Set();
    dr.forEach((d) => {
      if (d.kind === "bias_marker") return;
      fresh.add(d.id);
      const seen = drawableSeen.get(d.id);
      if (!seen) drawableSeen.set(d.id, { at: Date.now() });
      else seen.at = Date.now();
    });
    for (const id of Array.from(drawableSeen.keys())) if (!fresh.has(id)) drawableSeen.delete(id);
    drawables = dr.filter((d) => d.kind !== "bias_marker");
  }
  function liveStatusRow(o) {
    const cls = o.status === "rejected" ? "bad" : o.status === "filled" ? "ok" : o.status === "closed" ? "muted" : "warn";
    return `<span class="sc-live-chip ${cls}" title="${esc(o.label)}">LIVE ${esc(o.side || "")} ${esc(o.ticket == null ? "?" : o.ticket)} · ${esc(String(o.status || "").toUpperCase())}${o.pnl != null ? " · " + (Number(o.pnl) >= 0 ? "+" : "") + Number(o.pnl).toFixed(2) : ""}</span>`;
  }
  function drawCursor(g) {
    const c = ctx.c;
    const anchor = M.cursorAnchor(c, { viewport: c && ctx.viewport, ai_cursor: ctx.ai_cursor });
    const el = $("sc-ai");
    const show = anchor && on("live");
    if (!show) { if (el) el.classList.add("hidden"); return null; }
    const px = linearX(anchor);
    const py = anchor.price != null ? yPrice(anchor.price) : yPrice(c.bars[anchor.idx].c);
    const st = String(anchor.stage || "OBSERVE").toUpperCase();
    const conf = anchor.confidence == null ? "" : " · " + Math.round(anchor.confidence * 100) + "%";
    if (el) {
      // The card opens on whichever side keeps it inside the chart (never under the feed or the price axis).
      const leftSide = px != null && px > (chart.timeScale().width() - 300);
      el.classList.toggle("left", leftSide);
      el.classList.remove("hidden");
      el.style.left = Math.round(px == null ? 0 : px) + "px";
      el.style.top = Math.round(py == null ? 0 : py) + "px";
      el.innerHTML = `<span class="sc-ai-badge">AI<span class="sc-ai-stage">${esc(st)}</span></span>` +
        `<span class="sc-ai-card">${esc(anchor.action || "OBSERVING")} · ${esc(anchor.label || "")}${esc(conf)}${anchor.timeframe ? " · " + esc(anchor.timeframe) : ""}</span>`;
    }
    if (px == null || py == null || !g) return anchor;
    g.save();
    g.beginPath(); g.arc(px, py, 12, 0, Math.PI * 2);
    g.fillStyle = "rgba(34,211,238,0.14)"; g.fill();
    g.strokeStyle = "rgba(34,211,238,0.9)"; g.lineWidth = 1.5; g.stroke();
    g.beginPath(); g.moveTo(px, py); g.lineTo(px + 14, py + 5); g.lineTo(px + 6, py + 8); g.lineTo(px + 3, py + 16); g.closePath();
    g.fillStyle = "#22d3ee"; g.fill(); g.strokeStyle = "#06121f"; g.lineWidth = 1; g.stroke();
    g.restore();
    return anchor;
  }
  function linearX(anchor) {
    const x = chart.timeScale().timeToCoordinate(anchor.time);
    return x == null ? null : x;
  }
  function yPrice(v) {
    const y = SERIES.candles.priceToCoordinate(v);
    return y == null ? null : y;
  }
  // Screen x of a data epoch time (the chart converts shifted times to pixels).
  function xOfTime(t) {
    const c = ctx.c;
    if (t == null) return null;
    const x = chart.timeScale().timeToCoordinate(Number(t) + M.shift(c));
    return x == null ? null : x;
  }
  function drawDrawables(g, w) {
    drawables.forEach((d) => {
      if (!d || d.kind === "order_marker") return;
      const seen = drawableSeen.get(d.id) || { at: 0 };
      const age = Date.now() - seen.at, pop = age < 420 ? 1 + 0.14 * (1 - age / 420) : 1;
      const col = drawableColor(d), active = d.state === "active";
      const xa = xOfTime(d.t0), xb = d.t1 != null ? xOfTime(d.t1) : xa;
      const x0 = xa == null ? 0 : xa, x1 = xb == null ? w : Math.max(x0 + 2, xb);
      if (x1 < -20 || x0 > w + 20) return;
      if (d.low != null && d.high != null) {
        const yT = yPrice(d.high), yB = yPrice(d.low);
        if (yT == null || yB == null) return;
        const top = yT - (yT - yB) * (pop - 1) / 2, hgt = Math.abs(yB - yT) * pop;
        g.save();
        g.globalAlpha = active ? 1 : 0.5;
        g.fillStyle = d.bias === "BEARISH" ? "rgba(244,63,94,0.10)" : d.bias === "BULLISH" ? "rgba(16,185,129,0.10)" : "rgba(96,165,250,0.08)";
        g.strokeStyle = col; g.lineWidth = 1.2; g.setLineDash(active ? [] : [4, 3]);
        g.fillRect(x0, top, Math.max(2, x1 - x0), Math.max(1.5, hgt));
        g.strokeRect(Math.round(x0) + 0.5, Math.round(top) + 0.5, Math.max(2, Math.round(x1 - x0)) - 1, Math.max(1, Math.round(hgt)) - 1);
        g.setLineDash([]);
        if (d.label) {
          g.font = "600 9.5px " + fmt.mono; g.fillStyle = col; g.textBaseline = "bottom";
          const tw = g.measureText(d.label).width, lx = Math.max(2, Math.min(x0 + 3, w - tw - 4));
          g.fillText(d.label, lx, Math.max(11, top - 1));
        }
        g.restore();
      } else if (d.kind === "trendline" && d.price != null && d.low != null) {
        const y0 = yPrice(d.low), y1 = yPrice(d.high);
        if (y0 == null || y1 == null) return;
        g.save(); g.strokeStyle = col; g.lineWidth = 1.4; g.globalAlpha = active ? 1 : 0.5;
        g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1, y1); g.stroke(); g.restore();
      } else if (d.price != null) {
        const y = yPrice(d.price);
        if (y == null) return;
        g.save(); g.strokeStyle = col; g.lineWidth = 1.2; g.setLineDash(active ? [5, 4] : [2, 3]); g.globalAlpha = active ? 1 : 0.5;
        g.beginPath(); g.moveTo(x0, Math.round(y) + 0.5); g.lineTo(w, Math.round(y) + 0.5); g.stroke();
        g.setLineDash([]);
        if (d.label) { g.font = "600 9.5px " + fmt.mono; g.fillStyle = col; g.textBaseline = "bottom"; g.fillText(d.label, Math.max(2, Math.min(x0 + 3, w - 180)), Math.max(10, y - 2)); }
        g.restore();
      }
    });
    // LIVE order markers (magic 20261224 only): entry/SL/TP lines + status label, always on top.
    orders.list.forEach((o) => {
      const col = o.status === "rejected" ? DOWN : o.status === "closed" ? MUTED : o.side === "SELL" ? DOWN : UP;
      const x = xOfTime(o.t);
      const yE = o.entry != null ? yPrice(o.entry) : null;
      const yS = o.sl != null ? yPrice(o.sl) : null;
      const yT = o.tp != null ? yPrice(o.tp) : null;
      if (x != null) { g.save(); g.strokeStyle = col; g.globalAlpha = 0.35; g.setLineDash([2, 3]); g.beginPath(); g.moveTo(x, 0); g.lineTo(x, h); g.stroke(); g.restore(); }
      [[yS, "rgba(251,113,133,0.55)"], [yT, "rgba(52,211,153,0.5)"]].forEach(([y, c2]) => {
        if (y == null) return;
        g.save(); g.strokeStyle = c2; g.lineWidth = 1; g.setLineDash([2, 3]); g.beginPath(); g.moveTo(x == null ? 0 : x, y); g.lineTo(w, y); g.stroke(); g.restore();
      });
      if (yE == null) return;
      const txt = `${o.status === "closed" ? "CLOSED" : o.status === "rejected" ? "REJECTED" : "LIVE"} ${o.side || ""} ${o.lot || ""}`;
      g.font = "700 9.5px " + fmt.mono;
      const tw = g.measureText(txt).width + 10;
      const tx = x == null ? w - tw - 4 : Math.max(2, Math.min(x + 6, w - tw - 4));
      const ty = Math.max(2, yE - 22);
      g.fillStyle = "rgba(8,13,22,0.92)"; g.fillRect(tx, ty, tw, 14);
      g.strokeStyle = col; g.lineWidth = 1; g.strokeRect(tx + 0.5, ty + 0.5, tw - 1, 13);
      g.fillStyle = col; g.textBaseline = "middle"; g.font = "700 9.5px " + fmt.mono; g.fillText(txt, tx + 5, ty + 7.5);
    });
  }
  function renderFeed() {
    const el = $("sc-feed");
    if (!el) return;
    const items = (ctx.activity || { items: [] }).items || [];
    el.innerHTML = `<div class="sc-feed-head">LUỒNG HÀNH ĐỘNG CỦA AGENT<span class="sc-feed-live" title="Tự cập nhật từ /api/chart/activity">● LIVE</span></div>` +
      (items.length ? items.slice(-7).reverse().map((e) => {
        const ts = String(e.created_at || "").slice(11, 19);
        return `<div class="sc-feed-row" data-type="${esc(e.type)}"><span class="t">${esc(ts)}</span><b class="ty">${esc(e.type || "")}</b><span class="lb">${esc(e.label || "")}</span></div>`;
      }).join("") : `<div class="sc-feed-row"><span class="lb muted">Chưa có hành động nào.</span></div>`);
  }

  // ------------------------------------------------------------------ legend
  const row = (key, swatch, name, value) => {
    const off = ctx.layers[key] === false;
    return `<div class="sc-row${off ? " off" : ""}"><button class="sc-eye" data-action="toggle-layer" data-layer="${key}" title="${off ? "Hiện" : "Ẩn"} ${name}" aria-label="${off ? "Hiện" : "Ẩn"} ${name}" aria-pressed="${!off}">${off ? EYE_OFF : EYE}</button>` +
      (swatch ? `<i class="sc-sw" style="background:${swatch}"></i>` : "") + `<span class="sc-name">${name}</span><span class="sc-val">${value}</span></div>`;
  };
  const p = (v) => fmt.price(v, ctx.c.digits);
  const n2 = (v) => v === null || v === undefined ? "—" : Number(v).toFixed(2);
  const lastBar = () => { const b = ctx.c.bars; return b[b.length - 1]; };
  const on = (k) => ctx.layers[k] !== false;

  function ohlcHtml() {
    const b = hover || lastBar(), cls = b.c >= b.o ? "up" : "down", prev = ctx.c.bars[ctx.c.bars.length - 2];
    const chg = prev && prev.c ? 100 * (b.c / prev.c - 1) : null;
    return `<i>O</i>${p(b.o)} <i>H</i>${p(b.h)} <i>L</i>${p(b.l)} <i>C</i>${p(b.c)} <em>${chg === null ? "" : (chg >= 0 ? "+" : "") + chg.toFixed(2) + "%"}</em>` +
      (b.v !== undefined && b.v !== null ? ` <i>KL</i>${fmtVol(b.v)}` : "");
  }
  function renderOhlc() { const el = $("sc-ohlc"); if (el) { el.innerHTML = ohlcHtml(); el.className = "sc-ohlc " + ((hover || lastBar()).c >= (hover || lastBar()).o ? "up" : "down"); } }

  function renderLegend() {
    const c = ctx.c, ind = c.indicators || {}, st = c.structure || {};
    const ev = st.last_event || {};
    const structure = [st.trend, ev.kind ? ev.kind + " " + (ev.dir || "") : (st.bos && st.bos !== "NONE" ? "BOS " + st.bos : ""), (st.zones || []).length ? (st.zones || []).length + " zone" : ""].filter(Boolean).join(" · ") || "—";
    const vol = st.volatility || "—", atrp = st.atr_pct === null || st.atr_pct === undefined ? "—" : Number(st.atr_pct).toFixed(3) + "%";
    const pl = trade.plan || {}, risk = pl.entry > 0 && pl.sl > 0 && pl.tp > 0 ? (Math.abs(pl.tp - pl.entry) / Math.abs(pl.entry - pl.sl)).toFixed(1) : "—";
    $("sc-legend-0").innerHTML =
      `<div class="sc-title"><b>${esc(c.symbol)}</b><span class="sc-tf">${esc(c.timeframe)}</span><span id="sc-ohlc" class="sc-ohlc">${ohlcHtml()}</span></div>` +
      `<div class="sc-rows">${row("ema20", M.C.ema20, "EMA20", p(ind.ema20_last))}${row("ema50", M.C.ema50, "EMA50", p(ind.ema50_last))}` +
      `${row("atrb", M.C.band, "ATR14", p(ind.atr14))}${row("adx", null, "ADX14", n2(ind.adx14))}` +
      `${row("zones", null, "ZONE", (st.zones || []).length)}${row("swings", null, "SWING", (st.swings || []).length)}${row("events", null, "BOS/CHoCH", (st.events || []).length)}` +
      `${row("levels", M.C.entry, "KẾ HOẠCH", pl.entry > 0 ? `${sideVi(pl.side)} ${pl.lot} · RR ${risk}` : "—")}` +
      `${row("live", M.C.paper, "VỊ THẾ", trade.poss ? trade.poss.length + ((trade.orders || []).length ? " +" + trade.orders.length + " chờ" : "") : "—")}${row("markers", M.C.win, "GIAO DỊCH", trade.closed || 0)}</div>` +
      `<div class="sc-regime"><span class="sc-badge" style="color:${ind.trend === "TREND_UP" ? "#34d399" : ind.trend === "TREND_DOWN" ? "#fb7185" : "#cbd5e1"}">${esc(ind.trend || "—")}</span>` +
      `<span class="sc-badge">${esc(structure)}</span><span class="sc-badge" style="color:${vol === "HIGH" ? "#fbbf24" : vol === "LOW" ? "#94a3b8" : "#cbd5e1"}">VOL ${esc(vol)} · ATR ${esc(atrp)}</span></div>`;
    const bars = c.bars, last = bars[bars.length - 1];
    $("sc-legend-1").innerHTML = `<div class="sc-rows">${row("volume", null, "Volume", last ? fmtVol(last.v) : "—")}</div>`;
    $("sc-legend-2").innerHTML = `<div class="sc-rows">${row("rsi", M.C.rsi, "RSI14", n2(ind.rsi14))}</div>`;
    const demo = $("sc-demo"); demo.classList.toggle("hidden", !(c.is_demo || (ctx.state && ctx.state.market && ctx.state.market.is_demo)));
    // One thin line for everything that applies: stale market, LIVE read-only, data note.
    const S1 = ctx.state || {}, liveNote = S1.mode === "LIVE" ? (S1.safety || {}).live_note || "" : "";
    const stale = S1.market_stale ? `⏸ DỮ LIỆU ĐÔNG CỨNG · nến đóng ${fmt.fmtTime(S1.last_bar_time_iso).slice(0, 5)} (${fmt.ageStr(S1.stale_sec)} trước)` : "";
    const note = [stale, liveNote, c.note || (S1.market && S1.market.note) || ""].map((s) => String(s || "").trim()).filter(Boolean).join(" · ");
    const noteEl = $("sc-note"); noteEl.textContent = note; noteEl.classList.toggle("hidden", !note);
  }

  function renderMeta() {
    const c = ctx.c, m = (ctx.state || {}).market || {};
    const src = $("chart-source-chip");
    src.textContent = c.source_label || m.source_label || "—";
    src.className = "chip " + (m.is_live && !m.stale ? "chip-live" : m.stale ? "chip-warn" : "chip-demo");
    $("chart-live-dot").className = "live-dot " + (m.is_live && !m.stale ? "on" : "");
    $("chart-updated").textContent = m.as_of ? `as_of ${fmt.fmtTime(m.as_of)} · trễ ${fmt.ageStr(m.age_sec)} · ${m.source || ""}` : "";
  }

  // Trading status, bottom-left of the price pane. Paper numbers are labelled PAPER; live numbers come from LIVE AUTO.
  function renderStatus() {
    const c = ctx.c, st = ctx.state || {}, la = st.live_auto || {}, cb = la.circuit_breaker || {}, live = st.mode === "LIVE";
    const perf = live ? la.performance || {} : st.paper_stats || {}, gates = live ? la.risk_gates || {} : (st.risk || {}).limits || {};
    const armed = !!(la.armed && !cb.open), mode = !live ? "PAPER" : !st.live_execution_enabled ? "LIVE · READ-ONLY" : "LIVE AUTO · " + (armed ? "ĐÃ ARM" : "CHƯA ARM");
    const tag = live ? "LIVE" : "PAPER", cur = live ? perf.currency || "USD" : (st.account || {}).currency || "USD";
    const losses = live ? perf.consecutive_losses : Math.max(0, -(perf.streak || 0));
    const hist = (st.council || {}).history || [], lat = (st.council || {}).latest;
    const dec = lat && lat.symbol === c.symbol ? lat : hist.slice().reverse().find((d) => d.symbol === c.symbol);
    const act = dec ? (/BUY/i.test(dec.action || dec.side) ? "MUA" : /SELL/i.test(dec.action || dec.side) ? "BÁN" : "CHỜ") : null;
    const n = (v, d) => (v == null || isNaN(v) ? "—" : Number(v).toFixed(d)), sg = (v, d) => (v == null || isNaN(v) ? "—" : (v >= 0 ? "+" : "") + Number(v).toFixed(d));
    const vs = (v, lim) => (v == null ? "—" : lim == null ? String(v) : `${v}/${lim}`);
    const cell = (k, v, cls) => `<span class="sc-cell"><span class="sc-k">${k}</span><b class="sc-v${cls ? " " + cls : ""}">${v}</b></span>`;
    const pnlR = live ? perf.total_pnl_r ?? perf.total_r : perf.total_pnl_r, pnl = perf.total_pnl;
    $("sc-status").innerHTML =
      `<span class="sc-chip ${!live ? "paper" : armed ? "live" : "warn"}">${mode}</span>` +
      `<span class="sc-chip ${cb.open ? "bad" : "ok"}">CB ${cb.open ? "KÍCH HOẠT" + (cb.reason ? " · " + esc(cb.reason) : "") : "OK"}</span>` +
      cell("HÔM NAY", vs(perf.today_trades ?? perf.trades_today, gates.max_daily_trades)) +
      cell("CHUỖI LỖ", vs(losses, gates.max_consecutive_losses), gates.max_consecutive_losses != null && losses >= gates.max_consecutive_losses ? "down" : "") +
      cell(tag + " P&L", `${sg(pnlR, 2)}R · ${sg(pnl, 2)} ${esc(cur)}`, pnl > 0.005 ? "up" : pnl < -0.005 ? "down" : "") +
      cell("WIN", n(perf.winrate == null ? null : perf.winrate * 100, 1) + "%") +
      cell("GEN", n((st.evolution || {}).generation, 0)) +
      cell("QUYẾT ĐỊNH", dec ? `${fmt.fmtTime(dec.created_at)} · ${act}${dec.veto ? " · VETO" : ""} · ${n(dec.confidence == null ? null : dec.confidence * 100, 0)}%` : "—");
  }

  const fmtVol = (v) => { const x = fmt.num(v); return x === null ? "—" : x >= 1e6 ? (x / 1e6).toFixed(2) + "M" : x >= 1e3 ? (x / 1e3).toFixed(2) + "K" : String(Math.round(x)); };

  // Legends and boxes are positioned from the measured pane rectangles (pane elements cannot anchor children).
  function place() {
    if (!chart) return;
    const base = $("sc-ui").getBoundingClientRect(), panes = chart.panes();
    panes.forEach((pn, i) => {
      const el = pn.getHTMLElement(), box = $("sc-legend-" + i);
      if (!el || !box) return;
      const r = el.getBoundingClientRect();
      box.style.top = Math.round(r.top - base.top + 6) + "px";
      box.style.left = Math.round(r.left - base.left + 8) + "px";
    });
    const p0 = panes[0] && panes[0].getHTMLElement();
    if (!p0) return;
    const r = p0.getBoundingClientRect(), status = $("sc-status"), demo = $("sc-demo"), note = $("sc-note");
    status.style.top = Math.round(r.bottom - base.top - status.offsetHeight - 10) + "px";
    demo.style.top = Math.round(r.top - base.top + (r.height - demo.offsetHeight) / 2) + "px";
    // The note line sits right of the legend and stops at the price axis, so it never covers the OHLC read-out.
    const noteLeft = Math.max(r.left, $("sc-legend-0").getBoundingClientRect().right) - base.left + 12;
    note.style.left = Math.round(noteLeft) + "px";
    note.style.maxWidth = Math.round(r.right - base.left - chart.priceScale("right").width() - noteLeft - 12) + "px";
    const ps = chart.priceScale("right").width(), feed = $("sc-feed");
    if (feed) { feed.style.top = Math.round(r.top - base.top + 6) + "px"; feed.style.right = Math.round(ps + 8) + "px"; }
  }

  window.SuperChart = { init, render, error, chart: () => chart,
    stats: () => ({ draws: ov.draws, band: ov.data.band.length, zones: ov.data.zones.length, swings: ov.data.swings.length, events: ov.data.events.length,
      plan: trade.plan, positions: trade.poss, orders: trade.orders, closed: trade.closed, lines: lines.length, tags: ov.tags, boxes: ov.boxes,
      drawables: drawables.length, orderMarkers: orders.list.length, cursor: (ctx.ai_cursor && ctx.ai_cursor.action) || null,
      feed: ((ctx.activity || {}).items || []).length }) };
})();
