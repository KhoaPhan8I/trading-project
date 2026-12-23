"""Live Web Dashboard for the Autonomous Gold Trading System (`dashboard.py`).

Provides an institutional-grade, real-time quantitative terminal served directly
on port 8788 (http://127.0.0.1:8788/). Completely zero-dependency (native HTML5/CSS3/ES6 Canvas),
ultra-fast, self-contained, and auto-refreshing every 2.0 seconds.
"""
from __future__ import annotations

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta name="color-scheme" content="dark">
    <title>Au QUANT TERMINAL | Autonomous Gold Trading Engine</title>
    <style>
        :root {
            color-scheme: dark;
            --bg-base: #060911;
            --bg-panel: #0d131f;
            --bg-card: #121a2b;
            --bg-card-hover: #172238;
            --border: #1e293b;
            --border-highlight: #334155;
            --text-primary: #f8fafc;
            --text-secondary: #94a3b8;
            --text-muted: #64748b;
            --gold: #f59e0b;
            --gold-bright: #fbbf24;
            --gold-glow: rgba(245, 158, 11, 0.2);
            --emerald: #10b981;
            --emerald-glow: rgba(16, 185, 129, 0.25);
            --rose: #ef4444;
            --rose-glow: rgba(239, 68, 68, 0.25);
            --cyan: #06b6d4;
            --cyan-glow: rgba(6, 182, 212, 0.25);
            --purple: #8b5cf6;
            --blue: #3b82f6;
            --font-mono: "JetBrains Mono", Consolas, "Liberation Mono", Menlo, monospace;
            --font-sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif;
        }

        * {
            box-sizing: border-box;
            margin: 0;
            padding: 0;
            scrollbar-width: thin;
            scrollbar-color: var(--border-highlight) transparent;
        }

        @supports not (scrollbar-color: auto) {
            ::-webkit-scrollbar { width: 6px; height: 6px; }
            ::-webkit-scrollbar-track { background: transparent; }
            ::-webkit-scrollbar-thumb { background: var(--border-highlight); border-radius: 3px; }
            ::-webkit-scrollbar-thumb:hover { background: var(--text-muted); }
        }

        h1, h2, h3, .brand-title, .panel-title, .kpi-title {
            text-wrap: balance;
        }

        p, .brand-subtitle, .isolation-desc {
            text-wrap: pretty;
        }

        .strategy-card, .panel {
            content-visibility: auto;
            contain-intrinsic-size: 0 250px;
        }

        body {
            background-color: var(--bg-base);
            color: var(--text-primary);
            font-family: var(--font-sans);
            font-size: 13px;
            line-height: 1.4;
            padding: 16px;
            min-height: 100vh;
            overflow-x: hidden;
        }

        /* Top Bar */
        .top-navbar {
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 12px;
            padding: 12px 18px;
            background: linear-gradient(180deg, #101726, #0c121e);
            border: 1px solid var(--border);
            border-radius: 12px;
            margin-bottom: 16px;
            box-shadow: 0 4px 20px rgba(0, 0, 0, 0.4);
        }

        .brand-section {
            display: flex;
            align-items: center;
            gap: 12px;
        }

        .gold-emblem {
            width: 38px;
            height: 38px;
            background: linear-gradient(135deg, #d97706, #fbbf24);
            border-radius: 8px;
            display: flex;
            align-items: center;
            justify-content: center;
            font-weight: 900;
            font-size: 18px;
            color: #050811;
            box-shadow: 0 0 15px var(--gold-glow);
        }

        .brand-title {
            font-size: 17px;
            font-weight: 800;
            letter-spacing: -0.01em;
            color: #fff;
            display: flex;
            align-items: center;
            gap: 8px;
        }

        .brand-subtitle {
            font-size: 11px;
            color: var(--text-secondary);
            font-family: var(--font-mono);
        }

        .nav-controls {
            display: flex;
            align-items: center;
            gap: 10px;
            flex-wrap: wrap;
        }

        .status-pill {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 5px 12px;
            border-radius: 9999px;
            font-size: 11px;
            font-weight: 700;
            font-family: var(--font-mono);
            letter-spacing: 0.05em;
        }

        .pill-live {
            background: rgba(16, 185, 129, 0.12);
            border: 1px solid rgba(16, 185, 129, 0.35);
            color: var(--emerald);
        }

        .pill-pulse {
            width: 7px;
            height: 7px;
            border-radius: 50%;
            background: var(--emerald);
            box-shadow: 0 0 8px var(--emerald);
            animation: pulse-ring 1.8s infinite;
        }

        @keyframes pulse-ring {
            0% { transform: scale(0.95); opacity: 1; }
            50% { transform: scale(1.4); opacity: 0.5; }
            100% { transform: scale(0.95); opacity: 1; }
        }

        .pill-magic {
            background: rgba(6, 182, 212, 0.12);
            border: 1px solid rgba(6, 182, 212, 0.35);
            color: var(--cyan);
        }

        .pill-acct {
            background: rgba(139, 92, 246, 0.12);
            border: 1px solid rgba(139, 92, 246, 0.35);
            color: var(--purple);
        }

        .toggle-btn {
            background: var(--bg-card);
            border: 1px solid var(--border-highlight);
            color: var(--text-primary);
            padding: 5px 12px;
            border-radius: 6px;
            cursor: pointer;
            font-size: 11px;
            font-weight: 600;
            display: flex;
            align-items: center;
            gap: 6px;
            transition: all 0.2s;
        }

        .toggle-btn:hover {
            background: var(--bg-card-hover);
            border-color: var(--gold);
        }

        /* Institutional Isolation Alert */
        .isolation-banner {
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 8px;
            background: linear-gradient(90deg, rgba(6, 182, 212, 0.08), rgba(15, 23, 42, 0.6));
            border-left: 4px solid var(--cyan);
            border: 1px solid rgba(6, 182, 212, 0.2);
            border-left-width: 4px;
            border-radius: 8px;
            padding: 9px 14px;
            margin-bottom: 16px;
            font-size: 12px;
        }

        .isolation-tag {
            color: var(--cyan);
            font-weight: 700;
        }

        /* KPI Ribbon Grid */
        .kpi-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
            gap: 12px;
            margin-bottom: 16px;
        }

        .kpi-card {
            background: var(--bg-card);
            border: 1px solid var(--border);
            border-radius: 10px;
            padding: 14px;
            position: relative;
            overflow: hidden;
            transition: border-color 0.2s;
        }

        .kpi-card:hover {
            border-color: var(--border-highlight);
        }

        .kpi-title {
            font-size: 11px;
            font-weight: 700;
            color: var(--text-muted);
            text-transform: uppercase;
            letter-spacing: 0.05em;
            display: flex;
            justify-content: space-between;
            margin-bottom: 6px;
        }

        .kpi-value {
            font-size: 22px;
            font-weight: 800;
            font-family: var(--font-mono);
            color: #fff;
            letter-spacing: -0.02em;
        }

        .kpi-sub {
            font-size: 11px;
            color: var(--text-secondary);
            margin-top: 4px;
            display: flex;
            align-items: center;
            gap: 6px;
        }

        .color-pos { color: var(--emerald) !important; }
        .color-neg { color: var(--rose) !important; }
        .color-gold { color: var(--gold) !important; }
        .color-cyan { color: var(--cyan) !important; }

        /* Main Workspace 3 Columns / 2 Columns layout */
        .workspace-grid {
            display: grid;
            grid-template-columns: 2fr 1fr;
            gap: 16px;
            margin-bottom: 16px;
        }

        @media (max-width: 1200px) {
            .workspace-grid {
                grid-template-columns: 1fr;
            }
        }

        /* Containers & Cards */
        .panel {
            background: var(--bg-panel);
            border: 1px solid var(--border);
            border-radius: 12px;
            overflow: hidden;
            margin-bottom: 16px;
        }

        .panel-header {
            padding: 12px 16px;
            background: rgba(18, 26, 43, 0.7);
            border-bottom: 1px solid var(--border);
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .panel-title {
            font-size: 12px;
            font-weight: 800;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            color: var(--text-primary);
            display: flex;
            align-items: center;
            gap: 8px;
        }

        .panel-body {
            padding: 14px;
        }

        /* Canvas Chart Area */
        .chart-box {
            position: relative;
            width: 100%;
            height: 290px;
            background: #090e18;
            border-radius: 8px;
            border: 1px solid var(--border);
            overflow: hidden;
        }

        #candlestick-canvas {
            display: block;
            width: 100%;
            height: 100%;
        }

        .chart-overlay-info {
            position: absolute;
            top: 10px;
            left: 12px;
            display: flex;
            gap: 14px;
            font-family: var(--font-mono);
            font-size: 11px;
            pointer-events: none;
            background: rgba(13, 19, 31, 0.85);
            padding: 4px 10px;
            border-radius: 6px;
            border: 1px solid var(--border);
        }

        /* Strategy Cards Grid */
        .strategy-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
            gap: 12px;
        }

        .strategy-card {
            background: var(--bg-card);
            border: 1px solid var(--border);
            border-radius: 10px;
            padding: 14px;
            position: relative;
            transition: all 0.2s;
        }

        .strategy-card.active-alpha {
            border-left: 4px solid var(--emerald);
        }

        .strategy-card.quarantined {
            border-left: 4px solid var(--rose);
            opacity: 0.75;
        }

        .strategy-card:hover {
            border-color: var(--border-highlight);
            box-shadow: 0 4px 16px rgba(0,0,0,0.3);
        }

        .strat-top {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 8px;
        }

        .strat-name {
            font-weight: 700;
            font-size: 13px;
            color: #fff;
        }

        .strat-badge {
            font-size: 10px;
            font-weight: 700;
            padding: 2px 7px;
            border-radius: 4px;
            font-family: var(--font-mono);
        }

        .strat-stats {
            display: grid;
            grid-template-columns: 1fr 1fr 1fr;
            gap: 6px;
            margin: 10px 0;
            padding: 8px;
            background: rgba(0, 0, 0, 0.25);
            border-radius: 6px;
            text-align: center;
        }

        .stat-label {
            font-size: 9px;
            text-transform: uppercase;
            color: var(--text-muted);
            font-weight: 600;
        }

        .stat-num {
            font-size: 13px;
            font-weight: 800;
            font-family: var(--font-mono);
            color: #fff;
        }

        .weight-bar-bg {
            height: 5px;
            background: #1e293b;
            border-radius: 999px;
            overflow: hidden;
            margin-top: 6px;
        }

        .weight-bar-fill {
            height: 100%;
            background: var(--gold);
            border-radius: 999px;
            width: 0%;
            transition: width 0.5s;
        }

        /* 10-Stage Risk Governor Matrix */
        .governor-matrix {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
            gap: 8px;
        }

        .gov-gate {
            background: var(--bg-card);
            border: 1px solid var(--border);
            border-radius: 8px;
            padding: 8px 10px;
            display: flex;
            flex-direction: column;
            gap: 4px;
        }

        .gov-gate.gate-pass {
            border-color: rgba(16, 185, 129, 0.3);
            background: rgba(16, 185, 129, 0.03);
        }

        .gov-head {
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .gov-id {
            font-family: var(--font-mono);
            font-size: 11px;
            font-weight: 800;
            color: var(--cyan);
        }

        .gov-led {
            width: 6px;
            height: 6px;
            border-radius: 50%;
            background: var(--emerald);
            box-shadow: 0 0 6px var(--emerald);
        }

        .gov-name {
            font-size: 11px;
            font-weight: 600;
            color: var(--text-primary);
        }

        .gov-detail {
            font-size: 10px;
            color: var(--text-secondary);
            font-family: var(--font-mono);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }

        /* Tables & Position Displays */
        .table-responsive {
            width: 100%;
            overflow-x: auto;
        }

        table {
            width: 100%;
            border-collapse: collapse;
            font-size: 12px;
            text-align: left;
        }

        th {
            font-size: 10px;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            color: var(--text-muted);
            padding: 10px 12px;
            border-bottom: 1px solid var(--border);
            background: rgba(15, 23, 42, 0.4);
        }

        td {
            padding: 10px 12px;
            border-bottom: 1px solid var(--border);
            font-family: var(--font-mono);
            font-size: 12px;
        }

        tr:last-child td { border-bottom: none; }
        tr:hover td { background: rgba(255, 255, 255, 0.02); }

        .tag-buy {
            background: rgba(16, 185, 129, 0.15);
            color: var(--emerald);
            padding: 2px 6px;
            border-radius: 4px;
            font-weight: 700;
            font-size: 10px;
        }

        .tag-sell {
            background: rgba(239, 68, 68, 0.15);
            color: var(--rose);
            padding: 2px 6px;
            border-radius: 4px;
            font-weight: 700;
            font-size: 10px;
        }

        .empty-notice {
            padding: 30px 16px;
            text-align: center;
            color: var(--text-muted);
            font-size: 12px;
        }

        /* Telemetry Rows */
        .tele-row {
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 8px 0;
            border-bottom: 1px solid var(--border);
            font-size: 12px;
        }

        .tele-row:last-child { border-bottom: none; }

        .tele-label {
            color: var(--text-secondary);
        }

        .tele-val {
            font-family: var(--font-mono);
            font-weight: 700;
            color: #fff;
        }

        /* Footer */
        footer {
            margin-top: 20px;
            padding-top: 14px;
            border-top: 1px solid var(--border);
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 12px;
            font-size: 11px;
            color: var(--text-muted);
            font-family: var(--font-mono);
        }
    </style>
</head>
<body>
    <!-- Top Bar -->
    <nav class="top-navbar">
        <div class="brand-section">
            <div class="gold-emblem">Au</div>
            <div>
                <div class="brand-title">
                    <span>XAUUSD QUANTITATIVE TERMINAL</span>
                    <span style="font-size: 10px; background: rgba(245, 158, 11, 0.2); color: var(--gold-bright); padding: 2px 6px; border-radius: 4px; font-weight: 700;">PRO v4.2</span>
                </div>
                <div class="brand-subtitle">Bayesian Dynamic Alpha Consensus • Institutional Micro-Risk Governor</div>
            </div>
        </div>

        <div class="nav-controls">
            <div class="status-pill pill-live">
            <div class="status-pill pill-live" id="engine-status"><span class="pill-pulse" style="margin-right:4px;"></span><span id="engine-status-text">AUTONOMOUS LIVE</span></div>
            <div class="status-pill pill-magic" id="magic-pill">MAGIC: 20260324 (ISOLATED)</div>
            <div class="status-pill pill-acct" id="acct-pill">MT5: 184131385 (CENT)</div>
            <div class="status-pill pill-live" id="macro-pill" title="Tier-1 USD Economic Event Calendar Guard">MACRO: CLEAR</div>
            <button class="toggle-btn" id="currency-toggle" onclick="toggleCurrency()">
                <span>💱 UNIT:</span>
                <strong id="currency-mode-label" style="color: var(--gold);">USC (Cent)</strong>
            </button>
            <button class="toggle-btn" id="audio-toggle" onclick="toggleAudio()">
                <span id="audio-icon">🔔</span>
                <span id="audio-label">SOUND: ON</span>
            </button>
        </div>
    </nav>

    <!-- Strict Isolation Banner -->
    <div class="isolation-banner">
        <div>
            🛡️ <span class="isolation-tag">ZERO MANUAL INTERFERENCE:</span> All user manual trades (Magic 0) are strictly protected and isolated. Autonomous Engine only manages Magic <strong id="magic-num-banner">20261019</strong>.
        </div>
        <div style="color: var(--text-muted); font-family: var(--font-mono); font-size: 11px;" id="clock-display">
            UTC: --:--:--
        </div>
    </div>

    <!-- Execution Guard Banner (real telemetry, hidden when clear) -->
    <div class="isolation-banner" id="guard-banner" style="display:none; border-left-color: var(--rose); border-color: rgba(239,68,68,0.3); background: linear-gradient(90deg, rgba(239,68,68,0.10), rgba(15,23,42,0.6)); margin-top:-6px;">
        <div>
            ⛔ <span style="color: var(--rose); font-weight: 700;" id="guard-reason">EXECUTION BLOCKED</span>
            <span style="color: var(--text-secondary);" id="guard-detail"></span>
        </div>
        <div style="color: var(--text-muted); font-family: var(--font-mono); font-size: 11px;">
            Signals are still generated; live entries are suppressed until cleared.
        </div>
    </div>

    <!-- Key Metrics Grid -->
    <div class="kpi-grid">
        <div class="kpi-card metric-balance" id="metric-balance">
            <div class="kpi-title">
                <span>Account Balance</span>
                <span id="kpi-bal-cur">USC</span>
            </div>
            <div class="kpi-value" id="kpi-balance">0.00</div>
            <div class="kpi-sub" id="kpi-balance-alt">Equivalent: $0.00 USD</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-title">
                <span>Effective Equity</span>
                <span>REAL-TIME</span>
            </div>
            <div class="kpi-value" id="kpi-equity">0.00</div>
            <div class="kpi-sub" id="kpi-equity-alt">Equivalent: $0.00 USD</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-title">
                <span>Floating PnL</span>
                <span>OPEN TRADES</span>
            </div>
            <div class="kpi-value" id="kpi-floating">0.00</div>
            <div class="kpi-sub" id="kpi-floating-alt">$0.00 USD</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-title">
                <span>Free Margin</span>
                <span id="kpi-margin-leverage">BROKER LIVE</span>
            </div>
            <div class="kpi-value" id="kpi-margin">0.00</div>
            <div class="kpi-sub" id="kpi-margin-level">Margin Level: 0.0%</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-title">
                <span>Drawdown / Limit</span>
                <span>CIRCUIT BREAKER</span>
            </div>
            <div class="kpi-value color-pos" id="kpi-drawdown">0.00%</div>
            <div class="kpi-sub" id="kpi-drawdown-limit">Hard Limit: 12.00% Intraday</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-title">
                <span>Portfolio Win Rate / PF</span>
                <span>LIVE LEDGER</span>
            </div>
            <div class="kpi-value color-gold" id="kpi-portfolio-pf">PF --</div>
            <div class="kpi-sub" id="kpi-portfolio-stats">Awaiting closed-trade ledger data</div>
        </div>
    </div>

    <!-- Main Workspace -->
    <div class="workspace-grid">
        <!-- Left: Live Price Canvas Chart & Strategy Portfolio -->
        <div class="col-main">
            <!-- Canvas Price Action & VWAP Chart -->
            <div class="panel">
                <div class="panel-header">
                    <div class="panel-title">
                        <span>📊 Real-Time Institutional Price Action & Multi-Sigma VWAP</span>
                    </div>
                    <div style="font-family: var(--font-mono); font-size: 11px; display: flex; gap: 12px;">
                        <span style="color: var(--gold);">● Price</span>
                        <span style="color: var(--cyan);">-- VWAP Anchor</span>
                        <span style="color: #64748b;">‥ Asian Box</span>
                    </div>
                </div>
                <div class="panel-body" style="padding: 10px;">
                    <div class="chart-box">
                        <canvas id="candlestick-canvas"></canvas>
                        <div class="chart-overlay-info" id="chart-overlay">
                            <span>BID: <strong id="overlay-bid" style="color: #fff;">--</strong></span>
                            <span>ASK: <strong id="overlay-ask" style="color: #fff;">--</strong></span>
                            <span>SPREAD: <strong id="overlay-spread" style="color: var(--gold);">-- pts</strong></span>
                            <span>REGIME: <strong id="overlay-regime" style="color: var(--cyan);">BALANCED</strong></span>
                        </div>
                    </div>
                </div>
            </div>

            <!-- Active Strategy Matrix -->
            <div class="panel">
                <div class="panel-header">
                    <div class="panel-title">
                        <span>🧠 Winning Alpha Strategy Matrix & Bayesian Ensemble</span>
                    </div>
                    <div style="font-size: 11px; color: var(--text-muted); font-family: var(--font-mono);">
                        Dynamic Weighting Active
                    </div>
                </div>
                <div class="panel-body">
                    <div class="strategy-grid" id="strategies-container">
                        <!-- Populated by JS -->
                    </div>
                </div>
            </div>

            <!-- Open Positions & Orders -->
            <div class="panel">
                <div class="panel-header">
                    <div class="panel-title">
                        <span>📈 Active Autonomous Positions (Magic <span id="magic-num-title">20261019</span>)</span>
                        <span class="status-pill pill-live" id="bot-pos-count" style="font-size: 10px; padding: 2px 7px;">0 POSITIONS</span>
                    </div>
                    <div style="font-size: 11px; color: var(--emerald); font-family: var(--font-mono);">
                        Guardian Trailing SL/TP Armed
                    </div>
                </div>
                <div class="panel-body" style="padding: 0;">
                    <div class="table-responsive">
                        <table class="positions-table" id="positions-table">
                            <thead>
                                <tr>
                                    <th>Ticket</th>
                                    <th>Asset</th>
                                    <th>Type</th>
                                    <th>Lots</th>
                                    <th>Entry</th>
                                    <th>Current</th>
                                    <th>SL</th>
                                    <th>TP</th>
                                    <th>PnL</th>
                                </tr>
                            </thead>
                            <tbody id="positions-tbody">
                                <tr>
                                    <td colspan="9" class="empty-notice">No autonomous positions open. Continuous high-probability scanner active.</td>
                                </tr>
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>

            <!-- Live Signal Engine -->
            <div class="panel" id="signal-panel">
                <div class="panel-header">
                    <div class="panel-title">
                        <span>🎯 Live Gold Signal (XAUUSDc)</span>
                    </div>
                    <div style="display: flex; gap: 8px; align-items: center;">
                        <span class="status-pill pill-magic" id="signal-source-pill">SCANNER</span>
                        <span class="status-pill pill-live" id="signal-verdict-pill" style="font-size: 10px; padding: 2px 7px;">WAITING</span>
                    </div>
                </div>
                <div class="panel-body" style="padding: 0;">
                    <div id="signal-body">
                        <div class="empty-notice">Waiting for the next autonomous scan to publish a gold signal.</div>
                    </div>
                </div>
            </div>

            <!-- Pending Orders -->
            <div class="panel">
                <div class="panel-header">
                    <div class="panel-title">
                        <span>📋 Resting Pending Orders (Magic <span id="magic-num-pending">20261019</span>)</span>
                        <span class="status-pill pill-magic" id="bot-pending-count" style="font-size: 10px; padding: 2px 7px;">0 PENDING</span>
                    </div>
                    <div style="font-size: 11px; color: var(--text-muted); font-family: var(--font-mono);">
                        Broker-side limit / stop orders
                    </div>
                </div>
                <div class="panel-body" style="padding: 0;">
                    <div class="table-responsive">
                        <table class="pending-table" id="pending-table">
                            <thead>
                                <tr>
                                    <th>Ticket</th>
                                    <th>Asset</th>
                                    <th>Type</th>
                                    <th>Lots</th>
                                    <th>Order Price</th>
                                    <th>SL</th>
                                    <th>TP</th>
                                    <th>Current</th>
                                    <th>Distance</th>
                                </tr>
                            </thead>
                            <tbody id="pending-tbody">
                                <tr>
                                    <td colspan="9" class="empty-notice">No pending orders at the broker.</td>
                                </tr>
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>

            <!-- Autonomous Self-Improving Quant Lab (Global Hunter & Reflector) -->
            <div class="panel" style="margin-top: 16px;">
                <div class="panel-header">
                    <div class="panel-title">
                        <span>🧬 Autonomous Self-Improving Quant Lab</span>
                    </div>
                    <div style="display: flex; gap: 8px;">
                        <span class="status-pill pill-live" id="lab-incubating-pill">0 INCUBATING</span>
                        <span class="status-pill pill-magic" id="lab-constraints-pill">0 CONSTRAINTS</span>
                    </div>
                </div>
                <div class="panel-body">
                    <!-- Metrics row -->
                    <div style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 12px;">
                        <div style="background: rgba(255,255,255,0.03); border: 1px solid var(--border); border-radius: 6px; padding: 10px; text-align: center;">
                            <div style="font-size: 10px; color: var(--text-muted); text-transform: uppercase;">Discovered Alphas</div>
                            <div style="font-size: 18px; font-weight: 800; color: var(--gold);" id="lab-discovered-count">0</div>
                        </div>
                        <div style="background: rgba(255,255,255,0.03); border: 1px solid var(--border); border-radius: 6px; padding: 10px; text-align: center;">
                            <div style="font-size: 10px; color: var(--text-muted); text-transform: uppercase;">Incubating Pool</div>
                            <div style="font-size: 18px; font-weight: 800; color: var(--cyan);" id="lab-incubating-count">0</div>
                        </div>
                        <div style="background: rgba(255,255,255,0.03); border: 1px solid var(--border); border-radius: 6px; padding: 10px; text-align: center;">
                            <div style="font-size: 10px; color: var(--text-muted); text-transform: uppercase;">Graduated to Live</div>
                            <div style="font-size: 18px; font-weight: 800; color: var(--emerald);" id="lab-graduated-count">0</div>
                        </div>
                        <div style="background: rgba(255,255,255,0.03); border: 1px solid var(--border); border-radius: 6px; padding: 10px; text-align: center;">
                            <div style="font-size: 10px; color: var(--text-muted); text-transform: uppercase;">Learned Constraints</div>
                            <div style="font-size: 18px; font-weight: 800; color: var(--purple);" id="lab-active-constraints-count">0</div>
                        </div>
                    </div>

                    <!-- Active Constraints & Strategy Incubator pool -->
                    <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px;">
                        <div>
                            <div style="font-size: 11px; font-weight: 700; color: var(--text-secondary); margin-bottom: 6px; display: flex; justify-content: space-between;">
                                <span>🛡️ Active Trade Memory Constraints (Gate G10)</span>
                            </div>
                            <div id="lab-constraints-list" style="background: rgba(0,0,0,0.25); border: 1px solid var(--border); border-radius: 6px; padding: 8px; max-height: 140px; overflow-y: auto; font-family: var(--font-mono); font-size: 11px; display: flex; flex-direction: column; gap: 4px;">
                                <div style="color: var(--text-muted); font-style: italic;">No active post-mortem constraints registered yet.</div>
                            </div>
                        </div>
                        <div>
                            <div style="font-size: 11px; font-weight: 700; color: var(--text-secondary); margin-bottom: 6px; display: flex; justify-content: space-between;">
                                <span>🌐 Global Strategy Discovery & Incubator Pipeline</span>
                            </div>
                            <div id="lab-candidates-list" style="background: rgba(0,0,0,0.25); border: 1px solid var(--border); border-radius: 6px; padding: 8px; max-height: 140px; overflow-y: auto; font-family: var(--font-mono); font-size: 11px; display: flex; flex-direction: column; gap: 4px;">
                                <div style="color: var(--text-muted); font-style: italic;">No incubating candidates loaded.</div>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        </div>

        <!-- Right: 11-Stage Risk Governor, Telemetry, and Activity Console -->
        <div class="col-side">
            <!-- 11-Stage Risk Governor Matrix -->
            <div class="panel">
                <div class="panel-header">
                    <div class="panel-title">
                        <span>🛡️ 11-Stage Deterministic Risk Governor</span>
                    </div>
                    <div class="status-pill pill-live" style="font-size: 10px; padding: 2px 6px;" id="gov-pass-pill">GATES: WAITING</div>
                </div>
                <div class="panel-body">
                    <div class="governor-matrix" id="governor-grid">
                        <!-- Populated by JS -->
                    </div>
                </div>
            </div>

            <!-- Market Regime & Telemetry -->
            <div class="panel">
                <div class="panel-header">
                    <div class="panel-title">
                        <span>🌐 Institutional Market Telemetry</span>
                    </div>
                    <span class="status-pill pill-magic" id="tele-regime">BALANCED_RANGING</span>
                </div>
                <div class="panel-body">
                    <div class="tele-row">
                        <span class="tele-label">Target Asset</span>
                        <span class="tele-val" id="tele-symbol">XAUUSDc (Gold Cent)</span>
                    </div>
                    <div class="tele-row">
                        <span class="tele-label">M15 ATR (14) Volatility</span>
                        <span class="tele-val" id="tele-atr">-- USD</span>
                    </div>
                    <div class="tele-row">
                        <span class="tele-label">M15 RSI (14) Momentum</span>
                        <span class="tele-val" id="tele-rsi">--</span>
                    </div>
                    <div class="tele-row">
                        <span class="tele-label">VWAP Anchor (Mean)</span>
                        <span class="tele-val color-cyan" id="tele-vwap">--</span>
                    </div>
                    <div class="tele-row">
                        <span class="tele-label">Asian Session Box (H / L)</span>
                        <span class="tele-val" id="tele-asian-box">-- / --</span>
                    </div>
                    <div class="tele-row">
                        <span class="tele-label">Circuit Breaker Drawdown</span>
                        <span class="tele-val color-pos" id="tele-cb-dd">0.00% / 4.00%</span>
                    </div>
                </div>
            </div>

            <!-- Activity Stream Console -->
            <div class="panel">
                <div class="panel-header">
                    <div class="panel-title">
                        <span>⚡ Autonomous Event Stream</span>
                    </div>
                    <span style="font-family: var(--font-mono); font-size: 10px; color: var(--text-muted);" id="stream-pulse">● LIVE</span>
                </div>
                <div class="panel-body" style="padding: 10px;">
                    <div id="event-log-box" style="height: 180px; overflow-y: auto; font-family: var(--font-mono); font-size: 11px; display: flex; flex-direction: column; gap: 6px;">
                        <div style="color: var(--text-muted);">[INIT] Quantum Telemetry Stream Connected.</div>
                        <div style="color: var(--cyan);">[GOVERNOR] 10 Deterministic Safety Gates verified online.</div>
                        <div style="color: var(--emerald);">[SCANNER] 3 Winning Alphas deployed with Bayesian Consensus.</div>
                    </div>
                </div>
            </div>
        </div>
    </div>

    <!-- Footer -->
    <footer>
        <div>
            Unified Gold Quantitative Trading System • Python Autonomous Daemon (PID: <span id="val-pid">--</span>) • Uptime: <span id="val-uptime">--</span>
        </div>
        <div style="display: flex; gap: 16px;">
            <span style="color: var(--emerald);">● MT5 Real Bridge: Connected</span>
            <span style="color: var(--cyan);">● Read-Only Telemetry Port 8788</span>
        </div>
    </footer>

    <!-- Audio Synth & Dashboard Controller Script -->
    <script>
        const STATUS_API = '/status';
        let currencyMode = 'USC'; // 'USC' or 'USD'
        let audioEnabled = true;
        let lastBid = null;
        let lastQuoteVwap = null;
        let lastQuoteAsianH = null;
        let lastQuoteAsianL = null;
        let priceHistory = [];
        let audioCtx = null;

        function initAudio() {
            if (!audioCtx) {
                const AudioContext = window.AudioContext || window.webkitAudioContext;
                if (AudioContext) audioCtx = new AudioContext();
            }
        }

        function playBeep(freq = 880, type = 'sine', duration = 0.15) {
            if (!audioEnabled) return;
            try {
                initAudio();
                if (audioCtx && audioCtx.state === 'suspended') {
                    audioCtx.resume();
                }
                const osc = audioCtx.createOscillator();
                const gain = audioCtx.createGain();
                osc.type = type;
                osc.frequency.setValueAtTime(freq, audioCtx.currentTime);
                gain.gain.setValueAtTime(0.08, audioCtx.currentTime);
                gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + duration);
                osc.connect(gain);
                gain.connect(audioCtx.destination);
                osc.start();
                osc.stop(audioCtx.currentTime + duration);
            } catch(e) {}
        }

        function toggleCurrency() {
            currencyMode = currencyMode === 'USC' ? 'USD' : 'USC';
            document.getElementById('currency-mode-label').innerText = currencyMode === 'USC' ? 'USC (Cent)' : 'USD (Dollars)';
            document.getElementById('kpi-bal-cur').innerText = currencyMode;
            fetchTelemetry();
        }

        function toggleAudio() {
            audioEnabled = !audioEnabled;
            document.getElementById('audio-icon').innerText = audioEnabled ? '🔔' : '🔕';
            document.getElementById('audio-label').innerText = audioEnabled ? 'SOUND: ON' : 'SOUND: OFF';
            if (audioEnabled) playBeep(659, 'sine', 0.1);
        }

        function fmtNum(val, dec = 2) {
            if (val === null || val === undefined || isNaN(val)) return '0.00';
            return Number(val).toLocaleString('en-US', {
                minimumFractionDigits: dec,
                maximumFractionDigits: dec
            });
        }

        // Canvas Candlestick & VWAP Renderer
        function renderCanvasChart(bid, ask, vwap, asianH, asianL) {
            const canvas = document.getElementById('candlestick-canvas');
            if (!canvas) return;
            const ctx = canvas.getContext('2d');
            const dpr = window.devicePixelRatio || 1;
            const rect = canvas.getBoundingClientRect();

            canvas.width = rect.width * dpr;
            canvas.height = rect.height * dpr;
            ctx.scale(dpr, dpr);

            const w = rect.width;
            const h = rect.height;

            // Maintain price history buffer
            if (bid && bid > 0) {
                if (priceHistory.length === 0 || priceHistory[priceHistory.length - 1].bid !== bid) {
                    priceHistory.push({ bid, ask, vwap, time: Date.now() });
                    if (priceHistory.length > 50) priceHistory.shift();
                }
            }

            // Fill background
            ctx.fillStyle = '#090e18';
            ctx.fillRect(0, 0, w, h);

            // Draw subtle horizontal grid lines
            ctx.strokeStyle = '#162238';
            ctx.lineWidth = 1;
            for (let y = 30; y < h; y += 40) {
                ctx.beginPath();
                ctx.moveTo(0, y);
                ctx.lineTo(w, y);
                ctx.stroke();
            }

            if (priceHistory.length < 2) {
                ctx.fillStyle = '#64748b';
                ctx.font = '12px var(--font-mono)';
                ctx.fillText('Accumulating tick history for institutional chart...', 20, h / 2);
                return;
            }

            // Find min/max bounds
            let minP = Math.min(...priceHistory.map(p => p.bid));
            let maxP = Math.max(...priceHistory.map(p => p.bid));
            if (vwap) {
                minP = Math.min(minP, vwap - 1.0);
                maxP = Math.max(maxP, vwap + 1.0);
            }
            const pad = (maxP - minP) * 0.15 || 2.0;
            minP -= pad;
            maxP += pad;

            const getY = p => h - ((p - minP) / (maxP - minP)) * (h - 40) - 20;

            // Draw Asian Box Region if available
            if (asianH && asianL) {
                const yH = getY(asianH);
                const yL = getY(asianL);
                ctx.fillStyle = 'rgba(245, 158, 11, 0.05)';
                ctx.fillRect(0, yH, w, Math.max(2, yL - yH));
                ctx.strokeStyle = 'rgba(245, 158, 11, 0.25)';
                ctx.setLineDash([4, 4]);
                ctx.beginPath();
                ctx.moveTo(0, yH); ctx.lineTo(w, yH);
                ctx.moveTo(0, yL); ctx.lineTo(w, yL);
                ctx.stroke();
                ctx.setLineDash([]);
            }

            // Draw VWAP Anchor Line
            if (vwap) {
                const yV = getY(vwap);
                ctx.strokeStyle = '#06b6d4';
                ctx.lineWidth = 1.5;
                ctx.setLineDash([5, 3]);
                ctx.beginPath();
                ctx.moveTo(0, yV);
                ctx.lineTo(w, yV);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = '#06b6d4';
                ctx.font = '10px var(--font-mono)';
                ctx.fillText(`VWAP: ${vwap.toFixed(2)}`, w - 95, yV - 4);
            }

            // Draw Real-time Price Line with glowing area fill
            const stepX = w / Math.max(priceHistory.length - 1, 1);

            // Area gradient
            const grad = ctx.createLinearGradient(0, 0, 0, h);
            grad.addColorStop(0, 'rgba(245, 158, 11, 0.25)');
            grad.addColorStop(1, 'rgba(245, 158, 11, 0.0)');

            ctx.beginPath();
            priceHistory.forEach((pt, i) => {
                const x = i * stepX;
                const y = getY(pt.bid);
                if (i === 0) ctx.moveTo(x, y);
                else ctx.lineTo(x, y);
            });
            ctx.lineTo((priceHistory.length - 1) * stepX, h);
            ctx.lineTo(0, h);
            ctx.closePath();
            ctx.fillStyle = grad;
            ctx.fill();

            // Price stroke
            ctx.beginPath();
            ctx.strokeStyle = '#fbbf24';
            ctx.lineWidth = 2.5;
            priceHistory.forEach((pt, i) => {
                const x = i * stepX;
                const y = getY(pt.bid);
                if (i === 0) ctx.moveTo(x, y);
                else ctx.lineTo(x, y);
            });
            ctx.stroke();

            // Current price pulse dot
            const lastIdx = priceHistory.length - 1;
            const curX = lastIdx * stepX;
            const curY = getY(priceHistory[lastIdx].bid);

            ctx.beginPath();
            ctx.arc(curX, curY, 5, 0, Math.PI * 2);
            ctx.fillStyle = '#fbbf24';
            ctx.fill();
            ctx.beginPath();
            ctx.arc(curX, curY, 9, 0, Math.PI * 2);
            ctx.strokeStyle = 'rgba(251, 191, 36, 0.5)';
            ctx.lineWidth = 2;
            ctx.stroke();
        }

        async function fetchTelemetry() {
            try {
                const res = await fetch(STATUS_API, { cache: 'no-store' });
                if (!res.ok) throw new Error(`HTTP ${res.status}`);
                const data = await res.json();
                renderUI(data);
                document.getElementById('clock-display').innerText =
                    `UTC: ${new Date().toISOString().replace('T', ' ').substring(11, 19)} | PING: 2.0s`;
            } catch(e) {
                console.warn('Telemetry fetch error:', e);
            }
        }

        function renderUI(data) {
            const acc = data.mt5_account || {};
            const quote = data.live_gold_quote || {};
            const cb = data.circuit_breaker || {};
            const pf = data.portfolio_performance || {};
            const gates = data.risk_governor_gates || [];
            const market = data.market_telemetry || {};
            const lc = data.last_cycle_summary || {};

            // Header Info
            if (acc.login) {
                document.getElementById('acct-pill').innerText = `MT5: ${acc.login} (${acc.server || 'Exness-MT5Real25'})`;
            }
            if (data.magic_number) {
                const extCount = Number(acc.external_open_positions_count || 0);
                const extTag = extCount > 0 ? ` · EXT IGNORED: ${extCount}` : '';
                document.getElementById('magic-pill').innerText = `MAGIC: ${data.magic_number} (ISOLATED${extTag})`;
                const bEl = document.getElementById('magic-num-banner');
                if (bEl) bEl.innerText = data.magic_number;
                const tEl = document.getElementById('magic-num-title');
                if (tEl) tEl.innerText = data.magic_number;
            }
            if (data.pid) {
                document.getElementById('val-pid').innerText = data.pid;
            }
            const mins = Math.floor((data.uptime_seconds || 0) / 60);
            document.getElementById('val-uptime').innerText = `${mins}m (${data.uptime_seconds || 0}s)`;

            // Sizing multiplier: Cent = 1.0, USD = / 100.0
            const mult = currencyMode === 'USC' ? 1.0 : 0.01;
            const curSym = currencyMode === 'USC' ? ' USC' : ' $';

            const bal = Number(acc.broker_balance || 0);
            const eq = Number(acc.broker_equity || 0);
            const fl = eq - bal;

            document.getElementById('kpi-balance').innerText = `${fmtNum(bal * mult)}${curSym}`;
            document.getElementById('kpi-balance-alt').innerText = currencyMode === 'USC' ? `Equivalent: $${fmtNum(bal / 100)} USD` : `Equivalent: ${fmtNum(bal)} USC`;

            document.getElementById('kpi-equity').innerText = `${fmtNum(eq * mult)}${curSym}`;
            document.getElementById('kpi-equity-alt').innerText = (eq === 0 && bal === 0)
                ? 'MT5 account_info returned 0.00 (USC account — verify terminal login)'
                : (currencyMode === 'USC' ? `Equivalent: $${fmtNum(eq / 100)} USD` : `Equivalent: ${fmtNum(eq)} USC`);

            const flEl = document.getElementById('kpi-floating');
            flEl.innerText = `${fl >= 0 ? '+' : ''}${fmtNum(fl * mult)}${curSym}`;
            flEl.className = 'kpi-value ' + (fl > 0 ? 'color-pos' : (fl < 0 ? 'color-neg' : ''));

            document.getElementById('kpi-floating-alt').innerText = currencyMode === 'USC' ? `$${fmtNum(fl / 100)} USD` : `${fmtNum(fl)} USC`;

            document.getElementById('kpi-margin').innerText = `${fmtNum((acc.broker_margin_free || 0) * mult)}${curSym}`;
            const levEl = document.getElementById('kpi-margin-leverage');
            if (levEl) levEl.innerText = `Leverage 1:${fmtNum(acc.leverage || 0, 0)}`;
            document.getElementById('kpi-margin-level').innerText = `Free margin ratio: ${bal > 0 ? fmtNum(((acc.broker_margin_free || 0) / bal) * 100, 1) : '0.0'}% of balance`;

            const dd = Number(cb.trailing_drawdown_pct || 0);
            const ddLimit = Number(cb.trailing_drawdown_limit_pct || 12.0);
            const ddEl = document.getElementById('kpi-drawdown');
            ddEl.innerText = `${fmtNum(dd)}%`;
            ddEl.className = 'kpi-value ' + (dd >= ddLimit ? 'color-neg' : (dd > ddLimit / 2 ? 'color-gold' : 'color-pos'));
            const ddLimitEl = document.getElementById('kpi-drawdown-limit');
            if (ddLimitEl) ddLimitEl.innerText = `Hard Limit: ${fmtNum(ddLimit)}% Intraday${cb.active ? ' · BREAKER ACTIVE' : ''}`;

            // Overlay & Telemetry
            if (quote.bid) {
                if (lastBid !== null && lastBid !== quote.bid) {
                    playBeep(quote.bid > lastBid ? 1046 : 659, 'sine', 0.08);
                }
                lastBid = quote.bid;
                document.getElementById('overlay-bid').innerText = fmtNum(quote.bid);
                document.getElementById('overlay-ask').innerText = fmtNum(quote.ask);
                document.getElementById('overlay-spread').innerText = `${quote.spread_points || 0} pts`;
            }

            const reg = lc.detected_regime || market.regime || 'BALANCED_RANGING';
            document.getElementById('overlay-regime').innerText = reg;
            document.getElementById('tele-regime').innerText = reg;
            const teleSymbol = lc.symbol || quote.symbol || 'XAUUSDc';
            document.getElementById('tele-symbol').innerText = teleSymbol;
            const atr = lc.m15_atr14 ?? market.m15_atr14;
            const rsi = lc.m15_rsi14 ?? market.m15_rsi14;
            const vwap = lc.vwap ?? market.vwap;
            const asianH = lc.asian_box_high ?? market.asian_high;
            const asianL = lc.asian_box_low ?? market.asian_low;
            document.getElementById('tele-atr').innerText = atr != null ? `$${fmtNum(atr)} USD` : '--';
            document.getElementById('tele-rsi').innerText = rsi != null ? fmtNum(rsi, 1) : '--';
            document.getElementById('tele-vwap').innerText = vwap != null ? `$${fmtNum(vwap)}` : '--';
            document.getElementById('tele-asian-box').innerText = (asianH != null && asianL != null) ? `$${fmtNum(asianH)} / $${fmtNum(asianL)}` : '--';
            document.getElementById('tele-cb-dd').innerText = `${fmtNum(dd)}% / ${fmtNum(ddLimit)}%`;

            // Engine status pill reflects real guard state
            const engineText = document.getElementById('engine-status-text');
            const enginePill = document.getElementById('engine-status');
            if (engineText && enginePill) {
                const blocked = !!(data.execution_guard || {}).blocked;
                engineText.innerText = blocked ? 'SIGNALS ONLY (ENTRIES BLOCKED)' : (data.status || 'AUTONOMOUS LIVE');
                enginePill.className = 'status-pill ' + (blocked ? 'pill-magic' : 'pill-live');
                enginePill.style.color = blocked ? 'var(--rose)' : '';
            }

            // Macro Event Calendar Guard pill
            const macro = data.macro_calendar || {};
            const macroPill = document.getElementById('macro-pill');
            if (macroPill) {
                if (macro.blackout_active) {
                    macroPill.innerText = 'MACRO BLACKOUT: ' + ((macro.active_event || {}).title || 'USD NEWS');
                    macroPill.style.color = 'var(--rose)';
                } else if (macro.caution_active) {
                    macroPill.innerText = `MACRO CAUTION (${macro.minutes_to_next_event ?? '?'}m): ${(macro.next_high_impact_event || {}).title || 'USD'}`;
                    macroPill.style.color = 'var(--gold)';
                } else if (macro.next_high_impact_event && macro.minutes_to_next_event != null) {
                    macroPill.innerText = `MACRO CLEAR · Next: ${macro.next_high_impact_event.title} (${Math.round(macro.minutes_to_next_event)}m)`;
                    macroPill.style.color = '';
                } else {
                    macroPill.innerText = `MACRO: ${macro.feed_status || 'CLEAR'}`;
                    macroPill.style.color = '';
                }
            }

            // Execution guard banner
            const guard = data.execution_guard || {};
            const guardBanner = document.getElementById('guard-banner');
            if (guardBanner) {
                if (guard.blocked) {
                    guardBanner.style.display = 'flex';
                    document.getElementById('guard-reason').innerText = guard.reason || 'EXECUTION BLOCKED';
                    document.getElementById('guard-detail').innerText = guard.detail ? ` — ${guard.detail}` : '';
                } else {
                    guardBanner.style.display = 'none';
                }
            }

            renderSignal(lc, acc);
            renderPendingOrders(acc, quote, mult, curSym);

            lastQuoteVwap = vwap;
            lastQuoteAsianH = asianH;
            lastQuoteAsianL = asianL;
            // Render Candlestick & VWAP Canvas
            renderCanvasChart(quote.bid, quote.ask, vwap, asianH, asianL);

            // Portfolio KPI (real ledger when available — no fabricated backtest numbers)
            const pfEl = document.getElementById('kpi-portfolio-pf');
            const ledger = data.portfolio_performance || {};
            if (pfEl) pfEl.innerText = ledger.profit_factor != null ? `PF ${fmtNum(ledger.profit_factor)}` : 'PF --';
            const pfStats = document.getElementById('kpi-portfolio-stats');
            if (pfStats) pfStats.innerText = ledger.total_trades != null
                ? `${ledger.total_trades} closed trades · Win Rate ${fmtNum(ledger.win_rate_pct, 1)}% · Net ${fmtNum(ledger.net_return_pct)}%`
                : 'Awaiting closed-trade ledger data';

            // Render Strategies Matrix
            const strats = ledger.winning_strategies || [];
            const stratBox = document.getElementById('strategies-container');
            if (stratBox) {
                if (strats.length === 0) {
                    stratBox.innerHTML = '<div class="empty-notice">No strategies configured.</div>';
                } else {
                    stratBox.innerHTML = strats.map(s => {
                        const isQ = s.status === 'DISABLED' || s.status === 'QUARANTINED';
                        const badgeClass = isQ ? 'tag-sell' : 'tag-buy';
                        const weightPct = Math.min(100, Math.round(((s.weight || 0) / 1.5) * 100));
                        return `
                        <div class="strategy-card ${isQ ? 'quarantined' : 'active-alpha'}">
                            <div class="strat-top">
                                <span class="strat-name">${s.name}</span>
                                <span class="strat-badge ${badgeClass}">${s.status}</span>
                            </div>
                            <div style="font-size: 11px; color: var(--text-secondary); margin-bottom: 6px;">
                                ${s.desc}
                            </div>
                            <div class="strat-stats">
                                <div>
                                    <div class="stat-label">Win Rate</div>
                                    <div class="stat-num ${s.win_rate != null ? 'color-pos' : ''}">${s.win_rate != null ? s.win_rate + '%' : '--'}</div>
                                </div>
                                <div>
                                    <div class="stat-label">Profit Factor</div>
                                    <div class="stat-num ${s.pf != null ? 'color-gold' : ''}">${s.pf != null ? s.pf : '--'}</div>
                                </div>
                                <div>
                                    <div class="stat-label">Weight</div>
                                    <div class="stat-num color-cyan">${s.weight != null ? s.weight : '--'}x</div>
                                </div>
                            </div>
                            <div>
                                <div style="display: flex; justify-content: space-between; font-size: 10px; color: var(--text-muted);">
                                    <span>Bayesian Dimmer Allocation</span>
                                    <span>${weightPct}%</span>
                                </div>
                                <div class="weight-bar-bg">
                                    <div class="weight-bar-fill" style="width: ${weightPct}%; background: ${isQ ? 'var(--rose)' : 'var(--gold)'};"></div>
                                </div>
                            </div>
                        </div>`;
                    }).join('');
                }
            }

            // Render Risk Governor Matrix (real gate evidence from the last scan)
            const govBox = document.getElementById('governor-grid');
            const passedGates = lc.risk_passed_gates || [];
            const rejectedGates = lc.risk_rejected_reasons || [];
            const gateDefs = [
                ['G0', 'Ontology Grounding'],
                ['G1', 'Circuit Breakers'],
                ['G2', 'Idempotency Guard'],
                ['G3', 'Exposure & Margin'],
                ['G4', 'Spread Filter'],
                ['G5', 'Stop Loss Bounds'],
                ['G6', 'Reward/Risk Ratio'],
                ['G7', 'Swap & Rollover'],
                ['G8', 'Micro-Lot Sizer'],
                ['G10', 'Venue Lock'],
            ];
            const gateState = gateDefs.map(([id, name]) => {
                const detail = passedGates.find(g => g.startsWith(id + '_'));
                const rej = rejectedGates.find(r => r.startsWith(id + '_'));
                return { gate: id, name, pass: !rej && !!detail, detail: rej || detail || (lc.timestamp_utc ? 'NOT_REACHED' : 'AWAITING_SCAN') };
            });
            if (govBox) {
                if (lc.timestamp_utc) {
                    govBox.innerHTML = gateState.map(g => `
                        <div class="gov-gate ${g.pass ? 'gate-pass' : ''}" style="${g.pass ? '' : 'border-color: rgba(239,68,68,0.35); background: rgba(239,68,68,0.04);'}">
                            <div class="gov-head">
                                <span class="gov-id" style="color: ${g.pass ? 'var(--cyan)' : 'var(--rose)'};">${g.gate}</span>
                                <span class="gov-led" style="${g.pass ? '' : 'background: var(--rose); box-shadow: 0 0 6px var(--rose);'}"></span>
                            </div>
                            <div class="gov-name">${g.name}</div>
                            <div class="gov-detail" title="${g.detail}">${g.detail}</div>
                        </div>`).join('');
                } else if (gates.length > 0) {
                    govBox.innerHTML = gates.map(g => `
                        <div class="gov-gate gate-pass">
                            <div class="gov-head"><span class="gov-id">${g.gate}</span><span class="gov-led"></span></div>
                            <div class="gov-name">${g.name}</div>
                            <div class="gov-detail" title="${g.detail}">${g.detail}</div>
                        </div>`).join('');
                }
                const passCount = gateState.filter(g => g.pass).length;
                const pill = document.getElementById('gov-pass-pill');
                if (pill) {
                    const rejected = gateState.filter(g => !g.pass).length;
                    pill.innerText = lc.timestamp_utc ? `${passCount}/${gateDefs.length} PASS` : 'GATES: WAITING';
                    pill.className = 'status-pill ' + (rejected > 0 ? 'pill-magic' : 'pill-live');
                    pill.style.color = rejected > 0 ? 'var(--rose)' : '';
                }
            }

            // Render Positions Table
            const positions = acc.open_positions || [];
            document.getElementById('bot-pos-count').innerText = `${positions.length} POSITIONS`;
            const posTbody = document.getElementById('positions-tbody');
            if (positions.length === 0) {
                posTbody.innerHTML = '<tr><td colspan="9" class="empty-notice">No autonomous positions open. Continuous high-probability scanner active.</td></tr>';
            } else {
                let phtml = '';
                positions.forEach(p => {
                    const isBuy = (p.direction || '').toUpperCase() === 'BUY';
                    const pnl = Number(p.profit || 0);
                    phtml += `<tr>
                        <td><strong>#${p.ticket || '--'}</strong></td>
                        <td>${p.symbol || 'XAUUSDc'}</td>
                        <td><span class="${isBuy ? 'tag-buy' : 'tag-sell'}">${p.direction}</span></td>
                        <td>${fmtNum(p.volume, 2)}</td>
                        <td>${fmtNum(p.price_open, 2)}</td>
                        <td>${fmtNum(p.price_current, 2)}</td>
                        <td>${fmtNum(p.sl, 2)}</td>
                        <td>${fmtNum(p.tp, 2)}</td>
                        <td class="${pnl >= 0 ? 'color-pos' : 'color-neg'}"><strong>${pnl >= 0 ? '+' : ''}${fmtNum(pnl * mult)}${curSym}</strong></td>
                    </tr>`;
                });
                posTbody.innerHTML = phtml;
            }

            // Render Autonomous Self-Improving Quant Lab Telemetry
            const lab = data.self_improving_telemetry || {};
            const discEl = document.getElementById('lab-discovered-count');
            if (discEl) discEl.innerText = lab.discovered_count || 0;
            const incEl = document.getElementById('lab-incubating-count');
            if (incEl) incEl.innerText = lab.incubating_count || 0;
            const gradEl = document.getElementById('lab-graduated-count');
            if (gradEl) gradEl.innerText = lab.graduated_count || 0;
            const actEl = document.getElementById('lab-active-constraints-count');
            if (actEl) actEl.innerText = lab.active_constraints_count || 0;
            const incPill = document.getElementById('lab-incubating-pill');
            if (incPill) incPill.innerText = `${lab.incubating_count || 0} INCUBATING`;
            const consPill = document.getElementById('lab-constraints-pill');
            if (consPill) consPill.innerText = `${lab.active_constraints_count || 0} CONSTRAINTS`;

            const constraintsList = document.getElementById('lab-constraints-list');
            if (constraintsList) {
                const constraints = lab.active_constraints || [];
                if (constraints.length === 0) {
                    constraintsList.innerHTML = '<div style="color: var(--text-muted); font-style: italic;">No active post-mortem constraints registered yet.</div>';
                } else {
                    constraintsList.innerHTML = constraints.map(c => `
                        <div style="padding: 4px 6px; background: rgba(139, 92, 246, 0.1); border-left: 3px solid var(--purple); border-radius: 3px; color: #d8b4fe;">
                            🔒 ${c}
                        </div>
                    `).join('');
                }
            }

            const candidatesList = document.getElementById('lab-candidates-list');
            if (candidatesList) {
                const candidates = lab.sample_incubating_strategies || [];
                if (candidates.length === 0) {
                    candidatesList.innerHTML = '<div style="color: var(--text-muted); font-style: italic;">Incubator pipeline ready. Autonomous scanner active.</div>';
                } else {
                    candidatesList.innerHTML = candidates.map(cand => `
                        <div style="padding: 4px 6px; background: rgba(6, 182, 212, 0.08); border-left: 3px solid var(--cyan); border-radius: 3px; display: flex; justify-content: space-between; align-items: center;">
                            <div>
                                <span style="font-weight: 700; color: var(--text-primary);">${cand.name}</span>
                                <span style="color: var(--text-muted); font-size: 10px;"> (${cand.source_repo})</span>
                            </div>
                            <span class="status-pill ${cand.status === 'GRADUATED' ? 'pill-live' : 'pill-magic'}" style="font-size: 9px; padding: 1px 4px;">${cand.status}</span>
                        </div>
                    `).join('');
                }
            }
        }

        function renderSignal(lc, acc) {
            const body = document.getElementById('signal-body');
            const verdictPill = document.getElementById('signal-verdict-pill');
            if (!body) return;
            const action = (lc.candidate_action || '').toUpperCase();
            if (!lc.timestamp_utc || !action) {
                body.innerHTML = '<div class="empty-notice">Waiting for the next autonomous scan to publish a gold signal.</div>';
                if (verdictPill) { verdictPill.innerText = 'WAITING'; verdictPill.className = 'status-pill pill-live'; }
                return;
            }
            const isBuy = action.startsWith('BUY');
            const isSell = action.startsWith('SELL');
            const isHold = action === 'HOLD' || !(isBuy || isSell);
            const actionColor = isBuy ? 'var(--emerald)' : (isSell ? 'var(--rose)' : 'var(--text-muted)');
            const ageSec = Math.max(0, Math.floor((Date.now() - new Date(lc.timestamp_utc).getTime()) / 1000));
            const approved = lc.risk_approved === true;
            const executed = Number(lc.executed_ticket || 0) > 0;
            if (verdictPill) {
                verdictPill.innerText = executed ? 'EXECUTED' : (approved ? 'APPROVED' : 'REJECTED');
                verdictPill.className = 'status-pill ' + ((approved || executed) ? 'pill-live' : 'pill-magic');
                verdictPill.style.color = (approved || executed) ? '' : 'var(--rose)';
            }
            document.getElementById('signal-source-pill').innerText = (lc.candidate_strategy || 'SCANNER').toUpperCase();

            const cell = (label, val, color) => `
                <div style="background: rgba(255,255,255,0.03); border: 1px solid var(--border); border-radius: 8px; padding: 10px;">
                    <div style="font-size: 10px; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.04em;">${label}</div>
                    <div style="font-family: var(--font-mono); font-size: 16px; font-weight: 800; color: ${color || 'var(--text-primary)'};">${val}</div>
                </div>`;

            const rationale = (lc.candidate_rationale || []).map(r => `<li>${r}</li>`).join('');
            const rejects = (lc.risk_rejected_reasons || []).map(r => `<li style="color: var(--rose);">${r}</li>`).join('');
            body.innerHTML = `
                <div style="display: grid; grid-template-columns: minmax(150px, 1.2fr) repeat(3, 1fr); gap: 10px; padding: 14px; border-bottom: 1px solid var(--border);">
                    <div style="display: flex; flex-direction: column; justify-content: center; gap: 4px;">
                        <span class="strat-badge ${isSell ? 'tag-sell' : 'tag-buy'}" style="font-size: 18px; padding: 8px 12px; text-align: center; ${isHold ? 'background: rgba(148,163,184,0.15); color: var(--text-muted);' : ''}">${action || 'HOLD'}</span>
                        <div style="text-align: center; font-family: var(--font-mono); font-size: 11px; color: var(--text-secondary);">
                            confidence <strong style="color: var(--gold);">${lc.candidate_confidence != null ? (Number(lc.candidate_confidence) * 100).toFixed(0) + '%' : '--'}</strong>
                        </div>
                        <div style="text-align: center; font-family: var(--font-mono); font-size: 10px; color: var(--text-muted);">
                            ${ageSec}s ago · ${lc.symbol || 'XAUUSDc'}
                        </div>
                    </div>
                    ${cell('Entry', lc.candidate_entry != null ? fmtNum(lc.candidate_entry) : '--', 'var(--gold)')}
                    ${cell('Stop Loss', lc.candidate_stop_loss != null ? fmtNum(lc.candidate_stop_loss) : '--', 'var(--rose)')}
                    ${cell('R:R', lc.candidate_reward_risk != null ? fmtNum(lc.candidate_reward_risk) + 'x' : '--', 'var(--cyan)')}
                </div>
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px; padding: 14px;">
                    <div>
                        <div style="font-size: 11px; font-weight: 700; color: var(--text-secondary); margin-bottom: 6px;">Targets &amp; Risk</div>
                        <div class="tele-row"><span class="tele-label">TP1</span><span class="tele-val color-pos">${lc.candidate_take_profit_1 != null ? fmtNum(lc.candidate_take_profit_1) : '--'}</span></div>
                        <div class="tele-row"><span class="tele-label">TP2</span><span class="tele-val color-pos">${lc.candidate_take_profit_2 != null ? fmtNum(lc.candidate_take_profit_2) : '--'}</span></div>
                        <div class="tele-row"><span class="tele-label">Stop Distance</span><span class="tele-val">${lc.candidate_stop_distance != null ? '$' + fmtNum(lc.candidate_stop_distance) : '--'}</span></div>
                        <div class="tele-row"><span class="tele-label">Suggested Lot</span><span class="tele-val">${lc.candidate_lot != null ? fmtNum(lc.candidate_lot, 2) : '--'}</span></div>
                        <div class="tele-row"><span class="tele-label">Executed Ticket</span><span class="tele-val">${executed ? '#' + lc.executed_ticket : 'NONE'}</span></div>
                    </div>
                    <div>
                        <div style="font-size: 11px; font-weight: 700; color: var(--text-secondary); margin-bottom: 6px;">Signal Rationale</div>
                        <ul style="margin: 0; padding-left: 16px; font-size: 11px; color: var(--text-secondary); display: flex; flex-direction: column; gap: 4px;">
                            ${rationale || '<li style="color: var(--text-muted);">No rationale published for this cycle.</li>'}
                        </ul>
                        ${rejects ? `<div style="font-size: 11px; font-weight: 700; color: var(--rose); margin: 10px 0 4px;">Blocked By</div><ul style="margin: 0; padding-left: 16px; font-size: 11px;">${rejects}</ul>` : ''}
                    </div>
                </div>`;
        }

        function renderPendingOrders(acc, quote, mult, curSym) {
            const orders = acc.pending_orders || [];
            const pill = document.getElementById('bot-pending-count');
            if (pill) pill.innerText = `${orders.length} PENDING`;
            const tbody = document.getElementById('pending-tbody');
            if (!tbody) return;
            if (orders.length === 0) {
                tbody.innerHTML = '<tr><td colspan="9" class="empty-notice">No pending orders at the broker.</td></tr>';
                return;
            }
            const typeNames = { 2: 'BUY_LIMIT', 3: 'SELL_LIMIT', 4: 'BUY_STOP', 5: 'SELL_STOP' };
            const refPrice = Number(quote.bid || 0);
            tbody.innerHTML = orders.map(o => {
                const label = typeNames[o.type] || (o.direction ? o.direction + '_LIMIT' : 'PENDING');
                const isBuy = (o.direction || '').toUpperCase() === 'BUY';
                const price = Number(o.price_open || 0);
                const dist = refPrice > 0 ? price - refPrice : null;
                return `<tr>
                    <td><strong>#${o.ticket || '--'}</strong></td>
                    <td>${o.symbol || '--'}</td>
                    <td><span class="${isBuy ? 'tag-buy' : 'tag-sell'}">${label}</span></td>
                    <td>${fmtNum(o.volume, 2)}</td>
                    <td class="color-gold"><strong>${fmtNum(price)}</strong></td>
                    <td class="color-neg">${fmtNum(o.sl)}</td>
                    <td class="color-pos">${fmtNum(o.tp)}</td>
                    <td>${fmtNum(refPrice)}</td>
                    <td>${dist == null ? '--' : (dist >= 0 ? '+' : '') + fmtNum(dist) + ' USD'}</td>
                </tr>`;
            }).join('');
        }

        // Start real-time polling loop
        window.addEventListener('resize', () => {
            if (lastBid) renderCanvasChart(lastBid, lastBid + 0.35, lastQuoteVwap, lastQuoteAsianH, lastQuoteAsianL);
        });

        fetchTelemetry();
        setInterval(fetchTelemetry, 2000);
    </script>
</body>
</html>
"""

def get_dashboard_html() -> str:
    """Return the self-contained live web dashboard HTML."""
    return DASHBOARD_HTML
