/* AGI Trading Terminal — vanilla JS SPA (no build step, no CDN). */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const MONO = "'Cascadia Mono','Consolas','SFMono-Regular',monospace";
  const SANS = "'Inter','Segoe UI',system-ui,sans-serif";

  const LAYER_KEY = "agi_tw_chart_layers_v1";
  const LAYER_DEFAULTS = { swings: true, events: true, zones: true, levels: true, markers: true, live: true };
  function loadLayers() {
    try {
      const raw = window.localStorage ? window.localStorage.getItem(LAYER_KEY) : null;
      if (!raw) return Object.assign({}, LAYER_DEFAULTS);
      const obj = JSON.parse(raw);
      return Object.assign({}, LAYER_DEFAULTS, obj && typeof obj === "object" ? obj : {});
    } catch (e) { return Object.assign({}, LAYER_DEFAULTS); }
  }
  function saveLayers() {
    try { if (window.localStorage) window.localStorage.setItem(LAYER_KEY, JSON.stringify(S.layers)); } catch (e) { /* ignore */ }
  }

  const S = {
    state: null,
    candles: null,
    symbol: null,
    timeframe: null,
    mode: "PAPER",
    posTab: "positions",
    brainTab: "events",
    view: "dashboard",
    layers: loadLayers(),
    watchlist: null,
    runningJob: null,
    jobSeen: null,
    viewCount: 90,
    rightOffset: 0,
    drag: null,
    crosshair: null,
    hover: null,
    serverOffset: 0,
    fetchError: null,
    fetchingState: false,
    fetchingCandles: false,
    sse: null,
    sseConnected: false,
    modalStep: 1,
    modalMode: null,
    expandedDecisions: {},
    expandedJournal: {},
    liveToken: null,
    liveModalStep: 1,
    lastRenderJson: {},
    optionsPopulated: false,
    rafPending: false,
    // phase 3
    askHistory: [],
    askLoading: false,
    askJobId: null,
    systemsAgg: null,
    systemsLoading: false,
    systemsError: null,
    journalData: null,
    journalLoading: false,
    journalError: null,
    journalFilters: { symbol: "", action: "", outcome: "", q: "", page: 1, limit: 20 },
    lastJournalFetch: 0,
    lastSystemsFetch: 0,
    // phase 4
    evolution: null,
    liveAuto: null,
    evoLoading: false,
    evoError: null,
    lastEvoFetch: 0,
    lastLiveAutoFetch: 0,
  };

  // ------------------------------------------------------------- utilities
  function esc(v) {
    if (v === null || v === undefined) return "";
    return String(v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }
  function num(v, fallback = null) {
    const n = typeof v === "number" ? v : parseFloat(v);
    return Number.isFinite(n) ? n : fallback;
  }
  function price(v, digits) {
    const n = num(v);
    if (n === null) return "—";
    return n.toFixed(digits === undefined || digits === null ? 2 : digits);
  }
  function money(v, currency, signed) {
    const n = num(v);
    if (n === null) return "—";
    const sign = signed && n > 0 ? "+" : "";
    return sign + n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + (currency ? " " + currency : "");
  }
  function isCentCurrency(cur) {
    const c = String(cur || "").trim().toUpperCase();
    return c.length === 3 && c.endsWith("C");
  }
  function centCurrencyUsd(v, cur) {
    if (!isCentCurrency(cur)) return null;
    const n = num(v);
    return n === null ? null : n / 100;
  }
  function moneyWithUsd(v, currency, signed) {
    const base = money(v, currency, signed);
    const usd = centCurrencyUsd(v, currency);
    if (usd === null) return base;
    return `${base} ≈ ${money(usd, "USD", signed)}`;
  }
  function pct(v, digits = 1) {
    const n = num(v);
    if (n === null) return "—";
    return n.toFixed(digits) + "%";
  }
  function shortModel(m) {
    if (!m) return "—";
    const s = String(m);
    const parts = s.split("/");
    return parts[parts.length - 1] || s;
  }
  function fmtTime(iso, withDate) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    const ss = String(d.getSeconds()).padStart(2, "0");
    if (withDate) return `${String(d.getMonth() + 1).padStart(2, "0")}/${String(d.getDate()).padStart(2, "0")} ${hh}:${mm}`;
    return `${hh}:${mm}:${ss}`;
  }
  function ageStr(sec) {
    const n = num(sec);
    if (n === null) return "—";
    if (n < 60) return `${Math.round(n)}s`;
    if (n < 3600) return `${Math.floor(n / 60)}m`;
    if (n < 86400) return `${Math.floor(n / 3600)}h`;
    return `${Math.floor(n / 86400)}d`;
  }
  function pnlClass(v) {
    const n = num(v, 0) || 0;
    if (n > 0.004) return "pnl-pos";
    if (n < -0.004) return "pnl-neg";
    return "pnl-flat";
  }
  function signedStr(v, digits = 2) {
    const n = num(v);
    if (n === null) return "—";
    return (n > 0 ? "+" : "") + n.toFixed(digits);
  }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

  // ------------------------------------------------- live-mode truthful wording
  function liveModeEnabled(st) {
    return !!(st && st.safety && st.safety.live_execution_enabled);
  }
  function liveAccountLabel(st) {
    const a = (st && st.account && st.account.live_readonly) || {};
    if (a.login || a.server) return `${a.login || "?"}@${a.server || "?"}`;
    return "tài khoản MT5 thật (login/server chưa có trong state)";
  }
  function liveAutoGateFacts(st) {
    const la = (st && st.live_auto) || {};
    const safety = (st && st.safety) || {};
    const rg = la.risk_gates || safety.live_auto_risk_gates || (st && st.live && st.live.risk_gates) || {};
    return {
      risk: rg.max_risk_pct !== undefined ? rg.max_risk_pct : "—",
      hardCap: rg.hard_max_risk_pct !== undefined ? rg.hard_max_risk_pct : 1,
      maxLot: rg.max_volume !== undefined ? rg.max_volume : "—",
      maxDailyTrades: rg.max_daily_trades !== undefined ? rg.max_daily_trades : "—",
      maxPositions: rg.max_positions !== undefined ? rg.max_positions : "—",
      dailyLoss: rg.daily_loss_stop_pct !== undefined ? rg.daily_loss_stop_pct : "—",
      magic: rg.magic !== undefined ? rg.magic : (la.magic !== undefined ? la.magic : "—"),
      whitelist: (rg.symbol_whitelist || []).join(", ") || "—",
    };
  }
  function liveAutoGatesHtml(st) {
    const g = liveAutoGateFacts(st);
    return `<li>Giới hạn LIVE AUTO hiện tại: rủi ro/lệnh ≤ <b>${esc(String(g.risk))}%</b> (hard cap ≤ <b>${esc(String(g.hardCap))}%</b>), KL tối đa <b>${esc(String(g.maxLot))} lot</b>, tối đa <b>${esc(String(g.maxDailyTrades))} lệnh/ngày</b>, tối đa <b>${esc(String(g.maxPositions))} vị thế</b>, dừng lỗ ngày <b>${esc(String(g.dailyLoss))}%</b>, magic <b>${esc(String(g.magic))}</b>, whitelist <b>${esc(String(g.whitelist))}</b>.</li>`;
  }
  function evoScoreValue(v) {
    if (v === null || v === undefined) return null;
    const n = num(v);
    if (n === null || n <= -900) return null;
    return n;
  }
  function evoScoreText(am, stats) {
    if (stats && Number(stats.scored) === 0) return "chưa chấm";
    const v = evoScoreValue(am && am.score);
    return v === null ? "chưa chấm" : String(v);
  }

  function toast(msg, kind, ms) {
    const root = $("toast-root");
    if (!root) return;
    while (root.children.length >= 3) {
      try { root.removeChild(root.firstElementChild); } catch (e) { break; }
    }
    const div = document.createElement("div");
    div.className = "toast " + (kind || "ok");
    div.textContent = msg;
    root.appendChild(div);
    setTimeout(() => { try { root.removeChild(div); } catch (e) { /* ignore */ } }, ms || 4200);
  }

  async function api(path, opts) {
    const o = opts || {};
    const init = { method: o.method || "GET", headers: { "Accept": "application/json" } };
    if (o.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(o.body);
    }
    let resp;
    try {
      resp = await fetch(path, init);
    } catch (err) {
      throw new Error("Không kết nối được backend: " + err.message);
    }
    let data = null;
    try { data = await resp.json(); } catch (e) { data = { ok: false, error: "Phản hồi không phải JSON (HTTP " + resp.status + ")" }; }
    if (!resp.ok || data.ok === false) {
      const err = new Error((data && data.error) || ("HTTP " + resp.status));
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  // ------------------------------------------------------------- polling
  function applyState(st) {
    if (!st || !st.ok) return false;
    S.state = st;
    S.mode = st.mode;
    if (st.watchlist) S.watchlist = st.watchlist;
    if (st.live_auto) S.liveAuto = st.live_auto;
    if (st.evolution && st.evolution.ok) S.evolution = st.evolution;
    const firstLoad = !S.symbol;
    if (!S.symbol) S.symbol = st.watched.symbol;
    if (!S.timeframe) S.timeframe = st.watched.timeframe;
    S.serverOffset = (num(st.server_epoch, Date.now() / 1000) || Date.now() / 1000) - Date.now() / 1000;
    const c = st.council || {};
    if (c.running && c.job && c.job.job_id) {
      if (S.runningJob !== c.job.job_id) { S.runningJob = c.job.job_id; S.jobSeen = c.job.job_id; }
    }
    renderAll();
    if (firstLoad) { fetchCandles(); }
    return firstLoad;
  }

  async function fetchState() {
    if (S.fetchingState) return;
    S.fetchingState = true;
    try {
      const st = await api("/api/state");
      S.fetchError = null;
      applyState(st);
    } catch (err) {
      S.fetchError = err.message || "Lỗi không xác định";
      renderBanners();
      renderHeaderOffline();
    } finally {
      S.fetchingState = false;
    }
  }

  function connectStream() {
    if (!window.EventSource) { S.sseConnected = false; return; }
    try {
      if (S.sse) { try { S.sse.close(); } catch (e) { /* ignore */ } }
      const es = new EventSource("/api/stream?interval=2");
      S.sse = es;
      es.addEventListener("state", (ev) => {
        try {
          const payload = JSON.parse(ev.data || "{}");
          if (payload && payload.state) {
            S.sseConnected = true;
            S.fetchError = null;
            applyState(payload.state);
          }
        } catch (e) { /* ignore malformed frame, polling stays as backup */ }
      });
      es.onopen = () => { S.sseConnected = true; };
      es.onerror = () => { S.sseConnected = false; };
    } catch (e) { S.sseConnected = false; }
  }

  async function fetchCandles() {
    if (!S.symbol || S.fetchingCandles) return;
    S.fetchingCandles = true;
    try {
      const c = await api(`/api/candles?symbol=${encodeURIComponent(S.symbol)}&timeframe=${encodeURIComponent(S.timeframe)}&limit=300&source=auto`);
      const changed = !S.candles || S.candles.symbol !== c.symbol || S.candles.timeframe !== c.timeframe;
      S.candles = c;
      if (changed) {
        S.rightOffset = 0;
        S.viewCount = Math.min(90, Math.max(20, (c.bars || []).length));
      }
      renderChartMeta();
      drawChart();
    } catch (err) {
      const fb = $("chart-fallback");
      if (fb) { fb.textContent = "Không tải được dữ liệu nến: " + (err.message || "lỗi"); fb.classList.remove("hidden"); }
    } finally {
      S.fetchingCandles = false;
    }
  }

  async function pollJob() {
    if (!S.runningJob) return;
    const jid = S.runningJob;
    try {
      const j = await api("/api/council/status?job_id=" + encodeURIComponent(jid));
      if (j.running) {
        renderRunButton();
        return;
      }
      S.runningJob = null;
      renderRunButton();
      if (j.status === "error") {
        toast("Hội đồng lỗi: " + (j.error || "unknown") + " — đã fallback WAIT", "err", 6000);
      } else {
        const r = j.result || {};
        const veto = r.risk && r.risk.veto;
        toast(`Hội đồng hoàn tất: ${r.action || "WAIT"}${veto ? " (RISK VETO)" : ""} · ${r.summary_vi || ""}`, veto ? "warn" : "ok", 5000);
      }
      await Promise.all([fetchState(), fetchCandles()]);
    } catch (err) {
      // Job may have been trimmed; fall back to state
      S.runningJob = null;
      renderRunButton();
    }
  }

  function tickCountdown() {
    const st = S.state;
    const el = $("auto-countdown");
    if (!el) return;
    if (!st) { el.textContent = "—"; return; }
    const ac = st.auto || (st.council && st.council.auto_cycle) || {};
    const extra = $("auto-extra");
    const syms = (ac.effective_symbols || ac.symbols || []).join(", ");
    if (extra) {
      const bits = [];
      if (ac.enabled) bits.push(syms || "—");
      if (ac.backing_off) bits.push(`backoff ${ac.cooldown_remaining_sec || 0}s`);
      if (ac.consecutive_failures) bits.push(`lỗi FCC ×${ac.consecutive_failures}`);
      extra.textContent = bits.join(" · ");
    }
    if (!ac.enabled || !ac.next_cycle_at) { el.textContent = "Auto: TẮT"; return; }
    const now = Date.now() / 1000 + S.serverOffset;
    if (ac.backing_off && ac.cooldown_until) {
      const crm = Math.max(0, ac.cooldown_until - now);
      el.textContent = `FCC backoff: ${Math.ceil(crm)}s`;
      return;
    }
    const rem = Math.max(0, ac.next_cycle_at - now);
    const mm = String(Math.floor(rem / 60)).padStart(2, "0");
    const ss = String(Math.floor(rem % 60)).padStart(2, "0");
    el.textContent = rem <= 0 && st.council.running ? "Đang chạy chu kỳ…" : `Chu kỳ kế tiếp: ${mm}:${ss}`;
  }

  // ------------------------------------------------------------- header
  function populateControls() {
    const st = S.state;
    if (!st) return;
    const sel = $("symbol-select");
    if (sel && !S.optionsPopulated) {
      sel.innerHTML = (st.symbols || []).map((s) => `<option value="${esc(s.symbol)}">${esc(s.label || s.symbol)}</option>`).join("");
      S.optionsPopulated = true;
    }
    if (sel && sel.value !== S.symbol) sel.value = S.symbol;
    const pills = $("tf-pills");
    if (pills) {
      const tfs = st.timeframes || ["M1", "M5", "M15", "M30", "H1", "H4"];
      const html = tfs.map((tf) => `<button class="tf-pill ${tf === S.timeframe ? "active" : ""}" data-action="set-tf" data-tf="${esc(tf)}">${esc(tf)}</button>`).join("");
      if (pills.dataset.html !== html) { pills.innerHTML = html; pills.dataset.html = html; }
    }
  }

  function renderHeader() {
    const st = S.state;
    if (!st) return;
    populateControls();
    const m = st.market || {};
    const digits = m.digits !== undefined && m.digits !== null ? m.digits : 2;
    $("t-bid").textContent = price(m.bid, digits);
    $("t-ask").textContent = price(m.ask, digits);
    $("t-spread").textContent = m.spread_points !== null && m.spread_points !== undefined ? `${price(m.spread, digits)} (${Math.round(num(m.spread_points, 0))} pts)` : "—";
    const chg = num(m.change_pct);
    const chgEl = $("t-change");
    chgEl.textContent = chg === null ? "—" : (chg > 0 ? "+" : "") + chg.toFixed(2) + "%";
    chgEl.className = "t-val " + (chg === null ? "" : chg > 0 ? "up" : chg < 0 ? "down" : "");

    const acc = st.account || {};
    const cur = acc.currency || "USD";
    $("a-equity").textContent = moneyWithUsd(acc.equity, cur);
    $("a-balance").textContent = moneyWithUsd(acc.balance, cur);
    const fl = num(acc.floating_pnl, 0) || 0;
    const flEl = $("a-floating");
    flEl.textContent = moneyWithUsd(fl, cur, true);
    flEl.className = "acct-val " + (fl > 0.004 ? "pos" : fl < -0.004 ? "neg" : "flat");

    // Badges
    const fcc = (st.council && st.council.fcc) || {};
    const fccBadge = $("badge-fcc");
    const offline = S.fetchError || !fcc.healthy;
    let modelTxt = shortModel(fcc.model || "");
    if (modelTxt && modelTxt.length > 13) modelTxt = modelTxt.slice(0, 12) + "…";
    if (!S.fetchError && fcc.healthy) {
      fccBadge.className = "badge ok";
      fccBadge.title = `FCC gateway xử lý được (${fcc.base_url || "127.0.0.1:8082"}) · ${fcc.latency_ms || 0}ms`;
      fccBadge.innerHTML = `<span class="dot"></span><span class="b-text">FCC LIVE${modelTxt && modelTxt !== "—" ? " · " + esc(modelTxt) : ""}</span>`;
    } else {
      fccBadge.className = "badge bad";
      fccBadge.title = S.fetchError ? "Mất kết nối backend" : ("FCC OFFLINE: " + (fcc.error || "không phản hồi"));
      fccBadge.innerHTML = `<span class="dot"></span><span class="b-text">${S.fetchError ? "BACKEND OFFLINE" : "FCC OFFLINE · FAIL-CLOSED WAIT"}</span>`;
    }

    const srcBadge = $("badge-source");
    if (m.source) {
      const stale = !!m.stale;
      srcBadge.className = "badge " + (m.is_live && !stale ? "ok" : "warn");
      srcBadge.title = (m.note || "") + (m.as_of ? " · as_of " + m.as_of : "");
      srcBadge.innerHTML = `<span class="dot"></span><span class="b-text">${esc(m.source_label || m.source)}${stale ? " · CŨ " + ageStr(m.age_sec) : ""}</span>`;
    } else {
      srcBadge.className = "badge bad";
      srcBadge.innerHTML = `<span class="dot"></span><span class="b-text">NGUỒN: LỖI</span>`;
    }

    const mt5 = (st.systems && st.systems.mt5) || {};
    const mt5Badge = $("badge-mt5");
    if (mt5.available) {
      mt5Badge.className = "badge info";
      mt5Badge.title = "MetaTrader5 chỉ đọc qua python: " + (mt5.python || "—");
      mt5Badge.innerHTML = `<span class="dot"></span><span class="b-text">MT5 BRIDGE · READ-ONLY</span>`;
    } else {
      mt5Badge.className = "badge warn";
      mt5Badge.title = mt5.error || "MT5 không khả dụng — dùng feed snapshot/DEMO";
      mt5Badge.innerHTML = `<span class="dot"></span><span class="b-text">MT5 OFF · ${m.is_demo ? "DEMO" : "FEED"}</span>`;
    }

    const lat = num(m.latency_ms) || (m.is_live ? 0 : num(fcc.latency_ms, 0));
    const latBadge = $("badge-latency");
    latBadge.className = "badge " + (lat > 1500 ? "warn" : "info");
    latBadge.title = `Độ trễ lấy dữ liệu ${lat}ms · FCC ${fcc.latency_ms || 0}ms · cache ${m.cache_age_sec || 0}s`;
    latBadge.innerHTML = `<span class="dot"></span><span class="b-text">⚡ ${lat} ms</span>`;

    const modeBadge = $("mode-badge");
    const liveExecOn = liveModeEnabled(st);
    if (st.mode === "LIVE") {
      modeBadge.className = "mode-badge live";
      if (liveExecOn) {
        modeBadge.textContent = "LIVE · LỆNH THẬT";
        modeBadge.title = `Chế độ LIVE: sau khi arm LIVE EXECUTION hoặc LIVE AUTO, app SẼ gửi lệnh THẬT tới ${liveAccountLabel(st)}. Bấm để xem/quay về PAPER.`;
      } else {
        modeBadge.textContent = "LIVE · READ-ONLY";
        modeBadge.title = "Chế độ LIVE chỉ đọc. Bấm để quay về PAPER.";
      }
    } else {
      modeBadge.className = "mode-badge paper";
      modeBadge.textContent = "PAPER";
      modeBadge.title = liveExecOn
        ? "Chế độ PAPER mô phỏng. Bấm để chuyển sang LIVE (live_execution_enabled=true: LIVE + arm có thể gửi lệnh THẬT)."
        : "Chế độ PAPER mô phỏng. Bấm để xem chuyển sang LIVE (cần xác nhận kép).";
    }

    const live = acc.live_readonly;
    const acctLive = $("account-live");
    if (acctLive) {
      const acctTxt = live
        ? `${live.login || "?"}@${live.server || "?"} · ${live.currency || ""} ${money(live.balance, "").trim()} · equity ${money(live.equity, "").trim()}`
        : "chưa có dữ liệu";
      acctLive.textContent = liveExecOn ? `MT5 live: ${acctTxt}` : `MT5 (read-only): ${acctTxt}`;
    }
    const fLive = $("footer-live-state");
    if (fLive) {
      const liveOn = liveModeEnabled(st);
      const sessionArmed = !!(st.safety && (st.safety.live_execution_active || st.safety.live_session_armed));
      const autoArmed = !!(st.live_auto && st.live_auto.armed && !((st.live_auto.circuit_breaker || {}).open));
      if (!liveOn) fLive.textContent = "LIVE execution tắt an toàn";
      else if (sessionArmed || autoArmed) fLive.textContent = `LIVE execution ĐANG ARM${st.mode !== "LIVE" ? " (chờ chuyển mode LIVE)" : ""}`;
      else fLive.textContent = "LIVE execution ĐÃ BẬT · chưa arm";
    }
    $("footer-status").textContent = `Cập nhật ${fmtTime(st.server_time)} · chế độ ${st.mode} · ${st.source_mode === "demo" ? "nguồn DEMO (ép buộc)" : "nguồn tự động"}`;
  }

  function renderHeaderOffline() {
    // When state is null or stale, show obvious offline badges.
    const fccBadge = $("badge-fcc");
    if (fccBadge) {
      fccBadge.className = "badge bad";
      fccBadge.innerHTML = `<span class="dot"></span><span class="b-text">BACKEND OFFLINE</span>`;
    }
  }

  function renderBanners() {
    const stack = $("banner-stack");
    if (!stack) return;
    const items = [];
    if (S.fetchError) {
      items.push({ cls: "danger", html: `⛔ <b>MẤT KẾT NỐI BACKEND</b> — ${esc(S.fetchError)}. Dữ liệu hiển thị có thể đã cũ; hội đồng sẽ fail-closed về <b>WAIT</b>.` });
    }
    const st = S.state;
    if (st) {
      const m = st.market || {};
      const fcc = (st.council && st.council.fcc) || {};
      if (!S.fetchError && !fcc.healthy) {
        items.push({ cls: "danger", html: `⛔ <b>FCC OFFLINE</b> — hội đồng AGI sẽ fail-closed về <b>WAIT</b> (không có não AGI). Lỗi: ${esc(fcc.error || "không phản hồi")}.` });
      }
      const la = st.live_auto || {};
      const laCb = la.circuit_breaker || {};
      const laAuto = st.auto || {};
      if (st.market_stale) {
        const barIso = st.last_bar_time_iso || null;
        const barTxt = barIso ? fmtTime(barIso, true) : "—";
        items.push({ cls: "warn", html: `⏸ <b>THỊ TRƯỜNG ĐÓNG CỬA / DỮ LIỆU ĐÔNG CỨNG</b> — nến đóng gần nhất <b>${esc(barTxt)}</b> (${esc(ageStr(st.stale_sec))} trước, giới hạn ${esc(String((laAuto && laAuto.max_stale_bars) ?? 10))} bars). <b>Auto cycle tạm dừng</b> — không gọi hội đồng/LLM, không ghi thêm quyết định; LIVE AUTO từ chối giao dịch (<code>stale_data</code>).` });
      }
      if (laCb.open) {
        items.push({ cls: "danger", html: `⛔ <b>LIVE AUTO KHÓA CIRCUIT BREAKER</b> — lý do: <b>${esc(laCb.reason || "—")}</b> (ngày ${esc(laCb.date || "—")}). Hệ thống đã tự disarm và không gửi lệnh thật cho tới ngày mai hoặc tới khi bạn mở khoá thủ công.` });
      } else if (st.live_execution_enabled && st.mode === "LIVE" && laAuto.enabled && !la.armed) {
        items.push({ cls: "warn", html: `⚠ <b>LIVE AUTO CHƯA ARM / ĐÃ DISARM</b> — vòng lặp AUTO đang bật nhưng LIVE AUTO chưa được arm (hoặc đã hết hạn), nên không có lệnh thật nào được gửi. Arm trong panel <b>LIVE AUTO</b> nếu muốn tự động giao dịch thật.` });
      } else if (st.live_execution_enabled && la.armed && st.mode !== "LIVE") {
        items.push({ cls: "warn", html: `⚠ <b>LIVE AUTO đã arm nhưng đang ở chế độ ${esc(st.mode)}</b> — cần chuyển sang chế độ LIVE (xác nhận 2 lớp) thì LIVE AUTO mới gửi lệnh thật.` });
      }
      if (st.mode === "LIVE") {
        const laArmed = !!(la.armed && !laCb.open);
        const liveExecOn = liveModeEnabled(st);
        if (liveExecOn) {
          if (laArmed) {
            items.push({ cls: "danger", html: `🔥 <b>CHẾ ĐỘ LIVE — LIVE AUTO ĐANG ARM</b>: vòng lặp AUTO có thể tự gửi lệnh THẬT qua MT5 tới ${esc(liveAccountLabel(st))} (magic ${esc(String(la.magic ?? "—"))}, hết hạn ${esc(la.expires_at_iso || "—")}), qua risk gate + circuit breaker + audit.` });
          } else {
            items.push({ cls: "warn", html: `🔓 <b>CHẾ ĐỘ LIVE — LIVE EXECUTION ĐANG BẬT</b> trên ${esc(liveAccountLabel(st))}: chưa arm LIVE EXECUTION/LIVE AUTO nên hiện chưa gửi lệnh thật; sau khi arm bằng cụm từ <code>XAC NHAN LIVE</code>, app <b>SẼ gửi lệnh THẬT</b> lên tài khoản thật. Lệnh PAPER bị khoá trong chế độ LIVE.` });
          }
        } else {
          items.push({ cls: "info", html: `🔒 <b>CHẾ ĐỘ LIVE — READ-ONLY</b>: chỉ hiển thị dữ liệu broker MT5. Không có lệnh thật nào được gửi; đặt lệnh PAPER bị khoá trong chế độ LIVE.` });
        }
      }
      if (m.is_demo) {
        const extra = m.quote_source === "EXISTING_FEED" ? " Giá snapshot lấy từ feed hệ thống có sẵn (read-only); nến là dữ liệu mô phỏng neo theo giá đó." : "";
        items.push({ cls: "warn", html: `⚠ <b>DỮ LIỆU DEMO</b> — ${esc(m.note || "Nến mô phỏng, không phải giá thị trường thật.")}${extra}` });
      } else if (m.is_live && m.stale) {
        items.push({ cls: "warn", html: `⚠ Giá MT5 có thể đã cũ (${esc(ageStr(m.age_sec))} trước). Kiểm tra kết nối terminal.` });
      }
      if (m.quote_source === "MT5_LIVE" && m.is_demo) {
        items.push({ cls: "warn", html: `⚠ Giá lấy từ MT5 LIVE nhưng nến lịch sử là DEMO (không đủ nến từ terminal).` });
      }
      const errs = st.errors || [];
      if (errs.length) {
        items.push({ cls: "warn", html: `⚠ Lỗi adapter không nghiêm trọng: ${esc(errs.join(" · "))}` });
      }
    }
    const html = items.map((it) => `<div class="banner ${it.cls}">${it.html}</div>`).join("");
    if (stack.dataset.html !== html) { stack.innerHTML = html; stack.dataset.html = html; }
  }

  // ------------------------------------------------------------- chart
  function renderChartMeta() {
    const st = S.state;
    const c = S.candles;
    if (!st) return;
    const m = st.market || {};
    $("chart-symbol").textContent = S.symbol || m.symbol || "—";
    $("chart-tf").textContent = S.timeframe || m.timeframe || "—";
    const srcChip = $("chart-source-chip");
    const sourceLabel = (c && c.source_label) || m.source_label || "—";
    srcChip.textContent = sourceLabel;
    srcChip.className = "chip " + (m.is_live && !m.stale ? "chip-live" : (m.stale ? "chip-warn" : "chip-demo"));
    const dot = $("chart-live-dot");
    dot.className = "live-dot " + (m.is_live && !m.stale ? "on" : "");
    $("chart-updated").textContent = `as_of ${fmtTime(m.as_of)} · trễ ${ageStr(m.age_sec)} · ${m.source || ""}`;
    const ind = (c && c.indicators) || st.indicators || {};
    const digits = (c && c.digits) || m.digits || 2;
    $("ind-ema20").textContent = price(ind.ema20_last, digits);
    $("ind-ema50").textContent = price(ind.ema50_last, digits);
    $("ind-rsi").textContent = ind.rsi14 !== null && ind.rsi14 !== undefined ? Number(ind.rsi14).toFixed(2) : "—";
    $("ind-atr").textContent = ind.atr14 !== null && ind.atr14 !== undefined ? Number(ind.atr14).toFixed(digits) : "—";
    $("ind-adx").textContent = ind.adx14 !== null && ind.adx14 !== undefined ? Number(ind.adx14).toFixed(2) : "—";
    const trendEl = $("ind-trend");
    trendEl.textContent = ind.trend || "—";
    trendEl.style.color = ind.trend === "TREND_UP" ? "#34d399" : ind.trend === "TREND_DOWN" ? "#fb7185" : "#cbd5e1";
    const stObj = (c && c.structure) || st.structure || {};
    const stEl = $("ind-structure");
    if (stEl) {
      const ev = stObj.last_event || {};
      const bits = [];
      if (stObj.trend) bits.push(stObj.trend);
      if (ev.kind) bits.push(`${ev.kind} ${ev.dir || ""}`.trim());
      else if (stObj.bos && stObj.bos !== "NONE") bits.push("BOS " + stObj.bos);
      if ((stObj.zones || []).length) bits.push((stObj.zones || []).length + " zone");
      stEl.textContent = bits.length ? bits.join(" · ") : "—";
      stEl.title = stObj.closed_bars ? `${stObj.closed_bars} nến đóng · không lookahead` : "";
    }
    const volEl = $("ind-vol");
    if (volEl) {
      const vol = stObj.volatility || "—";
      const ap = stObj.atr_pct !== null && stObj.atr_pct !== undefined ? Number(stObj.atr_pct).toFixed(3) + "%" : "—";
      volEl.textContent = `${vol} · ATR ${ap}`;
      volEl.style.color = vol === "HIGH" ? "#fbbf24" : vol === "LOW" ? "#94a3b8" : "#cbd5e1";
    }
    document.querySelectorAll('[data-action="toggle-layer"]').forEach((b) => {
      const layer = b.getAttribute("data-layer");
      b.classList.toggle("on", S.layers[layer] !== false);
    });
    const noteEl = $("chart-note");
    noteEl.textContent = (c && c.note) || m.note || "";
    noteEl.className = "chart-note" + (m.is_demo ? " demo" : "");
  }

  function nearestBarIndex(bars, t) {
    let best = -1, bestD = Infinity;
    for (let i = 0; i < bars.length; i++) {
      const d = Math.abs(bars[i].t - t);
      if (d < bestD) { bestD = d; best = i; }
      if (bars[i].t > t && d > bestD) break;
    }
    return best;
  }
  function fmtBarTime(epoch, tf) {
    const d = new Date(epoch * 1000);
    const dd = String(d.getDate()).padStart(2, "0");
    const mo = String(d.getMonth() + 1).padStart(2, "0");
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    if (tf === "H4" || tf === "H1" || tf === "D1") return `${dd}/${mo} ${hh}:${mm}`;
    return `${hh}:${mm}`;
  }

  function drawChart() {
    const canvas = $("chart-canvas");
    const wrap = $("chart-wrap");
    const fb = $("chart-fallback");
    if (!canvas || !wrap) return;
    const rect = wrap.getBoundingClientRect();
    const W = Math.max(200, rect.width), H = Math.max(160, rect.height);
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const c = S.candles;
    if (!c || !Array.isArray(c.bars) || c.bars.length < 2) {
      if (fb) { fb.textContent = "Chưa có dữ liệu nến (đang tải hoặc nguồn lỗi)."; fb.classList.remove("hidden"); }
      return;
    }
    if (fb) fb.classList.add("hidden");
    const bars = c.bars;
    const n = bars.length;
    const digits = c.digits !== undefined && c.digits !== null ? c.digits : 2;
    const ind = c.indicators || {};
    const ema20 = ind.ema20 || [];
    const ema50 = ind.ema50 || [];

    S.viewCount = clamp(Math.round(S.viewCount), 15, n);
    S.rightOffset = clamp(Math.round(S.rightOffset), 0, Math.max(0, n - S.viewCount));
    const endIdx = n - S.rightOffset;
    const startIdx = Math.max(0, endIdx - S.viewCount);
    const count = endIdx - startIdx;
    if (count < 2) return;

    const padL = 8, padR = 70, padT = 10, padB = 22;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const volH = Math.max(30, plotH * 0.16);
    const priceH = plotH - volH - 10;
    const priceTop = padT, priceBottom = padT + priceH;
    const volBottom = padT + plotH, volTop = priceBottom + 10;
    const step = plotW / count;
    const xOf = (i) => padL + (i - startIdx + 0.5) * step;

    let hi = -Infinity, lo = Infinity;
    for (let i = startIdx; i < endIdx; i++) {
      const b = bars[i];
      if (b.h > hi) hi = b.h;
      if (b.l < lo) lo = b.l;
      if (ema20[i] !== undefined && ema20[i] !== null) { if (ema20[i] > hi) hi = ema20[i]; if (ema20[i] < lo) lo = ema20[i]; }
      if (ema50[i] !== undefined && ema50[i] !== null) { if (ema50[i] > hi) hi = ema50[i]; if (ema50[i] < lo) lo = ema50[i]; }
    }
    let levelLines = Array.isArray(c.level_lines) ? c.level_lines.slice() : (Array.isArray(c.levels) ? c.levels.slice() : []);
    if (!levelLines.length && c.levels && typeof c.levels === "object" && !Array.isArray(c.levels)) {
      const lv = c.levels;
      [["ENTRY", lv.entry], ["SL", lv.sl], ["TP", lv.tp]].forEach(([kind, p]) => {
        if (num(p) !== null && Number(p) > 0) levelLines.push({ kind, price: p, action: lv.action, from: lv.from, veto: lv.veto });
      });
    }
    levelLines = levelLines.filter((lv) => num(lv.price) !== null && num(lv.price) > 0);
    let baseRange = hi - lo;
    if (baseRange <= 0) baseRange = Math.abs(hi) * 0.001 || 1;
    for (const lv of levelLines) {
      const p = Number(lv.price);
      if (p >= lo - baseRange * 0.6 && p <= hi + baseRange * 0.6) { hi = Math.max(hi, p); lo = Math.min(lo, p); }
    }
    const struct = c.structure || {};
    if (S.layers.zones !== false) {
      for (const z of (struct.zones || []).slice(0, 6)) {
        const zt = num(z.top), zb = num(z.bottom);
        if (zt === null || zb === null) continue;
        if (zt >= lo - baseRange * 0.5 && zb <= hi + baseRange * 0.5) {
          hi = Math.max(hi, Math.min(zt, hi + baseRange * 0.25));
          lo = Math.min(lo, Math.max(zb, lo - baseRange * 0.25));
        }
      }
    }
    if (!isFinite(hi) || !isFinite(lo)) return;
    const padRange = (hi - lo) * 0.08 || 0.5;
    hi += padRange;
    lo -= padRange;
    const yOf = (p) => priceTop + ((hi - p) / (hi - lo)) * priceH;

    // background grid
    ctx.font = `10px ${MONO}`;
    ctx.textBaseline = "middle";
    for (let g = 0; g <= 4; g++) {
      const p = lo + (hi - lo) * (g / 4);
      const y = Math.round(yOf(p)) + 0.5;
      ctx.strokeStyle = "rgba(148,163,184,0.10)";
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.fillStyle = "#7f90a8";
      ctx.textAlign = "left";
      ctx.fillText(p.toFixed(digits), W - padR + 6, y);
    }
    const labelN = clamp(Math.floor(plotW / 120), 2, 6);
    for (let g = 0; g <= labelN; g++) {
      const idx = Math.round(startIdx + (count - 1) * (g / labelN));
      if (idx < 0 || idx >= n) continue;
      const x = Math.round(xOf(idx)) + 0.5;
      ctx.strokeStyle = "rgba(148,163,184,0.06)";
      ctx.beginPath(); ctx.moveTo(x, priceTop); ctx.lineTo(x, volBottom); ctx.stroke();
      ctx.fillStyle = "#65758d";
      ctx.textAlign = g === 0 ? "left" : (g === labelN ? "right" : "center");
      ctx.fillText(fmtBarTime(bars[idx].t, c.timeframe), g === 0 ? x - 2 : (g === labelN ? x + 2 : x), H - 10);
    }

    // volume
    let vmax = 0;
    for (let i = startIdx; i < endIdx; i++) if ((bars[i].v || 0) > vmax) vmax = bars[i].v;
    if (vmax <= 0) vmax = 1;
    const bodyW = Math.max(1, Math.min(15, step * 0.66));
    for (let i = startIdx; i < endIdx; i++) {
      const b = bars[i];
      const x = xOf(i);
      const h = Math.max(1, ((b.v || 0) / vmax) * (volBottom - volTop));
      const up = b.c >= b.o;
      ctx.fillStyle = up ? "rgba(16,185,129,0.30)" : "rgba(244,63,94,0.30)";
      ctx.fillRect(x - bodyW / 2, volBottom - h, bodyW, h);
    }

    // supply / demand zones (derived from closed candles)
    if (S.layers.zones !== false) {
      for (const z of (struct.zones || [])) {
        const zt = num(z.top), zb = num(z.bottom);
        if (zt === null || zb === null || zt <= zb) continue;
        const yT = yOf(zt), yB = yOf(zb);
        if (yB < priceTop || yT > priceBottom) continue;
        const sIdx = clamp(Math.round(num(z.start_idx, startIdx)), startIdx, endIdx - 1);
        const x0 = xOf(sIdx) - step / 2;
        const x1 = xOf(endIdx - 1) + step / 2;
        const top = clamp(Math.min(yT, yB), priceTop, priceBottom);
        const bot = clamp(Math.max(yT, yB), priceTop, priceBottom);
        if (bot - top < 1) continue;
        const isSupply = z.kind === "SUPPLY";
        ctx.save();
        ctx.fillStyle = isSupply ? "rgba(244,63,94,0.085)" : "rgba(16,185,129,0.085)";
        ctx.strokeStyle = isSupply ? "rgba(251,113,133,0.35)" : "rgba(52,211,153,0.35)";
        ctx.lineWidth = 1;
        ctx.setLineDash(isSupply ? [4, 3] : []);
        ctx.fillRect(x0, top, Math.max(2, x1 - x0), bot - top);
        ctx.strokeRect(x0 + 0.5, top + 0.5, Math.max(2, x1 - x0) - 1, bot - top - 1);
        ctx.setLineDash([]);
        ctx.font = `700 9px ${MONO}`;
        ctx.textAlign = "left";
        ctx.fillStyle = isSupply ? "rgba(253,164,175,0.85)" : "rgba(110,231,183,0.85)";
        const lbl = `${isSupply ? "SUPPLY" : "DEMAND"} ${zt.toFixed(digits)}–${zb.toFixed(digits)}${z.touches > 1 ? " ×" + z.touches : ""}`;
        const ly = isSupply ? top + 9 : bot - 9;
        if (ly > priceTop + 8 && ly < priceBottom - 2) ctx.fillText(lbl, Math.max(padL + 4, x0 + 4), ly);
        ctx.restore();
      }
    }

    // candles
    for (let i = startIdx; i < endIdx; i++) {
      const b = bars[i];
      const x = Math.round(xOf(i)) + 0.5;
      const up = b.c >= b.o;
      const col = up ? "#16c784" : "#f43f5e";
      ctx.strokeStyle = col;
      ctx.fillStyle = col;
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x, yOf(b.h)); ctx.lineTo(x, yOf(b.l)); ctx.stroke();
      const yO = yOf(b.o), yC = yOf(b.c);
      const top = Math.min(yO, yC), bh = Math.max(1, Math.abs(yC - yO));
      ctx.fillRect(x - bodyW / 2, top, bodyW, bh);
    }

    // EMAs
    function line(arr, color, width) {
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.beginPath();
      let started = false;
      for (let i = startIdx; i < endIdx; i++) {
        const v = arr[i];
        if (v === undefined || v === null || !isFinite(v)) continue;
        const x = xOf(i), y = yOf(v);
        if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
    line(ema20, "#22d3ee", 1.5);
    line(ema50, "#f59e0b", 1.5);

    // structure: swing labels (HH/LH/HL/LL)
    if (S.layers.swings !== false) {
      for (const sw of (struct.swings || [])) {
        const idx = num(sw.idx);
        if (idx === null || idx < startIdx || idx >= endIdx) continue;
        const p = num(sw.price);
        if (p === null) continue;
        const x = xOf(idx);
        const y = yOf(p);
        if (y < priceTop + 4 || y > priceBottom - 4) continue;
        const isHigh = sw.kind === "HIGH";
        const col = isHigh ? "#fca5a5" : "#86efac";
        ctx.save();
        ctx.fillStyle = col;
        ctx.beginPath();
        if (isHigh) { ctx.moveTo(x, y - 4); ctx.lineTo(x - 4, y - 11); ctx.lineTo(x + 4, y - 11); }
        else { ctx.moveTo(x, y + 4); ctx.lineTo(x - 4, y + 11); ctx.lineTo(x + 4, y + 11); }
        ctx.closePath(); ctx.fill();
        ctx.font = `700 8.5px ${MONO}`;
        ctx.textAlign = "center";
        ctx.fillStyle = isHigh ? "rgba(252,165,165,0.9)" : "rgba(134,239,172,0.9)";
        ctx.fillText(sw.label || "", x, isHigh ? y - 16 : y + 21);
        ctx.restore();
      }
    }

    // structure: BOS / CHoCH lines + labels
    if (S.layers.events !== false) {
      for (const ev of (struct.events || [])) {
        const idx = num(ev.idx);
        if (idx === null || idx < startIdx || idx >= endIdx) continue;
        const p = num(ev.price);
        if (p === null) continue;
        const y = yOf(p);
        if (y < priceTop - 4 || y > priceBottom + 4) continue;
        const sIdx = clamp(Math.round(num(ev.swing_idx, Math.max(startIdx, idx - 12))), startIdx, idx);
        const x0 = xOf(sIdx);
        const x1 = xOf(idx);
        const col = ev.dir === "BULL" ? (ev.kind === "CHoCH" ? "#c4b5fd" : "#34d399") : (ev.kind === "CHoCH" ? "#f0abfc" : "#fb7185");
        ctx.save();
        ctx.strokeStyle = col;
        ctx.lineWidth = 1.3;
        ctx.setLineDash([3, 3]);
        ctx.beginPath(); ctx.moveTo(Math.min(x0, x1), Math.round(y) + 0.5); ctx.lineTo(Math.max(x0, x1), Math.round(y) + 0.5); ctx.stroke();
        ctx.setLineDash([]);
        const txt = `${ev.kind} ${ev.dir === "BULL" ? "↑" : "↓"}`;
        ctx.font = `800 9px ${MONO}`;
        ctx.textAlign = "left";
        const tw = ctx.measureText(txt).width + 8;
        const tx = clamp(x1 + 3, padL, W - padR - tw);
        const ty = clamp(y - 16, priceTop + 1, priceBottom - 14);
        ctx.fillStyle = "rgba(8,13,22,0.88)";
        ctx.fillRect(tx, ty, tw, 13);
        ctx.strokeStyle = col; ctx.lineWidth = 1;
        ctx.strokeRect(tx + 0.5, ty + 0.5, tw - 1, 12);
        ctx.fillStyle = col;
        ctx.fillText(txt, tx + 4, ty + 7);
        ctx.restore();
      }
    }

    // levels + risk box (entry -> SL red, entry -> TP green) + signal arrow
    const levelColors = { ENTRY: "#60a5fa", SL: "#fb7185", TP: "#34d399" };
    if (S.layers.levels !== false) {
      const lvlByKind = {};
      for (const lv of levelLines) { if (!lvlByKind[lv.kind]) lvlByKind[lv.kind] = lv; }
      const lvEntry = lvlByKind.ENTRY, lvSl = lvlByKind.SL, lvTp = lvlByKind.TP;
      const pEntry = lvEntry ? num(lvEntry.price) : null;
      const pSl = lvSl ? num(lvSl.price) : null;
      const pTp = lvTp ? num(lvTp.price) : null;
      const action = (lvEntry && lvEntry.action) || (lvEntry && lvEntry.from) || "";
      const boxX0 = xOf(clamp(endIdx - Math.min(count, 34), startIdx, endIdx - 1));
      const boxX1 = W - padR - 2;
      if (pEntry !== null) {
        const yE = yOf(pEntry);
        if (pSl !== null) {
          const yS = yOf(pSl);
          const top = clamp(Math.min(yE, yS), priceTop, priceBottom), bot = clamp(Math.max(yE, yS), priceTop, priceBottom);
          if (bot - top > 0.5) {
            ctx.save();
            ctx.fillStyle = "rgba(244,63,94,0.13)";
            ctx.strokeStyle = "rgba(251,113,133,0.45)";
            ctx.fillRect(boxX0, top, Math.max(2, boxX1 - boxX0), bot - top);
            ctx.strokeRect(boxX0 + 0.5, top + 0.5, Math.max(2, boxX1 - boxX0) - 1, bot - top - 1);
            ctx.restore();
          }
        }
        if (pTp !== null) {
          const yT = yOf(pTp);
          const top = clamp(Math.min(yE, yT), priceTop, priceBottom), bot = clamp(Math.max(yE, yT), priceTop, priceBottom);
          if (bot - top > 0.5) {
            ctx.save();
            ctx.fillStyle = "rgba(16,185,129,0.13)";
            ctx.strokeStyle = "rgba(52,211,153,0.45)";
            ctx.fillRect(boxX0, top, Math.max(2, boxX1 - boxX0), bot - top);
            ctx.strokeRect(boxX0 + 0.5, top + 0.5, Math.max(2, boxX1 - boxX0) - 1, bot - top - 1);
            ctx.restore();
          }
        }
        // signal arrow at the right edge near entry
        const isBuy = /BUY/i.test(String(action));
        const isSell = /SELL/i.test(String(action));
        if ((isBuy || isSell) && yE >= priceTop && yE <= priceBottom) {
          const ax = clamp(boxX1 - 10, padL + 10, W - padR - 10);
          const col = isBuy ? "#34d399" : "#fb7185";
          ctx.save();
          ctx.fillStyle = col;
          ctx.beginPath();
          if (isBuy) { ctx.moveTo(ax, yE - 9); ctx.lineTo(ax - 7, yE + 3); ctx.lineTo(ax + 7, yE + 3); }
          else { ctx.moveTo(ax, yE + 9); ctx.lineTo(ax - 7, yE - 3); ctx.lineTo(ax + 7, yE - 3); }
          ctx.closePath(); ctx.fill();
          ctx.font = `800 9px ${MONO}`;
          ctx.textAlign = "center";
          ctx.fillText(isBuy ? "BUY" : "SELL", ax, isBuy ? yE - 14 : yE + 19);
          ctx.restore();
        }
      }
      for (const lv of levelLines) {
        const p = num(lv.price);
        if (p === null || p <= 0) continue;
        const y = yOf(p);
        if (y < priceTop - 2 || y > priceBottom + 2) continue;
        const col = levelColors[lv.kind] || "#94a3b8";
        ctx.save();
        ctx.strokeStyle = col;
        ctx.globalAlpha = 0.9;
        ctx.lineWidth = 1.2;
        ctx.setLineDash([5, 4]);
        ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
        ctx.restore();
        const txt = lv.kind === "ENTRY" ? `${action || "ENTRY"} ${p.toFixed(digits)}` : `${lv.kind} ${p.toFixed(digits)}`;
        ctx.font = `700 10px ${MONO}`;
        const tw = ctx.measureText(txt).width + 10;
        const tx = padL + 4;
        const ty = clamp(y - 9, priceTop + 2, priceBottom - 18);
        ctx.fillStyle = "rgba(8,13,22,0.85)";
        ctx.fillRect(tx, ty, tw, 16);
        ctx.strokeStyle = col;
        ctx.lineWidth = 1;
        ctx.strokeRect(tx + 0.5, ty + 0.5, tw - 1, 15);
        ctx.fillStyle = col;
        ctx.textAlign = "left";
        ctx.fillText(txt, tx + 5, ty + 8);
      }
    }

    // last price line/tag
    const lastB = bars[n - 1];
    const lastP = num(c.mid, lastB.c);
    if (lastP !== null) {
      const ly = yOf(lastP);
      if (ly >= priceTop && ly <= priceBottom) {
        const col = lastB.c >= lastB.o ? "#16c784" : "#f43f5e";
        ctx.save();
        ctx.strokeStyle = col;
        ctx.globalAlpha = 0.65;
        ctx.setLineDash([2, 3]);
        ctx.beginPath(); ctx.moveTo(padL, ly); ctx.lineTo(W - padR, ly); ctx.stroke();
        ctx.restore();
        ctx.fillStyle = col;
        ctx.fillRect(W - padR + 2, ly - 8, 64, 16);
        ctx.fillStyle = "#06121f";
        ctx.font = `700 10px ${MONO}`;
        ctx.textAlign = "left";
        ctx.fillText(lastP.toFixed(digits), W - padR + 6, ly);
      }
    }

    // markers (paper trades: entry/exit markers + win/loss)
    if (S.layers.markers !== false) {
      for (const m of (c.markers || [])) {
        const idx = nearestBarIndex(bars, num(m.t, 0));
        if (idx < startIdx || idx >= endIdx) continue;
        const x = xOf(idx);
        const p = num(m.price);
        const y = p !== null && p > 0 ? clamp(yOf(p), priceTop + 18, priceBottom - 18) : (m.kind === "BUY" ? priceBottom - 18 : priceTop + 18);
        ctx.font = `700 9.5px ${MONO}`;
        ctx.textAlign = "center";
        if (m.kind === "BUY") {
          ctx.fillStyle = "#34d399";
          ctx.beginPath(); ctx.moveTo(x, y + 10); ctx.lineTo(x - 5, y + 19); ctx.lineTo(x + 5, y + 19); ctx.closePath(); ctx.fill();
          ctx.fillText(m.label || "BUY", x, Math.min(priceBottom + 8, y + 29));
        } else if (m.kind === "SELL") {
          ctx.fillStyle = "#fb7185";
          ctx.beginPath(); ctx.moveTo(x, y - 10); ctx.lineTo(x - 5, y - 19); ctx.lineTo(x + 5, y - 19); ctx.closePath(); ctx.fill();
          ctx.fillText(m.label || "SELL", x, Math.max(priceTop + 8, y - 24));
        } else {
          ctx.fillStyle = m.outcome === "WIN" ? "#34d399" : (m.outcome === "LOSS" ? "#fb7185" : "#94a3b8");
          ctx.beginPath(); ctx.arc(x, y, 4.5, 0, Math.PI * 2); ctx.fill();
          ctx.fillText(m.label ? `${m.outcome || "EXIT"} ${m.label}` : String(m.outcome || "EXIT"), x, Math.max(priceTop + 8, y - 10));
        }
      }
    }

    // real MT5 open-position markers (read-only)
    if (S.layers.live !== false) {
      const livePos = ((S.state && S.state.account && S.state.account.live_positions) || []).filter((p) => p && p.symbol === c.symbol);
      let li = 0;
      for (const p of livePos) {
        const pPrice = num(p.entry !== undefined ? p.entry : p.price_open);
        if (pPrice === null) { li++; continue; }
        const y = yOf(pPrice);
        if (y < priceTop || y > priceBottom) { li++; continue; }
        const side = String(p.side || p.type || "").toUpperCase();
        const isBuy = /BUY/.test(side);
        const x = clamp(W - padR - 26 - (li % 5) * 16, padL + 12, W - padR - 12);
        const col = "#f472b6";
        ctx.save();
        ctx.strokeStyle = col; ctx.lineWidth = 1; ctx.setLineDash([2, 3]); ctx.globalAlpha = 0.65;
        ctx.beginPath(); ctx.moveTo(padL, Math.round(y) + 0.5); ctx.lineTo(W - padR, Math.round(y) + 0.5); ctx.stroke();
        ctx.setLineDash([]); ctx.globalAlpha = 1;
        ctx.fillStyle = col;
        ctx.beginPath();
        if (isBuy) { ctx.moveTo(x, y + 8); ctx.lineTo(x - 5, y + 17); ctx.lineTo(x + 5, y + 17); }
        else { ctx.moveTo(x, y - 8); ctx.lineTo(x - 5, y - 17); ctx.lineTo(x + 5, y - 17); }
        ctx.closePath(); ctx.fill();
        const lbl = `MT5 ${isBuy ? "BUY" : "SELL"} ${p.lot !== undefined ? Number(p.lot).toFixed(2) : ""}${p.ticket ? " #" + p.ticket : ""} · ${money(p.profit, "")}`.trim();
        ctx.font = `700 8.5px ${MONO}`;
        ctx.textAlign = "right";
        const tw = ctx.measureText(lbl).width + 8;
        const ty = clamp(isBuy ? y + 19 : y - 30, priceTop + 2, priceBottom - 14);
        ctx.fillStyle = "rgba(8,13,22,0.9)";
        ctx.fillRect(x - tw, ty, tw, 13);
        ctx.strokeStyle = col; ctx.strokeRect(x - tw + 0.5, ty + 0.5, tw - 1, 12);
        ctx.fillStyle = "#fbcfe8";
        ctx.fillText(lbl, x - 4, ty + 7);
        ctx.restore();
        li++;
      }
    }

    // DEMO watermark — never let demo candles look live
    if (c.is_demo) {
      ctx.save();
      ctx.translate(W / 2, priceTop + priceH * 0.45);
      ctx.rotate(-0.16);
      ctx.textAlign = "center";
      ctx.font = `800 44px ${SANS}`;
      ctx.fillStyle = "rgba(245,158,11,0.075)";
      ctx.fillText(c.source === "DEMO" ? "DEMO" : "DEMO BARS", 0, 0);
      ctx.font = `700 12px ${SANS}`;
      ctx.fillStyle = "rgba(245,158,11,0.32)";
      ctx.fillText("DỮ LIỆU MÔ PHỎNG — KHÔNG PHẢI GIÁ THẬT", 0, 24);
      ctx.restore();
    }

    // crosshair + tooltip
    if (S.crosshair) {
      const { x, y } = S.crosshair;
      if (x >= padL && x <= W - padR && y >= priceTop && y <= volBottom) {
        ctx.save();
        ctx.strokeStyle = "rgba(148,163,184,0.38)";
        ctx.setLineDash([3, 3]);
        ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, priceTop); ctx.lineTo(Math.round(x) + 0.5, volBottom); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(padL, Math.round(y) + 0.5); ctx.lineTo(W - padR, Math.round(y) + 0.5); ctx.stroke();
        ctx.restore();
        const hp = hi - ((y - priceTop) / priceH) * (hi - lo);
        ctx.fillStyle = "#1e293b";
        ctx.fillRect(W - padR + 2, y - 8, 64, 16);
        ctx.fillStyle = "#cbd5e1";
        ctx.font = `700 10px ${MONO}`;
        ctx.textAlign = "left";
        ctx.fillText(hp.toFixed(digits), W - padR + 6, y);
      }
    }
    if (S.hover && S.crosshair) {
      const b = S.hover;
      const lines = [
        fmtBarTime(b.t, c.timeframe) + " · " + (b.c >= b.o ? "TĂNG" : "GIẢM"),
        `O ${b.o.toFixed(digits)}  H ${b.h.toFixed(digits)}`,
        `L ${b.l.toFixed(digits)}  C ${b.c.toFixed(digits)}`,
        `V ${Math.round(b.v || 0).toLocaleString("en-US")}`,
      ];
      ctx.font = `10px ${MONO}`;
      const tw = Math.max(...lines.map((l) => ctx.measureText(l).width)) + 16;
      const th = lines.length * 14 + 8;
      const bx = padL + 8, by = priceTop + 6;
      ctx.fillStyle = "rgba(6,10,19,0.92)";
      ctx.strokeStyle = "rgba(148,163,184,0.28)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(bx, by, tw, th, 6) : ctx.rect(bx, by, tw, th);
      ctx.fill(); ctx.stroke();
      ctx.fillStyle = "#dbe6f6";
      ctx.textAlign = "left";
      lines.forEach((ln, i) => ctx.fillText(ln, bx + 8, by + 13 + i * 14));
    }
  }

  function scheduleChartDraw() {
    if (S.rafPending) return;
    S.rafPending = true;
    requestAnimationFrame(() => { S.rafPending = false; drawChart(); });
  }

  function chartGeometry() {
    const canvas = $("chart-canvas");
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    const c = S.candles;
    if (!c || !c.bars || c.bars.length < 2) return null;
    const n = c.bars.length;
    const count = clamp(Math.round(S.viewCount), 15, n);
    const endIdx = n - clamp(Math.round(S.rightOffset), 0, Math.max(0, n - count));
    const startIdx = Math.max(0, endIdx - count);
    return { rect, padL: 8, padR: 70, startIdx, endIdx, count, plotW: rect.width - 8 - 70 };
  }

  function onChartMove(ev) {
    const g = chartGeometry();
    if (!g) return;
    const x = ev.clientX - g.rect.left;
    const y = ev.clientY - g.rect.top;
    if (S.drag) {
      const step = g.plotW / g.count;
      const deltaBars = Math.round((ev.clientX - S.drag.x) / Math.max(3, step));
      const n = S.candles.bars.length;
      S.rightOffset = clamp(S.drag.startOffset + deltaBars, 0, Math.max(0, n - g.count));
      scheduleChartDraw();
      return;
    }
    S.crosshair = { x, y };
    if (x >= g.padL && x <= g.rect.width - g.padR) {
      const idx = clamp(g.startIdx + Math.floor((x - g.padL) / (g.plotW / g.count)), g.startIdx, g.endIdx - 1);
      S.hover = S.candles.bars[idx] || null;
    } else {
      S.hover = null;
    }
    scheduleChartDraw();
  }
  function onChartLeave() {
    S.crosshair = null;
    S.hover = null;
    if (!S.drag) scheduleChartDraw();
  }
  function onChartDown(ev) {
    const g = chartGeometry();
    if (!g) return;
    S.drag = { x: ev.clientX, startOffset: S.rightOffset };
    const cv = $("chart-canvas");
    if (cv) cv.style.cursor = "grabbing";
    ev.preventDefault();
  }
  function onChartUp() {
    if (S.drag) {
      S.drag = null;
      const cv = $("chart-canvas");
      if (cv) cv.style.cursor = "crosshair";
    }
  }
  function onChartWheel(ev) {
    if (!S.candles || !S.candles.bars) return;
    ev.preventDefault();
    const n = S.candles.bars.length;
    const delta = ev.deltaY > 0 ? 8 : -8;
    S.viewCount = clamp(S.viewCount + delta, 15, n);
    S.rightOffset = clamp(S.rightOffset, 0, Math.max(0, n - S.viewCount));
    scheduleChartDraw();
  }
  function zoomChart(delta) {
    if (!S.candles || !S.candles.bars) return;
    const n = S.candles.bars.length;
    S.viewCount = clamp(S.viewCount + delta, 15, n);
    S.rightOffset = clamp(S.rightOffset, 0, Math.max(0, n - S.viewCount));
    scheduleChartDraw();
  }

  // ------------------------------------------------------------- brain
  function renderRunButton() {
    const st = S.state;
    const btn = $("btn-run-council");
    const label = $("run-label");
    const spin = $("run-spinner");
    if (!btn || !label || !spin) return;
    const c = st ? st.council || {} : {};
    const running = !!(S.runningJob || c.running);
    btn.disabled = running || !st;
    spin.classList.toggle("hidden", !running);
    if (running) {
      const el = (c.job && c.job.elapsed_sec) || 0;
      label.textContent = `ĐANG CHẠY HỘI ĐỒNG… ${el ? Math.round(el) + "s" : ""}`.trim();
      btn.title = (c.job && c.job.progress) || "Hội đồng AGI đang phân tích";
    } else {
      label.textContent = "CHẠY HỘI ĐỒNG NGAY";
      btn.title = "Chạy 3 analyst → Execution Trader → Risk Manager (FCC :8082)";
    }
  }

  function agentCard(roleTitle, stance, stanceClass, model, latencyMs, conf, text, factors, failed) {
    const hasConf = conf !== null && conf !== undefined;
    const cw = hasConf ? clamp(Math.round(conf * 100), 0, 100) : 0;
    const factorsHtml = (factors && factors.length)
      ? `<div class="agent-factors">${factors.slice(0, 4).map((f) => `<span class="factor">${esc(f)}</span>`).join("")}</div>`
      : "";
    return `<div class="agent-card ${failed ? "fail" : ""}">
      <div class="agent-head">
        <span class="agent-role">${esc(roleTitle)}</span>
        <span class="agent-stance ${esc(stanceClass || stance || "NEUTRAL")}">${esc(stance || "—")}</span>
        <span class="agent-model" title="${esc(model || "")}">${esc(shortModel(model))}</span>
      </div>
      ${text ? `<div class="agent-text">${esc(text)}</div>` : ""}
      <div class="agent-meta">
        <div class="agent-bar"><div style="width:${cw}%"></div></div>
        <span class="agent-conf">${hasConf ? Math.round(conf * 100) + "%" : ""}${latencyMs !== null && latencyMs !== undefined ? " · " + Math.round(latencyMs) + "ms" : ""}</span>
      </div>
      ${factorsHtml}
    </div>`;
  }

  function renderBrain() {
    const st = S.state;
    if (!st) return;
    const c = st.council || {};
    const fcc = c.fcc || {};
    const v = c.latest || null;
    const body = $("brain-body");
    renderRunButton();
    const badge = $("council-status-badge");
    if (badge) {
      const running = !!(S.runningJob || c.running);
      if (running) { badge.textContent = "ĐANG CHẠY"; badge.className = "badge sm warn"; }
      else if (v) { badge.textContent = v.fcc && v.fcc.healthy ? "HOÀN TẤT" : "WAIT · FALLBACK"; badge.className = "badge sm " + (v.fcc && v.fcc.healthy ? "ok" : "bad"); }
      else { badge.textContent = "IDLE"; badge.className = "badge sm"; }
    }
    const cModel = $("council-model-badge");
    if (cModel) {
      const mu = v && v.fcc && v.fcc.model_used ? v.fcc.model_used : (fcc.model || "");
      cModel.textContent = mu ? shortModel(mu) : (fcc.healthy ? "FCC LIVE" : "FCC OFFLINE");
      cModel.className = "badge sm " + (fcc.healthy ? "info" : "bad");
      cModel.title = mu || "model chưa xác định";
    }
    const auto = $("auto-cycle-toggle");
    const autoSel = $("auto-interval");
    if (auto && auto !== document.activeElement) auto.checked = !!(c.auto_cycle && c.auto_cycle.enabled);
    if (autoSel && autoSel !== document.activeElement && c.auto_cycle && c.auto_cycle.interval_sec) {
      const iv = String(c.auto_cycle.interval_sec);
      if ([...autoSel.options].some((o) => o.value === iv)) autoSel.value = iv;
    }

    const running = !!(S.runningJob || c.running);
    const jobBox = running
      ? `<div class="banner info">⏳ <b>Hội đồng AGI đang chạy</b> — ${esc((c.job && c.job.progress) || "3 analyst → Execution Trader → Risk Manager…")} ${c.job && c.job.elapsed_sec ? `(${Math.round(c.job.elapsed_sec)}s)` : ""}</div>`
      : "";
    const offlineBox = !fcc.healthy
      ? `<div class="banner danger">⛔ <b>FCC OFFLINE</b> — backend sẽ fail-closed về <b>WAIT</b> (không có não AGI). ${esc(fcc.error || "")}</div>`
      : "";
    if (!v) {
      body.innerHTML = `${offlineBox}${jobBox}<div class="empty-state"><div class="big">Chưa có quyết định cho ${esc(S.symbol || "")} · ${esc(S.timeframe || "")}</div>Bấm <b>CHẠY HỘI ĐỒNG NGAY</b> để 3 analyst (cấu trúc, động lượng, bối cảnh) → Execution Trader → Risk Manager veto (deterministic) phân tích dữ liệu thị trường thực.<br><span class="muted">Chu kỳ mất ~5–25 giây qua FCC gateway cục bộ :8082.</span></div>`;
      renderBrainLog();
      return;
    }
    const votes = v.votes || {};
    const risk = v.risk || {};
    const veto = !!risk.veto;
    const action = v.action || "WAIT";
    const lowerAction = String(action).toLowerCase();
    const vetoed = veto && (v.proposed && v.proposed.action && v.proposed.action !== "WAIT");
    const conf = num(v.confidence, 0) || 0;
    const unc = num(v.uncertainty, 0) || 0;
    const align = num(votes.agent_alignment, Math.abs((num(votes.bull, 0) || 0) - (num(votes.bear, 0) || 0))) || 0;
    const digits = (st.market && st.market.digits !== undefined) ? st.market.digits : 2;
    const isDemoData = v.is_demo_data || (st.market && st.market.is_demo);
    const srcLabel = v.market_source_label || "—";

    const plan = `<div class="trade-card">
      <div class="trade-grid">
        <div class="trade-cell"><span class="k">ENTRY</span><span class="v cyan">${price(v.entry, digits)}</span></div>
        <div class="trade-cell"><span class="k">STOP LOSS</span><span class="v red">${price(v.sl, digits)}</span></div>
        <div class="trade-cell"><span class="k">TAKE PROFIT</span><span class="v green">${price(v.tp, digits)}</span></div>
        <div class="trade-cell"><span class="k">LOT</span><span class="v">${v.lot ? Number(v.lot).toFixed(2) : "0.00"}</span></div>
        <div class="trade-cell"><span class="k">RỦI RO</span><span class="v">${v.risk_pct ? pct(v.risk_pct, 2) : (risk.risk_pct ? pct(risk.risk_pct, 2) : "0%")}${risk.risk_amount ? " · $" + Number(risk.risk_amount).toFixed(2) : ""}</span></div>
        <div class="trade-cell"><span class="k">R:R</span><span class="v">${risk.rr ? Number(risk.rr).toFixed(2) : "—"}</span></div>
      </div>
    </div>`;

    const canPaper = !running && st.mode === "PAPER" && (action === "BUY" || action === "SELL") && !veto && num(v.lot, 0) > 0;
    let ctaLabel;
    if (st.mode === "LIVE") ctaLabel = liveModeEnabled(st) ? "LIVE — KHOÁ LỆNH PAPER" : "LIVE READ-ONLY — KHOÁ LỆNH PAPER";
    else if (vetoed) ctaLabel = "BỊ RISK VETO — KHÔNG VÀO LỆNH";
    else if (veto) ctaLabel = "RISK VETO — KHÔNG VÀO LỆNH";
    else if (canPaper) ctaLabel = `VÀO LỆNH PAPER · ${action} ${Number(v.lot).toFixed(2)} LOT`;
    else if (running) ctaLabel = "ĐANG CHẠY HỘI ĐỒNG…";
    else ctaLabel = "HỘI ĐỒNG KHUYẾN NGHỊ " + action + " — CHƯA VÀO LỆNH";
    const cta = `<div class="verdict-cta">
      <button class="btn ${canPaper ? "btn-buy" : ""}" data-action="paper-from-verdict" data-decision-id="${esc(v.id || "")}" ${canPaper ? "" : "disabled"}>${esc(ctaLabel)}</button>
      <span class="hint">PAPER<br>only</span>
    </div>`;

    const vetoBox = veto
      ? `<div class="veto-box"><b>🛡 RISK MANAGER VETO</b>${risk.llm_veto ? " (LLM review)" : " (deterministic)"}
          <ul>${(risk.veto_reasons || []).slice(0, 6).map((r) => `<li>${esc(r)}</li>`).join("") || "<li>(không có lý do)</li>"}</ul>
          ${risk.caps_applied && risk.caps_applied.length ? `<div class="muted small">Caps: ${esc((risk.caps_applied || []).join(", "))}</div>` : ""}
        </div>`
      : (risk.caps_applied && risk.caps_applied.length ? `<div class="rationale"><div class="rtitle">RISK CAPS ĐÃ ÁP DỤNG</div>${esc(risk.caps_applied.join(", "))}</div>` : "");

    // agents
    const councilArr = Array.isArray(v.council) ? v.council : [];
    const roleMap = [
      { role: "structure", title: "Cấu trúc thị trường" },
      { role: "momentum", title: "Động lượng / Biến động" },
      { role: "context", title: "Bối cảnh / Tin nhắn" },
    ];
    let agentsHtml = "";
    for (const rm of roleMap) {
      const a = councilArr.find((x) => x && x.role === rm.role);
      if (!a) {
        agentsHtml += agentCard(rm.title, "CHƯA CÓ", "NEUTRAL", "", null, null, "Agent không có trong chu kỳ này (FCC offline hoặc fallback).", [], true);
        continue;
      }
      const stance = a.ok ? (a.stance || "NEUTRAL") : "LỖI";
      const text = a.ok ? (a.rationale || "") : ((a.error ? "Lỗi: " + a.error : "") + " " + (a.rationale || ""));
      agentsHtml += agentCard(rm.title, stance, a.ok ? a.stance : "FAILED", a.model, a.latency_ms, a.confidence, text, a.key_factors || [], !a.ok);
    }
    // Risk Manager
    const checks = Array.isArray(risk.checks) ? risk.checks : [];
    const passed = checks.filter((ch) => ch && ch.passed).length;
    const rmStance = veto ? "VETO" : "APPROVED";
    const rmText = veto
      ? (risk.veto_reasons || []).join("; ") || "Risk Manager veto"
      : `${passed}/${checks.length || "?"} cổng rủi ro deterministic đạt.${risk.llm_notes ? " LLM note: " + risk.llm_notes : ""}`;
    const rmConf = checks.length ? passed / checks.length : (veto ? 0 : 1);
    agentsHtml += agentCard("Giám đốc Rủi ro (VETO)", rmStance, rmStance, risk.llm_veto ? "LLM risk review" : "deterministic rules", null, rmConf, rmText, (risk.caps_applied || []).slice(0, 3), veto);
    // Execution trader
    const exModel = (v.fcc && v.fcc.model_used) || "";
    const exStance = action;
    const exText = (v.rationale || "") + (v.fcc && v.fcc.error ? " · FCC: " + v.fcc.error : "");
    agentsHtml += agentCard("Execution Trader (Judge)", exStance, exStance, exModel, v.latency_ms, v.confidence, exText, [], false);

    body.innerHTML = `
      ${offlineBox}${jobBox}
      <div class="verdict-top">
        <div class="verdict-action ${esc(lowerAction)} ${veto ? "vetoed" : ""}">
          <span class="act">${esc(action)}</span>
          <span class="sub">${veto ? "VETO → WAIT" : (v.side && v.side !== "NONE" ? v.side : "KHÔNG LỆNH")}</span>
        </div>
        <div class="verdict-meta">
          <div class="meta-row">
            <span class="regime-chip">${esc(v.regime || "UNCERTAIN")}</span>
            ${veto ? `<span class="veto-chip">RISK VETO${risk.llm_veto ? " · LLM" : ""}</span>` : ""}
            <span class="badge sm ${isDemoData ? "warn" : "ok"}">${isDemoData ? "DỮ LIỆU DEMO" : "DỮ LIỆU " + esc(srcLabel)}</span>
            <span class="badge sm ghost">${esc(fmtTime(v.created_at))}</span>
          </div>
          <div class="gauge-row">
            <div class="gauge"><div class="gauge-label"><span>ĐỘ TIN CẬY</span><span>${Math.round(conf * 100)}%</span></div><div class="gauge-bar"><div class="gauge-fill cyan" style="width:${clamp(Math.round(conf * 100), 0, 100)}%"></div></div></div>
            <div class="gauge"><div class="gauge-label"><span>BẤT ĐỊNH</span><span>${Math.round(unc * 100)}%</span></div><div class="gauge-bar"><div class="gauge-fill amber" style="width:${clamp(Math.round(unc * 100), 0, 100)}%"></div></div></div>
            <div class="gauge"><div class="gauge-label"><span>ĐỒNG THUẬN</span><span>${Math.round(Math.abs(align) * 100)}%</span></div><div class="gauge-bar"><div class="gauge-fill violet" style="width:${clamp(Math.round(Math.abs(align) * 100), 0, 100)}%"></div></div></div>
          </div>
        </div>
      </div>
      <div class="votes-block">
        <div class="vote-row"><span class="vote-name bull">TĂNG ${votes.bull_count !== undefined ? "(" + votes.bull_count + ")" : ""}</span><div class="vote-track"><div class="vote-fill bull" style="width:${clamp(Math.round((num(votes.bull, 0) || 0) * 100), 0, 100)}%"></div></div><span class="vote-val">${Math.round((num(votes.bull, 0) || 0) * 100)}%</span></div>
        <div class="vote-row"><span class="vote-name bear">GIẢM ${votes.bear_count !== undefined ? "(" + votes.bear_count + ")" : ""}</span><div class="vote-track"><div class="vote-fill bear" style="width:${clamp(Math.round((num(votes.bear, 0) || 0) * 100), 0, 100)}%"></div></div><span class="vote-val">${Math.round((num(votes.bear, 0) || 0) * 100)}%</span></div>
        <div class="vote-row"><span class="vote-name neutral">TRUNG LẬP ${votes.neutral_count !== undefined ? "(" + votes.neutral_count + ")" : ""}</span><div class="vote-track"><div class="vote-fill neutral" style="width:${clamp(Math.round((num(votes.neutral, 0) || 0) * 100), 0, 100)}%"></div></div><span class="vote-val">${Math.round((num(votes.neutral, 0) || 0) * 100)}%</span></div>
      </div>
      ${plan}
      <div class="rationale"><div class="rtitle">NHẬN ĐỊNH TIẾNG VIỆT (${esc(v.summary_vi || "")})</div>${esc(v.rationale || "—")}</div>
      ${vetoBox}
      ${cta}
      <div class="panel-subhead" style="padding-left:0;padding-right:0;padding-top:12px">PHÂN TÍCH TỪNG AGENT</div>
      <div class="agents">${agentsHtml}</div>`;
    renderBrainLog();
  }

  function decisionDetailHtml(d) {
    const digits = (S.state && S.state.market && S.state.market.digits !== undefined) ? S.state.market.digits : 2;
    const r = d.risk || {};
    const ex = d.execution || {};
    const oc = d.outcome || null;
    const agents = d.agents || [];
    const checks = Array.isArray(r.checks) ? r.checks : [];
    const agentRows = agents.length
      ? `<div class="dec-agents">${agents.map((a) => `<div class="dec-agent ${a.ok === false ? "fail" : ""}">
          <div class="dec-agent-head"><b>${esc(a.title || a.role || "Agent")}</b>
            <span class="agent-stance ${esc(a.stance || "NEUTRAL")}">${esc(a.ok === false ? "LỖI" : (a.stance || "—"))}</span>
            <span class="src-tag">${esc(shortModel(a.model || "—"))}</span>
            <span class="src-tag">${a.confidence !== null && a.confidence !== undefined ? "conf " + Math.round(Number(a.confidence) * 100) + "%" : ""}${a.uncertainty !== null && a.uncertainty !== undefined ? " · unc " + Math.round(Number(a.uncertainty) * 100) + "%" : ""}</span>
            <span class="src-tag">${a.latency_ms !== null && a.latency_ms !== undefined ? Math.round(a.latency_ms) + "ms" : ""}</span>
          </div>
          <div class="dec-agent-text">${esc(a.rationale || "")}${a.error ? ` · Lỗi: ${esc(a.error)}` : ""}</div>
        </div>`).join("")}</div>`
      : `<div class="muted small">Không có dữ liệu agent cho quyết định này (quyết định cũ hoặc fallback).</div>`;
    const checkHtml = checks.length
      ? `<div class="dec-checks">${checks.map((ch) => `<span class="src-tag ${ch.passed ? "ok" : "bad"}" title="${esc(ch.detail || "")}">${ch.passed ? "✓" : "✗"} ${esc(ch.name || "")}</span>`).join("")}</div>`
      : "";
    const vetoReasons = (r.veto_reasons && r.veto_reasons.length)
      ? `<ul class="dec-list">${r.veto_reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
    const execBits = [];
    if (d.auto_cycle) execBits.push("AUTO cycle");
    if (ex.opened) execBits.push(`Đã mở PAPER ${ex.side || ""} ${ex.lot || ""} lot @ ${ex.entry || ""} (pos ${ex.position_id || ""})`);
    if (ex.closed && ex.closed.length) execBits.push(`Đã đóng ${ex.closed.length} vị thế: ${ex.closed.join(", ")}`);
    if (ex.note) execBits.push(ex.note);
    if (!execBits.length) execBits.push("Không có thực thi tự động (chạy thủ công / chưa đóng).");
    const ocHtml = oc
      ? `<div class="dec-outcome"><b>KẾT QUẢ:</b> <span class="outcome-pill ${esc(oc.outcome || "BE")}">${esc(oc.outcome || "BE")}</span>
          ${oc.pnl !== undefined ? " · PnL " + moneyWithUsd(oc.pnl, (S.state && S.state.account && S.state.account.currency) || "USD") : ""}${oc.pnl_r !== undefined ? " · " + signedStr(oc.pnl_r, 2) + "R" : ""}
          ${oc.exit_reason ? " · " + esc(oc.exit_reason) : ""}${oc.closed_at ? " · " + esc(fmtTime(oc.closed_at, true)) : ""}</div>`
      : `<div class="dec-outcome muted small">Chưa đóng — chưa có kết quả.</div>`;
    return `<div class="dec-detail">
      <div class="dec-grid">
        <div><span class="k">KẾ HOẠCH</span> Entry ${price(d.entry, digits)} · SL ${price(d.sl, digits)} · TP ${price(d.tp, digits)} · Lot ${d.lot !== undefined && d.lot !== null ? Number(d.lot).toFixed(2) : "—"}</div>
        <div><span class="k">RỦI RO</span> ${d.risk_pct ? pct(d.risk_pct, 2) : "—"} · R:R ${r.rr !== undefined && r.rr !== null ? Number(r.rr).toFixed(2) : "—"} · ${r.veto ? "VETO" : (r.approved ? "APPROVED" : "—")}${r.risk_amount ? " · $" + Number(r.risk_amount).toFixed(2) : ""}</div>
        <div><span class="k">MODEL</span> ${esc(shortModel(d.model_used || (d.fcc && d.fcc.model_used) || "—"))} · ${d.latency_ms !== null && d.latency_ms !== undefined ? Math.round(d.latency_ms) + "ms" : "—"} · ${esc(d.regime || "—")} · ${esc(d.market_source || "")}${d.is_demo_data ? " (DEMO)" : ""}</div>
      </div>
      ${d.rationale ? `<div class="dec-rationale"><b>Lý do:</b> ${esc(d.rationale)}</div>` : ""}
      ${r.veto ? `<div class="dec-veto"><b>RISK VETO:</b>${vetoReasons}</div>` : ""}
      ${checkHtml}
      <div class="dec-exec"><b>Thực thi:</b> ${esc(execBits.join(" · "))}</div>
      ${ocHtml}
      ${agentRows}
    </div>`;
  }

  function renderBrainLog() {
    const st = S.state;
    const root = $("brain-log");
    if (!root || !st) return;
    const c = st.council || {};
    if (S.brainTab === "events") {
      const rows = c.activity || [];
      root.innerHTML = rows.length
        ? rows.map((e) => `<div class="log-item ${esc(e.level || "info")}"><span class="lvl"></span><span class="log-time">${esc(fmtTime(e.ts))}</span><span class="log-text">${esc(e.text || "")}</span></div>`).join("")
        : `<div class="empty-state">Chưa có sự kiện.</div>`;
    } else {
      const rows = c.history || [];
      root.innerHTML = rows.length
        ? rows.map((d) => {
            const veto = d.veto;
            const cls = veto ? "warn" : (d.action === "BUY" ? "outcome" : d.action === "SELL" ? "warn" : "info");
            const vr = (d.veto_reasons && d.veto_reasons.length) ? " · VETO: " + d.veto_reasons.join("; ") : "";
            const did = d.id || "";
            const open = !!S.expandedDecisions[did];
            const exTag = d.execution && d.execution.opened ? ` · <span class="src-tag ok">AUTO mở ${esc(d.execution.side || "")}</span>`
              : (d.execution && d.execution.closed && d.execution.closed.length ? ` · <span class="src-tag warn">đóng ${d.execution.closed.length}</span>` : "");
            const ocTag = d.outcome ? ` · <span class="outcome-pill ${esc(d.outcome.outcome || "BE")}">${esc(d.outcome.outcome || "BE")} ${d.outcome.pnl_r !== undefined ? signedStr(d.outcome.pnl_r, 2) + "R" : ""}</span>` : "";
            return `<div class="log-item decision-item ${cls}">
              <div class="dec-head" data-action="toggle-decision" data-id="${esc(did)}" title="Bấm để mở/đóng chi tiết quyết định">
                <span class="lvl"></span><span class="log-time">${esc(fmtTime(d.ts))}</span>
                <span class="log-text"><b>${esc(d.action || "WAIT")}</b> ${esc(d.symbol || "")} ${esc(d.timeframe || "")}${d.auto_cycle ? ' <span class="src-tag">AUTO</span>' : ""} · ${esc((d.rationale || "").slice(0, 120))}${esc(vr.slice(0, 100))}${exTag}${ocTag} <span class="dec-caret">${open ? "▾" : "▸"}</span></span>
              </div>
              ${open ? decisionDetailHtml(d) : ""}
            </div>`;
          }).join("")
        : `<div class="empty-state">Chưa có lịch sử quyết định.</div>`;
    }
  }

  // ------------------------------------------------------------- positions
  function renderPositions() {
    const st = S.state;
    if (!st) return;
    const cur = (st.account && st.account.currency) || "USD";
    const digits = (st.market && st.market.digits !== undefined) ? st.market.digits : 2;
    const positions = st.positions || [];
    const orders = st.orders || [];
    const closed = st.closed_trades || [];
    const live = (st.account && st.account.live_positions) || [];
    const liveOrders = (st.account && st.account.live_orders) || [];
    $("cnt-positions").textContent = positions.length;
    $("cnt-orders").textContent = orders.length;
    $("cnt-history").textContent = closed.length;
    $("cnt-live").textContent = live.length + liveOrders.length;
    const ps = st.paper_stats || {};
    $("pos-summary").textContent = `${positions.length} mở · ${ps.trades_today || 0} lệnh hôm nay · PnL đóng ${signedStr(ps.total_pnl || 0)} ${cur}`;
    document.querySelectorAll('[data-action="pos-tab"]').forEach((b) => b.classList.toggle("active", b.getAttribute("data-tab") === S.posTab));

    const wrap = $("positions-body");
    let html = "";
    if (S.posTab === "positions") {
      const rows = positions.map((p) => `<tr>
        <td>${esc(p.symbol)}</td>
        <td><span class="side-pill ${esc(p.side)}">${esc(p.side)}</span></td>
        <td>${Number(p.lot).toFixed(2)}</td>
        <td>${price(p.entry, digits)}</td>
        <td>${price(p.mark, digits)}</td>
        <td>${p.sl ? price(p.sl, digits) : "—"} / ${p.tp ? price(p.tp, digits) : "—"}</td>
        <td class="${pnlClass(p.pnl)}">${(num(p.pnl, 0) > 0 ? "+" : "") + money(p.pnl, cur)}</td>
        <td>${esc(p.source || "—")}${p.decision_id ? ` · <span class="src-tag">${esc(String(p.decision_id).slice(0, 14))}</span>` : ""}</td>
        <td>${esc(ageStr(p.age_sec))}</td>
        <td>${st.mode === "PAPER" ? `<button class="btn btn-sm btn-ghost" data-action="close-position" data-id="${esc(p.id)}">Đóng</button>` : `<span class="src-tag">${liveModeEnabled(st) ? "LIVE · khoá PAPER" : "LIVE read-only"}</span>`}</td>
      </tr>`).join("");
      html = `<table class="data-table"><thead><tr><th>Mã</th><th>Hướng</th><th>Lot</th><th>Entry</th><th>Mark</th><th>SL / TP</th><th>PnL</th><th>Nguồn</th><th>Tuổi</th><th></th></tr></thead><tbody>${rows || `<tr class="empty-row"><td colspan="10">Chưa có vị thế PAPER. Chạy hội đồng rồi bấm <b>VÀO LỆNH PAPER</b>, hoặc dùng ô <b>PAPER nhanh</b> (MUA/BÁN) phía trên.</td></tr>`}</tbody></table>`;
    } else if (S.posTab === "orders") {
      const rows = orders.map((o) => `<tr>
        <td>${esc(fmtTime(o.ts))}</td><td>${esc(o.symbol)}</td>
        <td><span class="side-pill ${esc(o.side)}">${esc(o.side)}</span></td>
        <td>${Number(o.lot).toFixed(2)}</td><td>${price(o.entry, digits)}</td>
        <td>${o.sl ? price(o.sl, digits) : "—"}</td><td>${o.tp ? price(o.tp, digits) : "—"}</td>
        <td><span class="status-pill">${esc(o.status || "FILLED")}</span></td>
        <td>${esc(o.mode || "PAPER")}</td><td class="txt">${esc(o.source || "—")}</td>
      </tr>`).join("");
      html = `<table class="data-table"><thead><tr><th>Thời gian</th><th>Mã</th><th>Hướng</th><th>Lot</th><th>Entry</th><th>SL</th><th>TP</th><th>Trạng thái</th><th>Mode</th><th>Nguồn</th></tr></thead><tbody>${rows || `<tr class="empty-row"><td colspan="10">Chưa có lệnh PAPER nào.</td></tr>`}</tbody></table>`;
    } else if (S.posTab === "history") {
      const rows = closed.map((t) => `<tr>
        <td>${esc(fmtTime(t.closed_at))}</td><td>${esc(t.symbol)}</td>
        <td><span class="side-pill ${esc(t.side)}">${esc(t.side)}</span></td>
        <td>${price(t.entry, digits)} → ${price(t.exit, digits)}</td>
        <td class="${pnlClass(t.pnl)}">${(num(t.pnl, 0) > 0 ? "+" : "") + money(t.pnl, cur)}</td>
        <td>${signedStr(t.pnl_r, 2)}R</td>
        <td><span class="outcome-pill ${esc(t.outcome)}">${esc(t.outcome)}</span></td>
        <td class="txt">${esc(t.exit_reason_vi || t.exit_reason || "—")}</td>
      </tr>`).join("");
      html = `<table class="data-table"><thead><tr><th>Đóng lúc</th><th>Mã</th><th>Hướng</th><th>Vào → Ra</th><th>PnL</th><th>R</th><th>Kết quả</th><th>Lý do</th></tr></thead><tbody>${rows || `<tr class="empty-row"><td colspan="8">Chưa có lệnh PAPER nào được đóng.</td></tr>`}</tbody></table>`;
    } else {
      const armed = !!(st.safety && st.safety.live_session_armed);
      const canLiveClose = armed && !!S.liveToken && !!(st.safety && st.safety.live_execution_enabled);
      const appMagicRaw = (st.live_auto && st.live_auto.magic !== undefined && st.live_auto.magic !== null)
        ? st.live_auto.magic : (st.safety && st.safety.live_auto_magic);
      const appMagic = (appMagicRaw !== undefined && appMagicRaw !== null) ? Number(appMagicRaw) : null;
      const isOwnMagic = (x) => appMagic !== null && x && x.magic !== undefined && x.magic !== null && Number(x.magic) === appMagic;
      const totalLivePnl = live.reduce((acc, p) => acc + (Number(p.profit) || 0), 0);
      const rows = live.map((p) => {
        const own = isOwnMagic(p);
        const label = own
          ? `<span class="src-tag ok-tag">CỦA APP · magic ${esc(String(p.magic))}</span>`
          : `<span class="src-tag warn-tag" title="Không phải magic của app — chỉ đọc, app không bao giờ sửa/đóng vị thế này">HỆ THỐNG KHÁC · read-only</span>`;
        return `<tr>
        <td>${esc(p.ticket || "")}</td><td>${esc(p.symbol || "")}</td>
        <td><span class="side-pill ${esc(p.side)}">${esc(p.side)}</span></td>
        <td>${p.lot !== undefined ? Number(p.lot).toFixed(2) : "—"}</td>
        <td>${price(p.entry, digits)}</td><td>${price(p.price, digits)}</td>
        <td>${p.sl ? price(p.sl, digits) : "—"} / ${p.tp ? price(p.tp, digits) : "—"}</td>
        <td class="${pnlClass(p.profit)}">${money(p.profit, cur)}</td>
        <td>${esc(p.magic !== undefined && p.magic !== null ? p.magic : "")}</td>
        <td>${label}</td>
        <td>${(canLiveClose && own) ? `<button class="btn btn-sm btn-danger" data-action="live-close-position" data-ticket="${esc(p.ticket)}" title="Đóng vị thế THẬT của app (magic ${esc(String(appMagic))})">Đóng thật</button>` : `<span class="src-tag">read-only</span>`}</td>
      </tr>`;
      }).join("");
      const orderRows = liveOrders.map((o) => {
        const own = isOwnMagic(o);
        return `<tr>
        <td>${esc(o.ticket || "")}</td><td>${esc(o.symbol || "")}</td>
        <td><span class="side-pill ${esc(o.side)}">${esc(o.side)}</span></td>
        <td>${o.volume_current !== undefined ? Number(o.volume_current).toFixed(2) : "—"}</td>
        <td>${price(o.price_open, digits)}</td>
        <td>${o.sl ? price(o.sl, digits) : "—"} / ${o.tp ? price(o.tp, digits) : "—"}</td>
        <td>${esc(o.magic !== undefined && o.magic !== null ? o.magic : "")}</td>
        <td>${own ? `<span class="src-tag ok-tag">CỦA APP</span>` : `<span class="src-tag warn-tag">KHÁC · read-only</span>`}</td>
        <td class="txt">${esc(o.comment || "")}</td>
      </tr>`;
      }).join("");
      const liveNote = (st.safety && st.safety.live_execution_enabled)
        ? (armed ? `<div class="live-note warn">LIVE execution đang ARM${canLiveClose ? "" : " (token phiên chỉ lưu trong tab — disarm rồi arm lại nếu vừa tải lại trang)"}.</div>`
                 : `<div class="live-note">LIVE execution đã bật nhưng CHƯA ARM — chưa gửi lệnh thật; bảng vị thế MT5 chỉ đọc tới khi arm (LIVE EXECUTION/LIVE AUTO).</div>`)
        : `<div class="live-note">LIVE execution đang tắt để an toàn — bảng vị thế/lệnh MT5 chỉ đọc, không thể đặt/đóng lệnh thật.</div>`;
      const ownNote = `<div class="live-note">Vị thế/lệnh <b>CỦA APP</b> có magic <b>${esc(String(appMagic ?? "—"))}</b>; mọi vị thế <b>HỆ THỐNG KHÁC</b> (magic 0 của scalper khác…) chỉ hiển thị read-only và app không bao giờ sửa/đóng.</div>`;
      html = `${liveNote}${ownNote}
        <table class="data-table"><thead><tr><th>Ticket</th><th>Mã</th><th>Hướng</th><th>Lot</th><th>Entry</th><th>Hiện tại</th><th>SL / TP</th><th>PnL</th><th>Magic</th><th>Loại</th><th></th></tr></thead><tbody>${rows || `<tr class="empty-row"><td colspan="11">Không có vị thế MT5 thật (hoặc MT5 không khả dụng).</td></tr>`}</tbody></table>
        <div class="table-subhead">LỆNH CHỜ MT5 (read-only) · tổng PnL floating ${money(totalLivePnl, cur)}</div>
        <table class="data-table"><thead><tr><th>Ticket</th><th>Mã</th><th>Hướng</th><th>KL</th><th>Giá đặt</th><th>SL / TP</th><th>Magic</th><th>Loại</th><th>Ghi chú</th></tr></thead><tbody>${orderRows || `<tr class="empty-row"><td colspan="9">Không có lệnh chờ MT5.</td></tr>`}</tbody></table>`;
    }
    if (wrap.dataset.html !== html) { wrap.innerHTML = html; wrap.dataset.html = html; }

    // lock manual ticket in LIVE mode
    const locked = st.mode !== "PAPER";
    ["tk-lot", "tk-sl", "tk-tp"].forEach((id) => { const inp = $(id); if (inp) inp.disabled = locked; });
    document.querySelectorAll('[data-action="manual-order"]').forEach((b) => { b.disabled = locked; b.title = locked ? (liveModeEnabled(st) ? "LIVE — khoá lệnh PAPER (lệnh thật qua LIVE EXECUTION/LIVE AUTO)" : "LIVE read-only — không gửi lệnh") : "Mở lệnh PAPER mô phỏng"; });
  }

  // ------------------------------------------------------------- risk / journal
  function renderRisk() {
    const st = S.state;
    if (!st) return;
    const risk = st.risk || {};
    const cur = risk.current || {};
    const lim = risk.limits || {};
    const curCode = (st.account && st.account.currency) || "USD";
    $("risk-symbol").textContent = `${st.symbol || ""} · ${st.timeframe || ""}`;
    const gates = risk.gates || [];
    const gateDefs = {
      daily_loss_stop: { name: "Dừng lỗ ngày", fmt: (g) => `${Number(g.value).toFixed(2)}% / ${Number(g.limit).toFixed(2)}%` },
      spread_filter: { name: "Bộ lọc spread", fmt: (g) => `${Math.round(Number(g.value))} / ${Math.round(Number(g.limit))} pts` },
      max_positions: { name: "Số vị thế mở", fmt: (g) => `${g.value} / ${g.limit} lệnh` },
      max_daily_trades: { name: "Lệnh hôm nay", fmt: (g) => `${g.value} / ${g.limit} lệnh` },
    };
    $("risk-gates").innerHTML = gates.map((g) => {
      const d = gateDefs[g.name] || { name: g.name, fmt: () => String(g.value) };
      const ratio = num(g.value, 0) / (num(g.limit, 1) || 1);
      const cls = !g.passed ? "fail" : (ratio >= 0.7 ? "warn" : "");
      return `<div class="risk-card ${cls}">
        <div class="rk-top"><span class="rk-name">${esc(d.name)}</span><span class="rk-state ${g.passed ? "ok" : "fail"}">${g.passed ? "OK" : "CHẶN"}</span></div>
        <div class="rk-val">${esc(d.fmt(g))}</div>
        <div class="rk-bar"><div style="width:${clamp(Math.round(ratio * 100), 0, 100)}%"></div></div>
      </div>`;
    }).join("");

    // limits list
    const rows = [
      ["Rủi ro tối đa / lệnh", `${lim.max_risk_pct}% (hard cap ${lim.hard_max_risk_pct}%)`],
      ["Dừng lỗ ngày", `${lim.daily_loss_stop_pct}% ≈ ${money(cur.max_daily_loss_amount, curCode)}`],
      ["Số vị thế tối đa", `${lim.max_positions} lệnh`],
      ["Số lệnh tối đa / ngày", `${lim.max_daily_trades} lệnh`],
      ["Bộ lọc spread", `≤ ${lim.max_spread_points} pts`],
      ["Ngưỡng tin cậy tối thiểu", `${Number(lim.min_confidence || 0).toFixed(2)} · bất định ≤ ${Number(lim.max_uncertainty || 0).toFixed(2)}`],
      ["R:R tối thiểu", `${Number(lim.min_rr || 0).toFixed(2)} · SL ${lim.min_sl_atr}–${lim.max_sl_atr} ATR`],
      ["Khối lượng tối đa", `${lim.max_lot} lot`],
    ];
    $("risk-limits").innerHTML = rows.map(([k, v]) => `<div class="limit-row"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("");

    const vetoReasons = risk.veto_reasons || [];
    $("risk-veto").innerHTML = vetoReasons.length
      ? `<div class="veto-chip-list">${vetoReasons.slice(0, 5).map((r) => `<div class="veto-item">🛡 ${esc(r)}</div>`).join("")}</div>`
      : "";

    // equity stats
    const acc = st.account || {};
    const curve = st.equity_curve || [];
    const eq = num(acc.equity, 0) || 0;
    const init = num(acc.initial_balance, eq) || eq;
    const diff = eq - init;
    const diffPct = init > 0 ? (diff / init) * 100 : 0;
    const ps = st.paper_stats || {};
    $("equity-stats").textContent = `${money(eq, curCode)} (${diff >= 0 ? "+" : ""}${diff.toFixed(2)} · ${diffPct >= 0 ? "+" : ""}${diffPct.toFixed(2)}%) · ${ps.total_closed || 0} lệnh đóng · WR ${Math.round((num(ps.winrate, 0) || 0) * 100)}%`;

    // journal / memory lessons panel (trading_web outcomes + dca-bot agi_memory.jsonl)
    const j = st.journal || {};
    const ms = j.stats || {};
    const pst = j.paper_stats || {};
    const jStats = $("journal-stats");
    if (jStats) {
      const streak = num(ms.streak, 0) || 0;
      jStats.innerHTML = `
        <div class="jstat"><span>PAPER outcomes</span><b>${ms.outcomes || 0}</b></div>
        <div class="jstat"><span>Thắng / Thua</span><b>${ms.wins || 0} / ${ms.losses || 0}</b></div>
        <div class="jstat"><span>Winrate</span><b>${Math.round((num(ms.winrate, 0) || 0) * 100)}%</b></div>
        <div class="jstat"><span>Tổng PnL R</span><b class="${pnlClass(ms.total_pnl_r)}">${signedStr(ms.total_pnl_r || 0, 2)}R</b></div>
        <div class="jstat"><span>Chuỗi (streak)</span><b>${streak > 0 ? "+" + streak + " thắng" : (streak < 0 ? streak + " thua" : "0")}</b></div>
        <div class="jstat"><span>Paper PnL đóng</span><b class="${pnlClass(pst.total_pnl)}">${signedStr(pst.total_pnl || 0, 2)}</b></div>
        <div class="jstat"><span>dca agi_memory.jsonl</span><b>${j.dca_memory_count !== null && j.dca_memory_count !== undefined ? j.dca_memory_count + " dòng" : "—"}</b></div>
        <div class="jstat"><span>dca council feed</span><b>${j.dca_council_feed_lines !== null && j.dca_council_feed_lines !== undefined ? j.dca_council_feed_lines + " dòng" : "—"}</b></div>`;
    }
    const items = [];
    const seenOutcomes = {};
    for (const mo of (j.memory_outcomes || []).slice(0, 8)) {
      seenOutcomes[mo.ts + "|" + mo.symbol + "|" + mo.outcome] = true;
      items.push({ cls: "paper", tag: "PAPER", outcome: mo.outcome, ts: mo.ts, symbol: mo.symbol, side: mo.side, text: mo.lesson || mo.note || "", pnl_r: mo.pnl_r });
    }
    for (const dl of (j.lessons || []).slice(0, 8)) {
      items.push({ cls: "dca", tag: "dca-bot", outcome: (num(dl.pnl_usc, 0) || 0) > 0 ? "WIN" : ((num(dl.pnl_usc, 0) || 0) < 0 ? "LOSS" : "BE"), ts: dl.ts, symbol: dl.symbol, side: dl.side, text: dl.lesson || dl.root_cause || "", pnl_usc: dl.pnl_usc });
    }
    $("journal-list").innerHTML = items.length
      ? items.slice(0, 12).map((it) => `<div class="journal-item">
          <div class="journal-top">
            <span class="outcome-pill ${esc(it.outcome || "BE")}">${esc(it.outcome || "BE")}</span>
            <span class="src-tag">${esc(it.tag)}</span>
            <span>${esc(it.symbol || "")} ${esc(it.side || "")}</span>
            <span class="src-tag">${esc(fmtTime(it.ts, true))}</span>
            ${it.pnl_r !== undefined && it.pnl_r !== null ? `<span class="src-tag">${signedStr(it.pnl_r, 2)}R</span>` : ""}
          </div>
          <div class="journal-text">${esc(it.text || "—")}</div>
        </div>`).join("")
      : `<div class="empty-state">Chưa có bài học. Đóng lệnh PAPER hoặc chạy hội đồng để tích luỹ ký ức.</div>`;

    drawEquity(curve, init, curCode);
  }

  function drawEquity(curve, initial, currency) {
    const canvas = $("equity-canvas");
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const W = Math.max(120, rect.width), H = Math.max(40, rect.height);
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr);
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const pts = (curve || []).map((p) => ({ t: p.t, v: num(p.equity) })).filter((p) => p.v !== null);
    if (pts.length === 1) pts.push({ t: pts[0].t + 60, v: pts[0].v });
    if (pts.length < 2) {
      ctx.fillStyle = "#64748b"; ctx.font = `10px ${MONO}`; ctx.fillText("Chưa có đường vốn", 8, H / 2);
      return;
    }
    let lo = Math.min(...pts.map((p) => p.v)), hi = Math.max(...pts.map((p) => p.v));
    if (hi - lo < 0.01) { hi += 1; lo -= 1; }
    const pad = (hi - lo) * 0.12; hi += pad; lo -= pad;
    const xOf = (i) => 6 + (i / (pts.length - 1)) * (W - 12);
    const yOf = (v) => 6 + ((hi - v) / (hi - lo)) * (H - 12);
    const first = pts[0].v, last = pts[pts.length - 1].v;
    const col = last >= first ? "#34d399" : "#fb7185";
    // baseline initial
    if (initial && initial > lo && initial < hi) {
      const y = yOf(initial);
      ctx.strokeStyle = "rgba(148,163,184,0.25)"; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(4, y); ctx.lineTo(W - 4, y); ctx.stroke(); ctx.setLineDash([]);
    }
    const grad = ctx.createLinearGradient(0, 0, 0, H);
    grad.addColorStop(0, last >= first ? "rgba(52,211,153,0.35)" : "rgba(251,113,133,0.35)");
    grad.addColorStop(1, "rgba(15,23,42,0)");
    ctx.beginPath();
    ctx.moveTo(xOf(0), H);
    pts.forEach((p, i) => ctx.lineTo(xOf(i), yOf(p.v)));
    ctx.lineTo(xOf(pts.length - 1), H);
    ctx.closePath();
    ctx.fillStyle = grad; ctx.fill();
    ctx.beginPath();
    pts.forEach((p, i) => { if (i === 0) ctx.moveTo(xOf(i), yOf(p.v)); else ctx.lineTo(xOf(i), yOf(p.v)); });
    ctx.strokeStyle = col; ctx.lineWidth = 1.7; ctx.stroke();
    ctx.fillStyle = col;
    ctx.beginPath(); ctx.arc(xOf(pts.length - 1), yOf(last), 2.6, 0, Math.PI * 2); ctx.fill();
  }

  // ------------------------------------------------------------- systems
  function sysCard(title, dotClass, badges, kv, reason) {
    const kvHtml = kv.filter(([k, v]) => v !== undefined && v !== null && v !== "").map(([k, v]) => `<dt>${esc(k)}</dt><dd title="${esc(v)}">${esc(v)}</dd>`).join("");
    const bHtml = (badges || []).filter(Boolean).map((b) => `<span class="badge sm ${esc(b.cls || "")}">${esc(b.text)}</span>`).join("");
    return `<div class="sys-card">
      <div class="sys-head"><span class="sys-dot ${dotClass}"></span><span class="sys-name">${esc(title)}</span></div>
      <div class="sys-badge-row">${bHtml}</div>
      <dl class="sys-kv">${kvHtml}</dl>
      ${reason ? `<div class="sys-reason">${esc(reason)}</div>` : ""}
    </div>`;
  }

  function renderSystems() {
    const st = S.state;
    if (!st) return;
    const sys = st.systems || {};
    const dca = sys.dca_bot || {};
    const gold = sys.gold_daemon || {};
    const svc = sys.services || {};
    const mt5 = sys.mt5 || {};
    const cards = [];
    $("systems-time").textContent = sys.collected_at ? "thu thập " + fmtTime(sys.collected_at) : "";

    // dca-bot lanes
    const syms = dca.symbols || {};
    for (const sym of ["XAUUSDc", "BTCUSDc"]) {
      const d = syms[sym];
      if (!d || !d.telemetry_present) {
        cards.push(sysCard(`dca-bot · ${sym}`, "bad", [{ text: "KHÔNG CÓ DỮ LIỆU", cls: "warn" }], [], "Không đọc được telemetry của lane này (file thiếu hoặc dca-bot chưa chạy)."));
        continue;
      }
      const c = d.council || {};
      const sig = d.signal || {};
      const ml = d.ml || {};
      const decision = c.judge_decision || sig.side || "—";
      const decCls = /VETO/i.test(String(decision)) ? "warn" : (/CONFIRM|APPROVE/i.test(String(decision)) ? "ok" : "info");
      const dot = d.fresh ? "ok" : "warn";
      cards.push(sysCard(
        `dca-bot · ${sym}`,
        dot,
        [
          { text: `QUYẾT ĐỊNH: ${decision}`, cls: decCls },
          c.side ? { text: c.side, cls: "info" } : null,
          c.fallback ? { text: "FALLBACK", cls: "warn" } : null,
          { text: d.fresh ? `MỚI ${ageStr(d.age_sec)}` : `CŨ ${ageStr(d.age_sec)}`, cls: d.fresh ? "ok" : "warn" },
        ],
        [
          ["Regime", d.regime || "—"],
          ["HTF bias", d.htf_bias || "—"],
          ["M5 close", sig.m5_close !== null && sig.m5_close !== undefined ? Number(sig.m5_close).toFixed(2) : "—"],
          ["EMA20 / 50", sig.ema20 || sig.ema50 ? `${price(sig.ema20, 2)} / ${price(sig.ema50, 2)}` : "—"],
          ["ATR14", sig.atr14 !== null && sig.atr14 !== undefined ? Number(sig.atr14).toFixed(2) : "—"],
          ["Model", shortModel(c.model_used || "—")],
          ["Confidence", c.confidence !== null && c.confidence !== undefined ? Math.round(Number(c.confidence) * 100) + "%" : "—"],
          ["ML p_win", ml.p_win_long !== undefined ? `L ${ml.p_win_long} · S ${ml.p_win_short}` : "—"],
          ["Equity lane", d.equity !== undefined && d.equity !== null ? String(d.equity) : "—"],
          ["Entry block", d.entry_block || "—"],
        ],
        c.judge_rationale || sig.reason || ""
      ));
    }

    // Gold daemon
    const hb = gold.heartbeat || {};
    if (!gold.available || !gold.heartbeat) {
      cards.push(sysCard("gold_trading_system daemon", "bad", [{ text: "KHÔNG TÌM THẤY RUNTIME", cls: "warn" }], [], "Không thấy data/autonomous_daemon_heartbeat.json trong worktree hiện tại hoặc thư mục lân cận (có thể đặt GOLD_WORKSPACE_ROOT)."));
    } else {
      const acct = hb.mt5_account || {};
      const cyc = hb.last_cycle_summary || {};
      const metrics = hb.metrics || {};
      const quote = hb.live_gold_quote || {};
      const dot = hb.fresh && /RUNNING/i.test(String(hb.status || "")) ? "ok" : "warn";
      const reasonBits = [];
      if (cyc.risk_rejected_reasons && cyc.risk_rejected_reasons.length) reasonBits.push("Lý do chặn: " + cyc.risk_rejected_reasons.join(" | "));
      if (cyc.risk_venue) reasonBits.push(`Venue: ${cyc.risk_venue} · lệnh thực thi: ${cyc.executed_ticket || 0}`);
      cards.push(sysCard(
        "gold_trading_system daemon",
        dot,
        [
          { text: hb.status || "UNKNOWN", cls: hb.fresh ? "ok" : "warn" },
          { text: (hb.execution_mode || "—").toUpperCase(), cls: "warn" },
          { text: `HB ${ageStr(hb.age_sec)}`, cls: hb.fresh ? "ok" : "warn" },
        ],
        [
          ["Chu kỳ", `${metrics.cycles_completed ?? "—"} · guardian ${metrics.guardian_checks_completed ?? "—"}`],
          ["Lệnh live", `${metrics.live_orders_placed ?? "—"} placed · ${metrics.live_positions_modified ?? "—"} modified`],
          ["Quote", quote.bid ? `${price(quote.bid, 3)} / ${price(quote.ask, 3)} (spread ${quote.spread_points ?? "—"})` : "—"],
          ["Tài khoản", acct.login ? `${acct.login}@${acct.server} · ${acct.currency} bal ${acct.balance} · eq ${acct.equity}` : "—"],
          ["Vị thế mở", acct.open_positions_count !== undefined ? String(acct.open_positions_count) : "—"],
          ["Regime", cyc.detected_regime || "—"],
          ["Ứng viên", cyc.candidate_strategy ? `${cyc.candidate_strategy} · ${cyc.candidate_action || "—"} (${cyc.candidate_confidence ?? "—"})` : "—"],
          ["RSI/ATR M15", cyc.m15_rsi14 !== undefined ? `${cyc.m15_rsi14} / ${cyc.m15_atr14}` : "—"],
        ],
        reasonBits.join(" · ")
      ));
    }

    // Services + MT5
    const svcBadges = [];
    const svcKv = [];
    const fccInfo = (st.council && st.council.fcc) || {};
    for (const name of ["fcc", "laya", "bridge"]) {
      const s = svc[name] || {};
      svcBadges.push({ text: `${name.toUpperCase()} ${s.healthy ? "OK " + (s.latency_ms || 0) + "ms" : "OFF"}`, cls: s.healthy ? "ok" : "bad" });
      let detail = s.healthy ? `${s.url || ""} · ${s.latency_ms || 0}ms` : `${s.url || ""} · ${s.error || "OFFLINE"}`;
      if (name === "fcc") detail += ` · model ${fccInfo.model || "—"} · app-side ${fccInfo.healthy ? "OK " + (fccInfo.latency_ms || 0) + "ms" : "OFFLINE"}`;
      svcKv.push([name, detail]);
    }
    cards.push(sysCard(
      "Dịch vụ cục bộ & MT5 (read-only)",
      svc.fcc && svc.fcc.healthy ? "ok" : "warn",
      svcBadges,
      [
        ...svcKv,
        ["MT5", mt5.available ? `LIVE via ${mt5.python || "python"}` : (mt5.error || "Không khả dụng — fallback feed/DEMO")],
        ["Vị thế live", String((st.account && st.account.live_positions || []).length)],
      ],
      ""
    ));
    const gridHtml = cards.join("");
    if ($("systems-grid").dataset.html !== gridHtml) { $("systems-grid").innerHTML = gridHtml; $("systems-grid").dataset.html = gridHtml; }

    // feed boxes
    const feedBoxes = [];
    const feed = dca.council_feed && dca.council_feed.last ? dca.council_feed.last : null;
    const mem = (dca.memory && dca.memory.recent) || [];
    let dcaFeedHtml = "";
    if (feed) {
      dcaFeedHtml += `<div class="feed-line"><span class="ft">${esc(fmtTime(feed.ts, true))}</span><span class="fx"><b>${esc(feed.symbol || "")}</b> · ${esc(feed.judge_decision || "—")} ${esc(feed.side || "")} · ${esc(shortModel(feed.model_used))} · ${esc((feed.judge_rationale || "").slice(0, 140))}</span></div>`;
    }
    for (const m of mem.slice(0, 3)) {
      dcaFeedHtml += `<div class="feed-line"><span class="ft">${esc(fmtTime(m.ts, true))}</span><span class="fx">${esc(m.symbol || "")} ${esc(m.side || "")} · ${esc((m.lesson || "").slice(0, 150))}</span></div>`;
    }
    const memCount = dca.memory && dca.memory.count !== null && dca.memory.count !== undefined ? dca.memory.count : null;
    const feedLines = dca.council_feed_lines !== null && dca.council_feed_lines !== undefined ? dca.council_feed_lines : (dca.council_feed && dca.council_feed.total_lines);
    feedBoxes.push(`<div class="feed-box"><h4>DCA-BOT COUNCIL FEED &amp; MEMORY (READ-ONLY) · feed ${feedLines !== null && feedLines !== undefined ? feedLines : "—"} dòng · memory ${memCount !== null ? memCount : "—"} dòng</h4>${dcaFeedHtml || `<div class="feed-line"><span class="fx">Chưa có dữ liệu feed dca-bot.</span></div>`}</div>`);

    const db = gold.db || {};
    let goldFeedHtml = "";
    for (const ev of (db.audit_events || []).slice(0, 4)) {
      goldFeedHtml += `<div class="feed-line"><span class="ft">${esc(fmtTime(ev.created_at, true))}</span><span class="fx">${esc(ev.event_type || "")} ${esc(ev.action || "")} · ${ev.approved ? "APPROVED" : "BLOCKED"} ${esc(ev.venue || "")}${ev.summary ? " · " + esc(ev.summary.slice(0, 120)) : ""}</span></div>`;
    }
    for (const ex of (db.live_executions || []).slice(0, 2)) {
      goldFeedHtml += `<div class="feed-line"><span class="ft">${esc(fmtTime(ex.executed_at, true))}</span><span class="fx">LIVE EXEC ${esc(ex.action || "")} ${esc(ex.lot ?? "")} lot @ ${esc(ex.price ?? "")} · retcode ${esc(ex.retcode ?? "")}</span></div>`;
    }
    feedBoxes.push(`<div class="feed-box"><h4>GOLD DAEMON AUDIT &amp; LIVE EXECUTIONS (READ-ONLY)</h4>${goldFeedHtml || `<div class="feed-line"><span class="fx">Chưa có bản ghi audit/execution.</span></div>`}</div>`);

    const feedHtml = feedBoxes.join("");
    if ($("systems-feed").dataset.html !== feedHtml) { $("systems-feed").innerHTML = feedHtml; $("systems-feed").dataset.html = feedHtml; }
  }

  // ------------------------------------------------------------- live execution
  function renderLiveExec() {
    const st = S.state;
    if (!st) return;
    const safety = st.safety || {};
    const live = st.live || {};
    const enabled = !!safety.live_execution_enabled;
    const armed = !!safety.live_session_armed;
    if (!armed && S.liveToken) S.liveToken = null;
    const badge = $("live-exec-badge");
    const armBtn = $("btn-live-exec-arm");
    const disarmBtn = $("btn-live-exec-disarm");
    const closeAllBtn = $("btn-live-close-all");
    if (badge) {
      badge.textContent = enabled ? (armed ? "ĐANG ARM" : "ĐÃ BẬT · CHƯA ARM") : "ĐANG TẮT ĐỂ AN TOÀN";
      badge.className = "badge sm " + (enabled ? (armed ? "warn" : "info") : "ok");
    }
    const modeEl = $("live-exec-mode");
    if (modeEl) modeEl.textContent = `chế độ ${st.mode}${enabled ? " · token phiên " + (S.liveToken ? "trong tab" : "chưa giữ") : ""}`;
    if (armBtn) {
      armBtn.disabled = !enabled || armed;
      armBtn.textContent = armed ? "ĐANG ARM" : "BẬT LIVE EXECUTION";
      armBtn.title = !enabled ? "đang tắt để an toàn" : (armed ? "Phiên LIVE execution đang arm trong tab này" : "Bật LIVE execution: xác nhận kép + nhập cụm từ + chế độ LIVE");
    }
    if (disarmBtn) disarmBtn.classList.toggle("hidden", !armed);
    if (closeAllBtn) {
      closeAllBtn.classList.toggle("hidden", !armed);
      closeAllBtn.disabled = !S.liveToken;
      closeAllBtn.title = S.liveToken ? "Đóng TẤT CẢ vị thế MT5 của app này (lệnh thật)" : "Cần token phiên LIVE trong tab (disarm rồi arm lại)";
    }
    const body = $("live-exec-body");
    if (!body) return;
    const rg = live.risk_gates || safety.live_risk_gates || {};
    const gates = [
      ["Whitelist", (rg.symbol_whitelist || []).join(", ") || "—"],
      ["Rủi ro tối đa/lệnh", rg.max_risk_pct !== undefined ? rg.max_risk_pct + "%" : "—"],
      ["Dừng lỗ ngày", rg.daily_loss_stop_pct !== undefined ? rg.daily_loss_stop_pct + "%" : "—"],
      ["Max vị thế", rg.max_positions !== undefined ? String(rg.max_positions) : "—"],
      ["Spread tối đa", rg.max_spread_points !== undefined ? rg.max_spread_points + " pts" : "—"],
      ["KL tối đa", rg.max_volume !== undefined ? rg.max_volume + " lot" : "—"],
    ].map(([k, v]) => `<div class="lgate"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
    let html = "";
    if (!enabled) {
      html = `<div class="live-notice ok">🛡 <b>LIVE EXECUTION đang tắt để an toàn</b> (mặc định). Không có lệnh thật nào có thể gửi. Bật bằng <code>safety.live_execution_enabled</code> trong <code>config.json</code> hoặc env <code>TRADING_WEB_LIVE_EXECUTION_ENABLED=1</code> nếu thực sự muốn giao dịch thật (xem README). Vị thế/lệnh MT5 thật vẫn xem read-only ở tab <b>Live MT5</b>.</div>
        <div class="live-gates">${gates}</div>`;
    } else if (!armed) {
      const phrase = safety.live_execution_confirm_phrase || "XAC NHAN LIVE";
      html = `<div class="live-notice warn">⚠ LIVE EXECUTION đã bật cấu hình nhưng <b>chưa arm</b>. Cần: (1) chuyển chế độ <b>LIVE</b> với xác nhận 2 lớp, (2) bấm <b>BẬT LIVE EXECUTION</b>, (3) tích 2 xác nhận + nhập đúng cụm từ <span class="phrase">${esc(phrase)}</span>. Mọi lệnh thật đều đi qua risk gate deterministic và ghi audit log.</div>
        <div class="live-gates">${gates}</div>`;
    } else {
      const syms = st.symbols || [];
      const curSym = S.symbol || (st.watched && st.watched.symbol) || "";
      const audit = live.audit_tail || [];
      const auditHtml = audit.length
        ? audit.slice(0, 6).map((e) => `<div class="audit-row"><span class="ft">${esc(fmtTime(e.ts))}</span><span class="fx"><b>${esc(e.event || "")}</b>${e.data && e.data.order ? " · " + esc(e.data.order.symbol || "") + " " + esc(e.data.order.side || "") + " " + esc(e.data.order.volume || "") : ""}${e.data && e.data.reasons ? " · " + esc((e.data.reasons || []).join("; ").slice(0, 120)) : ""}${e.data && e.data.result && e.data.result.ticket ? " · ticket " + esc(e.data.result.ticket) : ""}</span></div>`).join("")
        : `<div class="muted small">Chưa có bản ghi audit.</div>`;
      html = `<div class="live-notice warn">🔥 <b>LIVE EXECUTION ĐANG ARM</b> — phím gửi lệnh THẬT đang mở tới ${esc(safety.live_armed_until || "—")}. Mọi lệnh phải qua risk gate (SL bắt buộc, rủi ro ≤ ${esc(rg.max_risk_pct)}%, spread, max vị thế, daily loss).</div>
        <div class="live-gates">${gates}</div>
        <div class="live-form">
          <label>Symbol <select id="live-order-symbol" class="mini-select">${syms.map((s) => `<option value="${esc(s.symbol)}" ${s.symbol === curSym ? "selected" : ""}>${esc(s.symbol)}</option>`).join("")}</select></label>
          <label>Hướng <select id="live-order-side" class="mini-select"><option value="BUY">BUY</option><option value="SELL">SELL</option></select></label>
          <label>KL (lot) <input id="live-order-volume" class="mini-input" type="number" step="0.01" min="0.01" value="0.01"></label>
          <label>SL <input id="live-order-sl" class="mini-input" type="number" step="0.001" placeholder="bắt buộc"></label>
          <label>TP <input id="live-order-tp" class="mini-input" type="number" step="0.001" placeholder="tuỳ chọn"></label>
          <button class="btn btn-danger btn-sm" data-action="live-submit-order" ${S.liveToken ? "" : "disabled title=\"Cần token phiên trong tab — disarm rồi arm lại\""}>GỬI LỆNH THẬT</button>
        </div>
        ${S.liveToken ? "" : `<div class="live-notice warn">Token phiên LIVE không có trong tab này (thường do tải lại trang). Bấm <b>DISARM</b> rồi arm lại để gửi lệnh.</div>`}
        <div class="audit-box"><div class="muted small" style="margin-bottom:4px">AUDIT LOG GẦN NHẤT (live_audit.jsonl)</div>${auditHtml}</div>`;
    }
    if (body.dataset.html !== html) {
      const prev = {};
      ["live-order-symbol", "live-order-side", "live-order-volume", "live-order-sl", "live-order-tp"].forEach((id) => {
        const el = $(id);
        if (el) prev[id] = el.value;
      });
      body.innerHTML = html;
      body.dataset.html = html;
      Object.keys(prev).forEach((id) => { const el = $(id); if (el && prev[id]) el.value = prev[id]; });
    }
  }

  // ------------------------------------------------------------- watchlist
  function sparkSvg(closes) {
    const arr = (closes || []).map((v) => num(v)).filter((v) => v !== null);
    if (arr.length < 2) return `<span class="muted" style="font-size:9px">—</span>`;
    const lo = Math.min(...arr), hi = Math.max(...arr);
    const span = hi - lo || 1;
    const pts = arr.map((v, i) => {
      const x = (i / (arr.length - 1)) * 64;
      const y = 19 - ((v - lo) / span) * 17;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(" ");
    const up = arr[arr.length - 1] >= arr[0];
    const col = up ? "#34d399" : "#fb7185";
    return `<svg class="watch-spark" viewBox="0 0 64 20" preserveAspectRatio="none" aria-hidden="true"><polyline points="${pts}" fill="none" stroke="${col}" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/></svg>`;
  }

  function renderWatchlist() {
    const body = $("watchlist-body");
    if (!body) return;
    const wl = S.watchlist || (S.state && S.state.watchlist) || {};
    const items = wl.items || [];
    if (!items.length) {
      const html = `<div class="empty-state">Chưa có dữ liệu watchlist.</div>`;
      if (body.dataset.html !== html) { body.innerHTML = html; body.dataset.html = html; }
      return;
    }
    const html = items.map((it) => {
      const digits = it.digits !== undefined && it.digits !== null ? it.digits : 2;
      const chg = num(it.change_pct);
      const chgCls = chg === null ? "flat" : (chg > 0 ? "up" : (chg < 0 ? "down" : "flat"));
      const srcCls = it.is_live && !it.stale ? "live" : (it.is_demo ? "demo" : "");
      const spread = it.spread_points !== null && it.spread_points !== undefined ? `${Math.round(Number(it.spread_points))} pts` : "—";
      const chgTxt = chg === null ? "—" : (chg > 0 ? "+" : "") + chg.toFixed(2) + "%";
      return `<button class="watch-item ${it.active ? "active" : ""}" data-action="watch-symbol" data-symbol="${esc(it.symbol)}" title="${esc(it.label || it.symbol)} · ${esc(it.source_label || it.source || "")}">
        <div class="watch-top">
          <span class="watch-sym"><span class="watch-src ${srcCls}"></span>${esc(it.symbol)}</span>
          <span class="watch-chg ${chgCls}">${esc(chgTxt)}</span>
        </div>
        <div class="watch-prices">
          <span class="wp-bid">B ${price(it.bid, digits)}</span>
          <span class="wp-ask">A ${price(it.ask, digits)}</span>
        </div>
        <div class="watch-meta"><span>spread ${esc(spread)}</span>${sparkSvg(it.sparkline)}</div>
      </button>`;
    }).join("");
    if (body.dataset.html !== html) { body.innerHTML = html; body.dataset.html = html; }
    const timeEl = $("watchlist-time");
    if (timeEl) timeEl.textContent = wl.updated_at ? `cập nhật ${fmtTime(wl.updated_at)} · ${items.length} symbol` : "";
  }

  // ------------------------------------------------------------- ask AGI
  function askMsgHtml(row) {
    const ok = row.ok !== false && !row.error;
    const cls = ok ? "assistant" : "error";
    const meta = [row.symbol, row.timeframe, row.model ? shortModel(row.model) : null,
      row.latency_ms !== undefined && row.latency_ms !== null ? Math.round(row.latency_ms) + "ms" : null,
      row.ts ? fmtTime(row.ts, true) : null].filter(Boolean).join(" · ");
    return `<div class="ask-msg user"><div class="ask-q">🧑 ${esc(row.symbol || "")} ${esc(row.timeframe || "")}</div>${esc(row.question || "")}</div>
      <div class="ask-msg ${cls}"><div class="ask-q">${ok ? "🤖 AGI" : "⚠ AGI (fail-closed)"}</div>${esc(ok ? (row.answer || "") : (row.error || "Không có phản hồi"))}${meta ? `<div class="ask-msg-meta">${esc(meta)}</div>` : ""}</div>`;
  }

  function renderAsk() {
    const box = $("ask-messages");
    if (!box) return;
    const st = S.state;
    const ctx = $("ask-ctx");
    if (ctx && st) ctx.textContent = `${S.symbol || st.watched.symbol} · ${S.timeframe || st.watched.timeframe} · ${st.mode || "PAPER"}`;
    const rows = (S.askHistory || []).slice().reverse();
    const parts = [];
    if (!rows.length && !S.askLoading && !S.askLastError) {
      parts.push(`<div class="empty-state">Chưa có câu hỏi nào. Nhập câu hỏi bên dưới hoặc bấm gợi ý — AGI sẽ trả lời dựa trên snapshot hiện tại (giá, chỉ báo, cấu trúc, hội đồng, vị thế, rủi ro, ký ức).</div>`);
    }
    for (const r of rows) parts.push(askMsgHtml(r));
    if (S.askLoading && S.askPending) {
      parts.push(`<div class="ask-msg user"><div class="ask-q">🧑 ${esc(S.askPending.symbol || "")} ${esc(S.askPending.timeframe || "")}</div>${esc(S.askPending.question || "")}</div>
        <div class="ask-msg loading"><span class="dots-loader"><i></i><i></i><i></i></span> AGI đang đọc snapshot và gọi FCC…</div>`);
    } else if (S.askLastError) {
      parts.push(`<div class="ask-msg error"><div class="ask-q">⚠ AGI (fail-closed)</div>${esc(S.askLastError)}</div>`);
    }
    const html = parts.join("");
    if (box.dataset.html !== html) {
      box.innerHTML = html;
      box.dataset.html = html;
      box.scrollTop = box.scrollHeight;
    }
    const sendBtn = $("ask-send");
    if (sendBtn) { sendBtn.disabled = !!S.askLoading; sendBtn.textContent = S.askLoading ? "Đang hỏi…" : "Gửi câu hỏi"; }
    const metaEl = $("ask-meta");
    if (metaEl) {
      const minIv = (st && st.ask && st.ask.min_interval_sec) || 10;
      const last = rows[rows.length - 1];
      metaEl.textContent = S.askLoading ? "Đang chờ FCC trả lời (có thể mất vài giây)…"
        : (last ? `Câu trả lời gần nhất: ${last.ok !== false ? "OK" : "lỗi"} · model ${shortModel(last.model || "—")} · ${Math.round(last.latency_ms || 0)}ms · giới hạn 1 câu / ${minIv}s` : `Giới hạn 1 câu / ${minIv}s · chỉ tư vấn read-only, không đặt lệnh.`);
    }
  }

  async function fetchAskHistory() {
    try {
      const res = await api("/api/ask/history?limit=20");
      S.askHistory = res.items || [];
      S.askLastError = null;
      renderAsk();
    } catch (e) { /* keep existing history */ }
  }

  async function submitAsk(text) {
    const q = String(text || "").trim();
    if (!q) return;
    if (S.askLoading) { toast("AGI đang trả lời câu trước — chờ một chút.", "warn"); return; }
    const inp = $("ask-input");
    if (inp) inp.value = "";
    S.askLoading = true;
    S.askLastError = null;
    S.askPending = { question: q, symbol: S.symbol, timeframe: S.timeframe };
    renderAsk();
    let jobId = null;
    try {
      const res = await api("/api/ask", { method: "POST", body: { question: q, symbol: S.symbol, timeframe: S.timeframe } });
      jobId = res.job_id;
    } catch (err) {
      S.askLoading = false;
      S.askPending = null;
      S.askLastError = err.message || "Không gửi được câu hỏi";
      renderAsk();
      toast("Không hỏi được AGI: " + S.askLastError, "err", 6000);
      return;
    }
    const deadline = Date.now() + 75000;
    while (Date.now() < deadline) {
      let j;
      try {
        j = await api("/api/ask/status?job_id=" + encodeURIComponent(jobId));
      } catch (err) {
        S.askLoading = false; S.askPending = null; S.askLastError = err.message || "Mất kết nối khi chờ AGI"; renderAsk();
        break;
      }
      if (j.status === "running") {
        await new Promise((r) => setTimeout(r, 650));
        continue;
      }
      S.askLoading = false;
      S.askPending = null;
      S.askLastError = j.status === "error" ? (j.error || "AGI lỗi không rõ nguyên nhân") : null;
      await fetchAskHistory();
      if (j.status === "done") toast("AGI đã trả lời" + (j.model ? " · " + shortModel(j.model) : ""), "ok", 3200);
      else toast("AGI fail-closed: " + String(S.askLastError || "").slice(0, 120), "err", 6000);
      renderAsk();
      return;
    }
    if (S.askLoading) {
      S.askLoading = false; S.askPending = null;
      S.askLastError = "AGI chưa trả lời trong 75s — thử lại sau hoặc kiểm tra FCC.";
      renderAsk();
    }
  }

  // ------------------------------------------------------------- systems view
  function fmtMetric(v) {
    if (v === null || v === undefined || v === "") return "—";
    if (typeof v === "boolean") return v ? "CÓ" : "KHÔNG";
    if (typeof v === "number") return Number.isInteger(v) ? String(v) : (Math.abs(v) >= 1000 ? v.toFixed(2) : String(Number(v.toFixed(4))));
    if (Array.isArray(v)) return v.length ? v.join(", ") : "—";
    if (typeof v === "object") return JSON.stringify(v);
    return String(v);
  }
  const SYS_METRIC_LABELS = {
    equity: "Equity", balance: "Balance", floating_pnl: "Floating PnL", positions_open: "Vị thế mở",
    volume_open: "Volume mở", closed_trades: "Lệnh đã đóng", winrate: "Winrate", total_pnl: "Tổng PnL",
    total_pnl_r: "Tổng R", streak: "Chuỗi", auto_enabled: "Auto", auto_interval_sec: "Chu kỳ (s)",
    auto_next_cycle_at: "Chu kỳ kế", auto_last_error: "Lỗi auto", lane: "Lane", running: "Đang chạy",
    last_update: "Cập nhật", positions: "Vị thế", pending_slots: "Pending", realized_today: "Realized hôm nay",
    effective_lot: "Lot hiệu dụng", trades_today: "Lệnh hôm nay", state_realized: "Realized state",
    decision: "Quyết định", side: "Hướng", regime: "Regime", htf_bias: "HTF bias", confidence: "Tin cậy",
    model: "Model", entry_block: "Entry block", rationale: "Lý do", status: "Trạng thái",
    execution_mode: "Mode", pid: "PID", cycles_completed: "Chu kỳ", live_orders_placed: "Lệnh live",
    account_login: "Login", account_server: "Server", currency: "Currency", open_positions_count: "Vị thế mở",
    quote: "Quote", spread_points: "Spread", candidate_action: "Candidate", live_executions: "Live exec",
    url: "URL", latency_ms: "Latency", http_status: "HTTP", service: "Service", models: "Models",
    healthy_app_side: "FCC app-side", latency_app_side_ms: "Latency app-side", available: "Khả dụng",
    python: "Python", source: "Nguồn", read_only: "Read-only", orders: "Lệnh chờ",
  };

  function sysvCardHtml(c) {
    const dot = c.status === "ok" ? "ok" : (c.status === "warn" ? "warn" : "bad");
    const badgeCls = c.status === "ok" ? "ok" : (c.status === "warn" ? "warn" : "bad");
    const kv = Object.keys(c.metrics || {})
      .filter((k) => c.metrics[k] !== null && c.metrics[k] !== undefined && c.metrics[k] !== "" && k !== "rationale")
      .map((k) => `<dt>${esc(SYS_METRIC_LABELS[k] || k)}</dt><dd title="${esc(fmtMetric(c.metrics[k]))}">${esc(fmtMetric(c.metrics[k]))}</dd>`).join("");
    const upd = c.last_updated ? `cập nhật ${fmtTime(c.last_updated, true)}${c.age_sec !== null && c.age_sec !== undefined ? " · " + ageStr(c.age_sec) + " trước" : ""}` : "không có mốc thời gian";
    const errs = (c.errors || []).map((e) => `<div class="sysv-err">⛔ ${esc(e)}</div>`).join("");
    const warns = (c.warnings || []).filter((w) => w && !(c.errors || []).includes(w)).map((w) => `<div class="sysv-warn">⚠ ${esc(w)}</div>`).join("");
    return `<div class="sysv-card ${dot}">
      <div class="sysv-head">
        <span class="sys-dot ${dot}"></span><span class="sys-name">${esc(c.name || c.id)}</span>
        <span class="badge sm ${badgeCls}">${esc(c.status_label || c.status)}</span>
        <span class="sysv-updated">${esc(upd)}</span>
      </div>
      ${c.summary ? `<div class="sysv-summary">${esc(c.summary)}</div>` : ""}
      ${c.metrics && c.metrics.rationale ? `<div class="sys-reason">${esc(c.metrics.rationale)}</div>` : ""}
      <dl class="sys-kv">${kv}</dl>
      ${errs}${warns}
    </div>`;
  }

  function renderSystemsView() {
    const expEl = $("sysv-exposure");
    const cardsEl = $("sysv-cards");
    const feedsEl = $("sysv-feeds");
    const errEl = $("sysv-errors");
    if (!expEl || !cardsEl) return;
    const agg = S.systemsAgg;
    if (S.systemsError && !agg) {
      expEl.innerHTML = `<div class="banner danger">Không tải được /api/systems: ${esc(S.systemsError)}</div>`;
      cardsEl.innerHTML = `<div class="empty-state">Lỗi tải dữ liệu hệ thống.</div>`;
      return;
    }
    if (!agg) return;
    const e = agg.exposure || {};
    const p = e.paper || {}, r = e.real || {}, comb = e.combined || {};
    const cur = (S.state && S.state.account && S.state.account.currency) || "USD";
    const accounts = (e.accounts || []).map((a) => `<div>${esc(a.source)} · ${esc(a.login || "?")}@${esc(a.server || "?")} · ${esc(a.currency || "")} balance ${money(a.balance, "").trim()} · equity ${money(a.equity, "").trim()}</div>`).join("");
    const bySym = (e.by_symbol || []).length
      ? `<table class="exposure-table"><thead><tr><th>Symbol</th><th>PAPER</th><th>PAPER vol</th><th>PAPER PnL</th><th>REAL</th><th>REAL vol</th><th>REAL PnL</th></tr></thead><tbody>${(e.by_symbol || []).map((s) => `<tr><td>${esc(s.symbol)}</td><td>${s.paper_positions}</td><td>${Number(s.paper_volume || 0).toFixed(2)}</td><td class="${pnlClass(s.paper_pnl)}">${signedStr(s.paper_pnl, 2)}</td><td>${s.real_positions}</td><td>${Number(s.real_volume || 0).toFixed(2)}</td><td class="${pnlClass(s.real_pnl)}">${signedStr(s.real_pnl, 2)}</td></tr>`).join("")}</tbody></table>`
      : `<div class="muted small" style="margin-top:6px">Không có vị thế mở (PAPER hoặc thật).</div>`;
    expEl.innerHTML = `
      <div class="exposure-card">
        <h4><span class="sys-dot ok"></span>PAPER (mô phỏng)</h4>
        <div class="exposure-big">${p.positions_count || 0} <span class="small muted">vị thế</span> · ${Number(p.volume || 0).toFixed(2)} lot</div>
        <div class="exposure-sub"><span>Floating <b class="${pnlClass(p.floating_pnl)}">${signedStr(p.floating_pnl, 2)}</b></span><span>Balance <b>${money(p.balance, cur)}</b></span><span>Equity <b>${money(p.equity, cur)}</b></span><span>Realized <b class="${pnlClass(p.realized_pnl)}">${signedStr(p.realized_pnl, 2)}</b></span></div>
      </div>
      <div class="exposure-card">
        <h4><span class="sys-dot ${r.positions_count ? "warn" : "ok"}"></span>THẬT (MT5 / gold daemon · read-only)</h4>
        <div class="exposure-big">${r.positions_count || 0} <span class="small muted">vị thế</span> · ${Number(r.volume || 0).toFixed(2)} lot</div>
        <div class="exposure-sub"><span>Floating <b class="${pnlClass(r.floating_pnl)}">${signedStr(r.floating_pnl, 2)}</b></span><span>Nguồn <b>${esc(r.source || "—")}</b></span></div>
        ${accounts ? `<div class="exposure-sub" style="display:block;line-height:1.6">${accounts}</div>` : ""}
      </div>
      <div class="exposure-card">
        <h4><span class="sys-dot ok"></span>TỔNG HỢP EXPOSURE</h4>
        <div class="exposure-big">${comb.positions_count || 0} <span class="small muted">vị thế</span> · ${Number(comb.volume || 0).toFixed(2)} lot</div>
        <div class="exposure-sub"><span>PAPER <b>${comb.paper_positions_count || 0}</b></span><span>THẬT <b>${comb.real_positions_count || 0}</b></span><span>Floating tổng <b class="${pnlClass(comb.floating_pnl)}">${signedStr(comb.floating_pnl, 2)}</b></span></div>
        ${bySym}
      </div>`;
    const cards = agg.cards || [];
    const html = cards.map(sysvCardHtml).join("");
    if (cardsEl.dataset.html !== html) { cardsEl.innerHTML = html; cardsEl.dataset.html = html; }
    const okN = cards.filter((c) => c.status === "ok").length;
    const cnt = $("sysv-count");
    if (cnt) cnt.textContent = `${okN}/${cards.length} hệ thống OK · read-only`;
    const timeEl = $("sysv-time");
    if (timeEl) timeEl.textContent = `cập nhật ${fmtTime(agg.generated_at || agg.collected_at, true)}`;
    if (errEl) {
      const errs = agg.errors || [];
      const warns = agg.warnings || [];
      errEl.innerHTML = errs.map((x) => `<div class="banner danger">⛔ ${esc(x)}</div>`).join("") + warns.slice(0, 6).map((x) => `<div class="banner warn">⚠ ${esc(x)}</div>`).join("");
    }
    if (feedsEl) {
      const feeds = agg.feeds || {};
      const cf = feeds.council_feed || {};
      const mem = feeds.memory || {};
      const cfRows = (cf.latest || []).map((r) => `<div class="feed-line"><span class="ft">${esc(fmtTime(r.ts, true))}</span><span class="fx"><b>${esc(r.symbol || "")}</b> · ${esc(r.judge_decision || "—")} ${esc(r.side || "")} · ${esc(shortModel(r.model_used))}${r.confidence !== null && r.confidence !== undefined ? " · " + Math.round(Number(r.confidence) * 100) + "%" : ""} · ${esc((r.judge_rationale || "").slice(0, 130))}</span></div>`).join("");
      const memRows = (mem.latest || []).map((m) => `<div class="feed-line"><span class="ft">${esc(fmtTime(m.ts, true))}</span><span class="fx">${esc(m.symbol || "")} ${esc(m.side || "")} · ${esc((m.lesson || "").slice(0, 150))}</span></div>`).join("");
      const fhtml = `<div class="feed-box"><h4>agi_council_feed.jsonl · ${cf.count !== null && cf.count !== undefined ? cf.count : "—"} dòng · mới nhất ${(cf.latest || []).length}</h4>${cfRows || `<div class="feed-line"><span class="fx">Chưa có dữ liệu feed (file thiếu hoặc dca-bot chưa chạy).</span></div>`}</div>
        <div class="feed-box"><h4>agi_memory.jsonl · ${mem.count !== null && mem.count !== undefined ? mem.count : "—"} dòng · mới nhất ${(mem.latest || []).length}</h4>${memRows || `<div class="feed-line"><span class="fx">Chưa có dữ liệu ký ức (file thiếu hoặc dca-bot chưa chạy).</span></div>`}</div>`;
      if (feedsEl.dataset.html !== fhtml) { feedsEl.innerHTML = fhtml; feedsEl.dataset.html = fhtml; }
    }
  }

  async function fetchSystems() {
    if (S.systemsLoading) return;
    S.systemsLoading = true;
    S.lastSystemsFetch = Date.now();
    try {
      const res = await api("/api/systems");
      S.systemsAgg = res;
      S.systemsError = null;
    } catch (err) {
      S.systemsError = err.message || "lỗi tải systems";
    } finally {
      S.systemsLoading = false;
      renderSystemsView();
    }
  }

  // ------------------------------------------------------------- journal view
  function perfCard(label, value, sub, cls) {
    return `<div class="perf-card"><div class="pk">${esc(label)}</div><div class="pv ${cls || ""}">${value}</div>${sub ? `<div class="ps">${esc(sub)}</div>` : ""}</div>`;
  }

  function drawJournalEquity(curve, initial, currency) {
    const canvas = $("journal-equity-canvas");
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const W = Math.max(240, rect.width), H = Math.max(120, rect.height || 190);
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr);
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const pts = (curve || []).map((p) => ({ t: p.t, v: num(p.equity) })).filter((p) => p.v !== null);
    if (pts.length === 1) pts.push({ t: pts[0].t + 60, v: pts[0].v });
    if (pts.length < 2) {
      ctx.fillStyle = "#64748b"; ctx.font = `11px ${MONO}`; ctx.fillText("Chưa có đường vốn", 10, H / 2); return;
    }
    const padL = 56, padR = 12, padT = 12, padB = 22;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    let lo = Math.min(...pts.map((p) => p.v)), hi = Math.max(...pts.map((p) => p.v));
    if (initial && initial > 0) { lo = Math.min(lo, initial); hi = Math.max(hi, initial); }
    if (hi - lo < 0.01) { hi += 1; lo -= 1; }
    const pad = (hi - lo) * 0.12; hi += pad; lo -= pad;
    const xOf = (i) => padL + (i / (pts.length - 1)) * plotW;
    const yOf = (v) => padT + ((hi - v) / (hi - lo)) * plotH;
    // grid + y labels
    ctx.font = `9.5px ${MONO}`; ctx.textBaseline = "middle";
    for (let g = 0; g <= 3; g++) {
      const val = lo + (hi - lo) * (g / 3);
      const y = Math.round(yOf(val)) + 0.5;
      ctx.strokeStyle = "rgba(148,163,184,0.10)"; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.fillStyle = "#7f90a8"; ctx.textAlign = "right";
      ctx.fillText(val.toFixed(2), padL - 6, y);
    }
    // baseline initial
    if (initial && initial > lo && initial < hi) {
      const y = yOf(initial);
      ctx.strokeStyle = "rgba(148,163,184,0.3)"; ctx.setLineDash([4, 3]);
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke(); ctx.setLineDash([]);
    }
    // drawdown shading: fill between running peak and equity
    let peak = pts[0].v;
    const peaks = pts.map((p) => { if (p.v > peak) peak = p.v; return peak; });
    ctx.beginPath();
    pts.forEach((p, i) => { if (i === 0) ctx.moveTo(xOf(i), yOf(peaks[i])); else ctx.lineTo(xOf(i), yOf(peaks[i])); });
    for (let i = pts.length - 1; i >= 0; i--) ctx.lineTo(xOf(i), yOf(pts[i].v));
    ctx.closePath();
    ctx.fillStyle = "rgba(244,63,94,0.10)";
    ctx.fill();
    // equity area
    const first = pts[0].v, last = pts[pts.length - 1].v;
    const col = last >= first ? "#34d399" : "#fb7185";
    const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
    grad.addColorStop(0, last >= first ? "rgba(52,211,153,0.30)" : "rgba(251,113,133,0.30)");
    grad.addColorStop(1, "rgba(15,23,42,0)");
    ctx.beginPath(); ctx.moveTo(xOf(0), padT + plotH);
    pts.forEach((p, i) => ctx.lineTo(xOf(i), yOf(p.v)));
    ctx.lineTo(xOf(pts.length - 1), padT + plotH); ctx.closePath();
    ctx.fillStyle = grad; ctx.fill();
    ctx.beginPath();
    pts.forEach((p, i) => { if (i === 0) ctx.moveTo(xOf(i), yOf(p.v)); else ctx.lineTo(xOf(i), yOf(p.v)); });
    ctx.strokeStyle = col; ctx.lineWidth = 1.9; ctx.stroke();
    ctx.fillStyle = col;
    ctx.beginPath(); ctx.arc(xOf(pts.length - 1), yOf(last), 3.2, 0, Math.PI * 2); ctx.fill();
    // x labels
    ctx.fillStyle = "#65758d"; ctx.font = `9.5px ${MONO}`; ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
    ctx.fillText(fmtTime(new Date(pts[0].t * 1000).toISOString(), true), padL, H - 5);
    ctx.textAlign = "right";
    ctx.fillText(fmtTime(new Date(pts[pts.length - 1].t * 1000).toISOString(), true), W - padR, H - 5);
    const statsEl = $("journal-equity-stats");
    if (statsEl) statsEl.textContent = `${pts.length} điểm · ${money(first, currency)} → ${money(last, currency)}`;
  }

  function renderJournalView() {
    const d = S.journalData || {};
    const perf = d.performance || (S.state && S.state.performance) || {};
    const cur = (S.state && S.state.account && S.state.account.currency) || "USD";
    const perfEl = $("perf-cards");
    if (perfEl) {
      const streak = num(perf.streak, 0) || 0;
      perfEl.innerHTML = [
        perfCard("QUYẾT ĐỊNH", perf.decisions !== undefined ? perf.decisions : "—", "tổng lịch sử hội đồng"),
        perfCard("LỆNH PAPER ĐÓNG", perf.paper_trades !== undefined ? perf.paper_trades : "—", `${perf.wins || 0} thắng · ${perf.losses || 0} thua · ${perf.be || 0} hoà`),
        perfCard("WINRATE", perf.winrate !== undefined ? Math.round((num(perf.winrate, 0) || 0) * 100) + "%" : "—", "WIN / (WIN+LOSS)"),
        perfCard("TỔNG PNL", signedStr(perf.total_pnl || 0, 2), `${signedStr(perf.total_pnl_r || 0, 2)}R`, pnlClass(perf.total_pnl)),
        perfCard("AVG R", signedStr(perf.avg_r || 0, 2) + "R", `thắng lớn nhất ${signedStr(perf.largest_win || 0, 2)}`),
        perfCard("PROFIT FACTOR", esc(perf.profit_factor_label || (perf.profit_factor === null ? "∞" : (perf.profit_factor !== undefined ? Number(perf.profit_factor).toFixed(2) : "—"))), `gross +${signedStr(perf.gross_profit || 0, 2)} / -${(num(perf.gross_loss, 0) || 0).toFixed(2)}`),
        perfCard("MAX DRAWDOWN", `${(num(perf.max_drawdown_pct, 0) || 0).toFixed(2)}%`, `-${money(perf.max_drawdown_abs || 0, cur).replace("-", "")}`),
        perfCard("CHUỖI HIỆN TẠI", streak > 0 ? `+${streak} thắng` : (streak < 0 ? `${streak} thua` : "0"), `tốt nhất +${perf.best_win_streak || 0} · xấu nhất ${perf.worst_loss_streak || 0}`),
      ].join("");
    }
    const curve = (S.state && S.state.equity_curve) || [];
    const init = (S.state && S.state.account && S.state.account.initial_balance) || 0;
    drawJournalEquity(curve, init, cur);
    const symEl = $("perf-symbols");
    if (symEl) {
      const rows = perf.per_symbol || [];
      symEl.innerHTML = rows.length ? `<table class="data-table"><thead><tr><th>Symbol</th><th class="num">Lệnh</th><th class="num">WR</th><th class="num">PnL</th><th class="num">R</th><th class="num">Avg R</th><th class="num">PF</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(r.symbol)}</td><td class="num">${r.trades}</td><td class="num">${Math.round((num(r.winrate, 0) || 0) * 100)}%</td><td class="num ${pnlClass(r.total_pnl)}">${signedStr(r.total_pnl, 2)}</td><td class="num ${pnlClass(r.total_pnl_r)}">${signedStr(r.total_pnl_r, 2)}</td><td class="num">${signedStr(r.avg_r, 2)}</td><td class="num">${esc(r.profit_factor_label || "—")}</td></tr>`).join("")}</tbody></table>` : `<div class="empty-state">Chưa có lệnh PAPER đóng — chưa có thống kê theo symbol.</div>`;
    }
    // filters reflect state
    const f = S.journalFilters;
    [["jf-symbol", "symbol"], ["jf-action", "action"], ["jf-outcome", "outcome"]].forEach(([id, key]) => {
      const el = $(id);
      if (el && el !== document.activeElement) el.value = f[key] || "";
    });
    const qEl = $("jf-q");
    if (qEl && qEl !== document.activeElement) qEl.value = f.q || "";
    const lEl = $("jf-limit");
    if (lEl && lEl !== document.activeElement) lEl.value = String(f.limit || 20);
    const csvBtn = $("journal-csv-btn");
    if (csvBtn) {
      const qp = new URLSearchParams();
      if (f.symbol) qp.set("symbol", f.symbol);
      if (f.action) qp.set("action", f.action);
      if (f.outcome) qp.set("outcome", f.outcome);
      if (f.q) qp.set("q", f.q);
      const qs = qp.toString();
      csvBtn.setAttribute("href", "/api/journal.csv" + (qs ? "?" + qs : ""));
    }
    const tableEl = $("journal-table");
    if (tableEl) {
      if (S.journalError && !d.decisions) {
        tableEl.innerHTML = `<div class="banner danger">Không tải được nhật ký: ${esc(S.journalError)}</div>`;
      } else if (S.journalLoading && !d.decisions) {
        tableEl.innerHTML = `<div class="skeleton-row"></div><div class="skeleton-row"></div>`;
      } else {
        const rows = d.decisions || [];
        const digits = (S.state && S.state.market && S.state.market.digits !== undefined) ? S.state.market.digits : 2;
        const body = rows.map((x) => {
          const oc = x.outcome || null;
          const risk = x.risk || {};
          const did = x.id || "";
          const open = !!S.expandedJournal[did];
          const oTxt = oc ? `<span class="outcome-pill ${esc(oc.outcome || "BE")}">${esc(oc.outcome || "BE")}</span> ${signedStr(oc.pnl_r, 2)}R · ${signedStr(oc.pnl, 2)}` : `<span class="src-tag">chưa đóng</span>`;
          return `<tr>
            <td>${esc(fmtTime(x.ts || x.created_at, true))}</td>
            <td><span class="side-pill ${esc(x.action || "WAIT")}">${esc(x.action || "WAIT")}</span>${risk.veto ? ' <span class="veto-chip">VETO</span>' : ""}</td>
            <td>${esc(x.symbol || "")} <span class="src-tag">${esc(x.timeframe || "")}</span></td>
            <td class="num">${x.confidence !== null && x.confidence !== undefined ? Math.round(Number(x.confidence) * 100) + "%" : "—"}</td>
            <td class="txt">${esc(x.regime || "—")}</td>
            <td class="txt">${esc(shortModel(x.model_used || (x.fcc && x.fcc.model_used) || "—"))}</td>
            <td class="txt">${oTxt}</td>
            <td class="txt">${esc(String(x.summary_vi || x.rationale || "").slice(0, 110))}</td>
            <td><button class="btn btn-sm btn-ghost" data-action="toggle-journal-decision" data-id="${esc(did)}">${open ? "▾ Ẩn" : "▸ Chi tiết"}</button></td>
          </tr>${open ? `<tr class="dec-expand-row"><td colspan="9">${decisionDetailHtml(x)}</td></tr>` : ""}`;
        }).join("");
        tableEl.innerHTML = `<table class="data-table"><thead><tr><th>Thời gian</th><th>Hành động</th><th>Symbol</th><th class="num">Tin cậy</th><th>Regime</th><th>Model</th><th>Kết quả</th><th>Lý do</th><th></th></tr></thead><tbody>${body || `<tr class="empty-row"><td colspan="9">Không có quyết định khớp bộ lọc. Hãy chạy hội đồng hoặc xoá lọc.</td></tr>`}</tbody></table>`;
      }
    }
    const cnt = $("journal-count");
    if (cnt) cnt.textContent = `${d.total !== undefined ? d.total : (d.decisions || []).length} quyết định · trang ${d.page || 1}/${d.pages || 1} · ${S.state ? S.state.errors && S.state.errors.length ? "" : "" : ""}`;
    const pager = $("journal-pager");
    if (pager) {
      const page = d.page || 1, pages = d.pages || 1, total = d.total || 0, limit = d.limit || 20;
      const from = total ? (page - 1) * limit + 1 : 0, to = Math.min(total, page * limit);
      pager.innerHTML = `<span>Hiển thị ${from}–${to} / ${total} · ${limit}/trang</span>
        <div class="pager-btns">
          <button class="btn btn-sm btn-ghost" data-action="journal-page" data-page="${Math.max(1, page - 1)}" ${page <= 1 ? "disabled" : ""}>‹ Trước</button>
          <span>Trang ${page}/${pages}</span>
          <button class="btn btn-sm btn-ghost" data-action="journal-page" data-page="${Math.min(pages, page + 1)}" ${page >= pages ? "disabled" : ""}>Sau ›</button>
        </div>`;
    }
    const lessonsEl = $("journal-lessons");
    if (lessonsEl) {
      const items = [];
      for (const mo of (d.memory_lessons || []).slice(0, 12)) {
        items.push({ tag: "PAPER outcome", outcome: mo.outcome, symbol: mo.symbol, side: mo.side, ts: mo.ts, text: mo.lesson || "", pnl_r: mo.pnl_r });
      }
      for (const dl of (d.lessons || []).slice(0, 12)) {
        const pnl = num(dl.pnl_usc, 0) || 0;
        items.push({ tag: "dca-bot", outcome: pnl > 0 ? "WIN" : (pnl < 0 ? "LOSS" : "BE"), symbol: dl.symbol, side: dl.side, ts: dl.ts, text: dl.lesson || dl.root_cause || "", pnl_r: null });
      }
      lessonsEl.innerHTML = items.length ? items.map((it) => `<div class="lesson-card">
        <div class="lh"><span class="outcome-pill ${esc(it.outcome || "BE")}">${esc(it.outcome || "BE")}</span><span class="src-tag">${esc(it.tag)}</span><span>${esc(it.symbol || "")} ${esc(it.side || "")}</span>${it.pnl_r !== null && it.pnl_r !== undefined ? `<span>${signedStr(it.pnl_r, 2)}R</span>` : ""}<span class="src-tag">${esc(fmtTime(it.ts, true))}</span></div>
        <div class="lt">${esc(it.text || "—")}</div></div>`).join("") : `<div class="empty-state">Chưa có bài học. Đóng lệnh PAPER hoặc chạy hội đồng để tích luỹ ký ức.</div>`;
    }
  }

  async function fetchJournal() {
    if (S.journalLoading) return;
    S.journalLoading = true;
    S.lastJournalFetch = Date.now();
    const f = S.journalFilters;
    const qp = new URLSearchParams();
    if (f.symbol) qp.set("symbol", f.symbol);
    if (f.action) qp.set("action", f.action);
    if (f.outcome) qp.set("outcome", f.outcome);
    if (f.q) qp.set("q", f.q);
    qp.set("page", String(f.page || 1));
    qp.set("limit", String(f.limit || 20));
    try {
      const res = await api("/api/journal?" + qp.toString());
      S.journalData = res;
      S.journalError = null;
      if (res.page) S.journalFilters.page = res.page;
    } catch (err) {
      S.journalError = err.message || "lỗi tải nhật ký";
    } finally {
      S.journalLoading = false;
      renderJournalView();
    }
  }

  function setView(view) {
    const views = ["dashboard", "systems", "journal", "evolution"];
    if (views.indexOf(view) < 0) view = "dashboard";
    S.view = view;
    views.forEach((v) => { const el = $("view-" + v); if (el) el.classList.toggle("hidden", v !== view); });
    document.querySelectorAll('[data-action="set-view"]').forEach((b) => b.classList.toggle("active", b.getAttribute("data-view") === view));
    try { if (window.history && window.history.replaceState) window.history.replaceState(null, "", "#/" + view); } catch (e) { /* ignore */ }
    if (view === "systems") { renderSystemsView(); fetchSystems(); }
    if (view === "journal") { renderJournalView(); fetchJournal(); }
    if (view === "evolution") { renderEvolutionView(); fetchEvolution(); fetchLiveAuto(); }
    if (view === "dashboard") { scheduleChartDraw(); }
  }

  // ------------------------------------------------- phase 4: evolution + live auto
  async function fetchEvolution() {
    if (S.evoLoading) return;
    S.evoLoading = true;
    S.lastEvoFetch = Date.now();
    try {
      S.evolution = await api("/api/evolution");
      S.evoError = null;
    } catch (err) {
      S.evoError = err.message || "lỗi tải tiến hóa";
    } finally {
      S.evoLoading = false;
      renderEvolutionView();
    }
  }

  async function fetchLiveAuto() {
    S.lastLiveAutoFetch = Date.now();
    try {
      S.liveAuto = await api("/api/live/auto");
    } catch (err) {
      S.liveAuto = { ok: false, error: err.message || "lỗi tải LIVE AUTO" };
    }
    renderEvolutionView();
  }

  function evoGenomeCards(d) {
    const g = (d && d.active_genome) || {};
    const bounds = (d && d.bounds) || {};
    const keys = Object.keys(g);
    if (!keys.length) return `<div class="empty-state">Chưa có genome.</div>`;
    return keys.map((k) => {
      const b = bounds[k] || [];
      const cur = num(g[k]);
      let pct = 50;
      if (cur !== null && b.length === 2 && b[1] > b[0]) pct = clamp(((cur - b[0]) / (b[1] - b[0])) * 100, 0, 100);
      return `<div class="evo-gene">
        <div class="evo-gene-top"><span class="evo-gene-name">${esc(k)}</span><span class="evo-gene-val">${cur === null ? "—" : esc(cur)}</span></div>
        <div class="evo-gene-bar"><i style="width:${pct.toFixed(0)}%"></i></div>
        <div class="evo-gene-range muted small"><span>${esc(b[0] ?? "—")}</span><span>${esc(b[1] ?? "—")}</span></div>
      </div>`;
    }).join("");
  }

  function evoBucketTable(obj) {
    const keys = Object.keys(obj || {});
    if (!keys.length) return `<div class="empty-state">Chưa có dữ liệu.</div>`;
    const rows = keys.map((k) => {
      const b = obj[k] || {};
      return `<tr><td>${esc(k)}</td><td>${esc(String(b.n ?? 0))}</td><td>${b.winrate !== undefined ? (Math.round(Number(b.winrate) * 1000) / 10) + "%" : "—"}</td><td>${b.expectancy_r !== undefined ? signedStr(b.expectancy_r, 2) + "R" : "—"}</td><td>${b.total_r !== undefined ? signedStr(b.total_r, 2) + "R" : "—"}</td></tr>`;
    }).join("");
    return `<table class="data-table"><thead><tr><th>Nhóm</th><th>N</th><th>Winrate</th><th>Expectancy</th><th>Tổng R</th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  function renderLiveAutoDashboard() {
    const st = S.state;
    if (!st) return;
    const la = st.live_auto || S.liveAuto || {};
    const badge = $("live-auto-badge");
    const headline = $("live-auto-headline");
    const armBtn = $("btn-live-auto-arm");
    const disarmBtn = $("btn-live-auto-disarm");
    const resetBtn = $("btn-live-auto-reset-circuit");
    const body = $("live-auto-body");
    if (!body) return;
    const enabled = !!la.enabled;
    const armed = !!la.armed;
    const cb = la.circuit_breaker || {};
    const circuit = !!cb.open;
    const perf = la.performance || {};
    const gates = la.risk_gates || {};
    let badgeText = "ĐANG TẮT ĐỂ AN TOÀN";
    let badgeCls = "badge sm ok";
    if (circuit) { badgeText = "KHÓA CIRCUIT BREAKER"; badgeCls = "badge sm bad"; }
    else if (enabled && armed) { badgeText = `ĐÃ ARM (hết hạn ${fmtTime(la.expires_at_iso, true)})`; badgeCls = "badge sm warn"; }
    else if (enabled) { badgeText = "TẮT"; badgeCls = "badge sm"; }
    if (badge) { badge.textContent = badgeText; badge.className = badgeCls; }
    if (headline) {
      headline.textContent = `chế độ ${la.mode || st.mode || "—"} · magic ${la.magic ?? "—"} · TTL ${la.ttl_sec ?? "—"}s` +
        (la.armed ? ` · còn ${ageStr(la.remaining_sec)}` : (la.arm_blocked_reason && enabled ? ` · ${la.arm_blocked_reason}` : "")) +
        (la.can_trade === false && la.trade_block_reason ? ` · không thể giao dịch: ${la.trade_block_reason}` : "");
    }
    const canArm = !!la.can_arm;
    if (armBtn) {
      armBtn.disabled = !canArm;
      armBtn.title = canArm ? "Arm LIVE AUTO (2 xác nhận + gõ XAC NHAN LIVE)" : (la.arm_blocked_reason || "đang tắt để an toàn");
    }
    if (disarmBtn) { disarmBtn.classList.toggle("hidden", !la.armed); disarmBtn.disabled = !la.armed; }
    if (resetBtn) { resetBtn.classList.toggle("hidden", !circuit); }
    const gateRows = [
      ["Whitelist", (gates.symbol_whitelist || []).join(", ") || "—"],
      ["Rủi ro/lệnh", gates.max_risk_pct !== undefined ? `${gates.max_risk_pct}% (hard cap ${gates.hard_max_risk_pct ?? 1}%)` : "—"],
      ["Dừng lỗ ngày", gates.daily_loss_stop_pct !== undefined ? gates.daily_loss_stop_pct + "%" : "—"],
      ["Max vị thế", gates.max_positions !== undefined ? `${gates.max_positions} (${gates.max_positions_per_symbol || 1}/symbol)` : "—"],
      ["Spread tối đa", gates.max_spread_points !== undefined ? gates.max_spread_points + " pts" : "—"],
      ["KL tối đa", gates.max_volume !== undefined ? gates.max_volume + " lot" : "—"],
      ["Lệnh/ngày", gates.max_daily_trades ?? "—"],
      ["Chuỗi thua tối đa", gates.max_consecutive_losses ?? "—"],
      ["Magic", gates.magic ?? la.magic ?? "—"],
    ].map(([k, v]) => `<div class="lgate"><span>${esc(k)}</span><b>${esc(String(v))}</b></div>`).join("");
    const ps = st.paper_stats || {};
    const paperCard = `<div class="evo-gene"><div class="evo-gene-top"><span class="evo-gene-name">PAPER</span><span class="evo-gene-val">${esc(String(ps.total_closed ?? ((ps.wins || 0) + (ps.losses || 0))))} lệnh</span></div>
      <div class="evo-sub small">Winrate <b>${ps.winrate !== undefined ? (Math.round(Number(ps.winrate) * 1000) / 10) + "%" : "—"}</b> · W/L ${esc(String(ps.wins ?? 0))}/${esc(String(ps.losses ?? 0))}</div>
      <div class="evo-sub small">PnL <b>${signedStr(ps.total_pnl || 0, 2)}</b> · Tổng R <b>${signedStr(ps.total_pnl_r || 0, 2)}R</b> · Streak ${esc(String(ps.streak ?? 0))}</div>
      <div class="evo-sub small muted">Hôm nay: ${esc(String(ps.trades_today ?? 0))} lệnh</div></div>`;
    const liveCard = `<div class="evo-gene"><div class="evo-gene-top"><span class="evo-gene-name">LIVE (magic ${esc(String(la.magic ?? "—"))})</span><span class="evo-gene-val">${esc(String(perf.closed ?? perf.trades ?? 0))} lệnh</span></div>
      <div class="evo-sub small">Winrate <b>${perf.winrate !== undefined ? (Math.round(Number(perf.winrate) * 1000) / 10) + "%" : "—"}</b> · W/L ${esc(String(perf.wins ?? 0))}/${esc(String(perf.losses ?? 0))}</div>
      <div class="evo-sub small">PnL <b>${signedStr(perf.total_pnl || 0, 2)}</b> · Tổng R <b>${signedStr(perf.total_pnl_r ?? perf.total_r ?? 0, 2)}R</b> · Expectancy <b>${signedStr(perf.expectancy_r || 0, 2)}R</b></div>
      <div class="evo-sub small muted">Hôm nay: ${esc(String(perf.today_trades ?? (perf.today && perf.today.trades) ?? 0))} lệnh · PnL ${signedStr(perf.today_pnl ?? (perf.today && perf.today.pnl) ?? 0, 2)} · Open ${esc(String(perf.open ?? 0))} · Chuỗi thua ${esc(String(perf.consecutive_losses ?? 0))}</div></div>`;
    const audit = la.audit_tail || [];
    const auditHtml = audit.length
      ? audit.slice(0, 6).map((e) => `<div class="audit-row"><span class="ft">${esc(fmtTime(e.ts))}</span><span class="fx"><b>${esc(e.event || "")}</b>${e.data && e.data.reason ? " · " + esc(String(e.data.reason).slice(0, 110)) : ""}${e.data && e.data.symbol ? " · " + esc(e.data.symbol) : ""}</span></div>`).join("")
      : `<div class="muted small">Chưa có bản ghi LIVE AUTO.</div>`;
    const staleData = !!(la.stale_data || la.market_stale || la.trade_block_reason === "stale_data");
    const staleNotice = staleData
      ? `<div class="live-notice warn">⏸ <b>DỮ LIỆU ĐÔNG CỨNG — stale_data</b>: nến đóng gần nhất ${esc(la.last_bar_time_iso ? fmtTime(la.last_bar_time_iso, true) : (la.last_bar_time || "—"))} (${esc(ageStr(la.stale_sec))} trước, giới hạn ${esc(String(la.stale_bars ?? 10))} bars). LIVE AUTO <b>không thể giao dịch</b> (lý do <code>stale_data</code>); arm vẫn giữ nguyên${la.armed ? "" : " (chưa arm)"}.</div>`
      : "";
    let html = "";
    if (!enabled) {
      html = staleNotice + `<div class="live-notice ok">🛡 <b>LIVE AUTO đang tắt để an toàn</b> — ${esc(la.arm_blocked_reason || "live_execution_enabled=false")} Không có lệnh thật nào được gửi. Bật <code>safety.live_execution_enabled</code> trong <code>config.json</code> hoặc env <code>TRADING_WEB_LIVE_EXECUTION_ENABLED=1</code> nếu thực sự muốn giao dịch thật (xem README).</div>
        <div class="live-gates">${gateRows}</div>
        <div class="panel-subhead" style="padding-left:0">HIỆU SUẤT PAPER vs LIVE</div>
        <div class="evo-genome">${paperCard}${liveCard}</div>`;
    } else if (circuit) {
      html = staleNotice + `<div class="live-notice err">⛔ <b>KHÓA CIRCUIT BREAKER</b> — lý do <b>${esc(String(cb.reason || "—"))}</b> (ngày ${esc(String(cb.date || "—"))}). Hệ thống đã tự disarm và khoá LIVE AUTO hết ngày; tự mở khoá vào ngày mai hoặc bấm <b>MỞ KHOÁ CIRCUIT</b> sau khi xử lý xong.</div>
        <div class="live-gates">${gateRows}</div>
        <div class="panel-subhead" style="padding-left:0">HIỆU SUẤT PAPER vs LIVE</div>
        <div class="evo-genome">${paperCard}${liveCard}</div>
        <div class="audit-box"><div class="muted small" style="margin-bottom:4px">AUDIT LIVE AUTO GẦN NHẤT (live_audit.jsonl)</div>${auditHtml}</div>`;
    } else if (!armed) {
      html = staleNotice + `<div class="live-notice warn">⚠ <b>LIVE AUTO đang TẮT (chưa arm)</b> — cần: (1) chuyển chế độ <b>LIVE</b> (xác nhận 2 lớp), (2) bấm <b>ARM LIVE AUTO</b>, (3) tích 2 xác nhận rủi ro + gõ đúng <span class="phrase">${esc(la.confirm_phrase_required || "XAC NHAN LIVE")}</span>. Khi đủ điều kiện (mode LIVE + arm + auto_cycle bật), vòng lặp AUTO sẽ tự gửi lệnh THẬT qua risk gate, chỉ quản lý vị thế magic <b>${esc(String(la.magic ?? "—"))}</b>.</div>
        <div class="live-gates">${gateRows}</div>
        <div class="panel-subhead" style="padding-left:0">HIỆU SUẤT PAPER vs LIVE</div>
        <div class="evo-genome">${paperCard}${liveCard}</div>
        <div class="audit-box"><div class="muted small" style="margin-bottom:4px">AUDIT LIVE AUTO GẦN NHẤT (live_audit.jsonl)</div>${auditHtml}</div>`;
    } else {
      html = staleNotice + `<div class="live-notice warn">🔥 <b>LIVE AUTO ĐANG ARM</b> — tự gửi lệnh THẬT khi vòng lặp AUTO chạy, tới <b>${esc(la.expires_at_iso || "—")}</b> (còn ${esc(ageStr(la.remaining_sec))}) · bởi ${esc(la.armed_by || "—")}${la.active ? "" : " · CHƯA ACTIVE (cần chế độ LIVE)"}.</div>
        <div class="live-gates">${gateRows}</div>
        <div class="panel-subhead" style="padding-left:0">HIỆU SUẤT PAPER vs LIVE</div>
        <div class="evo-genome">${paperCard}${liveCard}</div>
        <div class="audit-box"><div class="muted small" style="margin-bottom:4px">AUDIT LIVE AUTO GẦN NHẤT (live_audit.jsonl)</div>${auditHtml}</div>`;
    }
    if (body.dataset.html !== html) { body.innerHTML = html; body.dataset.html = html; }
  }

  function openLiveAutoModal() {
    const la = (S.state && S.state.live_auto) || S.liveAuto || {};
    if (!la.enabled) { toast("LIVE EXECUTION đang tắt để an toàn — không thể arm LIVE AUTO.", "warn"); return; }
    if (S.mode !== "LIVE") { toast("Cần chuyển sang chế độ LIVE (xác nhận 2 lớp) trước khi arm LIVE AUTO.", "warn"); return; }
    if (la.circuit_breaker && la.circuit_breaker.open) { toast("LIVE AUTO đang bị KHÓA CIRCUIT BREAKER — mở khoá trước.", "warn"); return; }
    const phrase = la.confirm_phrase_required || (S.state && S.state.safety && S.state.safety.live_execution_confirm_phrase) || "XAC NHAN LIVE";
    S.modalMode = "live-auto";
    showModal(`
      <h3>🔥 Arm LIVE AUTO — tự động giao dịch THẬT</h3>
      <div class="modal-warn">Đây là <b>giao dịch tiền thật KHÔNG GIÁM SÁT</b>: vòng lặp AUTO sẽ tự mở/đóng lệnh MT5 theo verdict hội đồng khi đang ở chế độ LIVE, chỉ với magic <b>${esc(String(la.magic ?? "—"))}</b>, qua risk gate deterministic + circuit breaker + audit.</div>
      <ul class="modal-list">
        <li>Chỉ arm bền tới ${esc(String(la.ttl_sec ?? "—"))}s; hết hạn tự disarm; restart server vẫn giữ arm tới khi hết hạn.</li>
        <li>Circuit breaker tự khoá hết ngày khi chạm dừng lỗ ngày / chuỗi thua tối đa / quá nhiều lỗi; FCC offline → không gửi lệnh.</li>
        <li>Không có gì đảm bảo lợi nhuận — bạn tự chịu trách nhiệm toàn bộ.</li>
      </ul>
      <label class="check-line"><input type="checkbox" id="la-modal-ack1"><span><b>Xác nhận 1 — rủi ro:</b> tôi hiểu rủi ro mất tiền thật và đồng ý tự chịu trách nhiệm.</span></label>
      <label class="check-line" style="margin-top:6px"><input type="checkbox" id="la-modal-ack2"><span><b>Xác nhận 2 — LIVE AUTO:</b> tôi đồng ý để hệ thống tự gửi lệnh THẬT không giám sát.</span></label>
      <label class="modal-label" for="la-modal-phrase" style="margin-top:10px">Nhập chính xác cụm từ <code>${esc(phrase)}</code></label>
      <input type="text" class="modal-input" id="la-modal-phrase" placeholder="${esc(phrase)}" autocomplete="off" spellcheck="false">
      <div class="modal-err hidden" id="la-modal-err"></div>
      <div class="modal-actions">
        <button class="btn btn-ghost" data-action="close-modal">Hủy</button>
        <button class="btn btn-danger" id="la-modal-confirm" disabled data-action="live-auto-modal-arm">ARM LIVE AUTO</button>
      </div>`);
    updateLiveAutoModalState();
  }

  function updateLiveAutoModalState() {
    const la = (S.state && S.state.live_auto) || S.liveAuto || {};
    const phrase = String(la.confirm_phrase_required || (S.state && S.state.safety && S.state.safety.live_execution_confirm_phrase) || "XAC NHAN LIVE").trim().toUpperCase();
    const a1 = $("la-modal-ack1"), a2 = $("la-modal-ack2"), inp = $("la-modal-phrase"), btn = $("la-modal-confirm");
    if (!a1 || !a2 || !inp || !btn) return;
    btn.disabled = !(a1.checked && a2.checked && inp.value.trim().toUpperCase() === phrase);
  }

  async function confirmLiveAutoModal() {
    const inp = $("la-modal-phrase");
    const phrase = inp ? inp.value.trim() : "";
    const errEl = $("la-modal-err");
    try {
      const res = await api("/api/live/auto/arm", { method: "POST", body: { confirm_auto_risk: true, confirm_live: true, confirm_phrase: phrase } });
      closeModal();
      toast(`LIVE AUTO đã arm tới ${res.expires_at || "—"}`, "warn", 6000);
      S.liveAuto = res.live_auto || null;
      await fetchState();
    } catch (err) {
      if (errEl) { errEl.textContent = err.message || "Xác nhận không hợp lệ"; errEl.classList.remove("hidden"); }
    }
  }

  function renderEvolutionView() {
    const d = S.evolution;
    const la = S.liveAuto;
    const setHtml = (id, html) => { const el = $(id); if (el) el.innerHTML = html; };

    // ---- LIVE AUTO card
    let laHtml = `<div class="skeleton-block"></div>`;
    if (la && la.ok) {
      const cb = la.circuit_breaker || {};
      const perf = la.performance || {};
      const active = !!la.active;
      const armed = !!la.armed;
      const en = !!la.enabled;
      const badge = cb.open ? "KHÓA CIRCUIT BREAKER" : (active ? "ĐANG CHẠY LIVE AUTO" : (armed ? "ĐÃ ARM · CHƯA ACTIVE" : (en ? "BẬT · CHƯA ARM" : "ĐANG TẮT")));
      const cls = cb.open ? "badge sm err" : (active ? "badge sm ok" : (armed ? "badge sm warn" : "badge sm info"));
      const gates = la.risk_gates || {};
      const gateRows = [
        ["Whitelist", (gates.symbol_whitelist || []).join(", ") || "—"],
        ["Rủi ro/lệnh", gates.max_risk_pct !== undefined ? gates.max_risk_pct + "%" : "—"],
        ["Dừng lỗ ngày", gates.daily_loss_stop_pct !== undefined ? gates.daily_loss_stop_pct + "%" : "—"],
        ["Max vị thế", gates.max_positions !== undefined ? String(gates.max_positions) : "—"],
        ["Spread tối đa", gates.max_spread_points !== undefined ? gates.max_spread_points + " pts" : "—"],
        ["KL tối đa", gates.max_volume !== undefined ? gates.max_volume + " lot" : "—"],
        ["Magic", gates.magic !== undefined ? String(gates.magic) : "—"],
      ].map(([k, v]) => `<div class="lgate"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
      const audit = la.audit_tail || [];
      const auditHtml = audit.length
        ? audit.slice(0, 8).map((e) => `<div class="audit-row"><span class="ft">${esc(fmtTime(e.ts))}</span><span class="fx"><b>${esc(e.event || "")}</b>${e.data && e.data.reason ? " · " + esc(String(e.data.reason).slice(0, 100)) : ""}${e.data && e.data.symbol ? " · " + esc(e.data.symbol) : ""}</span></div>`).join("")
        : `<div class="muted small">Chưa có bản ghi LIVE AUTO.</div>`;
      const staleEvoNotice = (la.stale_data || la.trade_block_reason === "stale_data")
        ? `<div class="live-notice warn">⏸ Dữ liệu đông cứng (<code>stale_data</code>) — LIVE AUTO không thể giao dịch; arm vẫn giữ.</div>` : "";
      const laBlockReasons = Array.isArray(la.block_reasons) ? la.block_reasons : [];
      const laBlockReasonsHtml = laBlockReasons.length
        ? `<div class="live-notice warn"><b>LIVE AUTO đang bị chặn — tất cả lý do:</b> ${laBlockReasons.map((r) => `<code>${esc(String(r))}</code>`).join(" · ")}</div>` : "";
      const perfRows = [
        ["Trades LIVE", perf.trades !== undefined ? perf.trades : "—"],
        ["Winrate", perf.winrate !== undefined ? (Math.round(perf.winrate * 1000) / 10) + "%" : "—"],
        ["Tổng R", perf.total_r !== undefined ? signedStr(perf.total_r, 2) + "R" : "—"],
        ["Lãi/ngày", perf.day_pl !== undefined ? money(perf.day_pl, perf.currency || "", true) : "—"],
      ].map(([k, v]) => `<div class="lgate"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
      const phrase = la.confirm_phrase_required || "XAC NHAN LIVE";
      laHtml = `
        <div class="evo-live-head">
          <span class="${cls}">${badge}</span>
          <span class="muted small">chế độ ${esc(la.mode || "—")} · magic ${esc(String(la.magic ?? "—"))} · TTL ${esc(String(la.ttl_sec ?? "—"))}s</span>
        </div>
        ${!en ? `<div class="live-notice ok">🛡 LIVE EXECUTION đang tắt để an toàn — không thể gửi lệnh thật. Bật trong <code>config.json</code> (<code>safety.live_execution_enabled</code>) nếu thực sự muốn giao dịch thật.</div>` : ""}
        ${la.arm_blocked_reason && en ? `<div class="live-notice warn">${esc(la.arm_blocked_reason)}</div>` : ""}
        ${staleEvoNotice}
        ${laBlockReasonsHtml}
        ${armed && la.expires_at_iso ? `<div class="live-notice warn">🔥 <b>LIVE AUTO ĐANG ARM</b> tới ${esc(la.expires_at_iso)} (còn ${esc(ageStr(la.remaining_sec))}) · bởi ${esc(la.armed_by || "—")}. AUTO sẽ gửi lệnh THẬT khi mode LIVE + risk gate pass.</div>` : ""}
        ${cb.open ? `<div class="live-notice err">⛔ CIRCUIT BREAKER đang khóa (${esc(cb.reason || "—")}) cho ngày ${esc(cb.date || "—")}. Tự mở khoá vào ngày mai hoặc bấm “Mở khoá circuit”.</div>` : ""}
        <div class="live-gates">${gateRows}</div>
        <div class="live-gates" style="margin-top:6px">${perfRows}</div>
        <div class="evo-live-actions">
          <button class="btn btn-sm btn-danger" data-action="live-auto-arm-open" ${la.can_arm ? "" : "disabled"}>ARM LIVE AUTO</button>
          <button class="btn btn-sm btn-ghost" data-action="live-auto-disarm" ${armed ? "" : "disabled"}>DISARM</button>
          <button class="btn btn-sm btn-ghost" data-action="live-auto-reset-circuit" ${cb.open ? "" : "disabled"}>Mở khoá circuit</button>
        </div>
        <div class="evo-live-form" id="live-auto-arm-form" style="display:none">
          <div class="muted small">Xác nhận để LIVE AUTO tự giao dịch THẬT khi mode LIVE (tối đa ${esc(String(la.ttl_sec ?? "—"))}s):</div>
          <label class="chk"><input type="checkbox" id="la-confirm-risk"> Tôi hiểu rủi ro, risk gate + circuit breaker chỉ là giới hạn, có thể thua lỗ thật.</label>
          <label class="chk"><input type="checkbox" id="la-confirm-live"> Tôi xác nhận muốn hệ thống tự gửi lệnh THẬT (LIVE).</label>
          <label>Nhập cụm từ <code>${esc(phrase)}</code> <input type="text" id="la-phrase" class="mini-input" autocomplete="off" placeholder="${esc(phrase)}"></label>
          <div class="evo-live-form-actions">
            <button class="btn btn-sm btn-danger" data-action="live-auto-arm-confirm">XÁC NHẬN ARM LIVE AUTO</button>
            <button class="btn btn-sm btn-ghost" data-action="live-auto-arm-cancel">Hủy</button>
          </div>
        </div>
        <div class="audit-box"><div class="muted small" style="margin-bottom:4px">AUDIT LIVE AUTO (live_audit.jsonl)</div>${auditHtml}</div>`;
    } else if (la && la.error) {
      laHtml = `<div class="empty-state">Không tải được LIVE AUTO: ${esc(la.error)}</div>`;
    }
    setHtml("evo-live-auto", laHtml);
    const laTime = $("evo-live-auto-time");

    // ---- evolution card
    let evoHtml = `<div class="skeleton-block"></div>`;
    if (S.evoError) {
      evoHtml = `<div class="empty-state">Không tải được tiến hóa: ${esc(S.evoError)}</div>`;
    } else if (d && d.ok) {
      const gen = d.generation || 0;
      const stats = d.stats || {};
      const lc = d.last_cycle || {};
      const lr = d.last_reflection || {};
      const am = d.active_metrics || {};
      const lessons = (d.lessons || []).slice().reverse();
      const changes = d.recent_changes || [];
      const lessonsHtml = lessons.length
        ? lessons.slice(0, 8).map((l) => `<div class="lesson-card"><div class="lh"><span class="src-tag">reflection</span><span class="src-tag">gen ${esc(String(l.generation ?? ""))}</span><span class="src-tag">${esc(fmtTime(l.ts, true))}</span></div><div class="lt">${esc(typeof l === "string" ? l : (l.lesson || ""))}</div></div>`).join("")
        : `<div class="empty-state">Chưa có bài học reflection. Bấm “Reflect ngay” để gọi FCC; hoặc chờ đủ ${esc(String(d.reflection_every_outcomes ?? "—"))} outcome / ${esc(String(d.reflection_interval_sec ?? "—"))}s.</div>`;
      const lcTxt = lc && Object.keys(lc).length
        ? `Đã xử lý: gen ${esc(String(lc.generation ?? "—"))} · ${lc.promoted ? `<span class="outcome-pill WIN">PROMOTED</span>` : `<span class="outcome-pill BE">${esc(lc.reason || "—")}</span>`} · score ${evoScoreValue(lc.score_before) === null ? "—" : esc(String(lc.score_before))} → ${evoScoreValue(lc.score_after) === null ? "—" : esc(String(lc.score_after))} · ${esc(fmtTime(lc.ts, true))}`
        : "Chưa chạy cycle nào.";
      const lrTxt = lr && Object.keys(lr).length
        ? `${lr.ok ? "OK" : (lr.reason || "lỗi")} · ${esc(fmtTime(lr.ts, true))}${lr.model ? " · " + esc(shortModel(lr.model)) : ""}${lr.summary_vi ? " · " + esc(String(lr.summary_vi).slice(0, 160)) : ""}`
        : "Chưa reflect lần nào.";
      const pending = d.pending_suggestions || {};
      const pendingHtml = Object.keys(pending).length ? Object.keys(pending).map((k) => `${esc(k)}=${esc(pending[k])}`).join(" · ") : "—";
      const changesHtml = changes.length
        ? changes.slice(0, 8).map((c) => `<div class="audit-row"><span class="ft">${esc(fmtTime(c.ts, true))}</span><span class="fx">gen ${esc(String(c.generation ?? "—"))} · ${c.promoted ? "PROMOTED" : "Đã xử lý: " + esc(String(c.reason || "").slice(0, 100))}${c.score_before !== undefined ? " · score " + (evoScoreValue(c.score_before) === null ? "—" : esc(String(c.score_before))) + " → " + (evoScoreValue(c.score_after) === null ? "—" : esc(String(c.score_after))) : ""}</span></div>`).join("")
        : `<div class="muted small">Chưa có thay đổi genome.</div>`;
      evoHtml = `
        <div class="evo-metrics">
          <div class="metric"><div class="m-label">THẾ HỆ</div><div class="m-val">${esc(String(gen))}</div></div>
          <div class="metric"><div class="m-label">SAMPLES (OUTCOMES)</div><div class="m-val">${esc(String(d.samples ?? stats.n ?? 0))}</div></div>
          <div class="metric"><div class="m-label">WINRATE</div><div class="m-val">${stats.winrate !== undefined ? (Math.round(stats.winrate * 1000) / 10) + "%" : "—"}</div></div>
          <div class="metric"><div class="m-label">EXPECTANCY</div><div class="m-val">${stats.expectancy_r !== undefined ? signedStr(stats.expectancy_r, 2) + "R" : "—"}</div></div>
          <div class="metric"><div class="m-label">MAX DRAWDOWN</div><div class="m-val">${stats.max_drawdown_r !== undefined ? signedStr(-Math.abs(Number(stats.max_drawdown_r) || 0), 2) + "R" : "—"}</div></div>
          <div class="metric" title="Outcome rows thiếu confidence/uncertainty/rr/vote_alignment (legacy) — vẫn tính vào totals/buckets, KHÔNG đưa vào chấm genome"><div class="m-label">UNSCORED (LEGACY)</div><div class="m-val">${esc(String(stats.unscored ?? 0))} / ${esc(String(stats.total ?? 0))}</div></div>
          <div class="metric"><div class="m-label">SCORE ACTIVE</div><div class="m-val">${esc(evoScoreText(am, stats))}</div></div>
        </div>
        <div class="evo-sub muted small">Cycle gần nhất: ${lcTxt}</div>
        <div class="evo-sub muted small">Reflection gần nhất: ${lrTxt}</div>
        <div class="evo-sub muted small">Đề xuất chờ evaluator duyệt: ${pendingHtml}</div>
        <div class="evo-actions">
          <button class="btn btn-sm btn-primary" data-action="evo-run-cycle" ${S.evoLoading ? "disabled" : ""}>Chạy cycle tiến hóa</button>
          <button class="btn btn-sm" data-action="evo-reflect" ${S.evoLoading ? "disabled" : ""}>Reflect ngay (FCC)</button>
          <button class="btn btn-sm btn-ghost" data-action="refresh-evolution">⟲ Làm mới</button>
          <span class="muted small">min_samples ${esc(String(d.min_samples ?? "—"))} · giới hạn rủi ro ${esc(String(d.hard_max_risk_pct ?? "—"))}%</span>
        </div>
        <div class="panel-subhead" style="padding-left:0">GENOME ĐANG HOẠT ĐỘNG (bounded)</div>
        <div class="evo-genome">${evoGenomeCards(d)}</div>
        <div class="panel-subhead" style="padding-left:0">BÀI HỌC REFLECTION</div>
        <div class="lessons-grid">${lessonsHtml}</div>
        <div class="panel-subhead" style="padding-left:0">THỐNG KÊ THEO SYMBOL / REGIME</div>
        <div class="journal-two-col">
          <div><div class="muted small" style="margin-bottom:4px">THEO SYMBOL</div>${evoBucketTable(stats.per_symbol)}</div>
          <div><div class="muted small" style="margin-bottom:4px">THEO REGIME</div>${evoBucketTable(stats.per_regime)}</div>
        </div>
        <div class="panel-subhead" style="padding-left:0">LỊCH SỬ THAY ĐỔI GENOME</div>
        <div class="audit-box">${changesHtml}</div>`;
    } else {
      evoHtml = `<div class="empty-state">Tiến hóa chưa sẵn sàng.</div>`;
    }
    setHtml("evo-evolution", evoHtml);
  }

  // ------------------------------------------------------------- render all
  function renderAll() {
    if (!S.state) return;
    renderHeader();
    renderBanners();
    renderChartMeta();
    renderWatchlist();
    drawChart();
    renderBrain();
    renderPositions();
    renderRisk();
    renderAsk();
    renderLiveExec();
    renderLiveAutoDashboard();
    renderEvolutionView();
    renderSystems();
    updatePosTabHighlight();
    updateBrainTabHighlight();
    tickCountdown();
  }

  function updatePosTabHighlight() {
    document.querySelectorAll('[data-action="pos-tab"]').forEach((b) => b.classList.toggle("active", b.getAttribute("data-tab") === S.posTab));
  }
  function updateBrainTabHighlight() {
    document.querySelectorAll('[data-action="brain-tab"]').forEach((b) => b.classList.toggle("active", b.getAttribute("data-tab") === S.brainTab));
  }

  // ------------------------------------------------------------- actions
  async function setSelection(symbol, timeframe) {
    const sym = symbol || S.symbol, tf = timeframe || S.timeframe;
    if (!sym || !tf) return;
    try {
      const res = await api("/api/config", { method: "POST", body: { symbol: sym, timeframe: tf } });
      S.symbol = res.symbol;
      S.timeframe = res.timeframe;
      S.rightOffset = 0;
      S.viewCount = 90;
      S.candles = null;
      populateControls();
      $("chart-symbol").textContent = S.symbol;
      $("chart-tf").textContent = S.timeframe;
      await Promise.all([fetchCandles(), fetchState()]);
    } catch (err) {
      toast("Không đổi được cặp/khung: " + err.message, "err");
    }
  }

  async function triggerCouncil() {
    if (S.runningJob) return;
    try {
      const res = await api("/api/council/run", { method: "POST", body: { symbol: S.symbol, timeframe: S.timeframe } });
      S.runningJob = res.job_id;
      S.jobSeen = res.job_id;
      renderRunButton();
      toast(res.dedup ? "Hội đồng đang chạy sẵn cho cặp này — dùng job hiện có." : "Đã gửi yêu cầu chạy hội đồng AGI…", "ok", 2600);
      fetchState();
    } catch (err) {
      toast("Không chạy được hội đồng: " + err.message, "err", 5500);
    }
  }

  async function openPaperFromVerdict(decisionId) {
    if (!decisionId) return;
    if (S.state && S.state.mode !== "PAPER") { toast(liveModeEnabled(S.state) ? "LIVE đang bật (lệnh thật qua LIVE EXECUTION/LIVE AUTO) — không thể đặt lệnh PAPER." : "LIVE là chế độ read-only — không thể đặt lệnh PAPER.", "warn"); return; }
    try {
      const res = await api("/api/paper/order", { method: "POST", body: { decision_id: decisionId } });
      const p = res.position || {};
      toast(`Đã mở lệnh PAPER ${p.side || ""} ${p.lot || ""} lot ${p.symbol || ""} @ ${p.entry ?? ""}`, "ok", 4500);
      await Promise.all([fetchState(), fetchCandles()]);
    } catch (err) {
      toast("Không vào được lệnh PAPER: " + err.message, "err", 5500);
    }
  }

  async function manualPaperOrder(side) {
    if (!S.state || S.state.mode !== "PAPER") { toast(liveModeEnabled(S.state) ? "Chỉ đặt lệnh PAPER ở chế độ PAPER (LIVE dùng LIVE EXECUTION/LIVE AUTO cho lệnh thật)." : "Chỉ đặt lệnh PAPER ở chế độ PAPER (LIVE read-only).", "warn"); return; }
    const lot = parseFloat($("tk-lot").value);
    const sl = parseFloat($("tk-sl").value);
    const tp = parseFloat($("tk-tp").value);
    if (!Number.isFinite(lot) || lot <= 0) { toast("Lot không hợp lệ", "err"); return; }
    const body = { symbol: S.symbol, side, lot, sl: Number.isFinite(sl) ? sl : 0, tp: Number.isFinite(tp) ? tp : 0 };
    try {
      const res = await api("/api/paper/order", { method: "POST", body });
      const p = res.position || {};
      toast(`PAPER ${side} ${p.lot} lot ${p.symbol} @ ${p.entry} (mô phỏng)`, "ok", 4000);
      $("tk-sl").value = "";
      $("tk-tp").value = "";
      await Promise.all([fetchState(), fetchCandles()]);
    } catch (err) {
      toast("Lệnh PAPER bị từ chối: " + err.message, "err", 5500);
    }
  }

  async function closePaperPosition(id) {
    if (!id) return;
    if (!window.confirm("Đóng vị thế PAPER này tại giá thị trường hiện tại?")) return;
    try {
      const res = await api("/api/paper/close", { method: "POST", body: { id } });
      const t = res.trade || {};
      toast(`Đã đóng PAPER ${t.symbol || ""} ${t.side || ""}: ${t.outcome || ""} ${signedStr(t.pnl, 2)} (${signedStr(t.pnl_r, 2)}R)`, t.outcome === "LOSS" ? "warn" : "ok", 4500);
      await Promise.all([fetchState(), fetchCandles()]);
    } catch (err) {
      toast("Không đóng được vị thế: " + err.message, "err", 5000);
    }
  }

  async function resetPaper() {
    if (!window.confirm("Đặt lại tài khoản PAPER về số dư ban đầu? Toàn bộ vị thế/lệnh PAPER hiện tại sẽ bị xoá (lịch sử bài học memory được giữ lại).")) return;
    try {
      await api("/api/paper/reset", { method: "POST", body: { confirm: true } });
      toast("Đã đặt lại tài khoản PAPER.", "ok");
      await Promise.all([fetchState(), fetchCandles()]);
    } catch (err) {
      toast("Không reset được PAPER: " + err.message, "err");
    }
  }

  async function updateAutoCycle(enabled, interval) {
    try {
      const body = { enabled: !!enabled };
      if (interval) body.interval_sec = Number(interval);
      await api("/api/auto", { method: "POST", body });
      await fetchState();
    } catch (err) {
      toast("Không cập nhật auto-cycle: " + err.message, "err");
      fetchState();
    }
  }

  // ------------------------------------------------------------- mode modal
  function showModal(html) {
    const root = $("modal-root");
    $("modal-card").innerHTML = html;
    root.classList.remove("hidden");
  }
  function closeModal() {
    const root = $("modal-root");
    root.classList.add("hidden");
    $("modal-card").innerHTML = "";
    S.modalMode = null;
    S.modalStep = 1;
  }

  function openModeModal() {
    const st = S.state;
    if (!st) return;
    const liveOn = liveModeEnabled(st);
    const acct = liveAccountLabel(st);
    const execPhrase = (st.safety && st.safety.live_execution_confirm_phrase) || "XAC NHAN LIVE";
    if (st.mode === "LIVE") {
      S.modalMode = "live-info";
      if (liveOn) {
        showModal(`
          <h3>🔓 Chế độ LIVE đang bật — có thể gửi lệnh THẬT</h3>
          <div class="modal-warn">Chế độ LIVE đang kết nối <b>${esc(acct)}</b>. Vì <code>live_execution_enabled=true</code>, sau khi arm <b>LIVE EXECUTION</b> hoặc <b>LIVE AUTO</b> bằng cụm từ <span class="phrase">${esc(execPhrase)}</span>, ứng dụng <b>SẼ gửi lệnh THẬT</b> lên tài khoản thật này. Chưa arm thì chưa gửi lệnh; lệnh PAPER bị khoá trong chế độ LIVE.</div>
          <ul class="modal-list">
            ${liveAutoGatesHtml(st)}
            <li>LIVE AUTO khi đã arm + bật auto-cycle sẽ TỰ ĐỘNG mở/đóng lệnh THẬT bằng magic của app, qua risk gate deterministic + circuit breaker + audit.</li>
          </ul>
          <div class="modal-actions">
            <button class="btn btn-ghost" data-action="close-modal">Đóng</button>
            <button class="btn btn-primary" data-action="mode-to-paper">QUAY VỀ PAPER</button>
          </div>`);
      } else {
        showModal(`
          <h3>🔒 Chế độ LIVE (read-only) đang bật</h3>
          <div class="modal-warn">Chế độ LIVE chỉ hiển thị dữ liệu tài khoản MT5 thật ở dạng <b>chỉ đọc</b>. Ứng dụng không gửi lệnh thật và khoá đặt lệnh PAPER.</div>
          <div class="modal-actions">
            <button class="btn btn-ghost" data-action="close-modal">Đóng</button>
            <button class="btn btn-primary" data-action="mode-to-paper">QUAY VỀ PAPER</button>
          </div>`);
      }
      return;
    }
    S.modalMode = "live-confirm";
    S.modalStep = 1;
    const phrase = (st.safety && st.safety.live_confirm_phrase) || "LIVE READ-ONLY";
    if (liveOn) {
      showModal(`
        <h3>⚠ Chuyển sang chế độ LIVE</h3>
        <div class="modal-warn">Chế độ <b>LIVE</b> kết nối <b>${esc(acct)}</b>. Vì <code>live_execution_enabled=true</code>, sau khi arm <b>LIVE EXECUTION</b> (cụm từ <span class="phrase">${esc(execPhrase)}</span>) hoặc arm <b>LIVE AUTO</b>, ứng dụng <b>SẼ gửi lệnh THẬT</b> lên tài khoản thật này. Đây là thao tác yêu cầu xác nhận 2 lớp.</div>
        <ul class="modal-list">
          <li>Chưa arm thì chưa gửi lệnh thật; ở LIVE, nút đặt lệnh PAPER bị khoá hoàn toàn.</li>
          <li><b>LIVE AUTO</b> khi đã arm + bật auto-cycle sẽ TỰ ĐỘNG mở/đóng lệnh THẬT bằng magic của app, qua risk gate deterministic + circuit breaker + audit.</li>
          ${liveAutoGatesHtml(st)}
          <li>Bạn có thể quay lại PAPER bất cứ lúc nào.</li>
        </ul>
        <label class="check-line"><input type="checkbox" id="modal-ack1"><span>Tôi hiểu LIVE có thể gửi lệnh THẬT tới ${esc(acct)} sau khi arm LIVE EXECUTION hoặc LIVE AUTO.</span></label>
        <div class="modal-actions">
          <button class="btn btn-ghost" data-action="close-modal">Hủy</button>
          <button class="btn btn-danger" id="modal-next" disabled data-action="modal-next">Tiếp tục →</button>
        </div>`);
    } else {
      showModal(`
        <h3>⚠ Chuyển sang chế độ LIVE</h3>
        <div class="modal-warn">Chế độ <b>LIVE</b> hiển thị dữ liệu broker MT5 thật ở dạng <b>CHỈ ĐỌC</b>. Đây là thao tác yêu cầu xác nhận 2 lớp.</div>
        <ul class="modal-list">
          <li>Ứng dụng <b>không gửi lệnh thật</b> — không có API đặt lệnh MT5 nào được gọi.</li>
          <li>Mọi lệnh tạo trong app đều là <b>PAPER</b>; ở LIVE, nút đặt lệnh bị khoá hoàn toàn.</li>
          <li>Bạn có thể quay lại PAPER bất cứ lúc nào.</li>
        </ul>
        <label class="check-line"><input type="checkbox" id="modal-ack1"><span>Tôi hiểu LIVE là chế độ chỉ đọc và không thực hiện giao dịch thật.</span></label>
        <div class="modal-actions">
          <button class="btn btn-ghost" data-action="close-modal">Hủy</button>
          <button class="btn btn-danger" id="modal-next" disabled data-action="modal-next">Tiếp tục →</button>
        </div>`);
    }
  }

  function showModalStep2() {
    const st = S.state;
    const liveOn = liveModeEnabled(st);
    const acct = liveAccountLabel(st);
    const execPhrase = (st && st.safety && st.safety.live_execution_confirm_phrase) || "XAC NHAN LIVE";
    const phrase = (st.safety && st.safety.live_confirm_phrase) || "LIVE READ-ONLY";
    S.modalStep = 2;
    if (liveOn) {
      showModal(`
        <h3>⚠ Xác nhận lần 2 — LIVE</h3>
        <div class="modal-warn">Nhập <b>chính xác</b> cụm từ <span class="phrase">${esc(phrase)}</span> và tích xác nhận để bật chế độ LIVE trên <b>${esc(acct)}</b>. Sau bước này, việc arm <b>LIVE EXECUTION</b> hoặc <b>LIVE AUTO</b> bằng cụm từ <span class="phrase">${esc(execPhrase)}</span> <b>sẽ gửi lệnh THẬT</b> lên tài khoản thật này.</div>
        <ul class="modal-list">${liveAutoGatesHtml(st)}</ul>
        <label class="modal-label" for="modal-phrase">Cụm từ xác nhận</label>
        <input type="text" class="modal-input" id="modal-phrase" placeholder="${esc(phrase)}" autocomplete="off" spellcheck="false">
        <label class="check-line" style="margin-top:10px"><input type="checkbox" id="modal-ack2"><span>Tôi hiểu LIVE có thể gửi lệnh THẬT sau khi arm — tôi xác nhận chuyển sang chế độ LIVE.</span></label>
        <div class="modal-err hidden" id="modal-err"></div>
        <div class="modal-actions">
          <button class="btn btn-ghost" data-action="close-modal">Hủy</button>
          <button class="btn btn-ghost" data-action="modal-back">← Quay lại</button>
          <button class="btn btn-danger" id="modal-confirm-live" disabled data-action="modal-confirm-live">XÁC NHẬN LIVE</button>
        </div>`);
    } else {
      showModal(`
        <h3>⚠ Xác nhận lần 2 — LIVE (read-only)</h3>
        <div class="modal-warn">Nhập <b>chính xác</b> cụm từ <span class="phrase">${esc(phrase)}</span> và tích xác nhận để bật chế độ LIVE (chỉ đọc).</div>
        <label class="modal-label" for="modal-phrase">Cụm từ xác nhận</label>
        <input type="text" class="modal-input" id="modal-phrase" placeholder="${esc(phrase)}" autocomplete="off" spellcheck="false">
        <label class="check-line" style="margin-top:10px"><input type="checkbox" id="modal-ack2"><span>Tôi xác nhận chuyển sang LIVE (chỉ đọc) — không có lệnh thật nào được gửi.</span></label>
        <div class="modal-err hidden" id="modal-err"></div>
        <div class="modal-actions">
          <button class="btn btn-ghost" data-action="close-modal">Hủy</button>
          <button class="btn btn-ghost" data-action="modal-back">← Quay lại</button>
          <button class="btn btn-danger" id="modal-confirm-live" disabled data-action="modal-confirm-live">XÁC NHẬN LIVE (READ-ONLY)</button>
        </div>`);
    }
    const inp = $("modal-phrase");
    if (inp) inp.focus();
    updateModalStep2State();
  }

  function updateModalStep2State() {
    const st = S.state;
    const phrase = ((st && st.safety && st.safety.live_confirm_phrase) || "LIVE READ-ONLY").toUpperCase();
    const inp = $("modal-phrase");
    const ack = $("modal-ack2");
    const btn = $("modal-confirm-live");
    if (!inp || !ack || !btn) return;
    const ok = inp.value.trim().toUpperCase() === phrase && ack.checked;
    btn.disabled = !ok;
  }

  async function confirmLive() {
    const inp = $("modal-phrase");
    const phrase = inp ? inp.value.trim().toUpperCase() : "";
    const errEl = $("modal-err");
    const liveOn = liveModeEnabled(S.state);
    const acct = liveAccountLabel(S.state);
    try {
      await api("/api/mode", { method: "POST", body: { mode: "LIVE", confirm_live: true, confirm_risk: true, confirm_phrase: phrase } });
      closeModal();
      if (liveOn) {
        toast(`Đã chuyển sang LIVE (${acct}). Chưa gửi lệnh nào — chỉ sau khi arm LIVE EXECUTION/LIVE AUTO mới gửi lệnh THẬT.`, "warn", 5200);
      } else {
        toast("Đã chuyển sang LIVE (READ-ONLY). Không có lệnh thật nào được gửi.", "warn", 4200);
      }
      await fetchState();
    } catch (err) {
      if (errEl) { errEl.textContent = err.message || "Xác nhận không hợp lệ"; errEl.classList.remove("hidden"); }
    }
  }

  async function setModeToPaper() {
    try {
      await api("/api/mode", { method: "POST", body: { mode: "PAPER" } });
      S.liveToken = null;
      closeModal();
      toast("Đã quay về chế độ PAPER an toàn.", "ok");
      await fetchState();
    } catch (err) {
      toast("Không chuyển được về PAPER: " + err.message, "err");
    }
  }

  // ------------------------------------------------------------- live exec modal
  function openLiveExecModal() {
    const st = S.state;
    const enabled = !!(st && st.safety && st.safety.live_execution_enabled);
    if (!enabled) { toast("LIVE EXECUTION đang tắt để an toàn — không thể bật giao dịch thật.", "warn"); return; }
    if (!st || st.mode !== "LIVE") { toast("Cần chuyển sang chế độ LIVE (xác nhận 2 lớp) trước khi arm LIVE execution.", "warn"); return; }
    S.modalMode = "live-exec";
    S.liveModalStep = 1;
    const acct = liveAccountLabel(st);
    showModal(`
      <h3>🔥 Bật LIVE EXECUTION (giao dịch THẬT)</h3>
      <div class="modal-warn">Đây là <b>giao dịch tiền thật</b> trên <b>${esc(acct)}</b> qua MetaTrader 5. Sau khi arm, <b>LIVE EXECUTION</b> sẽ gửi lệnh THẬT từ form lệnh; <b>LIVE AUTO</b> cũng có thể tự động gửi lệnh THẬT nếu được arm riêng. Lệnh chỉ được gửi sau khi qua <b>risk gate deterministic</b> và được ghi vào <b>audit log</b>.</div>
      <ul class="modal-list">
        <li>Mọi lệnh bắt buộc có SL; rủi ro/lệnh ≤ giới hạn cấu hình; chặn spread xấu, quá số vị thế, vượt dừng lỗ ngày, ngoài whitelist.</li>
        ${liveAutoGatesHtml(st)}
        <li>Phiên arm có thời hạn và chỉ sống trong phiên bản này; rời chế độ LIVE sẽ tự disarm.</li>
        <li>Không có gì đảm bảo lợi nhuận — bạn tự chịu trách nhiệm.</li>
      </ul>
      <label class="check-line"><input type="checkbox" id="live-ack1"><span>Tôi hiểu đây là lệnh THẬT trên ${esc(acct)} và đồng ý tự chịu rủi ro.</span></label>
      <div class="modal-actions">
        <button class="btn btn-ghost" data-action="close-modal">Hủy</button>
        <button class="btn btn-danger" id="live-modal-next" disabled data-action="live-modal-next">Tiếp tục →</button>
      </div>`);
  }

  function showLiveExecModalStep2() {
    const st = S.state;
    const phrase = (st && st.safety && st.safety.live_execution_confirm_phrase) || "XAC NHAN LIVE";
    S.liveModalStep = 2;
    const acct = liveAccountLabel(st);
    showModal(`
      <h3>🔥 Xác nhận lần 2 — LIVE EXECUTION</h3>
      <div class="modal-warn">Nhập <b>chính xác</b> cụm từ <span class="phrase">${esc(phrase)}</span> và tích xác nhận để arm phiên giao dịch THẬT trên <b>${esc(acct)}</b>.</div>
      <label class="modal-label" for="live-exec-phrase">Cụm từ xác nhận</label>
      <input type="text" class="modal-input" id="live-exec-phrase" placeholder="${esc(phrase)}" autocomplete="off" spellcheck="false">
      <label class="check-line" style="margin-top:10px"><input type="checkbox" id="live-ack2"><span>Tôi xác nhận arm LIVE EXECUTION — các lệnh thật sẽ đi qua risk gate và audit log.</span></label>
      <div class="modal-err hidden" id="live-modal-err"></div>
      <div class="modal-actions">
        <button class="btn btn-ghost" data-action="close-modal">Hủy</button>
        <button class="btn btn-ghost" data-action="open-live-exec-modal">← Quay lại</button>
        <button class="btn btn-danger" id="live-confirm-arm" disabled data-action="live-modal-arm">ARM LIVE EXECUTION</button>
      </div>`);
    const inp = $("live-exec-phrase");
    if (inp) inp.focus();
    updateLiveExecModalState();
  }

  function updateLiveExecModalState() {
    const st = S.state;
    const phrase = ((st && st.safety && st.safety.live_execution_confirm_phrase) || "XAC NHAN LIVE").toUpperCase();
    const inp = $("live-exec-phrase");
    const ack = $("live-ack2");
    const btn = $("live-confirm-arm");
    if (!inp || !ack || !btn) return;
    btn.disabled = !(inp.value.trim().toUpperCase() === phrase && ack.checked);
  }

  async function confirmLiveExecArm() {
    const inp = $("live-exec-phrase");
    const phrase = inp ? inp.value.trim() : "";
    const errEl = $("live-modal-err");
    try {
      const res = await api("/api/live/arm", { method: "POST", body: { confirm_live: true, confirm_risk: true, confirm_phrase: phrase } });
      S.liveToken = res.token || null;
      closeModal();
      toast("Đã ARM LIVE EXECUTION — phiên thật có thời hạn. Mọi lệnh đều qua risk gate.", "warn", 5000);
      await fetchState();
    } catch (err) {
      if (errEl) { errEl.textContent = err.message || "Xác nhận không hợp lệ"; errEl.classList.remove("hidden"); }
    }
  }

  async function disarmLiveExec() {
    try {
      await api("/api/live/disarm", { method: "POST", body: {} });
      S.liveToken = null;
      toast("Đã DISARM LIVE EXECUTION.", "ok");
      await fetchState();
    } catch (err) {
      toast("Không disarm được: " + err.message, "err");
    }
  }

  async function submitLiveOrder() {
    if (!S.liveToken) { toast("Chưa có token phiên LIVE trong tab — disarm rồi arm lại.", "warn"); return; }
    const symbol = $("live-order-symbol") ? $("live-order-symbol").value : S.symbol;
    const side = $("live-order-side") ? $("live-order-side").value : "BUY";
    const volume = parseFloat($("live-order-volume") ? $("live-order-volume").value : "0");
    const sl = parseFloat($("live-order-sl") ? $("live-order-sl").value : "0");
    const tp = parseFloat($("live-order-tp") ? $("live-order-tp").value : "0");
    if (!Number.isFinite(volume) || volume <= 0) { toast("Khối lượng không hợp lệ", "err"); return; }
    if (!Number.isFinite(sl) || sl <= 0) { toast("LIVE yêu cầu SL bắt buộc", "err"); return; }
    if (!window.confirm(`GỬI LỆNH THẬT ${side} ${volume} lot ${symbol} @ thị trường, SL ${sl}${Number.isFinite(tp) && tp > 0 ? ", TP " + tp : ""}?`)) return;
    try {
      const res = await api("/api/live/order", { method: "POST", body: { token: S.liveToken, symbol, side, volume, sl, tp: Number.isFinite(tp) ? tp : 0, comment: "agi-webapp" } });
      const r = res.result || {};
      toast(`LỆNH THẬT đã gửi: ticket ${r.ticket || "—"} (retcode ${r.retcode || "—"})`, "warn", 6000);
      await fetchState();
    } catch (err) {
      toast("LỆNH THẬT bị chặn/từ chối: " + err.message, "err", 8000);
      await fetchState();
    }
  }

  async function closeLivePosition(ticket) {
    if (!S.liveToken) { toast("Chưa có token phiên LIVE trong tab — disarm rồi arm lại.", "warn"); return; }
    if (!window.confirm(`ĐÓNG VỊ THẾ THẬT ticket ${ticket} tại giá thị trường?`)) return;
    try {
      const res = await api("/api/live/close", { method: "POST", body: { token: S.liveToken, ticket: Number(ticket) } });
      toast(`Đã gửi lệnh đóng vị thế thật ${ticket}: retcode ${(res.result || {}).retcode || "—"}`, "warn", 5000);
      await fetchState();
    } catch (err) {
      toast("Không đóng được vị thế thật: " + err.message, "err", 6000);
    }
  }

  async function closeAllLivePositions() {
    if (!S.liveToken) { toast("Chưa có token phiên LIVE trong tab — disarm rồi arm lại.", "warn"); return; }
    if (!window.confirm("ĐÓNG TẤT CẢ vị thế THẬT của app này trên MT5?")) return;
    try {
      const res = await api("/api/live/close_all", { method: "POST", body: { token: S.liveToken, symbol: S.symbol, confirm: true } });
      toast(`Đã đóng ${(res.result || {}).count || 0} vị thế thật.`, "warn", 5000);
      await fetchState();
    } catch (err) {
      toast("close_all lỗi: " + err.message, "err", 6000);
    }
  }

  async function runEvolutionCycle() {
    if (S.evoLoading) return;
    S.evoLoading = true;
    renderEvolutionView();
    try {
      const res = await api("/api/evolution/cycle", { method: "POST", body: {} });
      toast(res.promoted ? `Đã promote genome mới (gen ${res.generation})` : `Cycle xong: ${res.reason || "kept active"}`, res.promoted ? "ok" : "info", 5000);
    } catch (err) {
      toast("Cycle tiến hóa lỗi: " + err.message, "err", 6000);
    } finally {
      S.evoLoading = false;
      await fetchEvolution();
    }
  }

  async function runEvolutionReflect() {
    if (S.evoLoading) return;
    S.evoLoading = true;
    renderEvolutionView();
    toast("Đang gọi FCC để reflection (có thể mất vài giây)…", "info", 3000);
    try {
      const res = await api("/api/evolution/reflect", { method: "POST", body: {} });
      if (res.ok) toast(`Reflection xong: ${(res.lessons || []).length} bài học, ${Object.keys(res.suggestions_bounded || {}).length} đề xuất`, "ok", 5000);
      else toast(`Reflection chưa chạy: ${res.reason || res.error || "unknown"}`, "warn", 6000);
    } catch (err) {
      toast("Reflection lỗi: " + err.message, "err", 7000);
    } finally {
      S.evoLoading = false;
      await fetchEvolution();
    }
  }

  async function confirmLiveAutoArm() {
    const risk = $("la-confirm-risk") ? $("la-confirm-risk").checked : false;
    const live = $("la-confirm-live") ? $("la-confirm-live").checked : false;
    const phrase = $("la-phrase") ? $("la-phrase").value : "";
    if (!risk || !live) { toast("Cần tích cả 2 xác nhận rủi ro + LIVE.", "warn"); return; }
    try {
      const res = await api("/api/live/auto/arm", { method: "POST", body: { confirm_auto_risk: true, confirm_live: true, confirm_phrase: phrase } });
      toast(`LIVE AUTO đã arm tới ${res.expires_at || "—"}`, "warn", 6000);
      S.liveAuto = res.live_auto || null;
      renderEvolutionView();
      await fetchState();
    } catch (err) {
      toast("Không arm được LIVE AUTO: " + err.message, "err", 8000);
    }
  }

  async function disarmLiveAuto(resetCircuit) {
    const body = { reason: resetCircuit ? "reset_circuit" : "user" };
    if (resetCircuit) body.reset_circuit = true;
    if (!window.confirm(resetCircuit ? "Mở khoá circuit breaker LIVE AUTO?" : "DISARM LIVE AUTO (dừng tự động gửi lệnh thật)?")) return;
    try {
      const res = await api("/api/live/auto/disarm", { method: "POST", body });
      S.liveAuto = res.live_auto || null;
      toast(resetCircuit ? "Đã mở khoá circuit breaker." : "Đã disarm LIVE AUTO.", "ok");
      renderEvolutionView();
      renderLiveAutoDashboard();
      await fetchState();
    } catch (err) {
      toast("Lỗi: " + err.message, "err", 6000);
    }
  }

  // ------------------------------------------------------------- events
  function bindEvents() {
    const sel = $("symbol-select");
    if (sel) sel.addEventListener("change", () => setSelection(sel.value, S.timeframe));
    const auto = $("auto-cycle-toggle");
    if (auto) auto.addEventListener("change", () => {
      const iv = $("auto-interval") ? $("auto-interval").value : 60;
      updateAutoCycle(auto.checked, iv);
    });
    const autoSel = $("auto-interval");
    if (autoSel) autoSel.addEventListener("change", () => {
      const en = $("auto-cycle-toggle") ? $("auto-cycle-toggle").checked : false;
      updateAutoCycle(en, autoSel.value);
    });

    document.addEventListener("click", (ev) => {
      const el = ev.target.closest ? ev.target.closest("[data-action]") : null;
      if (!el) return;
      const action = el.getAttribute("data-action");
      if (action === "set-tf") { setSelection(S.symbol, el.getAttribute("data-tf")); return; }
      if (action === "run-council") { triggerCouncil(); return; }
      if (action === "paper-from-verdict") { openPaperFromVerdict(el.getAttribute("data-decision-id")); return; }
      if (action === "manual-order") { manualPaperOrder(el.getAttribute("data-side")); return; }
      if (action === "close-position") { closePaperPosition(el.getAttribute("data-id")); return; }
      if (action === "reset-paper") { resetPaper(); return; }
      if (action === "brain-tab") { S.brainTab = el.getAttribute("data-tab") || "events"; updateBrainTabHighlight(); renderBrainLog(); return; }
      if (action === "toggle-decision") {
        const did = el.getAttribute("data-id") || "";
        if (did) { S.expandedDecisions[did] = !S.expandedDecisions[did]; renderBrainLog(); }
        return;
      }
      if (action === "pos-tab") { S.posTab = el.getAttribute("data-tab") || "positions"; updatePosTabHighlight(); renderPositions(); return; }
      if (action === "chart-zoom-in") { zoomChart(-12); return; }
      if (action === "chart-zoom-out") { zoomChart(12); return; }
      if (action === "chart-reset") {
        if (S.candles && S.candles.bars) { S.viewCount = Math.min(90, S.candles.bars.length); S.rightOffset = 0; }
        scheduleChartDraw(); return;
      }
      if (action === "set-view") { setView(el.getAttribute("data-view") || "dashboard"); return; }
      if (action === "watch-symbol") {
        const sym = el.getAttribute("data-symbol") || "";
        if (sym && sym !== S.symbol) setSelection(sym, S.timeframe);
        return;
      }
      if (action === "toggle-layer") {
        const layer = el.getAttribute("data-layer") || "";
        if (layer) { S.layers[layer] = S.layers[layer] === false; saveLayers(); renderChartMeta(); scheduleChartDraw(); }
        return;
      }
      if (action === "ask-suggest") {
        const q = el.getAttribute("data-q") || "";
        const inp = $("ask-input");
        if (inp) inp.value = q;
        submitAsk(q);
        return;
      }
      if (action === "refresh-systems") { fetchSystems(); return; }
      if (action === "refresh-journal") { fetchJournal(); return; }
      if (action === "toggle-journal-decision") {
        const did = el.getAttribute("data-id") || "";
        if (did) { S.expandedJournal[did] = !S.expandedJournal[did]; renderJournalView(); }
        return;
      }
      if (action === "journal-page") {
        const p = parseInt(el.getAttribute("data-page") || "1", 10);
        if (Number.isFinite(p) && p >= 1) { S.journalFilters.page = p; fetchJournal(); }
        return;
      }
      if (action === "journal-clear") {
        S.journalFilters = { symbol: "", action: "", outcome: "", q: "", page: 1, limit: S.journalFilters.limit || 20 };
        fetchJournal();
        return;
      }
      if (action === "open-mode-modal") { openModeModal(); return; }
      if (action === "close-modal") { closeModal(); return; }
      if (action === "mode-to-paper") { setModeToPaper(); return; }
      if (action === "modal-next") { if ($("modal-ack1") && $("modal-ack1").checked) showModalStep2(); return; }
      if (action === "modal-back") { openModeModal(); return; }
      if (action === "modal-confirm-live") { confirmLive(); return; }
      if (action === "open-live-exec-modal") { openLiveExecModal(); return; }
      if (action === "live-modal-next") { if ($("live-ack1") && $("live-ack1").checked) showLiveExecModalStep2(); return; }
      if (action === "live-modal-arm") { confirmLiveExecArm(); return; }
      if (action === "disarm-live-exec") { disarmLiveExec(); return; }
      if (action === "live-submit-order") { submitLiveOrder(); return; }
      if (action === "live-close-position") { closeLivePosition(el.getAttribute("data-ticket")); return; }
      if (action === "live-close-all") { closeAllLivePositions(); return; }
      if (action === "refresh-evolution") { fetchEvolution(); fetchLiveAuto(); return; }
      if (action === "evo-run-cycle") { runEvolutionCycle(); return; }
      if (action === "evo-reflect") { runEvolutionReflect(); return; }
      if (action === "live-auto-arm-open") { const f = $("live-auto-arm-form"); if (f) f.style.display = "block"; return; }
      if (action === "live-auto-arm-cancel") { const f = $("live-auto-arm-form"); if (f) f.style.display = "none"; return; }
      if (action === "live-auto-arm-confirm") { confirmLiveAutoArm(); return; }
      if (action === "open-live-auto-modal") { openLiveAutoModal(); return; }
      if (action === "live-auto-modal-arm") { confirmLiveAutoModal(); return; }
      if (action === "live-auto-disarm") { disarmLiveAuto(false); return; }
      if (action === "live-auto-reset-circuit") { disarmLiveAuto(true); return; }
    });

    document.addEventListener("change", (ev) => {
      const t = ev.target;
      if (!t || !t.id) return;
      if (t.id === "modal-ack1") {
        const btn = $("modal-next");
        if (btn) btn.disabled = !t.checked;
      } else if (t.id === "modal-ack2") {
        updateModalStep2State();
      } else if (t.id === "live-ack1") {
        const btn = $("live-modal-next");
        if (btn) btn.disabled = !t.checked;
      } else if (t.id === "live-ack2") {
        updateLiveExecModalState();
      } else if (t.id === "la-modal-ack1" || t.id === "la-modal-ack2") {
        updateLiveAutoModalState();
      } else if (t.id === "jf-symbol" || t.id === "jf-action" || t.id === "jf-outcome") {
        const key = t.id.slice(3);
        S.journalFilters[key] = t.value || "";
        S.journalFilters.page = 1;
        fetchJournal();
      } else if (t.id === "jf-limit") {
        S.journalFilters.limit = parseInt(t.value, 10) || 20;
        S.journalFilters.page = 1;
        fetchJournal();
      }
    });
    document.addEventListener("input", (ev) => {
      const t = ev.target;
      if (!t) return;
      if (t.id === "modal-phrase") updateModalStep2State();
      else if (t.id === "live-exec-phrase") updateLiveExecModalState();
      else if (t.id === "la-modal-phrase") updateLiveAutoModalState();
      else if (t.id === "jf-q") {
        clearTimeout(S._journalQTimer);
        S._journalQTimer = setTimeout(() => {
          S.journalFilters.q = t.value || "";
          S.journalFilters.page = 1;
          fetchJournal();
        }, 280);
      }
    });
    const askForm = $("ask-form");
    if (askForm) askForm.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const inp = $("ask-input");
      submitAsk(inp ? inp.value : "");
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        const root = $("modal-root");
        if (root && !root.classList.contains("hidden")) closeModal();
      } else if (ev.key === "/" && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
        const tag = (ev.target && ev.target.tagName) || "";
        if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag) || (ev.target && ev.target.isContentEditable)) return;
        const inp = $("ask-input");
        if (inp) { ev.preventDefault(); if (S.view !== "dashboard") setView("dashboard"); inp.focus(); inp.select && inp.select(); }
      }
    });

    const canvas = $("chart-canvas");
    if (canvas) {
      canvas.addEventListener("mousemove", onChartMove);
      canvas.addEventListener("mouseleave", onChartLeave);
      canvas.addEventListener("mousedown", onChartDown);
      window.addEventListener("mouseup", onChartUp);
      canvas.addEventListener("wheel", onChartWheel, { passive: false });
      canvas.addEventListener("dblclick", () => {
        if (S.candles && S.candles.bars) { S.viewCount = Math.min(90, S.candles.bars.length); S.rightOffset = 0; }
        scheduleChartDraw();
      });
    }
    window.addEventListener("resize", () => {
      scheduleChartDraw();
      drawEquity((S.state && S.state.equity_curve) || [], (S.state && S.state.account && S.state.account.initial_balance) || 0, (S.state && S.state.account && S.state.account.currency) || "USD");
      if (S.view === "journal") drawJournalEquity((S.state && S.state.equity_curve) || [], (S.state && S.state.account && S.state.account.initial_balance) || 0, (S.state && S.state.account && S.state.account.currency) || "USD");
    });
  }

  // ------------------------------------------------------------- boot
  async function boot() {
    bindEvents();
    let hashView = (window.location.hash || "").replace(/^#\/?/, "");
    if (hashView === "systems" || hashView === "journal" || hashView === "dashboard" || hashView === "evolution") setView(hashView);
    await fetchState();
    if (S.symbol) await fetchCandles();
    fetchAskHistory();
    connectStream();
    // SSE pushes state; polling stays as automatic fallback when the stream is down.
    setInterval(() => { if (!S.sseConnected) fetchState(); }, 2500);
    setInterval(fetchCandles, 6000);
    setInterval(pollJob, 700);
    setInterval(tickCountdown, 500);
    setInterval(() => { if (S.view === "systems") fetchSystems(); }, 5000);
    setInterval(() => { if (S.view === "journal") fetchJournal(); }, 8000);
    setInterval(() => { if (S.view === "evolution") { fetchEvolution(); fetchLiveAuto(); } }, 10000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
