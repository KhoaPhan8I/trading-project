# AGI Trading Terminal — Web App Giao Dịch Riêng (Local)

Web app giao dịch **riêng** (browser UI + backend cục bộ), **không phải EA/chart MT5**. Ứng dụng tổng hợp dữ liệu thị trường thật từ MetaTrader 5 (read-only) và các hệ thống đang chạy sẵn trên máy (`dca-bot`, `gold_trading_system daemon`, FCC gateway `:8082`, Laya `:8090`, onchart bridge `:8099`), đưa qua **Hội đồng AGI 5 agent** (3 analyst → Execution Trader → Risk Manager veto deterministic) và cho phép **giao dịch PAPER mô phỏng** an toàn.

> **Mặc định luôn là PAPER.** App **không có đường nào gửi lệnh thật** ra broker. Chế độ LIVE chỉ là *read-only* và yêu cầu xác nhận 2 lớp.

---

## 1. Chạy nhanh (1 lệnh)

Yêu cầu: Python 3.11+ (đã kiểm chứng trên Python 3.14). **Không cần cài thêm package** — backend + frontend đều dùng thư viện chuẩn (stdlib) và vanilla JS, không CDN, không build step.

```powershell
# Từ thư mục repo
python -m trading_web.server
```

Mở trình duyệt: **http://127.0.0.1:8788**

Tùy chọn:

```powershell
python -m trading_web.server --port 8790                  # cổng khác nếu 8788 bận
python -m trading_web.server --source demo                # luôn dùng dữ liệu DEMO (không gọi MT5)
python -m trading_web.server --state-dir .\data\tw_test   # đổi thư mục state (paper, memory)
python -m trading_web.server --open                       # tự mở trình duyệt
```

- Cổng mặc định **8788** (cấu hình `port` trong `trading_web/config.json`; nếu bận server tự chọn cổng trống kế tiếp và in ra URL thực).
- Bind mặc định `127.0.0.1` (chỉ cục bộ). State mặc định: `data/trading_web/` (đã nằm trong `.gitignore` của repo).
- Biến môi trường: `TRADING_WEB_PORT`, `TRADING_WEB_HOST`, `TRADING_WEB_STATE_DIR`, `TRADING_WEB_CONFIG`, `TRADING_WEB_SOURCE=demo`, `TRADING_WEB_DCA_BOT_DIR`, `GOLD_WORKSPACE_ROOT`, `TRADING_WEB_MT5_PYTHON`, `TRADING_WEB_QUIET=1`.

---

## 2. Kiến trúc

```
┌───────────────────────────── Browser (dark SPA, vanilla JS + canvas) ─────────────────────────────┐
│ Header: symbol/tf, bid/ask/spread, badges FCC/MT5/nguồn/latency, PAPER|LIVE, equity/balance/PnL   │
│ Chart: nến canvas + volume + EMA20/50 + RSI/ATR/ADX + entry/SL/TP + markers + zoom/pan/crosshair  │
│ AGI Brain: votes, regime, confidence/uncertainty, action, entry/SL/TP/lot, rationale, 5 agent      │
│ Positions/Orders/History/Live MT5 (read-only) · Risk gates + equity sparkline + journal lessons    │
│ Systems strip: dca-bot XAU/BTC · gold_trading_system daemon · services · council feed (read-only)  │
└───────────────▲───────────────────────────────────────────────────────────────┬────────────────────┘
                │ fetch JSON (polling 2.5s state / 6s candles / 0.7s job)       │ POST actions
┌───────────────┴──────────────────── trading_web/server.py (stdlib ThreadingHTTPServer) ───────────┐
│ REST /api/health /api/state /api/candles /api/council/* /api/mode /api/config /api/paper/*        │
└───────────────▲───────────────────────────────────────────────────────────────┬────────────────────┘
                │                                                               │
┌───────────────┴──────────── trading_web/app.py (TradingWebApp) ───────────────┴────────────────────┐
│ State aggregation · Council job queue (ThreadPoolExecutor, 202 + poll) · auto-cycle scheduler       │
│ Safety mode PAPER/LIVE(read-only) · Paper order flow · event/memory log                            │
├───────────────┬─────────────────────┬───────────────────────┬──────────────────────────────────────┤
│ market.py     │ paper.py            │ existing_systems.py   │ onchart_bridge/ (vendored)           │
│ MarketService │ PaperBroker         │ read-only adapters    │ council.py · risk.py · schema.py     │
│ source chain  │ positions/orders/   │ dca-bot files · gold  │ indicators.py · fcc_client.py        │
│ MT5→feed→DEMO │ SL/TP auto-close    │ daemon hb/sqlite ·    │ memory.py · skills_loader.py         │
│               │ equity curve        │ service health        │ skills/*/SKILL.md                    │
├───────────────┴─────────────────────┴───────────────────────┴──────────────────────────────────────┤
│ mt5_probe.py (subprocess read-only) ── C:\Python314\python.exe + MetaTrader5 → JSON                │
└──────────────────────────────────────────────────────────────────────────────────────────────────┘
```

### Nguồn dữ liệu thị trường (không bao giờ giả lập thành live)

Thứ tự ưu tiên trong `market.py`:

1. **`MT5_LIVE`** — đọc trực tiếp từ terminal MetaTrader 5 đang chạy qua `mt5_probe.py` (subprocess, **chỉ đọc**: `initialize`, `account_info`, `symbol_info`, `symbol_info_tick`, `copy_rates_from_pos`, `positions_get`; **không gọi `order_send`/`order_check`**). Package MetaTrader5 trên máy chỉ import được từ `C:\Python314\python.exe`, nên web app (stdlib, chạy bằng `python` bất kỳ) tự dò interpreter có `MetaTrader5` (env → config `mt5.python_candidates` → `sys.executable`). Lỗi/không có → tự chuyển bước 2.
2. **`FEED_SNAPSHOT+DEMO_BARS`** — snapshot giá thật từ feed có sẵn (`gold_trading_system` heartbeat `live_gold_quote`, `dca-bot` telemetry `signal.m5_close`) + nến **DEMO** sinh xác định neo theo giá snapshot. UI hiện badge vàng `FEED SNAPSHOT + NẾN DEMO` + watermark `DEMO BARS`, nêu rõ nguồn.
3. **`DEMO`** — chuỗi nến mô phỏng xác định (seed theo symbol/tf/bar), luôn có badge `DEMO (mô phỏng)` + watermark `DEMO — DỮ LIỆU MÔ PHỎNG` trên chart. Có thể ép buộc bằng `--source demo`.

Mỗi payload `/api/state`, `/api/candles` đều có `source`, `source_label`, `quote_source`, `is_live`, `is_demo`, `stale`, `age_sec`, `note`.

---

## 3. Tận dụng hệ thống có sẵn trên máy (read-only)

| Hệ thống trên máy | Cách app dùng (chỉ đọc, không ghi/không lệnh) | Hiển thị ở đâu |
|---|---|---|
| **FCC gateway** `127.0.0.1:8082` (`repos/free-claude-code`) | `FCCClient` gọi `/health` và `/v1/messages` cho hội đồng | Badge `FCC LIVE · <model>` / `FCC OFFLINE`, panel AGI Brain |
| **onchart_agi/bridge** (commit `2cfa030`, worktree `onchart-agi`) | Vendor `council.py`, `risk.py`, `schema.py`, `indicators.py`, `fcc_client.py`, `memory.py`, `skills_loader.py` vào `trading_web/onchart_bridge/` (xem `PROVENANCE.md`) + 5 `SKILL.md`; dùng trực tiếp `council.run_council`, `risk.evaluate_risk`, `MemoryStore`, `SkillLoader` | AGI Brain, risk veto, journal/memory |
| **MetaTrader 5 terminal** (`C:\Program Files\MetaTrader 5 - Pro`) | `mt5_probe.py` subprocess read-only: quote bid/ask/spread, nến M1..H4, account info, positions (read-only) | Chart, header, tab "Live MT5", account read-only |
| **dca-bot** `C:\Users\khoa phan\orca\dca-bot` | Đọc telemetry/state của `xau_scalper`, `btc_scalper`; `agi_council_cache.json` (mới nhất theo symbol), `agi_council_feed.jsonl` (tail), `agi_memory.jsonl` (bài học), tail log | Card `dca-bot · XAUUSDc/BTCUSDc`, feed box, journal |
| **gold_trading_system daemon** (`data/autonomous_daemon_heartbeat.json`, `_status.json`, `data/gold_trading_state.db`) | Tự dò runtime dir (env `GOLD_WORKSPACE_ROOT` → config → repo → thư mục sibling); đọc heartbeat, metrics, last_cycle_summary, guardian actions; sqlite `mode=ro` đọc `live_executions`, `audit_events` | Card `gold_trading_system · daemon`, feed box audit |
| **Laya :8090**, **onchart bridge :8099** | Health check HTTP (cache 5s) | Card "Dịch vụ cục bộ" |
| **Vibe-Trading / TradingAgents** | Tham khảo ý tưởng; SPA tự viết canvas chart thuần, không phụ thuộc runtime/CDN | Toàn bộ giao diện |

Adapter trong `existing_systems.py` **chống lỗi tuyệt đối**: thiếu file → field `None`/`available: false`; JSON hỏng/sqlite bận → bỏ qua + ghi `errors`, không bao giờ crash app. App không ghi gì vào dca-bot/MT5.

---

## 4. Tính năng UI (tiếng Việt, dark, responsive)

- **Header**: tên app, chọn cặp (`XAUUSDc`, `BTCUSDc`), khung (`M1/M5/M15/M30/H1/H4`), bid/ask/spread/% thay đổi, badge **FCC LIVE/OFFLINE + model**, badge **nguồn dữ liệu** (MT5 LIVE / DEMO…), **MT5 BRIDGE · READ-ONLY**, latency, pill **PAPER** / **LIVE · READ-ONLY**, equity / số dư / floating PnL PAPER + dòng tài khoản MT5 read-only.
- **Biểu đồ nến canvas** (tự vẽ, không thư viện/CDN): nến + volume, EMA20/50, readout RSI14/ATR14/ADX14/xu hướng, đường Entry/SL/TP từ quyết định hội đồng hoặc vị thế PAPER, marker BUY/SELL/EXIT, zoom bằng nút/cuộn chuột, kéo pan, double-click reset, crosshair + OHLC tooltip; watermark DEMO rõ ràng khi không phải dữ liệu live.
- **AGI Brain**: phiếu hội đồng TĂNG/GIẢM/TRUNG LẬP, regime, 3 gauge (tin cậy / bất định / đồng thuận), action badge BUY/SELL/WAIT/HOLD/CLOSE + chip RISK VETO, plan Entry/SL/TP/Lot/Rủi ro/R:R, luận điểm tiếng Việt, box lý do veto, breakdown 5 agent (Cấu trúc thị trường, Động lượng/Biến động, Bối cảnh/Tâm lý, Giám đốc Rủi ro, Execution Trader) kèm stance/confidence/model/latency/key factors, nút **CHẠY HỘI ĐỒNG NGAY**, toggle **Auto-cycle** + chọn chu kỳ + đếm ngược, log **Sự kiện** / **Lịch sử quyết định**, nút **VÀO LỆNH PAPER** (chỉ bật khi BUY/SELL đã được Risk Manager phê duyệt).
- **Vị thế & Lệnh**: tab Vị thế PAPER (PnL, SL/TP, nút Đóng), Lệnh, Lịch sử đóng, Live MT5 (read-only); ô **PAPER nhanh** MUA/BÁN lot + SL/TP (vẫn chịu hard risk cap 1%/lệnh khi có SL); nút đặt lại tài khoản PAPER.
- **Rủi ro & Tài khoản**: 4 cổng (dừng lỗ ngày, bộ lọc spread, số vị thế, số lệnh/ngày) + limits chi tiết, box veto gần nhất, **equity sparkline**, danh sách **bài học & ký ức** (memory outcomes PAPER + lessons dca-bot).
- **Hệ thống có sẵn trên máy**: card dca-bot XAU/BTC (telemetry, council judge, ML p_win…), card gold daemon (trạng thái, metrics, quote, cycle, risk venue + lý do chặn, DB read-only), card dịch vụ + MT5 read-only, feed box council feed/memory dca-bot + audit/live executions của gold daemon.
- **Responsive**: ≥1420px 2 cột (chart + brain), tự xếp 1 cột dưới 1180px, mobile ≤860px/520px.

---

## 5. Safety modes — PAPER mặc định, LIVE read-only

| Chế độ | Ý nghĩa | Điều kiện |
|---|---|---|
| **PAPER** (mặc định mỗi lần khởi động) | Mọi lệnh là mô phỏng (`paper.py`), lưu `data/trading_web/paper.json`; balance khởi điểm $10,000; SL/TP tự đóng khi chạm giá thị trường; đóng lệnh ghi outcome + bài học vào memory | Luôn sẵn sàng |
| **LIVE · READ-ONLY** | Hiển thị dữ liệu broker MT5 thật ở chế độ đọc; **khoá nút đặt lệnh PAPER & ô PAPER nhanh**; banner đỏ nhắc rõ chỉ đọc; không có API/lệnh thật nào tới broker | Bấm pill chế độ → modal **xác nhận 2 lớp**: (1) tích hiểu LIVE là chỉ đọc, (2) nhập đúng cụm từ `LIVE READ-ONLY` + tích xác nhận. API: `POST /api/mode {mode:"LIVE", confirm_live:true, confirm_risk:true, confirm_phrase:"LIVE READ-ONLY"}` — thiếu/sai → HTTP 400. |
| Quay về PAPER | Luôn được phép ngay | `POST /api/mode {mode:"PAPER"}` |

- `live_execution_enabled` / `live_execution_active` luôn `false`; `safety.live_read_only = true`. Không có module nào gọi `order_send` hay API giao dịch.
- **FCC/backend offline → fail-closed WAIT**: `council.run_council` trả verdict `WAIT`, `lot=0`, `risk.veto=true`, `fcc.healthy=false`; UI hiện badge đỏ `FCC OFFLINE · FAIL-CLOSED WAIT` + banner; nút vào lệnh PAPER bị tắt. Backend mất kết nối → banner đỏ `MẤT KẾT NỐI BACKEND`.
- **Risk Manager deterministic veto** (`risk.py`): equity>0, daily loss stop, spread filter, max positions, max daily trades, confidence/uncertainty, council conflict/opposes, SL/TP geometry & ATR bounds, risk % + hard cap 1%, lot sizing từ broker metadata. LLM chỉ được *thêm* veto, không bao giờ xóa veto deterministic. Spread XAUUSDc thực tế ~200 pts ≤ ngưỡng 350 pts (config `risk_by_symbol`), BTC ≤ 1500 pts.
- Ngưỡng rủi ro trong `trading_web/config.json`: `risk` + ghi đè `risk_by_symbol` (broker tính point 0.001 cho XAUUSDc, 0.01 cho BTCUSDc).

---

## 6. API

| Method | Path | Mô tả |
|---|---|---|
| GET | `/` , `/static/*` | SPA + assets (không CDN) |
| GET | `/api/health` | Trạng thái app, FCC, mode, MT5 interpreter, skills, memory, pending jobs |
| GET | `/api/state` | State tổng hợp: market, indicators, account, positions, orders, closed_trades, equity_curve, risk (limits/current/gates/veto), council (latest/history/auto_cycle/fcc/activity/job), journal, systems, errors. Query `?symbol=&timeframe=` để đổi cặp/khung |
| GET | `/api/candles?symbol=&timeframe=&limit=300&source=auto` | Nến + indicators (ema20/50 arrays, rsi14, atr14, adx14, trend, features) + `levels` + `markers` + metadata nguồn |
| POST | `/api/council/run` | Chạy hội đồng bất đồng bộ: trả **202** `{job_id, status:"running"}`; nếu đang có job cùng cặp → `dedup:true`. Không block UI |
| GET | `/api/council/status?job_id=` | Trạng thái job: `running|done|error`, `elapsed_ms`, `result` (verdict schema 1.0), `error` |
| GET | `/api/council/latest?symbol=&timeframe=` | Verdict mới nhất (kể cả sau restart từ `latest_verdicts.json`) |
| GET | `/api/council/history?limit=20` | Lịch sử decision đã ghi trong memory |
| POST | `/api/mode` | `{mode:"PAPER"\|"LIVE", ...}` — LIVE cần double confirm như trên |
| POST | `/api/config` | `{symbol, timeframe, auto_cycle:{enabled, interval_sec}}` — interval 15..3600s |
| POST | `/api/paper/order` | Mở lệnh PAPER: `{decision_id}` (từ verdict đã duyệt) hoặc `{symbol, side, lot, sl?, tp?}` (manual, chịu hard risk cap nếu có SL) |
| POST | `/api/paper/close` | `{id}` đóng vị thế PAPER theo giá hiện tại (bid cho BUY / ask cho SELL) |
| POST | `/api/paper/reset` | `{confirm:true}` đặt lại tài khoản PAPER |
| GET | `/api/journal` | Bài học memory PAPER + lessons dca-bot + stats |
| GET | `/api/systems` | Dữ liệu read-only từ dca-bot, gold daemon (heartbeat + sqlite), services health |

Ví dụ:

```powershell
curl.exe http://127.0.0.1:8788/api/health
$job = (curl.exe -s -X POST http://127.0.0.1:8788/api/council/run -H "Content-Type: application/json" -d '{\"symbol\":\"XAUUSDc\",\"timeframe\":\"M5\"}' | ConvertFrom-Json).job_id
curl.exe "http://127.0.0.1:8788/api/council/status?job_id=$job"
```

---

## 7. Kiểm thử

```powershell
# Toàn bộ unit + integration (mock FCC, không cần mạng/MT5 — chạy ~3-6 giây)
python -m unittest discover -s trading_web/tests -v

# Live smoke (FCC :8082 thật + MT5 read-only thật; ~30-120 giây tuỳ model free)
$env:TRADING_WEB_LIVE_SMOKE="1"; python -m unittest trading_web.tests.test_trading_web.LiveSmokeTests -v
```

Bộ test bao phủ: schema `/api/state` & `/api/health`, nến DEMO/indicators, council run mock FCC (approve BUY → vào lệnh PAPER → đóng → memory outcome + lesson), auto TP/SL hit, manual paper order + hard risk cap, council veto khi Execution Trader ngược hướng hội đồng, veto deterministic spread filter & daily loss stop, FCC offline fail-closed WAIT, LIVE double-confirm + khóa paper order, adapter đọc file fixture (thiếu file → null, không crash) + adapter đọc file thật trên máy, HTTP endpoints (static, health, state, candles, council 202/poll/dedup, paper order/close, mode, config, 404/400), và live smoke (nguồn MT5_LIVE + hội đồng FCC thật).

Bằng chứng lưu trong `docs/evidence/`:
- `trading_web_ui.png` — screenshot giao diện bằng Orca embedded browser (headless tab), có verdict hội đồng
- `trading_web_ui_systems.png` — screenshot phần rủi ro / hệ thống có sẵn (cuộn trang)
- `trading_web_unit_tests.txt` — output unittest (mock, 24 tests, 2 live skip)
- `trading_web_live_smoke.txt` — output LiveSmokeTests (FCC + MT5 thật, 2/2 pass)
- `trading_web_http_smoke.txt` — output HTTP smoke trên server thật (static, endpoints, council 202+poll, safety)
- `trading_web_health.json` — `/api/health` thực tế (MT5_LIVE)
- `trading_web_live_verdict.json` — verdict live gần nhất từ FCC (WAIT hợp lệ, 3 analyst trả lời, rationale tiếng Việt)

---

## 8. Cấu trúc thư mục

```
trading_web/
  __init__.py  __main__.py
  server.py            # HTTP server stdlib, routes, static, CLI
  app.py               # TradingWebApp: state, council jobs, scheduler, safety, paper flow
  market.py            # MarketService: MT5 → feed snapshot → DEMO, indicators, demo bars
  mt5_probe.py         # subprocess read-only MetaTrader5 probe
  existing_systems.py  # read-only adapters dca-bot / gold daemon / services
  paper.py             # PaperBroker: positions, orders, SL/TP monitor, equity curve, memory outcomes
  config.json          # cấu hình app (port, symbols, models, risk, sources)
  onchart_bridge/      # vendored từ onchart_agi/bridge @ 2cfa030 + PROVENANCE.md
  skills/              # 5 SKILL.md prompts của hội đồng (vendored)
  static/              # index.html, styles.css, app.js, favicon.svg (no-build, no-CDN)
  tests/test_trading_web.py
  README.md
```

State runtime mặc định ở `data/trading_web/` (gitignored): `paper.json`, `council/decisions.jsonl`, `outcomes.jsonl`, `events.jsonl`, `day_state.json`, `latest_verdicts.json`.

---

## 9. Troubleshooting

| Triệu chứng | Nguyên nhân / cách xử lý |
|---|---|
| Badge `FCC OFFLINE` | Gateway `:8082` tắt. Kiểm tra `curl http://127.0.0.1:8082/health`. Hội đồng vẫn chạy nhưng trả WAIT fail-closed, không vào lệnh. |
| Badge nguồn hiện `FEED SNAPSHOT + NẾN DEMO` / `DEMO` | Không import được `MetaTrader5` hoặc terminal MT5 chưa chạy. Kiểm tra `C:\Python314\python.exe -c "import MetaTrader5"`, đặt `TRADING_WEB_MT5_PYTHON` nếu interpreter khác. App **không bao giờ** hiển thị nến demo như live (có watermark + badge). |
| Không thấy `gold_trading_system daemon` | App dò `data/autonomous_daemon_heartbeat.json` ở config/repo/sibling worktree. Đặt `GOLD_WORKSPACE_ROOT` hoặc `sources.gold_runtime_dir` trong config nếu daemon chạy nơi khác. |
| Không thấy dca-bot | Kiểm tra `sources.dca_bot_dir` (mặc định `C:\Users\khoa phan\orca\dca-bot`) hoặc env `TRADING_WEB_DCA_BOT_DIR`. Thiếu file chỉ làm trống card, không lỗi. |
| Cổng 8788 bận | Server tự thử cổng kế tiếp và in URL thực; hoặc chỉ định `--port`. |
| Hội đồng lâu / fallback WAIT (`circuit_open`, timeout) | FCC free lane trên máy có thể quá tải khi 3 analyst gọi song song. App xoay vòng model theo từng analyst (`council.py` patch), timeout 25s/model, budget 90s; nếu Execution Trader không phản hồi → fallback WAIT an toàn, thử lại sau vài chục giây. |
| Muốn dữ liệu ổn định để demo UI | `python -m trading_web.server --source demo` — nến DEMO rõ nhãn, không gọi MT5. |
| Reset trạng thái | Nút `↺ Reset` trong panel Vị thế (hoặc `POST /api/paper/reset {confirm:true}`); xoá `data/trading_web/` nếu muốn xoá cả memory hội đồng. |
| Chạy test bị chiếm cổng | Test HTTP dùng cổng ngẫu nhiên `127.0.0.1:0`, không đụng server đang chạy. |
