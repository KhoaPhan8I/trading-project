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

  let chart, SERIES, fmt = {}, ctx = { c: null, state: null, layers: {}, registry: null, registryDrill: null, loop: null, viewport: null, ai_cursor: null, objects: [], activity: null }, hover = null, cur = null, keepRange = null, pending = false;

  function init(f) {
    fmt = f;
    chart = LWC.createChart($("sc-chart"), {
      layout: { background: { type: "solid", color: "#070b14" }, textColor: MUTED, fontSize: 11,
        fontFamily: "Inter, 'Segoe UI', system-ui, sans-serif",
        // D7: the licence logo stays visible; CSS (styles.css, a#tv-attr-logo) keeps it in the bottom-right
        // corner, clear of the compacted price-pane legend and the pane text.
        attributionLogo: true,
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
    // D7: the chart only follows its container when told; without this the canvas keeps its old
    // width after a viewport change and runs under the price axis and the overlays.
    const fitChart = () => {
      const host = $("sc-chart");
      if (!host || host.clientWidth <= 0 || host.clientHeight <= 0) return;
      const w = Math.floor(host.getBoundingClientRect().width), h = Math.floor(host.getBoundingClientRect().height);
      if (w > 0 && h > 0) { try { chart.applyOptions({ width: w, height: h }); } catch (e) { /* chart not laid out yet */ } }
    };
    new ResizeObserver(() => requestAnimationFrame(() => { fitChart(); place(); })).observe($("sc-chart"));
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
    // Phase 6b: the registry (source of truth for what the Agent drew) replaces the legacy structure layers
    // (zones, swings, events) so one concept is drawn once. Swings are no longer drawn (the registry has none).
    const reg = ctx.registry || { objects: [], events: [], latest_seq: 0 };
    const drawables = M.registryDrawables(c, reg.objects || []);
    const marks = M.registryMarkers(c, drawables);
    const drill = ctx.registryDrill || null;
    const ai = on("ai") ? M.aiCursor(c, { viewport: ctx.viewport, ai_cursor: ctx.ai_cursor }) : null;
    if (ai) { ai.text = M.aiCursorText(ai); }
    ov.data = { band: on("atrb") ? M.atrBand(c, 2) : [], boxes: (drill ? [drill] : []).concat(M.registryBoxes(c, drawables, ctx.layers)), marks, drill, ai };
    renderTrades(drawables, marks);
    if (ov.api) ov.api.requestUpdate();
    renderFeed();
    renderLegend();
    renderMeta();
    renderStatus();
    place();
    drawCursor(null);
  }

  function barIndexAtTime(t) {
    const c = ctx.c; if (!c || !c.bars) return null;
    return M.barIndexAt(c, t - M.shift(c));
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
    api: null, draws: 0, data: { band: [], boxes: [], marks: [], drill: null, ai: null }, registry: [], boxes: [], tags: [],
    attached(param) { this.api = param; },
    detached() { this.api = null; },
    updateAllViews() {},
    paneViews() {
      return ["bottom", "normal"].map((z) => ({ zOrder: () => z, renderer: () => ({ draw: (t) => this.draw(t, z) }) }));
    },
    priceAxisViews() {
      const s = this.api && this.api.series;
      if (!s) return [];
      const takenY = [];
      const out = [];
      this.tags.forEach((t) => {
        const y = s.priceToCoordinate(t.price);
        if (y != null && isFinite(y)) {
          if (takenY.some((yy) => Math.abs(yy - y) < 16)) return;
          takenY.push(y);
        }
        out.push({ coordinate: () => s.priceToCoordinate(t.price), text: () => t.text, textColor: () => "#06121f", backColor: () => t.back, tickVisible: () => false });
      });
      return out;
    },
    draw(target, zOrder) {
      const api = this.api; if (!api) return;
      const d = this.data, s = api.series, ts = api.chart.timeScale(), vr = ts.getVisibleLogicalRange() || { from: 0, to: 0 };
      const x = (i) => ts.logicalToCoordinate(i), y = (v) => s.priceToCoordinate(v);
      const inView = (i, pad) => i >= vr.from - pad && i <= vr.to + pad;
      const hitRect = (a, b) => a.l < b.r && a.r > b.l && a.t < b.b && a.b > b.t;
      const exclusions = [];
      const p0El = api.chart.panes && api.chart.panes()[0] && api.chart.panes()[0].getHTMLElement();
      if (p0El) {
        const pr = p0El.getBoundingClientRect();
        ["sc-legend-0", "sc-feed"].forEach((id) => {
          const el = $(id);
          if (!el) return;
          const b = el.getBoundingClientRect();
          if (b.width > 0 && b.height > 0) exclusions.push({ l: b.left - pr.left - 2, t: b.top - pr.top - 2, r: b.right - pr.left + 2, b: b.bottom - pr.top + 2 });
        });
      }
      this.draws++;
      target.useMediaCoordinateSpace(({ context: g, mediaSize: { width: w, height: h } }) => {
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
          g.font = "700 10px " + fmt.mono;
          const drawnBoxLabels = [];
          d.boxes.forEach((z) => {
            if (!(z.top > z.bottom)) return;
            const x0 = x(z.i0), x1 = z.i1 == null ? w : x(z.i1);
            if (x0 > w || x1 < 0 || x0 === x1) return;
            const yT = y(z.top), yB = y(z.bottom);
            if (yB < 0 || yT > h) return;
            const sup = z.bias === "BEARISH", neu = z.bias === "NEUTRAL";
            if (z.drill) {
              g.fillStyle = "rgba(34,211,238,0.06)";
            } else {
              g.fillStyle = neu ? "rgba(148,163,184,0.07)" : sup ? "rgba(244,63,94,0.085)" : "rgba(16,185,129,0.085)";
            }
            g.strokeStyle = z.drill ? "rgba(34,211,238,0.95)" : neu ? "rgba(148,163,184,0.35)" : sup ? "rgba(251,113,133,0.35)" : "rgba(52,211,153,0.35)";
            g.lineWidth = z.drill ? 1.5 : 1; g.setLineDash(z.drill ? [6, 4] : z.bias === "BULLISH" ? [] : [4, 3]);
            const rx = Math.max(-2, x0), rw = Math.max(0, Math.min(w, x1) - rx);
            g.fillRect(rx, yT, rw, yB - yT);
            g.strokeRect(Math.round(rx) + 0.5, Math.round(yT) + 0.5, Math.round(rw) - 1, Math.round(yB - yT) - 1);
            g.setLineDash([]);
            const kind = z.drill ? "VÙNG ĐANG QUAN SÁT" : String(z.kind || "").replace(/_/g, " ").toUpperCase();
            const lbl = `${kind} ${z.label || ""} ${fmt.price(z.top, ctx.c.digits)}–${fmt.price(z.bottom, ctx.c.digits)}`.replace(/\s+/g, " ").trim();
            const tw = g.measureText(lbl).width, tx = Math.max(4, Math.min(Math.max(x0, 0) + 4, w - tw - 4)), ty = Math.max(9, yT + 9);
            const lr = { l: tx - 2, t: ty - 6, r: tx + tw + 2, b: ty + 6 };
            if (!exclusions.some((er) => hitRect(lr, er)) && !drawnBoxLabels.some((er) => hitRect(lr, er))) {
              drawnBoxLabels.push(lr);
              g.fillStyle = neu ? "rgba(203,213,225,0.9)" : sup ? "rgba(253,164,175,0.9)" : "rgba(110,231,183,0.9)";
              g.fillText(lbl, tx, ty);
            }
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
        // Phase 7: the AI cursor reticle is drawn by drawCursor() once per frame; the legacy canvas label
        // stays behind __legacyAiLabel so nothing double-draws by default.
        if (d.ai && on("ai")) {
          if (window.__superchartCanvasAi) {
            const ax = x(d.ai.i), ay = y(d.ai.price);
            if (ax != null && ay != null) {
              const lbl = M.aiCursorText(d.ai), tw = g.measureText(lbl).width + 10;
              g.fillStyle = "rgba(34,211,238,0.92)"; g.fillRect(ax - 4, ay - 26, tw, 16);
              g.fillStyle = "#06121f"; g.fillText(lbl, ax + 1, ay - 18);
            }
          }
        }
        drawCursor(g);
        g.font = "700 10px " + fmt.mono;
        const drawnTagRects = [];
        this.tags.forEach((t) => {
          if (!t.label) return;
          const py = y(t.price);
          if (py < 16 || py > h - 2) return;
          const tw = g.measureText(t.label).width + 10, tx = w - tw - 4, ty = py - 17;
          const tr = { l: tx - 1, t: ty - 1, r: tx + tw + 1, b: ty + 15 };
          if (exclusions.some((er) => hitRect(tr, er)) || drawnTagRects.some((er) => hitRect(tr, er))) return;
          drawnTagRects.push(tr);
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
  const sideVi = (s) => (/SELL/i.test(String(s)) ? "BÁN" : "MUA");
  const pos = (v) => { const x = Number(v); return isFinite(x) && x > 0 ? x : 0; };

  function renderTrades(drawables, regMarks) {
    const c = ctx.c, st = ctx.state || {};
    drawables = drawables || [];
    const regsr = (st.chart_registry || {}).entry_plan || null;
    const planFromRegistry = regsr ? M.registryPlans(c, drawables, ctx.layers)[0] || null : null;
    trade = { plan: planFromRegistry || M.plan(c, st), poss: M.positions(c, st), orders: M.pendingOrders(c, st) };
    trade.tags = M.registryTags(c, drawables, ctx.layers);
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
    const seen = {};
    trade.tags.forEach((t) => {
      const key = t.price + "|" + t.text;
      if (seen[key]) return; seen[key] = 1;
      ov.tags.push(Object.assign({ label: t.text }, t));
    });
    // regMarks come from registryMarkers() (Phase 6b). Phase 7 activity events draw as separate markers.
    regMarks = regMarks || [];
    const acts = ((ctx.activity || {}).events || (ctx.activity || {}).items || []).map((e) => {
      if (e.price == null || e.t == null) return null;
      const up = e.bias === "BULLISH", tone = e.type === "ORDER_REJECTED" ? M.C.sl : e.type === "ORDER_FILLED" ? M.C.win : e.type === "LIQUIDITY_SWEEP_DETECTED" ? M.C.band : up ? M.C.tp : M.C.sl;
      return { time: e.t + M.shift(c), position: up ? "belowBar" : "aboveBar", shape: "circle", color: tone, text: e.label || e.type, size: 0.6, activity: true };
    }).filter(Boolean).slice(-30);
    const allReg = regMarks.concat(acts);
    ov.data.marks = allReg;
    marks.setMarkers(on("markers") ? M.tradeMarkers(c, st).concat(allReg) : on("signals") ? allReg : []);
    const srcObjs = (Array.isArray(ctx.objects) && ctx.objects.length) ? ctx.objects : ((ctx.registry && ctx.registry.objects) || []);
    orders.objs = srcObjs.filter((o) => o && o.kind === "order_marker");
    orders.list = on("live") ? M.orderMarkers(c, orders.objs, st) : [];
    orders.list.forEach((o) => {
      const col = o.status === "rejected" ? DOWN : o.status === "closed" ? MUTED : o.side === "SELL" ? DOWN : UP;
      line(pos(o.entry), col, `${o.side || ""} #${o.ticket == null ? "?" : o.ticket}`, { lineStyle: LWC.LineStyle.Solid, axisLabelVisible: true });
      if (o.status !== "closed") {
        line(pos(o.sl), M.C.sl, "LIVE SL");
        line(pos(o.tp), M.C.tp, "LIVE TP");
      }
      const txt = "LIVE " + (o.side || "") + " " + (o.lot || "") + (o.status === "closed" && o.pnl != null ? " " + (o.pnl >= 0 ? "+" : "") + Number(o.pnl).toFixed(2) : "") + " · " + o.status.toUpperCase();
      ov.tags.push({ price: pos(o.entry), text: txt, back: col, label: "" });
    });
  }

  // Phase 7: AI cursor card + live action feed + LIVE order markers. Display-only, one renderer each.
  let orders = { objs: [], list: [] };
  function drawCursor(g) {
    const c = ctx.c;
    const anchor = c ? M.cursorAnchor(c, { viewport: ctx.viewport, ai_cursor: ctx.ai_cursor }) : null;
    const el = $("sc-ai");
    const show = anchor && on("ai");
    if (!show) { if (el) el.classList.add("hidden"); return null; }
    const px = linearX(anchor);
    const py = anchor.price != null ? yPrice(anchor.price) : yPrice(c.bars[anchor.idx].c);
    const stg = String(anchor.stage || "OBSERVE").toUpperCase();
    const conf = anchor.confidence == null ? "" : " · " + Math.round(anchor.confidence * 100) + "%";
    if (el) {
      const leftSide = px != null && px > (chart.timeScale().width() - 300);
      el.classList.toggle("left", leftSide);
      el.classList.remove("hidden");
      el.style.left = Math.round(px == null ? 0 : px) + "px";
      el.style.top = Math.round(py == null ? 0 : py) + "px";
      el.innerHTML = `<span class="sc-ai-badge">AI<span class="sc-ai-stage">${esc(stg)}</span></span>` +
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
  function xOfTime(t) {
    const c = ctx.c;
    if (t == null) return null;
    const x = chart.timeScale().timeToCoordinate(Number(t) + M.shift(c));
    return x == null ? null : x;
  }
  function renderFeed() {
    const el = $("sc-feed");
    if (!el) return;
    const items = ((ctx.activity || {}).items || (ctx.activity || {}).events || []);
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
    const reg = ctx.registry || { objects: [] };
    const aiCur = M.aiCursor(c, ctx.viewport || null);
    const draws = M.registryDrawables(c, reg.objects || []);
    const live = (layer) => draws.filter((d) => d.layer === layer && !d.terminal);
    const zoneN = live("zones").length, levelN = live("levels").length, signalN = live("signals").length;
    const evs = draws.filter((d) => d.layer === "events" && !d.terminal)
      .slice().sort((a, b) => ((b.times && (b.times.t1 || b.times.t0)) || 0) - ((a.times && (a.times.t1 || a.times.t0)) || 0));
    const evLast = evs[0];
    const structure = [st.trend, evLast ? (evLast.label || evLast.kind) : "", zoneN ? zoneN + " vùng" : ""].filter(Boolean).join(" · ") || "—";
    const vol = st.volatility || "—", atrp = st.atr_pct === null || st.atr_pct === undefined ? "—" : Number(st.atr_pct).toFixed(3) + "%";
    const pl = trade.plan || {}, risk = pl.entry > 0 && pl.sl > 0 && pl.tp > 0 ? (Math.abs(pl.tp - pl.entry) / Math.abs(pl.entry - pl.sl)).toFixed(1) : "—";
    $("sc-legend-0").innerHTML =
      `<div class="sc-title"><b>${esc(c.symbol)}</b><span class="sc-tf">${esc(c.timeframe)}</span><span id="sc-ohlc" class="sc-ohlc">${ohlcHtml()}</span></div>` +
      `<div class="sc-rows">${row("ema20", M.C.ema20, "EMA20", p(ind.ema20_last))}${row("ema50", M.C.ema50, "EMA50", p(ind.ema50_last))}` +
      `${row("atrb", M.C.band, "ATR14", p(ind.atr14))}${row("adx", null, "ADX14", n2(ind.adx14))}` +
      `${row("zones", null, "VÙNG", zoneN)}${row("events", null, "CẤU TRÚC", live("events").length)}` +
      `${row("levels", M.C.entry, "KẾ HOẠCH", pl.entry > 0 ? `${sideVi(pl.side)} ${pl.lot || ""} · RR ${risk}` : levelN ? levelN + " kế hoạch" : "—")}` +
      `${row("live", M.C.paper, "VỊ THẾ", trade.poss ? trade.poss.length + ((trade.orders || []).length ? " +" + trade.orders.length + " chờ" : "") : "—")}${row("markers", M.C.win, "GIAO DỊCH", trade.closed || 0)}` +
      `${row("ai", "#22d3ee", "AI", aiCur ? (String(aiCur.action || "OBSERVING_ZONE").replace(/_/g, " ")) : "—")}</div>` +
      `<div class="sc-regime"><span class="sc-badge" style="color:${ind.trend === "TREND_UP" ? "#34d399" : ind.trend === "TREND_DOWN" ? "#fb7185" : "#cbd5e1"}">${esc(ind.trend || "—")}</span>` +
      `<span class="sc-badge">${esc(structure)}</span><span class="sc-badge" style="color:${vol === "HIGH" ? "#fbbf24" : vol === "LOW" ? "#94a3b8" : "#cbd5e1"}">VOL ${esc(vol)} · ATR ${esc(atrp)}</span></div>`;
    const bars = c.bars, last = bars[bars.length - 1];
    $("sc-legend-1").innerHTML = `<div class="sc-rows">${row("volume", null, "Volume", last ? fmtVol(last.v) : "—")}</div>`;
    $("sc-legend-2").innerHTML = `<div class="sc-rows">${row("rsi", M.C.rsi, "RSI14", n2(ind.rsi14))}${row("signals", M.C.sl, "TÍN HIỆU", signalN)}</div>`;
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
    const liveExec = Boolean((st.safety && st.safety.live_execution_enabled) || st.live_execution_enabled);
    const armed = !!(la.armed && !cb.open), mode = !live ? "PAPER" : !liveExec ? "LIVE · READ-ONLY" : armed ? "LIVE AUTO · ĐÃ ARM" : "LIVE · CHƯA ARM";
    const tag = live ? "LIVE" : "PAPER";
    const cur = live
      ? (perf.currency
        || (st.live_positions && st.live_positions.account && st.live_positions.account.currency)
        || (st.account && st.account.live_readonly && st.account.live_readonly.currency)
        || (st.watched && /c$/i.test(st.watched.symbol || "") ? "USC" : ((st.account && st.account.currency) || "USD")))
      : ((st.account && st.account.currency) || "USD");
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

  // D7: the activity panel floats inside the price pane, right of the status text and left of the price axis,
  // so it never covers the RSI pane, the right axis labels or the TradingView logo lane.
  function placeActivity() {
    const act = $("sc-activity"), ui = $("sc-ui");
    if (!act || !ui || !chart) return;
    const panes = chart.panes();
    const p0 = panes[0] && panes[0].getHTMLElement();
    if (!p0) return;
    const r = p0.getBoundingClientRect(), base = ui.getBoundingClientRect();
    const axW = Math.round(chart.priceScale("right").width() || 0);
    const right = Math.round(window.innerWidth - r.right + axW + 10);
    act.style.left = "auto";
    act.style.right = right + "px";
    act.style.top = "auto";
    act.style.width = Math.min(320, Math.max(220, Math.round(window.innerWidth * 0.24))) + "px";
    const status = $("sc-status"), st = status ? status.getBoundingClientRect() : null;
    const actLeft = window.innerWidth - right - act.offsetWidth;
    const aboveStatus = st && st.width > 0 && actLeft < st.right + 6;
    act.style.bottom = aboveStatus ? Math.round(window.innerHeight - st.top + 4) + "px" : Math.round(window.innerHeight - r.bottom + 8) + "px";
    const maxByPane = Math.round((aboveStatus ? st.top - 4 : r.bottom - 8) - (r.top + 8));
    act.style.maxHeight = Math.max(96, Math.min(Math.round(window.innerHeight * 0.34), maxByPane)) + "px";
  }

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
    const ps = chart.priceScale("right").width(), feed = $("sc-feed");
    if (feed) { feed.style.top = Math.round(r.top - base.top + 6) + "px"; feed.style.right = Math.round(ps + 8) + "px"; }
    // The note line sits cleanly between the legend and the live feed (or drops below the legend when narrow).
    const lgRect = $("sc-legend-0").getBoundingClientRect();
    const feedRect = feed ? feed.getBoundingClientRect() : null;
    const noteLeft = Math.max(r.left, lgRect.right) - base.left + 12;
    const noteRight = (feedRect && feedRect.width > 0 ? feedRect.left : r.right - ps) - base.left - 12;
    if (noteRight - noteLeft >= 120) {
      note.style.top = "0px";
      note.style.left = Math.round(noteLeft) + "px";
      note.style.maxWidth = Math.round(noteRight - noteLeft) + "px";
    } else {
      note.style.top = Math.round(lgRect.bottom - base.top + 4) + "px";
      note.style.left = "8px";
      note.style.maxWidth = Math.max(120, Math.round(noteRight - 8)) + "px";
    }
    placeActivity();
    drawCursor(null);
  }

  // D7: measured geometry of the price-pane legend and the TradingView attribution logo (paid, not moved).
  function layout() {
    const r = (el) => { if (!el) return null; const cs = window.getComputedStyle(el); if (cs.display === "none" || cs.visibility === "hidden" || el.classList.contains("hidden")) return null; const b = el.getBoundingClientRect(); if (!(b.width > 0 && b.height > 0)) return null; return { l: Math.round(b.left), t: Math.round(b.top), r: Math.round(b.right), b: Math.round(b.bottom), w: Math.round(b.width), h: Math.round(b.height) }; };
    const lg = $("sc-legend-0"), logo = $("tv-attr-logo"), noteEl = $("sc-note"), feedEl = $("sc-feed"), toastEl = $("toast-root");
    const rows = lg ? [...lg.querySelectorAll(".sc-row")].map(r).filter(Boolean) : [];
    const lr = r(lg), lo = r(logo), nr = r(noteEl), fr = r(feedEl), tr = r(toastEl);
    const overlap = (a, b) => !!a && !!b && a.l < b.r && a.r > b.l && a.t < b.b && a.b > b.t;
    const named = [["legend", lr], ["note", nr], ["feed", fr], ["toast", tr], ["logo", lo]].filter((x) => !!x[1]);
    const pairs = [];
    for (let i = 0; i < named.length; i++) {
      for (let j = i + 1; j < named.length; j++) {
        if (overlap(named[i][1], named[j][1])) pairs.push(named[i][0] + "/" + named[j][0]);
      }
    }
    return { vw: window.innerWidth, vh: window.innerHeight, legend: lr, rows, logo: lo, note: nr, feed: fr, toast: tr,
      wrapped: rows.length > 4, overlap: overlap(lr, lo) || rows.some((x) => overlap(x, lo)),
      panelOverlaps: { hasOverlap: pairs.length > 0, pairs } };
  }

  window.SuperChart = { init, render, error, chart: () => chart, layout,
    stats: () => ({ draws: ov.draws, band: (ov.data.band || []).length, zones: (ov.data.boxes || []).length, marks: (ov.data.marks || []).length,
      ai: ov.data.ai ? { i: ov.data.ai.i, price: ov.data.ai.price, action: ov.data.ai.action } : null,
      plan: trade.plan, positions: trade.poss, orders: trade.orders, closed: trade.closed, lines: lines.length, tags: ov.tags, boxes: ov.boxes,
      activity: (ov.data.marks || []).filter((m) => m.activity).length,
      drawables: (ctx.registry && ctx.registry.objects || []).filter((o) => o && o.kind !== "order_marker").length,
      orderMarkers: orders.list.length,
      cursor: (ctx.ai_cursor && ctx.ai_cursor.action) || null,
      feed: ((ctx.activity || {}).items || (ctx.activity || {}).events || []).length }) };
})();
