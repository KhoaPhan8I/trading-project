# AGI Trading Terminal — Web App Giao Dịch Riêng (Local)

Web app giao dịch **riêng** (browser UI + backend cục bộ), **không phải EA/chart MT5**. Ứng dụng tổng hợp dữ liệu thị trường thật từ MetaTrader 5 (read-only) và các hệ thống đang chạy sẵn trên máy (`dca-bot`, `gold_trading_system daemon`, FCC gateway `:8082`, Laya `:8090`, onchart bridge `:8099`), đưa qua **Hội đồng AGI 5 agent** (3 analyst → Execution Trader → Risk Manager veto deterministic) và cho phép **giao dịch PAPER mô phỏng** an toàn.

> **Mặc định luôn là PAPER.** Vòng lặp AUTO tự chạy hội đồng và tự giao dịch **PAPER** (mở/đóng theo SL/TP, lệnh CLOSE của hội đồng, vô hiệu hoá kết cấu hoặc cổng rủi ro ngày — mục 5D; ghi outcome + bài học). **LIVE execution (gửi lệnh thật qua MT5) đã được xây dựng nhưng TẮT mặc định** (`safety.live_execution_enabled=false`) — muốn bật phải sửa config/env, xác nhận 2 lớp, nhập cụm từ `XAC NHAN LIVE`, và mọi lệnh vẫn phải qua risk gate deterministic + ghi audit log. Xem mục 5.
>
> **Phase 4 — LIVE AUTO không giám sát + Tự tiến hóa:** khi đủ 4 điều kiện (mode LIVE, `safety.live_execution_enabled=true`, LIVE AUTO đã arm bền qua `POST /api/control/live/auto/arm` (từ Phase 6a; xem mục 5B), `auto_cycle.enabled=true`), vòng lặp AUTO tự thực thi verdict trên MT5 thật qua `live_broker.py`/`mt5_trade.py` với SL/TP bắt buộc, **chỉ quản lý vị thế/lệnh mang magic của app** (`live.magic`, mặc định `20261224`), chịu risk gate deterministic + circuit breaker (dừng lỗ ngày / chuỗi thua / lỗi) + audit đầy đủ. Song song, **Evolution Engine** tự tối ưu genome bounded (`min_confidence`, `max_uncertainty`, `min_rr`, `default_sl_atr`, `risk_pct`, `vote_min_alignment`) bằng replay evaluator trên outcome đã đóng (cần ≥20 mẫu mới được promote), reflection định kỳ qua FCC và lưu bài học vào memory dùng cho analyst prompts. **Cảnh báo: LIVE AUTO là giao dịch tiền thật, tự chịu rủi ro; không có gì đảm bảo lợi nhuận.** Xem mục 5B và 5C.
>
> **Phase 6a — vòng lặp Agent tự chủ + SuperChart Only View (PAPER):** vòng AUTO chạy qua `AgentLoop` 11 stage (`OBSERVE → ANALYZE → FORM_HYPOTHESIS → VALIDATE → RISK_CHECK → EXECUTE → MONITOR → ADAPT → CLOSE → EVALUATE → LEARN`). Agent quan sát, phân tích, vẽ, quyết định, giao dịch và đánh giá bằng các đối tượng trong tiến trình (`AgentChartController` + registry, `IndependentRiskPolicy`, `ExecutionEngine`, `TradeLedger`); không có đường tắt nào qua HTTP. HTTP chỉ có 2 loại caller: **người xem (chỉ GET)** và **control plane** `POST /api/control/<action>` (cần header `X-Control-Who` + đúng cụm từ xác nhận; mọi lần gọi đều ghi `control_audit.jsonl`). Mọi route POST cũ trả **403 `viewer_read_only`**. UI trong `static/` chưa được nối với control plane (task tiếp theo), nên các nút đổi trạng thái trên UI hiện nhận 403. Xem mục 5D, mục 6 và `docs/PHASE6_LOOP.md`.

---

## 1. Chạy nhanh (1 lệnh)

Yêu cầu: Python 3.11+ (đã kiểm chứng trên Python 3.14). **Không cần cài thêm package** — backend + frontend đều dùng thư viện chuẩn (stdlib) và vanilla JS, không CDN, không build step.

```powershell
# Cách 1 — script khởi động (tự lấy đường dẫn repo hiện tại, chạy được từ mọi bản copy)
python run_server.py
# hoặc: .\start_server.bat

# Cách 2 — module
python -m trading_web.server
```

Mở trình duyệt: **http://127.0.0.1:8788**

Tùy chọn:

```powershell
python run_server.py --port 8790                  # cổng khác nếu 8788 bận
python run_server.py --source demo                # luôn dùng dữ liệu DEMO (không gọi MT5)
python run_server.py --state-dir .\data\tw_test   # đổi thư mục state (paper, memory, auto_config, audit)
python run_server.py --open                       # tự mở trình duyệt
python run_server.py --no-scheduler               # tắt scheduler auto-cycle (vẫn chạy cycle thủ công qua control plane được)
```

- Cổng mặc định **8788** (cấu hình `port` trong `trading_web/config.json`; nếu bận server tự chọn cổng trống kế tiếp và in ra URL thực).
- Bind mặc định `127.0.0.1` (chỉ cục bộ). State mặc định: `data/trading_web/` (đã nằm trong `.gitignore` của repo); log ứng dụng: `data/trading_web/logs/app.log`.
- Không hardcode đường dẫn worktree: `run_server.py`/`start_server.bat` tự tính repo root từ vị trí file, config đọc cạnh package `trading_web/config.json`, state ở `<repo>/data/trading_web`.
- Biến môi trường: `TRADING_WEB_PORT`, `TRADING_WEB_HOST`, `TRADING_WEB_STATE_DIR`, `TRADING_WEB_CONFIG`, `TRADING_WEB_SOURCE=demo`, `TRADING_WEB_DCA_BOT_DIR`, `GOLD_WORKSPACE_ROOT`, `TRADING_WEB_MT5_PYTHON`, `TRADING_WEB_QUIET=1`, `TRADING_WEB_LIVE_EXECUTION_ENABLED=1` (bật LIVE execution — chỉ khi thật sự muốn giao dịch thật).

### Bảng tuỳ chọn `config.json` (chính)

| Khoá | Mặc định | Ý nghĩa |
|---|---|---|
| `port` / `host` | `8788` / `127.0.0.1` | Địa chỉ bind HTTP (chỉ cục bộ) |
| `default_symbol` / `default_timeframe` | `XAUUSDc` / `M5` | Cặp & khung mặc định |
| `symbols[]` | XAUUSDc, BTCUSDc | Metadata symbol (digits, point, tick_size/value, lot_min/step/max…) |
| `paper.initial_balance` / `currency` | `10000` / `USD` | Tài khoản PAPER khởi điểm |
| `risk.*` | xem file | Ngưỡng Risk Manager deterministic (max_risk_pct, hard_max_risk_pct, daily_loss_stop_pct, max_positions, max_spread_points, max_daily_trades, min_confidence, max_uncertainty, min_rr, ATR bounds, max_lot…) |
| `risk_by_symbol` | XAU/BTC spread | Ghi đè ngưỡng theo symbol |
| `auto_cycle.enabled` | `false` | Bật/tắt vòng lặp AUTO (đổi runtime qua control plane `POST /api/control/auto`, cụm từ `SET_AUTO` — xem mục 5D; trạng thái lưu `auto_config.json`) |
| `auto_cycle.interval_sec` | `60` | Chu kỳ AUTO (30–600 giây) |
| `auto_cycle.symbols` | `[]` | Danh sách symbol AUTO chạy (rỗng = symbol trong workspace của Agent, xem `chart_workspace` trong `/api/state`) |
| `auto_cycle.auto_execute` | `true` | Tự mở/đóng lệnh PAPER theo verdict khi AUTO chạy |
| `safety.live_execution_enabled` | `false` | **Công tắc tổng LIVE execution (mặc định TẮT)**; env `TRADING_WEB_LIVE_EXECUTION_ENABLED=1` ghi đè |
| `safety.live_confirm_phrase` | `LIVE READ-ONLY` | Cụm từ xác nhận chế độ LIVE read-only |
| `safety.live_execution_confirm_phrase` | `XAC NHAN LIVE` | Cụm từ xác nhận arm phiên giao dịch thật |
| `live.symbol_whitelist` | XAU/BTC | Whitelist symbol được phép giao dịch thật |
| `live.max_risk_pct` / `daily_loss_stop_pct` / `max_positions` / `max_spread_points` / `max_volume` | `0.5` / `3.0` / `2` / `350` / `1.0` | Risk gate deterministic cho lệnh thật (SL bắt buộc) |
| `live.magic` / `deviation` / `token_ttl_sec` | `20261224` / `20` / `600` | Magic number, slippage, thời hạn token phiên arm |
| `live.backoff_base_sec` / `backoff_max_sec` | `15` / `300` | Backoff/cooldown scheduler khi FCC lỗi liên tiếp |
| `live.auto_arm_ttl_sec` | `604800` (7 ngày) | Thời hạn arm bền của LIVE AUTO (`live_auto_state.json`), hết hạn tự disarm |
| `live.hard_max_risk_pct` | `1.0` | Hard cap rủi ro/lệnh cho LIVE (luôn ≤ 1% dù `live.max_risk_pct` cấu hình cao hơn) |
| `live.max_positions_per_symbol` | `1` | Dedupe: tối đa 1 vị thế magic của app / symbol |
| `live.max_daily_trades` | `5` | Số lệnh LIVE AUTO tối đa/ngày |
| `live.max_consecutive_losses` | `2` | Circuit breaker: khoá LIVE AUTO hết ngày khi thua liên tiếp đủ N |
| `live.max_errors` | `5` | Circuit breaker: khoá LIVE AUTO hết ngày khi lỗi broker liên tiếp đủ N |
| `live.order_retry_cooldown_sec` | `60` | Không retry đặt lệnh trong cooldown sau lỗi broker |
| `evolution.enabled` | `true` | Bật/tắt tự tiến hóa (env `TRADING_WEB_EVOLUTION_ENABLED=0` để tắt) |
| `evolution.min_samples` / `population_size` / `promotion_margin` | `20` / `4` / `0.05` | Số outcome đóng tối thiểu trước khi promote; số mutant/cycle; biên điểm cần vượt |
| `evolution.reflection_every_outcomes` / `reflection_interval_sec` | `10` / `14400` | Gọi FCC reflection mỗi N outcome mới hoặc mỗi 4 giờ |
| `evolution.cycle_interval_sec` / `cycle_every_outcomes` | `1800` / `20` | Timer/outcome counter chạy evaluator cycle |
| `evolution.seed` / `history_limit` / `lessons_limit` | `20261224` / `500` / `20` | Seed RNG tất định cho mutation; giới hạn lịch sử/bài học |
| `sources.*` | xem file | Đường dẫn đọc read-only dca-bot / gold daemon, URL health FCC/Laya/bridge |
| `watchlist` | `["XAUUSDc", "BTCUSDc"]` | Danh sách symbol hiển thị ở Watchlist sidebar (tự bổ sung symbol có trong dca-bot/system local nếu thuộc `symbols[]`) |
| `stream.interval_sec` / `stream.max_seconds` | `2.0` / `120` | Chu kỳ đẩy SSE `/api/stream` và thời hạn tối đa mỗi kết nối trước khi client tự reconnect |
| `ask.min_interval_sec` / `max_tokens` / `timeout_sec` / `history_limit` | `10` / `1200` / `30` / `100` | Giới hạn rate-limit "Hỏi AGI" (1 câu / 10s), độ dài trả lời, timeout FCC và số dòng lịch sử `ask_history.jsonl` |
| `mt5.enabled` / `python_candidates` | `true` / `C:\Python314\python.exe` | Bật probe read-only + interpreter có package MetaTrader5 |

### Cấu hình `RiskPolicyConfig` — 11 cổng rủi ro độc lập (`risk_policy.py`, Phase 5/6a)

Mỗi lệnh của Agent đi qua `IndependentRiskPolicy` trước khi `ExecutionEngine` gửi nó; một cổng không qua thì lệnh bị từ chối (`ORDER_REJECTED`, lý do `RISK_REJECTED`). Chính sách được dựng một lần khi khởi động từ `config.json` (`RiskPolicyConfig.from_app_config`) và **chỉ đổi được khi chạy qua control plane** `POST /api/control/risk_limits`.

| Khoá `config.json` | Trường `RiskPolicyConfig` | Giá trị với `config.json` sẵn có | Cổng / ý nghĩa |
|---|---|---|---|
| `risk.max_risk_pct` | `max_risk_per_trade_pct` | `0.5` | `risk_per_trade` — rủi ro tối đa % equity / lệnh; volume tính lại từ khoảng SL |
| `risk.hard_max_risk_pct` | `hard_max_risk_pct` | `1.0` | Trần tuyệt đối (luôn ≤ 1.0); `max_risk_per_trade_pct` không được vượt |
| `risk.min_rr` | `min_rr` | `1.5` | `risk_per_trade` — RR tối thiểu của kế hoạch |
| — | `require_tp` | `false` | `risk_per_trade` — bắt buộc có TP |
| `live.max_volume` (hoặc `risk.max_lot`) | `max_lot` | `1.0` | `risk_per_trade` — khối lượng tối đa / lệnh |
| `risk.daily_loss_stop_pct` | `max_daily_loss_pct` | `3.0` | `max_daily_loss` — chạm → đóng vị thế, thoát `RISK_DAILY_LOSS_STOP` |
| `risk.max_drawdown_pct` | `max_drawdown_pct` | `8.0` | `max_drawdown` — chạm → đóng vị thế, thoát `RISK_MAX_DRAWDOWN` |
| `live.max_positions` (hoặc `risk.max_positions`) | `max_open_positions` | `2` | `max_open_positions` — số vị thế mở tối đa |
| `live.max_positions_per_symbol` | `max_positions_per_symbol` | `1` | `max_open_positions` — tối đa / symbol |
| — | `count_pending_in_max_positions` | `true` | `max_open_positions` — lệnh chờ có tính vào giới hạn |
| `risk.max_total_volume` | `max_total_volume` | `2.0` (mặc định `max_lot × max_open_positions`) | `max_exposure` — tổng volume mở tối đa |
| `risk.max_total_exposure_risk_pct` | `max_total_exposure_risk_pct` | `2.0` | `max_exposure` — tổng rủi ro % của các vị thế mở |
| `risk.max_spread_points` | `max_spread_points` | `350` | `max_spread` |
| `risk_by_symbol.<sym>.max_spread_points` (bị `live.max_spread_points_by_symbol` ghi đè) | `max_spread_points_by_symbol` | `XAUUSDc 350`, `BTCUSDc 1500` | `max_spread` theo symbol |
| `live.deviation` | `max_slippage_points` | `20` | `slippage_protection` — trượt giá tối đa (points) giữa giá yêu cầu và giá khớp |
| — | `min_margin_level_pct` | `150` | `margin_protection` — margin level sau lệnh ≥ giá trị này |
| — | `max_free_margin_utilization_pct` | `80` | `margin_protection` — % free margin được dùng tối đa |
| — | `default_leverage` | `100` | Đòn bẩy giả định khi tài khoản không báo leverage |
| `live.max_consecutive_losses` | `max_consecutive_losses` | `2` | `emergency_stop_and_circuit_breaker` — chuỗi thua liên tiếp (đếm từ ledger) mở circuit breaker; `0` (chỉ qua config) = không kiểm tra |
| `data.max_stale_bars` | `max_stale_bars` | `10` | `broker_connection_and_symbol_freshness` — nến cũ tối đa của symbol được giao dịch (cổng 11 của policy); riêng `stale_data` của vòng lặp dùng `data.max_stale_bars` từ config |
| — | `max_stale_seconds` | `0` | Giới hạn tuổi dữ liệu bằng giây; `0` = không dùng |
| `default_timeframe` | `default_timeframe` | `M5` | Khung mặc định |
| `live.symbol_whitelist` | `symbol_whitelist` | `XAUUSDc, BTCUSDc` | `broker_connection_and_symbol_freshness` — rỗng = không kiểm whitelist |
| — | `require_live_broker_spec_in_live_mode` | `true` | Ở LIVE, thông số symbol phải đến từ broker thật (không dùng fallback config) |

Hai cổng còn lại không có khoá cấu hình riêng: `duplicate_order_protection` (chống gửi trùng theo idempotency key, decision_id và cùng symbol/side/nến — mã chặn `duplicate_order`) và mã `emergency_stop` trong `emergency_stop_and_circuit_breaker` (khi vòng lặp đang `EMERGENCY_STOP`). Thứ tự đánh giá: kết nối broker & độ tươi dữ liệu → emergency stop & circuit breaker → rủi ro/lệnh → lỗ ngày → drawdown → số vị thế → exposure → spread → trượt giá → margin → trùng lệnh.

**Đổi giới hạn khi đang chạy (chỉ qua control plane):**

```powershell
curl.exe -s -X POST http://127.0.0.1:8788/api/control/risk_limits -H "X-Control-Who: khoa" -H "Content-Type: application/json" ^
  -d '{"confirm":"SET_RISK_LIMITS","limits":{"max_risk_per_trade_pct":0.25,"max_daily_loss_pct":2.0,"max_spread_points_by_symbol":{"XAUUSDc":300}}}'
curl.exe -s http://127.0.0.1:8788/api/control/risk_limits
```

- Thiếu header `X-Control-Who` → **400** `who_required`; thiếu/sai `confirm` → **403** `confirmation_required` (kèm `required_confirm`). Mọi lần gọi, kể cả bị từ chối, ghi vào `control_audit.jsonl`.
- `limits` chỉ nhận tên trường của `RiskPolicyConfig`. Tên lạ, sai kiểu, giá trị âm/vô hạn, số nguyên < 1, `hard_max_risk_pct > 1.0` hay `max_risk_per_trade_pct > hard_max_risk_pct` → **400** `risk limits không hợp lệ: …` và không đổi gì.
- Kết quả lưu `<state_dir>/control_limits.json` (`{"limits", "set_by"}`), được áp dụng lại khi khởi động và sau `paper/reset`. Đọc lại qua `GET /api/control/risk_limits` hoặc `/api/state` → `control.risk_limits`.
- `app.risk_limits()` (khoá `risk.*` + genome tiến hóa) là đối tượng khác: đó là ngưỡng pre-check của hội đồng (confidence, uncertainty, RR…), không phải `RiskPolicyConfig`.

---

## 2. Kiến trúc

```
┌───────────────────────────── Browser (dark SPA, vanilla JS + canvas) ─────────────────────────────┐
│ Header: symbol/tf, bid/ask/spread, badges FCC/MT5/nguồn/latency, PAPER|LIVE, equity/balance/PnL   │
│ Chart: nến canvas + volume + EMA20/50 + RSI/ATR/ADX + entry/SL/TP + markers + zoom/pan/crosshair  │
│ AGI Brain: votes, regime, confidence/uncertainty, action, entry/SL/TP/lot, rationale, 5 agent      │
│ AUTO server-side: toggle + đếm ngược/backoff · Decisions 50 chi tiết · LIVE EXECUTION (TẮT default)│
│ Positions/Orders/History/Live MT5 read-only (positions+orders) · Risk gates + equity + memory stats│
│ Systems strip: dca-bot XAU/BTC · gold_trading_system daemon · services · council feed (read-only)  │
└───────────────▲───────────────────────────────────────────────────────────────┬────────────────────┘
                │ fetch JSON (polling 2.5s state / 6s candles / 0.7s job)       │ GET (viewer, Only View) + POST /api/control/<action> (control plane)
┌───────────────┴──────────────────── trading_web/server.py (stdlib ThreadingHTTPServer) ───────────┐
│ GET /api/health /api/state /api/candles /api/council/* /api/chart/* /api/control/* (Only View)    │
│ POST /api/control/<action> = control plane; legacy POST routes -> 403 viewer_read_only            │
└───────────────▲───────────────────────────────────────────────────────────────┬────────────────────┘
                │                                                               │
┌───────────────┴──────────── trading_web/app.py (TradingWebApp) ───────────────┴────────────────────┐
│ Agent loop 11 stages (agent_loop.py) · chart agent_activity/chart_registry · risk_policy · engine  │
│ Safety PAPER/LIVE + LIVE execution gates (disabled default: env/config + arm token + risk gates)   │
│ Paper auto-open/close (SL/TP, CLOSE, risk, structure) · outcome/lesson memory · audit log          │
├───────────────┬─────────────────────┬───────────────────────┬──────────────────────────────────────┤
│ market.py     │ paper.py            │ existing_systems.py   │ live_broker.py · mt5_trade.py        │
│ MarketService │ PaperBroker         │ read-only adapters    │ LiveBroker · evaluate_live_order     │
│ MT5→feed→DEMO │ close_symbol/stats  │ dca-bot files · gold  │ LiveAuditLog · gated MT5 executor    │
│               │ SL/TP auto-close    │ daemon hb/sqlite ·    │ onchart_bridge/ (vendored)           │
│               │ equity curve        │ service health        │ council/risk/schema/memory/skills    │
├───────────────┴─────────────────────┴───────────────────────┴──────────────────────────────────────┤
│ mt5_probe.py (read-only subprocess) ── C:\Python314\python.exe + MetaTrader5 → JSON                │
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
| **MetaTrader 5 terminal** (`C:\Program Files\MetaTrader 5 - Pro`) | `mt5_probe.py` subprocess **read-only**: quote bid/ask/spread, nến M1..H4, account info, positions + orders (read-only). Gửi lệnh thật chỉ qua `live_broker.py` + `mt5_trade.py` khi LIVE execution được bật + arm + qua risk gate (mặc định TẮT) | Chart, header, tab "Live MT5" (vị thế + lệnh chờ + PnL), panel LIVE EXECUTION |
| **dca-bot** `C:\Users\khoa phan\orca\dca-bot` | Đọc telemetry/state của `xau_scalper`, `btc_scalper`; `agi_council_cache.json` (mới nhất theo symbol), `agi_council_feed.jsonl` (tail), `agi_memory.jsonl` (bài học), tail log | Card `dca-bot · XAUUSDc/BTCUSDc`, feed box, journal |
| **gold_trading_system daemon** (`data/autonomous_daemon_heartbeat.json`, `_status.json`, `data/gold_trading_state.db`) | Tự dò runtime dir (env `GOLD_WORKSPACE_ROOT` → config → repo → thư mục sibling); đọc heartbeat, metrics, last_cycle_summary, guardian actions; sqlite `mode=ro` đọc `live_executions`, `audit_events` | Card `gold_trading_system · daemon`, feed box audit |
| **Laya :8090**, **onchart bridge :8099** | Health check HTTP (cache 5s) | Card "Dịch vụ cục bộ" |
| **Vibe-Trading / TradingAgents** | Tham khảo ý tưởng; SPA tự viết canvas chart thuần, không phụ thuộc runtime/CDN | Toàn bộ giao diện |

Adapter trong `existing_systems.py` **chống lỗi tuyệt đối**: thiếu file → field `None`/`available: false`; JSON hỏng/sqlite bận → bỏ qua + ghi `errors`, không bao giờ crash app. App không ghi gì vào dca-bot/MT5.

---

## 4. Tính năng UI (tiếng Việt, dark, responsive)

- **Header**: tên app, chọn cặp (`XAUUSDc`, `BTCUSDc`), khung (`M1/M5/M15/M30/H1/H4`), bid/ask/spread/% thay đổi, badge **FCC LIVE/OFFLINE + model**, badge **nguồn dữ liệu** (MT5 LIVE / DEMO…), **MT5 BRIDGE · READ-ONLY**, latency, pill **PAPER** / **LIVE · READ-ONLY**, equity / số dư / floating PnL PAPER + dòng tài khoản MT5 read-only.
- **Biểu đồ nến canvas** (tự vẽ, không thư viện/CDN): nến + volume, EMA20/50, readout RSI14/ATR14/ADX14/xu hướng, đường Entry/SL/TP từ quyết định hội đồng hoặc vị thế PAPER, marker BUY/SELL/EXIT, zoom bằng nút/cuộn chuột, kéo pan, double-click reset, crosshair + OHLC tooltip; watermark DEMO rõ ràng khi không phải dữ liệu live.
- **AGI Brain**: phiếu hội đồng TĂNG/GIẢM/TRUNG LẬP, regime, 3 gauge (tin cậy / bất định / đồng thuận), action badge BUY/SELL/WAIT/HOLD/CLOSE + chip RISK VETO, plan Entry/SL/TP/Lot/Rủi ro/R:R, luận điểm tiếng Việt, box lý do veto, breakdown 5 agent (Cấu trúc thị trường, Động lượng/Biến động, Bối cảnh/Tâm lý, Giám đốc Rủi ro, Execution Trader) kèm stance/confidence/uncertainty/model/latency/key factors, nút **CHẠY HỘI ĐỒNG NGAY**, **toggle Auto-cycle (server-side, lưu bền)** + chọn chu kỳ 30–600s + đếm ngược / trạng thái FCC backoff, log **Sự kiện** / **Lịch sử quyết định** (50 quyết định gần nhất, **bấm để mở chi tiết** từng agent, risk check/veto, thực thi AUTO, kết quả PnL/R nếu đã đóng), nút **VÀO LỆNH PAPER** (chỉ bật khi BUY/SELL đã được Risk Manager phê duyệt).
- **Vòng lặp AUTO PAPER (server-side)**: khi bật AUTO, scheduler chạy hội đồng theo chu kỳ cho symbol trong workspace của Agent (`chart_workspace`; `auto_cycle.symbols` rỗng = symbol đó, có thể cấu hình nhiều symbol); verdict BUY/SELL đã duyệt → qua 11 cổng rủi ro + `ExecutionEngine` (mục 5D) để mở vị thế PAPER với entry/SL/TP/lot của hội đồng; vị thế được mark-to-market theo tick thị trường, tự đóng khi chạm SL/TP, khi hội đồng ra **CLOSE**, khi kết cấu bị vô hiệu hoá hoặc khi cổng rủi ro ngày (`RISK_DAILY_LOSS_STOP`, `RISK_MAX_DRAWDOWN`) vượt; HOLD/WAIT không làm gì; ghi outcome + bài học (memory) và gắn kết quả vào lịch sử quyết định; equity/balance/winrate/streak/tổng R cập nhật từ ledger. Chống chạy trùng (dedupe/no overlap), fail-closed WAIT khi lỗi, **backoff/cooldown** khi FCC lỗi liên tiếp. Toàn bộ state (paper, equity curve, decisions, outcomes, auto config, latest verdicts) ghi atomic và khôi phục sau restart.
- **Vị thế & Lệnh**: tab Vị thế PAPER (PnL, SL/TP, nút Đóng), Lệnh, Lịch sử đóng, **Live MT5 (read-only)** hiển thị vị thế THẬT (ticket/symbol/side/lot/entry/giá hiện tại/SL/TP/PnL/magic) + **lệnh chờ** + tổng PnL floating; ô **PAPER nhanh** MUA/BÁN lot + SL/TP (vẫn chịu hard risk cap 1%/lệnh khi có SL); nút đặt lại tài khoản PAPER.
- **LIVE EXECUTION · MT5 (panel riêng, mặc định TẮT)**: badge `ĐANG TẮT ĐỂ AN TOÀN`, nút bật **disabled** với tooltip `đang tắt để an toàn`; khi cấu hình bật + chế độ LIVE: modal **xác nhận 2 lớp** + gõ đúng `XAC NHAN LIVE` để arm phiên (token có TTL, chỉ giữ trong tab), sau đó mở form gửi lệnh thật (SL bắt buộc) + nút đóng vị thế thật / đóng tất cả; hiển thị risk gates + audit log gần nhất (`live_audit.jsonl`).
- **Rủi ro & Tài khoản**: 4 cổng (dừng lỗ ngày, bộ lọc spread, số vị thế, số lệnh/ngày) + limits chi tiết, box veto gần nhất, **equity sparkline**, **bảng thống kê ký ức** (số outcomes, thắng/thua, winrate, tổng PnL R, streak, PnL đóng, số dòng `agi_memory.jsonl` và `agi_council_feed.jsonl` của dca-bot), danh sách **bài học** (memory outcomes PAPER + lessons dca-bot).
- **Hệ thống có sẵn trên máy**: card dca-bot XAU/BTC (telemetry, council judge, ML p_win…), card gold daemon (trạng thái, metrics, quote, cycle, risk venue + lý do chặn, DB read-only), card dịch vụ (FCC health/latency/model, Laya, onchart bridge) + MT5 read-only, feed box council feed/memory dca-bot + audit/live executions của gold daemon.
- **Responsive**: 3 cột (watchlist · chart/positions · brain/risk) ở 1366×768 & 1920×1080, tự xếp 1 cột dưới 1180px, mobile ≤860px/520px.
- **Phase 3 — Market structure overlays (chart)**: lớp phủ bật/tắt được, trạng thái lưu `localStorage` (`agi_tw_chart_layers_v1`): nhãn Swing HH/HL/LH/LL, đường + nhãn **BOS/CHoCH**, vùng **Supply/Demand** hình chữ nhật tô màu, đường Entry/SL/TP + **risk box** (Entry→SL đỏ, Entry→TP xanh) + mũi tên tín hiệu BUY/SELL, marker lệnh PAPER (entry/exit, WIN/LOSS), marker vị thế MT5 thật (read-only, ticket/lot/PnL), cùng EMA20/50, volume, crosshair và readout RSI14/ATR14/ADX14 + Cấu trúc + Biến động (ATR% / LOW·NORMAL·HIGH). Mọi tính toán cấu trúc chỉ trên **nến đã đóng** (loại nến đang hình thành) — không lookahead.
- **Phase 3 — Watchlist sidebar + live updates**: panel trái hiển thị bid/ask, spread points, %change, mini sparkline; click để chuyển symbol; tự bổ sung symbol từ config/local systems. State được đẩy qua **SSE `/api/stream`** (tự reconnect), có polling 2.5s fallback khi stream mất; nến refresh 6s.
- **Phase 3 — Tab “Hệ thống”**: trang tổng hợp read-only toàn bộ hệ thống local: trading_web PAPER (auto/positions/PnL/stats), dca-bot live scalpers XAU/BTC (telemetry/state, positions/open slots, floating/realized, last update, running/stale), gold_trading_system daemon (heartbeat, metrics, account, quote, regime), FCC :8082 (health/model/latency), Laya :8090, onchart bridge :8099, MT5 read-only; **unified exposure** PAPER vs THẬT (số vị thế, volume, floating PnL, bảng theo symbol, accounts); feed mới nhất từ `agi_council_feed.jsonl` và `agi_memory.jsonl`; card có status dot + last updated + errors/warnings; auto refresh 5s; thiếu file không crash.
- **Phase 3 — “Hỏi AGI” chat panel (read-only)**: ô hỏi đáp trên dashboard + chip gợi ý, phím `/` focus nhanh. Backend dựng prompt grounded từ snapshot hiện tại (giá, chỉ báo, cấu trúc, verdict/agents mới nhất, vị thế, risk, bài học) rồi gọi FCC qua client hiện có; hiển thị câu trả lời + model + latency, loading state, lỗi fail-closed rõ ràng; rate-limit 1 câu/10s; lưu lịch sử `ask_history.jsonl`; **không bao giờ đặt lệnh** (chỉ tư vấn).
- **Phase 3 — Tab “Nhật ký & Hiệu suất”**: stats cards (decisions, paper trades, winrate, total PnL, avg R, profit factor, max drawdown, streak, best/worst streak), equity curve chi tiết có drawdown shading + trục giá/thời gian, bảng hiệu suất theo symbol, bảng **Decision journal** có filter (symbol / action / outcome), tìm kiếm, phân trang, expand chi tiết từng quyết định (agents/risk/execution/outcome), **xuất CSV** `/api/journal.csv` theo bộ lọc, và danh sách bài học memory.
- **Phase 4 — Panel “LIVE AUTO · TỰ ĐỘNG THẬT”** (dashboard): badge trạng thái `TẮT / ĐÃ ARM (hết hạn …) / KHÓA CIRCUIT BREAKER`; nút **ARM LIVE AUTO** mở modal xác nhận 2 lớp (tick 2 xác nhận rủi ro + LIVE + gõ đúng `XAC NHAN LIVE`), **DISARM**, **MỞ KHOÁ CIRCUIT** (khi bị khoá); hiển thị risk gates LIVE AUTO, magic, hiệu suất **PAPER vs LIVE** cards (wins/losses/winrate/PnL/expectancy, hôm nay PnL/trades, open, chuỗi thua), audit tail `live_audit.jsonl`; khi tắt hiển thị rõ lý do + tooltip `đang tắt để an toàn`. Banner cảnh báo tự bật khi LIVE AUTO chưa arm/đã disarm trong mode LIVE hoặc khi circuit breaker khoá. Tab **Live MT5** phân biệt vị thế/lệnh **CỦA APP (magic 20261224)** với **HỆ THỐNG KHÁC (read-only)** — nút đóng thật chỉ hiện với magic của app.
- **Phase 4 — Tab “🧬 Tiến hóa & LIVE AUTO”**: panel LIVE AUTO đầy đủ + panel **Tiến hóa chiến lược**: thế hệ, samples/outcomes, winrate, expectancy, max drawdown, score active genome, genome cards bounded (giá trị + thanh bounds), lịch sử thay đổi gần nhất (promoted/kept, score trước→sau), bài học reflection từ FCC, bảng thống kê theo symbol/regime; nút **Chạy cycle tiến hóa**, **Reflect ngay (FCC)**, **Làm mới**; state tự cập nhật qua SSE `/api/stream`.
- **Phase 6a — Only View (SuperChart theo workspace của Agent):** SuperChart theo `chart_workspace` trong `/api/state` (symbol/khung Agent đang làm việc, viewport, con trỏ AI); người xem **không có route nào đổi được** symbol/khung Agent làm việc — `GET /api/state?symbol=…` trả 403 `viewer_read_only`. Đối tượng chart đọc từ `GET /api/chart/objects`; hoạt động của Agent (vùng đang quan sát, đánh dấu FVG / order block / liquidity sweep, bias đổi, gửi lệnh, khớp, từ chối, đóng vị thế, từng stage của vòng lặp) đọc từ `GET /api/chart/activity`. Cho tới khi renderer mới được nối (Phase 6a không sửa `static/`), các nút của UI hiện tại gửi POST tới route cũ và nhận **403 `viewer_read_only`**: `POST /api/config` (chọn cặp/khung), `/api/council/run`, `/api/auto`, `/api/mode`, `/api/paper/*`, `/api/live/*`, `/api/evolution/*`, `/api/ask` — thay bằng control plane `POST /api/control/<action>` (mục 6).

---

## 5. Safety modes — PAPER mặc định; LIVE execution TẮT mặc định

| Chế độ | Ý nghĩa | Điều kiện |
|---|---|---|
| **PAPER** (mặc định mỗi lần khởi động) | Mọi lệnh là mô phỏng (`paper.py` → `ExecutionEngine` + `TradeLedger`; lệnh/vị thế mang `mode`/`source_mode` `PAPER` và `is_simulated: true`), lưu `paper.json`, `paper.engine.json`, `trade_ledger.jsonl`; balance khởi điểm $10,000; SL/TP tự đóng khi chạm giá thị trường; vòng lặp Agent tự mở/đóng lệnh PAPER; đóng lệnh ghi outcome + bài học vào memory | Luôn sẵn sàng |
| **LIVE (xác nhận 2 lớp)** | Hiển thị dữ liệu broker MT5 thật; **khoá đặt lệnh PAPER**; nếu `live_execution_enabled=false` (mặc định) thì **không có đường nào gửi lệnh thật**, panel LIVE EXECUTION disable với tooltip `đang tắt để an toàn`. | Control plane: `POST /api/control/mode {"confirm":"SET_MODE","mode":"LIVE","confirm_live":true,"confirm_risk":true,"confirm_phrase":"LIVE READ-ONLY"}` + header `X-Control-Who` — thiếu header → 400 `who_required`; sai `confirm` → 403 `confirmation_required`; thiếu xác nhận LIVE → 400. |
| **LIVE EXECUTION (gửi lệnh thật — mặc định TẮT)** | Chỉ khả dụng khi (1) cấu hình/env bật, (2) đang ở chế độ LIVE, (3) gọi `POST /api/control/live/arm {"confirm":"ARM_LIVE","confirm_live":true,"confirm_risk":true,"confirm_phrase":"XAC NHAN LIVE"}` để nhận token phiên (TTL 600s, mất khi rời LIVE/restart), (4) mọi lệnh qua **risk gate deterministic**. | Xem “Cách bật LIVE execution”. |
| Quay về PAPER | Luôn được phép ngay, tự disarm LIVE execution | `POST /api/control/mode {"confirm":"SET_MODE","mode":"PAPER"}` |

### Cách bật LIVE execution (chỉ khi thật sự muốn giao dịch thật — TỰ CHỊU RỦI RO)

> ⚠️ **CẢNH BÁO**: Bật LIVE execution nghĩa là app có thể gửi **lệnh thật** tới tài khoản MetaTrader 5. Chỉ làm trên tài khoản demo hoặc khi bạn hiểu rõ rủi ro. Mặc định **TẮT** và mọi test/dev đều dùng broker giả lập (không bao giờ gửi lệnh thật).

1. Mở `trading_web/config.json` → đặt `"safety": {"live_execution_enabled": true, ...}` **hoặc** đặt env `TRADING_WEB_LIVE_EXECUTION_ENABLED=1` trước khi chạy server.
2. (Tuỳ chọn) siết risk gate trong khối `live`: `symbol_whitelist`, `max_risk_pct`, `daily_loss_stop_pct`, `max_positions`, `max_spread_points`, `max_volume`, `magic`.
3. Khởi động lại server. UI hiện panel **LIVE EXECUTION · MT5** ở trạng thái `ĐÃ BẬT · CHƯA ARM`.
4. Trên UI: bấm pill chế độ → chuyển sang **LIVE** (2 lớp, gõ `LIVE READ-ONLY`).
5. Bấm **BẬT LIVE EXECUTION** → tích 2 xác nhận → gõ đúng `XAC NHAN LIVE` → **ARM LIVE EXECUTION**. Token phiên chỉ lưu trong bộ nhớ tab, hết hạn sau `live.token_ttl_sec` giây.
6. Gửi lệnh thật từ form (SL **bắt buộc**). Mỗi lệnh phải qua các cổng: đang bật + token hợp lệ + chế độ LIVE; symbol whitelist; volume trong `[lot_min, max_volume]` đúng bước lot; spread ≤ ngưỡng; số vị thế mở < `max_positions`; daily loss < `daily_loss_stop_pct` (lưu `live_day_state.json`); risk % = |entry−SL|×volume×value_per_price / equity × 100 ≤ `max_risk_pct`; SL/TP đúng hướng; equity > 0. Bị chặn → HTTP 400 kèm lý do; **mọi lần thử (kể cả bị chặn) ghi vào `data/trading_web/live_audit.jsonl`**.
7. Tắt lại bất cứ lúc nào: **DISARM** / quay về PAPER / đặt lại `live_execution_enabled=false`. API thực thi cũng trả **403** nếu đang tắt (kể cả khi có token giả).

Từ Phase 6a các nút UI ở bước 4–7 nhận **403 `viewer_read_only`** cho tới khi renderer được nối với control plane (task tiếp theo); gọi bằng API qua control plane (header `X-Control-Who` + `confirm`, xem mục 6): bước 4 `POST /api/control/mode` (`SET_MODE`), bước 5 `POST /api/control/live/arm` (`ARM_LIVE`), bước 6 `POST /api/control/live/order` (`LIVE_ORDER`), đóng lệnh `POST /api/control/live/close` (`LIVE_CLOSE`) hoặc `live/close_all` (`LIVE_CLOSE_ALL`), bước 7 `POST /api/control/live/disarm` (`DISARM_LIVE`). Các route cũ `/api/mode`, `/api/live/*` trả 403 `viewer_read_only`.

### 5B. LIVE AUTO không giám sát — arm bền, risk guard, circuit breaker (Phase 4)

> ⚠️ **CẢNH BÁO NGHIÊM TRỌNG**: LIVE AUTO sẽ **tự gửi lệnh THẬT không cần người ngồi máy** khi đủ 4 điều kiện: (1) app đang ở mode **LIVE**, (2) `safety.live_execution_enabled=true`, (3) LIVE AUTO đang **armed** (còn hạn), (4) `auto_cycle.enabled=true`. Chỉ arm khi bạn thực sự muốn tự động giao dịch tiền thật; mọi trách nhiệm thuộc về bạn.

**Điều kiện thực thi:** mode `LIVE` + `safety.live_execution_enabled=true` + `live_auto_state.json` armed & chưa hết hạn & không bị circuit breaker + `auto_cycle.enabled=true` + `auto_execute=true` + FCC healthy + verdict không bị veto + mọi risk gate pass. Nếu thiếu bất kỳ điều kiện nào, AUTO chỉ ghi audit block và **không gửi lệnh**.

**Quy tắc quản lý vị thế:** app chỉ đọc/đóng/sửa các vị thế/lệnh có `magic == live.magic` (mặc định **20261224**). Vị thế của hệ thống khác (scalper magic 0…) chỉ hiển thị read-only, app **không bao giờ** đóng/sửa. BUY/SELL đã duyệt → mở lệnh thật kèm SL/TP bắt buộc (broker tự xử lý SL/TP); verdict CLOSE → đóng vị thế magic app của symbol; verdict ngược chiều → đóng vị thế magic app ngược chiều trước khi cân nhắc entry mới; HOLD/WAIT → không làm gì.

**Risk gate deterministic cho LIVE AUTO** (không thể bị LLM xoá): whitelist symbol; spread filter; `live.max_volume` (lot size tính lại theo **equity thật** qua `risk.calc_lot`, không dùng equity PAPER); `live.max_risk_pct` + hard cap **≤ 1%**; SL bắt buộc + đúng hướng + TP bắt buộc; đếm `max_positions` và dedupe 1 vị thế magic app/symbol; `daily_loss_stop_pct`; `max_daily_trades`; ngưỡng `min_confidence` / `max_uncertainty` / `min_rr` / `vote_min_alignment` (lấy từ `risk.*` + genome tiến hóa đang active); FCC offline → không gửi lệnh; cooldown chống retry dồn dập sau lỗi broker.

**Circuit breaker:** tự động **disarm + khoá LIVE AUTO hết ngày** (state `circuit_open=true`, `circuit_date=YYYY-MM-DD`) khi: chạm `live.daily_loss_stop_pct` (tính theo equity ngày), thua liên tiếp ≥ `live.max_consecutive_losses` (mặc định 2), hoặc lỗi liên tiếp ≥ `live.max_errors` (mặc định 5). Circuit tự mở khoá khi sang ngày mới; hoặc mở khoá thủ công bằng `POST /api/control/live/auto/disarm {"confirm":"DISARM_LIVE_AUTO","reset_circuit": true}` (reset cả streak/errors + baseline dừng lỗ ngày). Khi circuit đang khoá, `POST /api/control/live/auto/arm` trả **423** và UI hiện `KHÓA CIRCUIT BREAKER`.

**Arm bền (persistent):** lưu `data/trading_web/live_auto_state.json` gồm `armed, armed_at, expires_at, armed_by, note` + circuit fields; TTL `live.auto_arm_ttl_sec` mặc định **604800s (7 ngày)**; giữ qua restart server tới khi hết hạn (lưu ý: mode vẫn reset về PAPER sau restart theo mặc định an toàn — cần chuyển lại mode LIVE để LIVE AUTO active). Hết hạn tự disarm + audit `live_auto_expired`. Mọi sự kiện arm/disarm/order/veto/block/close/trade/circuit đều ghi `data/trading_web/live_audit.jsonl` (event tiền tố `live_auto_*`).

**Quy trình arm LIVE AUTO (API):**

```powershell
# Mọi lệnh đổi trạng thái đi qua control plane: header X-Control-Who (tên người thao tác) + confirm đúng cụm từ.
# 1) Bật cấu hình (làm 1 lần): sửa trading_web/config.json safety.live_execution_enabled=true
#    hoặc env TRADING_WEB_LIVE_EXECUTION_ENABLED=1 rồi khởi động lại server.
# 2) Chuyển mode LIVE (xác nhận 2 lớp)
curl.exe -s -X POST http://127.0.0.1:8788/api/control/mode -H "X-Control-Who: khoa" -H "Content-Type: application/json" ^
  -d '{"confirm":"SET_MODE","mode":"LIVE","confirm_live":true,"confirm_risk":true,"confirm_phrase":"LIVE READ-ONLY"}'
# 3) Arm LIVE AUTO (bền tới live.auto_arm_ttl_sec; cần confirm_auto_risk + đúng cụm từ)
curl.exe -s -X POST http://127.0.0.1:8788/api/control/live/auto/arm -H "X-Control-Who: khoa" -H "Content-Type: application/json" ^
  -d '{"confirm":"ARM_LIVE_AUTO","confirm_auto_risk":true,"confirm_live":true,"confirm_phrase":"XAC NHAN LIVE","note":"owner unattended"}'
# 4) Bật vòng lặp AUTO (interval 30..600s, chọn symbol)
curl.exe -s -X POST http://127.0.0.1:8788/api/control/auto -H "X-Control-Who: khoa" -H "Content-Type: application/json" ^
  -d '{"confirm":"SET_AUTO","enabled":true,"interval_sec":60,"symbols":["XAUUSDc"]}'
# 5) Kiểm tra trạng thái / performance / circuit breaker (GET — người xem)
curl.exe -s http://127.0.0.1:8788/api/live/auto
# 6) Dừng khẩn cấp
curl.exe -s -X POST http://127.0.0.1:8788/api/control/live/auto/disarm -H "X-Control-Who: khoa" -H "Content-Type: application/json" -d '{"confirm":"DISARM_LIVE_AUTO","reason":"owner_stop"}'
```

Qua control plane, `POST /api/control/live/auto/arm` trả **400** `who_required` nếu thiếu header `X-Control-Who` và **403** `confirmation_required` nếu `confirm` khác `ARM_LIVE_AUTO`; sau đó action giữ nguyên mã cũ: **403** nếu `live_execution_enabled=false` hoặc chưa ở mode LIVE; **423** nếu circuit breaker đang khoá; **400** nếu thiếu `confirm_auto_risk=true` hoặc sai cụm từ `XAC NHAN LIVE`. Có thể gọi alias `GET /api/live/auto/status`; trạng thái LIVE AUTO cũng nằm trong `GET /api/live/status` (field `auto`) và `GET /api/state` (field `live_auto`, `live_performance`, `safety.live_auto_*`).

**Cấu hình đề xuất thận trọng** (đặc biệt tài khoản nhỏ ~488–506 USC ≈ $4.9–5.1, XAUUSDc min lot 0.01, ATR ~3.4, tick_value 0.1/tick/1 lot):

```json
"live": {
  "symbol_whitelist": ["XAUUSDc"],
  "max_risk_pct": 0.75,
  "hard_max_risk_pct": 1.0,
  "daily_loss_stop_pct": 2.0,
  "max_positions": 1,
  "max_positions_per_symbol": 1,
  "max_daily_trades": 3,
  "max_spread_points": 250,
  "max_volume": 0.01,
  "magic": 20261224,
  "auto_arm_ttl_sec": 604800,
  "max_consecutive_losses": 2,
  "max_errors": 3,
  "order_retry_cooldown_sec": 120.0
}
```
Lưu ý toán rủi ro thực tế: với equity ~506 USC, lot tối thiểu 0.01 XAUUSDc, mỗi $1 giá đi ngược ≈ 1 USC (1 lot ≈ 100 USC/$1). SL 1.5×ATR (~5.1) ≈ 5.1 USC ≈ **~1.0% equity** — sát/vượt hard cap 1%, nên LIVE AUTO có thể bị veto `lot_sizing: min_lot_exceeds_hard_risk_cap` nếu SL quá xa; với `max_risk_pct=0.75%` chỉ vào được khi SL ≲ 3.8 USC (ATR thấp) hoặc khi genome `default_sl_atr` về gần 1.0. **Khuyến nghị:** nạp thêm vốn (≥ ~$20–50) hoặc chỉ test trên tài khoản demo trước; không nới hard cap 1%; bắt đầu `max_volume=0.01`, `max_daily_trades=3`, `max_positions=1`.

### 5C. Tự tiến hóa (Evolution Engine — Phase 4)

- **Genome bounded** (lưu `data/trading_web/evolution.json` + lịch sử `evolution_history.jsonl`):
  - `min_confidence` ∈ [0.50, 0.80] → override `risk.min_confidence` (gate confidence trong `risk.evaluate_risk`, dùng cho cả PAPER và LIVE).
  - `max_uncertainty` ∈ [0.40, 0.75] → override `risk.max_uncertainty`.
  - `min_rr` ∈ [1.2, 3.0] → override `risk.min_rr` (TP tối thiểu + clamp RR).
  - `default_sl_atr` ∈ [1.0, 3.0] → override `risk.default_sl_atr` (SL mặc định theo ATR).
  - `risk_pct` ∈ [0.25, 1.0] và **≤ hard_max_risk_pct** → override `risk.max_risk_pct` (risk %/lệnh + clamp).
  - `vote_min_alignment` ∈ [0.5, 1.0] → gate `vote_alignment` trong `risk.evaluate_risk` (council votes phải cùng phe với action).
  - Override được merge trong `TradingWebApp.risk_limits()` nên áp dụng thật cho verdict council (PAPER) và risk gate LIVE AUTO; bounds được clamp lại mỗi lần load/suggest.
- **Evaluator replay**: đọc decision journal + outcomes đã đóng (features: confidence, uncertainty, rr, regime, vote_alignment, symbol; outcome: pnl_r/win), lọc theo genome ứng viên rồi tính expectancy_r, winrate, profit_factor, max_drawdown_r; outcome gần đây có trọng số cao hơn (`recency_decay`). `score = 0.6·expectancy_r + 0.3·winrate + 0.1·min(profit_factor, 3)`.
- **Mutation & promotion**: mỗi cycle sinh `population_size` mutant bounded (RNG seed tất định `evolution.seed + generation`), cộng thêm đề xuất reflection đã bound (nếu có); chỉ promote genome tốt nhất nếu **có ≥ `evolution.min_samples` (mặc định 20) outcome đã đóng** và `score_candidate > score_active + promotion_margin`; ngược lại giữ nguyên. Mỗi cycle lưu `generation`, `params_before/after`, `score_before/after`, `n`, `reason`, danh sách candidates vào lịch sử.
- **FCC reflection**: scheduler server-side (timer + outcome counter) tự chạy async mỗi `reflection_every_outcomes` outcome mới hoặc mỗi `reflection_interval_sec` (4h); tóm tắt decisions/outcomes gần đây + active genome + lessons, gọi FCC qua `client.complete_json` để sinh bài học tiếng Việt ngắn + gợi ý tham số; gợi ý bị **validate/bound** vào giới hạn (không bao giờ ra ngoài bounds; `risk_pct ≤ 1%`), chỉ là candidate cho evaluator — không tự promote. Bài học lưu vào memory (`council/evolution_lessons.jsonl`) và được chèn vào prompt analyst (`EVOLUTION_LESSONS`) trong `council.build_context_text`. FCC offline/lỗi/JSON sai → fail-closed skip, không raise, không block AUTO.
- **Tắt/bật**: `evolution.enabled` (mặc định `true`) hoặc env `TRADING_WEB_EVOLUTION_ENABLED=0`. API: `GET /api/evolution`; chạy thủ công qua control plane `POST /api/control/evolution/cycle {"confirm":"EVOLUTION_CYCLE"}` và `POST /api/control/evolution/reflect {"confirm":"EVOLUTION_REFLECT"}` (header `X-Control-Who`). State cũng có trong `GET /api/state` field `evolution`; UI tab **Tiến hóa & LIVE AUTO** refresh qua SSE.
- **Giới hạn an toàn**: tiến hóa chỉ đổi tham số trong bounds cố định, không thể nới hard cap rủi ro, không đổi magic, không tắt risk gate/circuit breaker, không đặt lệnh trực tiếp.

- **FCC/backend offline → fail-closed WAIT**: `council.run_council` trả verdict `WAIT`, `lot=0`, `risk.veto=true`, `fcc.healthy=false`; UI hiện badge đỏ `FCC OFFLINE · FAIL-CLOSED WAIT` + banner; nút vào lệnh PAPER bị tắt. Backend mất kết nối → banner đỏ `MẤT KẾT NỐI BACKEND`. AUTO gặp FCC lỗi liên tiếp sẽ tăng backoff (15s → 30s → … tối đa 300s) và không spam FCC. Từ Phase 6a vòng lặp còn vào **`SAFE_LOCK`** (lý do `agent_error: FCC OFFLINE: <lỗi>`) và ghi sự kiện chart `LOOP_STAGE` stage `VALIDATE` outcome `agent_error`; trong `SAFE_LOCK` stage RISK_CHECK chặn mọi lệnh mới (`loop_state:SAFE_LOCK`). Vòng lặp tự về `RUNNING` ở chu kỳ kế tiếp sau khi broker reconcile thành công (`recovered: broker reconciliation ok`), hoặc ngay khi operator gọi `POST /api/control/resume {"confirm":"RESUME"}`.
- **Stage nào của vòng lặp ném lỗi** → vòng lặp vào `SAFE_LOCK` (lý do `<stage>: <lỗi>`), sự kiện chart `LOOP_STAGE` của stage đó có outcome `error`; broker mất kết nối → `SAFE_LOCK` `broker_disconnected: <lỗi>` và stage OBSERVE dừng ở `broker_disconnected`. Dữ liệu của symbol được giao dịch cũ hơn `data.max_stale_bars` × độ dài nến của khung (M5 → 3000 giây) → OBSERVE `stale_data`, chu kỳ AUTO dừng tại đó và scheduler báo `paused_reason: market_stale` (xem `auto` trong `/api/state`).
- **Risk Manager deterministic veto** (`risk.py`): equity>0, daily loss stop, spread filter, max positions, max daily trades, confidence/uncertainty, council conflict/opposes, SL/TP geometry & ATR bounds, risk % + hard cap 1%, lot sizing từ broker metadata. LLM chỉ được *thêm* veto, không bao giờ xóa veto deterministic. Spread XAUUSDc thực tế ~200 pts ≤ ngưỡng 350 pts (config `risk_by_symbol`), BTC ≤ 1500 pts.
- Ngưỡng rủi ro trong `trading_web/config.json`: `risk` + ghi đè `risk_by_symbol` (broker tính point 0.001 cho XAUUSDc, 0.01 cho BTCUSDc).

### 5D. Vòng lặp Agent tự chủ ở PAPER (Phase 6a)

Mỗi chu kỳ `AgentLoop.run_cycle` đi qua 11 stage (`OBSERVE → ANALYZE → FORM_HYPOTHESIS → VALIDATE → RISK_CHECK → EXECUTE → MONITOR → ADAPT → CLOSE → EVALUATE → LEARN`). Agent quan sát và vẽ lên SuperChart qua `AgentChartController` (đối tượng trong `chart_objects.json`, dòng hoạt động trong `chart_activity.json`), quyết định qua hội đồng, và vào lệnh PAPER **chỉ** qua `IndependentRiskPolicy` → `ExecutionEngine` → `TradeLedger`. Chi tiết từng stage, sự kiện chart và bảng quyền route: `docs/PHASE6_LOOP.md`.

**1. Chạy trên dữ liệu PAPER / DEMO, cổng trống, thư mục state tạm:**

```powershell
python run_server.py --port 8790 --state-dir .\data\tw_paper --source demo
```

`live_trading_armed` luôn `false` ở chế độ PAPER; `--source demo` buộc nến DEMO (có nhãn, không gọi MT5).

**2. Chọn workspace của Agent và bật AUTO (control plane):**

```powershell
curl.exe -s -X POST http://127.0.0.1:8790/api/control/workspace -H "X-Control-Who: khoa" -H "Content-Type: application/json" ^
  -d '{"confirm":"SET_WORKSPACE","symbol":"XAUUSDc","timeframe":"M5"}'
curl.exe -s -X POST http://127.0.0.1:8790/api/control/auto -H "X-Control-Who: khoa" -H "Content-Type: application/json" ^
  -d '{"confirm":"SET_AUTO","enabled":true,"interval_sec":60,"symbols":["XAUUSDc"]}'
```

Hoặc bật sẵn bằng `auto_cycle.enabled=true` + `auto_cycle.symbols` trong `config.json`; `symbols` rỗng = chạy trên symbol trong workspace của Agent.

**3. Chạy một chu kỳ thủ công (chỉ quan sát, phân tích, vẽ và kiểm tra rủi ro — không vào lệnh):**

```powershell
curl.exe -s -X POST http://127.0.0.1:8790/api/control/council/run -H "X-Control-Who: khoa" -H "Content-Type: application/json" ^
  -d '{"confirm":"RUN_COUNCIL","symbol":"XAUUSDc","timeframe":"M5"}'
curl.exe -s "http://127.0.0.1:8790/api/council/status?job_id=<job_id>"
```

Trả **202** `{job_id}` (**409** khi Agent đang `PAUSED`/`EMERGENCY_STOP`); kết quả job có `stages`, `stage_meta`, `execution`, `paused`. Chỉ chu kỳ AUTO (`auto_execute=true`) mới mở/đóng lệnh PAPER.

**4. Quan sát (GET — người xem):**

```powershell
curl.exe -s http://127.0.0.1:8790/api/control/status        # loop_state, agent_paused, emergency_stop, circuit_breaker_open, risk_limits
curl.exe -s http://127.0.0.1:8790/api/state                  # loop, auto, watched, chart_workspace, market_stale, positions, performance
curl.exe -s "http://127.0.0.1:8790/api/chart/activity?limit=50"   # OBSERVING_ZONE, MARKING_FVG, ORDER_FILLED, CLOSING_POSITION, LOOP_STAGE…
curl.exe -s "http://127.0.0.1:8790/api/chart/objects?symbol=XAUUSDc&timeframe=M5&state=active"
curl.exe -s "http://127.0.0.1:8790/api/control/audit?limit=50"    # mọi lần gọi control plane: ai, lúc nào, kết quả
```

**5. Dừng:**

```powershell
curl.exe -s -X POST http://127.0.0.1:8790/api/control/auto -H "X-Control-Who: khoa" -H "Content-Type: application/json" -d '{"confirm":"SET_AUTO","enabled":false}'
curl.exe -s -X POST http://127.0.0.1:8790/api/control/pause -H "X-Control-Who: khoa" -H "Content-Type: application/json" -d '{"confirm":"PAUSE"}'
curl.exe -s -X POST http://127.0.0.1:8790/api/control/emergency_stop -H "X-Control-Who: khoa" -H "Content-Type: application/json" ^
  -d '{"confirm":"EMERGENCY_STOP","reason":"owner stop","close_positions":true}'
curl.exe -s -X POST http://127.0.0.1:8790/api/control/emergency_release -H "X-Control-Who: khoa" -H "Content-Type: application/json" -d '{"confirm":"EMERGENCY_RELEASE"}'
curl.exe -s -X POST http://127.0.0.1:8790/api/control/resume -H "X-Control-Who: khoa" -H "Content-Type: application/json" -d '{"confirm":"RESUME"}'
```

Trạng thái vòng lặp (`loop.state` trong `/api/state`; mỗi lần đổi ghi `loop_state.json`, giữ qua restart):

| Trạng thái | Vì sao vào | Agent làm gì | Ra bằng cách nào |
|---|---|---|---|
| `RUNNING` | Mặc định | Chạy đủ 11 stage | — |
| `PAUSED` | Operator `pause` | Không chạy stage nào (chu kỳ `skipped`); `council/run` trả 409 | `resume` |
| `EMERGENCY_STOP` | Operator `emergency_stop` (kill switch) | Không chạy stage nào; mọi đường vào lệnh bị chặn; `close_positions:true` đóng vị thế PAPER với `exit_reason` `EMERGENCY_STOP` | `emergency_release` (`pause`/`resume` trả 409 cho tới lúc đó) |
| `SAFE_LOCK` | Tự vào: broker mất kết nối, FCC offline, hoặc một stage ném lỗi | Vẫn quan sát/phân tích nhưng RISK_CHECK chặn lệnh mới | Tự về `RUNNING` ở chu kỳ kế tiếp khi broker reconcile ok, hoặc `resume` |

**Ledger và audit ghi ở đâu** (`<state_dir>`, mặc định `data/trading_web/`):

| File | Nội dung |
|---|---|
| `trade_ledger.jsonl` | Sổ giao dịch bất biến: mỗi dòng `{seq, event_id, ts, ts_epoch, event_type, order_id, prev_hash, payload, entry_hash}` nối thành chuỗi SHA-256; `payload.trade` mang Unique Order ID (`order_id`), `broker_ticket`, `agent_id`, `strategy_id`, `symbol`, `execution_status` (`SIGNAL_DETECTED → SIGNAL_VALIDATED → … → POSITION_CLOSED`, mỗi chuyển trạng thái là một dòng `STATE_TRANSITION` kèm `broker_confirmed`), `entry`/`sl`/`tp`/volume, `actual_fill_price`, `exit_reason`, `is_simulated`, `magic`. Kiểm chuỗi: `TradeLedger.verify_chain()` |
| `trade_ledger.jsonl.head` | Con dấu đầu chuỗi `{last_seq, head_hash, initial_balance}` |
| `paper.engine.json` | Trạng thái broker mô phỏng: vị thế mở, lệnh chờ, deals, balance |
| `paper.json` | Tài khoản PAPER + lịch sử đóng |
| `control_audit.jsonl` | Mọi lần gọi control plane (kể cả bị từ chối): `{id, ts, event, data {who, request, status, ok, result}}` |
| `loop_state.json` | Trạng thái vòng lặp |
| `control_limits.json` | Giới hạn `RiskPolicyConfig` đặt qua control plane (`{"limits", "set_by"}`) |
| `chart_objects.json`, `chart_activity.json`, `chart_viewport.json` | Đối tượng SuperChart, dòng hoạt động (`seq` tăng đơn điệu qua restart), viewport |
| `council/decisions.jsonl`, `outcomes.jsonl`, `events.jsonl` | Verdict hội đồng, outcome sau khi đóng, sự kiện |
| `logs/app.log` | Log ứng dụng |

---

## 6. API

Từ Phase 6a HTTP chỉ có 2 loại caller. **Người xem: chỉ GET**, không route nào của người xem đổi được trạng thái server (lệnh, vị thế, SL/TP, mode, chiến lược, giới hạn rủi ro, đối tượng chart, symbol/khung Agent làm việc). **Control plane: `POST /api/control/<action>`**, với 3 quy tắc (`control_plane.py`):

1. Header `X-Control-Who: <tên người thao tác>` bắt buộc (cắt ở 64 ký tự, chỉ lấy từ header, không lấy từ body) — thiếu → **400** `who_required`. Header tuỳ chỉnh không gửi được cross-origin nếu server không trả CORS preflight, nên một trang web khác không thể gọi control plane.
2. Body phải có `confirm` đúng cụm từ của action (ví dụ `"SET_AUTO"`, `"EMERGENCY_STOP"`) — thiếu/sai → **403** `confirmation_required` kèm `required_confirm`. Danh sách cụm từ: `GET /api/control/status` → `actions`.
3. Mọi lần gọi (thành công hay bị từ chối) ghi `control_audit.jsonl` với `who`, `request`, `status`, `result`; đọc qua `GET /api/control/audit?limit=50`.

19 route POST cũ (`/api/ask`, `/api/council/run`, `/api/auto`, `/api/mode`, `/api/config`, `/api/paper/*`, `/api/live/*` kể cả alias, `/api/evolution/*`) trả **403 `viewer_read_only`** kèm `control_path` của action thay thế; POST tới `/api/*` không tồn tại → 404; PUT/PATCH/DELETE → 405; ghi vào `/api/chart/*` → 403 `only_view_enforced`. Control plane chỉ trả lời client loopback: `Host` không phải loopback → **403** `control plane answers loopback clients only`.

| Method | Path | Mô tả |
|---|---|---|
| GET | `/` , `/static/*` | SPA + assets (không CDN) |
| GET | `/api/health` | Trạng thái app, FCC, mode, MT5 interpreter, skills, memory, pending jobs |
| GET | `/api/state` | State tổng hợp: market, indicators, account (kèm live_positions/live_orders read-only), positions, orders, closed_trades, equity_curve, risk (limits/current/gates/veto), council (latest/history 50/auto_cycle/fcc/activity/job), **auto**, **live**, safety, journal, systems, errors. Từ Phase 6a thêm **`loop`** (`state`, `reason`, `cycles_completed`, `stages`), **`control`** (`loop_state`, `agent_paused`, `emergency_stop`, `circuit_breaker_open`, `live_trading_armed`, `risk_limits`), **`watched`** và **`chart_workspace`** (workspace của Agent: viewport, bias, watched_zones, `ai_cursor`), **`market_stale`**/`stale_sec`/`stale_limit_sec`/`stale_bars`, **`performance`** + `equity_curve` tính từ ledger (`equity_source: "ledger"`). Chỉ đọc: `?symbol=&timeframe=` trả 403 `viewer_read_only` |
| GET | `/api/chart/objects?symbol=&timeframe=&state=&kind=` | Đối tượng SuperChart (Only View): `{ok, only_view, objects[]}` — `id`, `kind` (13 loại: horizontal_line, trendline, price_zone, liquidity_zone, liquidity_sweep, fvg, order_block, support_resistance, bos_choch, entry_plan, signal_marker, focus_region, bias_marker), `coords`, `label`, `bias`, `state` (`active` / `mitigated` / `expired` / `cancelled` / `consumed`), `source`, `meta`; lọc theo symbol/khung (`timeframe` hoặc `tf`)/state/kind — 400 nếu state/kind không hợp lệ |
| GET | `/api/chart/activity?limit=50&since_seq=&symbol=` | Hoạt động của Agent trên chart (feed giữ tối đa 200 dòng; `limit` 1–200; `seq > since_seq`): `OBSERVING_ZONE`, `SWITCHING_TIMEFRAME`, `ZOOMING_REGION`, `BIAS_CHANGED`, `MARKING_FVG`, `MARKING_ORDER_BLOCK`, `LIQUIDITY_SWEEP_DETECTED`, `SUBMITTING_ORDER`, `ORDER_FILLED`, `ORDER_REJECTED`, `CLOSING_POSITION`, `LOOP_STAGE` |
| GET | `/api/chart/viewport` | Viewport của Agent: `{symbol, timeframe, visible_from_t, visible_to_t, focus_price_low, focus_price_high, bias, ai_cursor, updated_at}` |
| GET | `/api/control/status` | `{ok, loop_state, agent_paused, emergency_stop, emergency_stop_reason, circuit_breaker_open, live_trading_armed, mode, live_execution_enabled, risk_limits, actions, audit_tail}` |
| GET | `/api/control/risk_limits` · `/api/control/audit?limit=50` | Giới hạn `RiskPolicyConfig` hiện hành · audit control plane (mặc định 50, tối đa 1000 dòng) |
| GET | `/api/candles?symbol=&timeframe=&limit=300&source=auto` | Nến + indicators (ema20/50 arrays, rsi14, atr14, adx14, trend, features) + `levels` (dict giữ nguyên tương thích) + `level_lines[]` (ENTRY/SL/TP) + `markers` + `structure` + metadata nguồn |
| GET | `/api/structure?symbol=&timeframe=&limit=300&source=auto` | Cấu trúc thị trường từ **nến đã đóng**: `swings` (fractal HH/LH/HL/LL), `events` (BOS/CHoCH), `zones` (SUPPLY/DEMAND), `atr14`, `atr_pct`, `atr_ratio`, `volatility` (LOW/NORMAL/HIGH), `trend`, `bos`, `summary_vi`; kèm `closed_bars`, `lookahead:false` |
| GET | `/api/watchlist` | Watchlist quotes: từng symbol có `bid`, `ask`, `spread`, `spread_points`, `change_pct`, `sparkline[]` (30 close), `source`, `is_live`, `is_demo`, `active` |
| GET | `/api/stream?interval=2&once=0` | **SSE** đẩy `event: state` với `{type:"state", ts, state}` (state đầy đủ gồm watchlist + structure + performance) mỗi `interval` giây; `once=1` trả 1 event rồi đóng (tiện test); client tự reconnect |
| POST | `/api/control/ask` (`ASK`) | `{confirm:"ASK", question, symbol?, timeframe?}` → **202** `{job_id, status:"running", read_only:true}`; **429** kèm `retry_after_sec` khi hỏi quá nhanh (mặc định 1 câu/10s); **400** khi thiếu câu hỏi/symbol sai. Tư vấn read-only, **không bao giờ đặt lệnh** |
| GET | `/api/ask/status?job_id=` | Trạng thái job hỏi AGI: `running` / `done` / `error`, `answer`, `model`, `latency_ms`, `elapsed_ms`, `error` (fail-closed khi FCC offline) |
| GET | `/api/ask/history?limit=20` | Lịch sử Q/A đã lưu (`ask_history.jsonl`), mới nhất trước, kèm `ok`, `model`, `latency_ms`, `error` |
| POST | `/api/control/council/run` (`RUN_COUNCIL`) | `{confirm:"RUN_COUNCIL", symbol?, timeframe?, source?}` chạy một chu kỳ vòng lặp bất đồng bộ: **202** `{job_id, status:"running", dedup}` (`dedup:true` nếu đã có job cùng cặp); **409** khi Agent đang `PAUSED`/`EMERGENCY_STOP`. Chu kỳ thủ công không vào lệnh (`execution.opened=false`) |
| GET | `/api/council/status?job_id=` | Trạng thái job: `running` / `done` / `error`, `elapsed_ms`, `result` (verdict schema 1.0), `error` |
| GET | `/api/council/latest?symbol=&timeframe=` | Verdict mới nhất (kể cả sau restart từ `latest_verdicts.json`) |
| GET | `/api/council/history?limit=50` | Lịch sử decision đã ghi trong memory (mặc định 50, gồm `agents`/`risk`/`execution`/`outcome` đầy đủ) |
| GET | `/api/decisions/<id>` | Chi tiết 1 quyết định trong lịch sử |
| POST | `/api/control/auto` (`SET_AUTO`) | `{confirm:"SET_AUTO", enabled?, interval_sec?, symbols?, auto_execute?}` (ít nhất một trong `enabled`/`interval_sec`/`symbols`) — bật/tắt vòng lặp AUTO server-side (interval **30..600s**), lưu `auto_config.json` |
| POST | `/api/control/mode` (`SET_MODE`) | `{confirm:"SET_MODE", mode:"PAPER"}` hoặc `{confirm:"SET_MODE", mode:"LIVE", confirm_live:true, confirm_risk:true, confirm_phrase:"LIVE READ-ONLY"}` — LIVE cần double confirm như trên; về PAPER tự disarm LIVE execution |
| POST | `/api/control/workspace` (`SET_WORKSPACE`) | `{confirm:"SET_WORKSPACE", symbol, timeframe, auto_cycle?:{enabled, interval_sec}}` — đổi symbol/khung Agent làm việc (SuperChart theo `chart_workspace`); interval 30..600s |
| POST | `/api/control/pause` (`PAUSE`) · `/api/control/resume` (`RESUME`) | `{confirm:"PAUSE", reason?}` / `{confirm:"RESUME"}` — vòng lặp `PAUSED` không chạy stage nào / về `RUNNING`; **409** khi `EMERGENCY_STOP` đang bật |
| POST | `/api/control/emergency_stop` (`EMERGENCY_STOP`) | `{confirm:"EMERGENCY_STOP", reason?, close_positions?:true}` — kill switch: vòng lặp `EMERGENCY_STOP`, mọi đường vào lệnh bị chặn; `close_positions:true` đóng vị thế PAPER (`exit_reason` `EMERGENCY_STOP`) |
| POST | `/api/control/emergency_release` (`EMERGENCY_RELEASE`) | `{confirm:"EMERGENCY_RELEASE"}` — gỡ kill switch, vòng lặp về `RUNNING`; **409** nếu không đang stop |
| POST | `/api/control/risk_limits` (`SET_RISK_LIMITS`) | `{confirm:"SET_RISK_LIMITS", limits:{<trường RiskPolicyConfig>: giá trị}}` — đổi giới hạn rủi ro độc lập (xem “Cấu hình `RiskPolicyConfig`”); **400** nếu không hợp lệ |
| POST | `/api/control/paper/order` (`PAPER_ORDER`) | Mở lệnh PAPER: `{confirm:"PAPER_ORDER", decision_id}` (từ verdict đã duyệt) hoặc `{confirm:"PAPER_ORDER", symbol, side, lot, sl?, tp?}` (manual, chịu hard risk cap nếu có SL) — luôn qua `IndependentRiskPolicy` + `ExecutionEngine` |
| POST | `/api/control/paper/close` (`PAPER_CLOSE`) | `{confirm:"PAPER_CLOSE", id}` đóng vị thế PAPER theo giá hiện tại (bid cho BUY / ask cho SELL) |
| POST | `/api/control/paper/reset` (`PAPER_RESET`) | `{confirm:"PAPER_RESET"}` đặt lại tài khoản PAPER (giữ giới hạn đã đặt qua `risk_limits`) |
| GET | `/api/journal?symbol=&action=&outcome=&q=&page=1&limit=50` | Bài học memory PAPER + lessons dca-bot + stats + **`performance`** (decisions, paper_trades, winrate, total_pnl, avg_r, profit_factor, max_drawdown, streak, per_symbol) + **`decisions`** đã lọc & phân trang (`total`, `page`, `pages`, `limit`, `filters`); `outcome=PENDING` lọc quyết định chưa đóng; search `q` trên id/symbol/action/rationale/summary/model/lý do thoát |
| GET | `/api/journal.csv?symbol=&action=&outcome=&q=` | Xuất CSV (UTF-8 BOM, `Content-Disposition: attachment`) toàn bộ quyết định khớp bộ lọc: id, ts, symbol, timeframe, action, side, entry/sl/tp/lot, confidence, regime, veto, model, outcome, pnl, pnl_r, exit_reason, execution_note, rationale… |
| GET | `/api/systems` | Aggregate read-only: giữ nguyên `dca_bot`, `gold_daemon`, `services`, `errors` (tương thích) + thêm `cards[]` (status dot/status_label/last_updated/age_sec/summary/metrics/errors/warnings cho paper, dca_XAUUSDc, dca_BTCUSDc, gold_daemon, fcc, laya, onchart, mt5), `exposure` (paper/real/combined/accounts/by_symbol), `feeds` (latest `agi_council_feed.jsonl` + `agi_memory.jsonl`) |
| GET | `/api/live/status` | Trạng thái LIVE execution: `live_execution_enabled`, `armed`, `armed_until`, risk gates, audit tail (không bao giờ trả token) |
| GET | `/api/live/positions` | Snapshot MT5 **read-only** (account, positions, orders, quotes) — hoạt động cả khi LIVE execution tắt |
| GET | `/api/live/audit?limit=30` | Tail audit log LIVE execution (`live_audit.jsonl`) |
| POST | `/api/control/live/arm` (`ARM_LIVE`) | `{confirm:"ARM_LIVE", confirm_live:true, confirm_risk:true, confirm_phrase:"XAC NHAN LIVE"}` → **403** nếu LIVE execution tắt; cần chế độ LIVE; trả token phiên có TTL |
| POST | `/api/control/live/disarm` (`DISARM_LIVE`) | `{confirm:"DISARM_LIVE"}` huỷ token phiên LIVE ngay |
| POST | `/api/control/live/order` (`LIVE_ORDER`) | `{confirm:"LIVE_ORDER", token, symbol, side, volume, sl, tp?, comment?}` — **403** nếu tắt/sai token/không ở LIVE; **400** nếu vi phạm risk gate; **502** nếu broker từ chối; **200** kèm ticket khi broker khớp |
| POST | `/api/control/live/close` (`LIVE_CLOSE`) | `{confirm:"LIVE_CLOSE", token, ticket}` đóng 1 vị thế thật |
| POST | `/api/control/live/close_all` (`LIVE_CLOSE_ALL`) | `{confirm:"LIVE_CLOSE_ALL", token, symbol?}` đóng tất cả vị thế thật (lọc magic của app) |
| GET | `/api/live/auto` (alias `/api/live/auto/status`) | Trạng thái LIVE AUTO bền: `enabled, mode, armed, active, armed_at, expires_at/expires_at_iso, remaining_sec, ttl_sec, armed_by, note, status_label (TẮT/ĐÃ ARM/KHÓA CIRCUIT BREAKER), circuit_breaker{open,reason,date,...}, can_arm, arm_blocked_reason, magic, risk_gates, performance{...}, audit_tail[]` |
| POST | `/api/control/live/auto/arm` (`ARM_LIVE_AUTO`) | `{confirm:"ARM_LIVE_AUTO", confirm_auto_risk:true, confirm_phrase:"XAC NHAN LIVE", confirm_live?:true, note?}` → **403** nếu LIVE execution tắt hoặc chưa mode LIVE; **423** nếu circuit breaker đang khoá; **400** thiếu xác nhận/sai cụm từ; **200** lưu `live_auto_state.json` (TTL `live.auto_arm_ttl_sec`) + audit `live_auto_armed` |
| POST | `/api/control/live/auto/disarm` (`DISARM_LIVE_AUTO`) | `{confirm:"DISARM_LIVE_AUTO", reason?, reset_circuit?:true}` → disarm LIVE AUTO ngay; `reset_circuit:true` mở khoá circuit breaker + reset streak/errors + baseline dừng lỗ ngày; audit `live_auto_disarmed` |
| GET | `/api/evolution` | Trạng thái evolution: `enabled, generation, active_genome, bounds, lessons, pending_suggestions, last_cycle, last_reflection, recent_changes, stats{total,wins,losses,winrate,expectancy_r,max_drawdown_r,per_symbol,per_regime}, active_metrics, samples, risk_overrides` |
| POST | `/api/control/evolution/cycle` (`EVOLUTION_CYCLE`) | Chạy 1 evaluator cycle thủ công (mutate → evaluate → promote nếu đủ mẫu + vượt margin), trả `generation, promoted, reason, n, score_before/after, params_before/after, candidates` |
| POST | `/api/control/evolution/reflect` (`EVOLUTION_REFLECT`) | Gọi FCC reflection ngay (đồng bộ); fail-closed trả `{ok:false, reason}` nếu FCC offline/lỗi; không bao giờ đặt lệnh |

Ghi chú: `GET /api/state` trả thêm `auto` (enabled/interval/symbols/next_cycle_at/countdown/backoff), `live` (status + audit tail + `auto`), `safety` (cờ LIVE execution + phrase + `live_auto_*`), `account.live_orders`, `council.history` (50), `council.job` (tiến độ), `journal` (stats ký ức), và từ Phase 3: **`structure`** (cấu trúc nến đóng của symbol đang xem), **`watchlist`** (quotes + sparkline), **`performance`** (analytics PAPER), **`ask`** (`min_interval_sec`, câu hỏi/trả lời gần nhất); từ Phase 4: **`live_auto`** (trạng thái LIVE AUTO + performance LIVE riêng), **`live_performance`** (wins/losses/winrate/PnL/expectancy/today/circuit), **`evolution`** (genome/generation/lessons/stats per symbol+regime); từ Phase 6a: **`loop`** (trạng thái vòng lặp), **`control`**, **`watched`** và **`chart_workspace`** (workspace của Agent), **`market_stale`**/`stale_sec`/`stale_limit_sec`/`stale_bars`, **`performance`** và `equity_curve` tính từ ledger. Các endpoint GET cũ giữ nguyên hợp đồng (chỉ thêm trường mới); các endpoint POST cũ từ Phase 6a trả **403 `viewer_read_only`** — gọi action tương ứng trong `/api/control/*`.

Ví dụ:

```powershell
curl.exe http://127.0.0.1:8788/api/health
# Chạy 1 chu kỳ thủ công qua control plane (header X-Control-Who + confirm RUN_COUNCIL)
$job = (curl.exe -s -X POST http://127.0.0.1:8788/api/control/council/run -H "X-Control-Who: khoa" -H "Content-Type: application/json" -d '{\"confirm\":\"RUN_COUNCIL\",\"symbol\":\"XAUUSDc\",\"timeframe\":\"M5\"}' | ConvertFrom-Json).job_id
curl.exe "http://127.0.0.1:8788/api/council/status?job_id=$job"
curl.exe "http://127.0.0.1:8788/api/chart/activity?limit=20"
```

---

## 7. Kiểm thử

```powershell
# Toàn bộ unit + integration (mock FCC, mock broker — KHÔNG gửi lệnh thật, không cần mạng/MT5).
# 216 test, khoảng 6 phút (đo ngày 2026-12-27: "Ran 216 tests in 345.996s" / "OK (skipped=2)")
python -m unittest discover -s trading_web/tests -v
# hoặc: python -m pytest trading_web/tests -q

# Live smoke (FCC :8082 thật + MT5 read-only thật; ~30-120 giây tuỳ model free)
$env:TRADING_WEB_LIVE_SMOKE="1"; python -m unittest trading_web.tests.test_trading_web.LiveSmokeTests -v
```

Bộ test Phase 2 (`trading_web/tests/test_phase2.py`) bao phủ: auto config (biên 30–600s + lưu/khôi phục), scheduler AUTO mở vị thế PAPER theo verdict, chặn vượt max_positions / trùng decision, HOLD giữ vị thế (đổi ở Phase 6a) + CLOSE đóng vị thế (`COUNCIL_CLOSE`) + outcome/lesson + liên kết decision history, SL/TP auto-close + streak/winrate/R, persistence sau restart (paper/equity/verdict/memory/auto config), FCC offline backoff/cooldown, dedupe chống chạy trùng, LIVE endpoints trả 403 khi tắt, env bật tắt, arm cần 2 cờ + đúng cụm từ + chế độ LIVE, token sai/hết hạn bị chặn, toàn bộ risk gate (whitelist, SL bắt buộc, volume cap, spread, max positions, daily loss stop, max risk %, SL/TP geometry), mock broker nhận lệnh/đóng lệnh đúng 1 lần + audit log, adapter `LiveBroker` bọc protocol subprocess MT5 + snapshot lỗi an toàn, lịch sử quyết định 50 + chi tiết agent + outcome, đếm dòng `agi_memory.jsonl`/`agi_council_feed.jsonl`, HTTP `/api/auto`, `/api/live/*` 403, `/api/state` mới. **Mọi test dùng mock broker — tuyệt đối không gửi lệnh thật.**

Bộ test Phase 4 (`trading_web/tests/test_phase4.py`) bao phủ (mọi test LIVE dùng `LiveAutoMockBroker`, **không gửi lệnh thật**, PAPER stats tách biệt): 403 auto-arm khi LIVE execution tắt; 403 khi mode PAPER; 400 khi thiếu `confirm_auto_risk`/sai cụm từ; arm bền ghi đủ field `live_auto_state.json` + audit arm/disarm; persistence qua restart; hết hạn TTL tự disarm + audit `live_auto_expired`; circuit breaker do streak lỗi chặn arm (423) và reset thủ công; AUTO loop LIVE+armed đặt lệnh mock đúng `magic`, SL/TP bắt buộc, đúng volume cap; risk veto (volume cap) chặn + audit lý do; dedupe 1 vị thế/symbol; **không bao giờ đóng/sửa vị thế magic 0 của EA khác**, CLOSE chỉ đóng ticket magic app; circuit breaker dừng lỗ ngày tự disarm/khoá; circuit breaker chuỗi thua 2 lệnh (fallback quote + deal history) tự disarm/khoá; tracking performance LIVE riêng (win/loss/winrate/PnL/expectancy/today PnL/trades); FCC offline không gửi lệnh; retry cooldown chống loop; quá nhiều lỗi trip circuit `too_many_errors`; disarm/expiry ngăn lệnh; PAPER mode vẫn chỉ mở lệnh PAPER; hard risk cap ≤1%; HTTP `/api/live/auto*`, `/api/evolution*`, state fields, audit; evolution genome bounds/validation/clamp + `risk_pct ≤ hard_max`; mutation bounded + deterministic seed; evaluator replay (filter theo genome, recency weighting, per-symbol/regime, max drawdown) + min-sample guard (≥20, không promote, vẫn log history); promotion chỉ khi vượt margin + log params/score/n/reason + persistence/restore; LLM reflection mocked FCC parse lessons + suggestions clamp bounds + lưu memory/evolution history + xuất hiện trong prompt analyst + fail-closed offline/error; pending suggestions chỉ promote qua evaluator; genome override áp dụng thật vào `risk_limits`/`evaluate_risk`/LIVE gates; scheduler tick async reflection + timer cycle + toggle `evolution.enabled=false`; evolution không có side effect lên broker/live audit.

Bộ test Phase 3 (`trading_web/tests/test_phase3.py`) bao phủ: tính cấu trúc (fractal swings, BOS/CHoCH, supply/demand zones, ATR/volatility, **không lookahead** — sửa nến cuối không đổi swing/event đã xác nhận, cửa sổ nến đóng bỏ nến đang hình thành, shape `/api/structure` + `/api/candles.structure`), performance analytics (winrate, PnL, avg R, profit factor, max drawdown, streak, per-symbol), systems aggregation (cards/status/exposure/feeds/accounts + thiếu file vẫn an toàn + `/api/systems`), watchlist state shape, SSE `/api/stream?once=1`, **ask AGI với FCC mock** (202 + poll, prompt grounded có giá/chỉ báo/cấu trúc/risk/vị thế, lưu history, rate-limit 429, offline fail-closed, **không mở lệnh/không gọi broker/không ghi live audit**), journal filter/search/pagination + outcome link + `/api/journal.csv`, safety (LIVE vẫn tắt mặc định, `/api/live/*` trả 403).

Bộ test Phase 5 (`test_phase5_execution.py`) và Phase 6a (`test_phase6_loop_stages.py`, `test_phase6_chart_analysis.py`, `test_phase6_execution_engine.py`, `test_phase6_exits.py`, `test_phase6_freshness.py`, `test_phase6_performance.py`, `test_phase6_control_plane.py`, `test_phase6_failure_safety.py`; helper `control_helpers.py` ánh xạ route cũ sang action control plane) bao phủ: vòng lặp 11 stage luôn phát đủ sự kiện chart `LOOP_STAGE`; phân tích SMC/MTF được vẽ lên chart; mọi lệnh PAPER đi qua `ExecutionEngine` + `TradeLedger` (không đường tắt); thoát vị thế theo cổng rủi ro / vô hiệu hoá kết cấu / hội đồng; độ tươi dữ liệu theo symbol được giao dịch; metrics từ ledger; Only View (mọi route gọi với đúng loại caller, POST cũ 403) và control plane (header, cụm từ xác nhận, audit); an toàn khi lỗi (FCC offline, agent lỗi, timeout khi gửi lệnh, broker bị khóa, `resume` không vượt khóa broker). Mọi test dùng broker mô phỏng + FCC giả, bind cổng 0, **không gửi lệnh thật**. Bằng chứng Phase 6a: `PHASE6A_REPORT.md` ở gốc repo (commit, dòng tóm tắt test, bảng quyền route, nhãn từng deliverable).

Bằng chứng Phase 4 lưu trong `docs/evidence/`:
- `phase4_unit_tests.txt` — output toàn bộ pytest/unittest (Phase 4 + regression; live smoke skipped)
- `phase4_http_smoke.txt` / `phase4_smoke_*.json` — smoke trên port 8789: health, state (live_auto/live_performance/evolution), `/api/live/auto`, `/api/evolution`, `/api/live/positions` (MT5 read-only thật), auto-arm 403 khi tắt, evolution cycle, reflect FCC thật (nếu khả dụng)
- `phase4_live_auto_1366.png`, `phase4_live_auto_1920.png`, `phase4_evolution_1366.png`, `phase4_evolution_1920.png` — screenshot panel LIVE AUTO + tab Tiến hóa
- `phase4_report.md` — báo cáo tổng hợp Phase 4 (files, tests, live smoke, config/API để bật LIVE AUTO an toàn, risks/blockers)

Bằng chứng Phase 3 lưu trong `docs/evidence/` (Phase 3):
- `phase3_unit_tests.txt` — output toàn bộ pytest/unittest (56+ passed, live smoke skipped)
- `phase3_http_smoke.txt` / `phase3_smoke_*.json` — smoke HTTP trên port 8789: health, state, structure, watchlist, systems, journal, journal.csv, ask (mock/live FCC), SSE
- `phase3_ask_live.txt` — smoke `/api/ask` với FCC :8082 thật nếu khả dụng
- `phase3_ui_1366.png`, `phase3_ui_1920.png`, `phase3_systems_1366.png`, `phase3_journal_1920.png`, `phase3_ask_1920.png` — screenshot kiểm chứng UI/responsive
- `phase3_report.md` — báo cáo tổng hợp Phase 3 (files, tests, live smoke, endpoints, blockers)

Bằng chứng Phase 2 vẫn giữ: `phase2_unit_tests.txt`, `phase2_demo_*.json` / `phase2_demo_auto.txt`, `phase2_ui_1366.png`, `phase2_ui_1920.png`, `phase2_ui_live_disabled.png`, `phase2_ui_decision_detail.png`, `phase2_demo_live_disabled.txt`, `phase2_report.md`. Phase 1 evidence cũ vẫn giữ: `trading_web_*.png`, `trading_web_unit_tests.txt`, `trading_web_live_smoke.txt`, `trading_web_http_smoke.txt`, `trading_web_health.json`, `trading_web_live_verdict.json`.

---

## 8. Cấu trúc thư mục

```
run_server.py            # start script thay thế `python -m trading_web.server` (works from any copy)
start_server.bat         # shortcut Windows (gọi run_server.py %*)
trading_web/
  __init__.py  __main__.py
  server.py            # HTTP server stdlib, routes, static, CLI
  app.py               # TradingWebApp: state, council jobs, AUTO scheduler (auto-open/close PAPER), safety, live gates
  market.py            # MarketService: MT5 → feed snapshot → DEMO, indicators, demo bars
  mt5_probe.py         # subprocess read-only MetaTrader5 probe (quotes, bars, account, positions, orders)
  mt5_trade.py         # subprocess executor LIVE (chỉ gọi khi LIVE execution bật + arm + qua risk gate)
  live_broker.py       # LiveBroker + evaluate_live_order (risk gate deterministic) + LiveAuditLog
  existing_systems.py  # read-only adapters dca-bot / gold daemon / services (+ feed recent list)
  structure.py         # Phase 3: swings, BOS/CHoCH, supply/demand zones, ATR/volatility (closed candles only)
  performance.py       # Phase 3: analytics winrate/PnL/avg R/profit factor/drawdown/streak/per-symbol
  systems_view.py      # Phase 3: aggregate cards/exposure/feeds cho tab "Hệ thống"
  advisor.py           # Phase 3: grounded prompt builder cho "Hỏi AGI" (read-only)
  paper.py             # PaperBroker: positions, orders, SL/TP monitor, close_symbol, equity curve, stats (+ all_closed/all_equity_curve); từ Phase 5 mọi lệnh PAPER đi qua ExecutionEngine + TradeLedger
  live_auto.py         # Phase 4: persistent LIVE AUTO arm/circuit state, deterministic live-auto guards, sizing theo equity thật, live-only performance summary, deal history
  evolution.py         # Phase 4: bounded strategy genome, replay evaluator, seeded mutation, promotion guard, FCC reflection lessons, scheduler tick
  agent_loop.py        # Phase 6a: AgentLoop — 11 stage OBSERVE…LEARN, trạng thái RUNNING/PAUSED/EMERGENCY_STOP/SAFE_LOCK, phát sự kiện chart LOOP_STAGE
  agent_activity.py    # AgentViewportState + AgentActivityFeed + AgentChartController: Agent đang nhìn/đánh dấu/vẽ gì (chart_activity.json, chart_viewport.json)
  chart_registry.py    # ChartObjectRegistry: đối tượng chart (FVG, order block, liquidity, hỗ trợ/kháng cự…), dedup + trạng thái, persist chart_objects.json
  smc_detectors.py     # phát hiện cấu trúc SMC (FVG, order block, liquidity, hỗ trợ/kháng cự), phân tích theo timeframe + MTF confluence
  risk_policy.py       # Phase 5: RiskPolicyConfig + IndependentRiskPolicy — 11 cổng rủi ro độc lập, SymbolSpec resolver
  execution_engine.py  # Phase 5: ExecutionEngine (state machine lệnh, reconcile, safe lock), PaperSimulatedBrokerAdapter, MT5ReadAndScopedAdapter (read-only, magic 20261224)
  trade_ledger.py      # Phase 5: TradeLedger + TradeStateMachine — sổ giao dịch nối chuỗi SHA-256 (trade_ledger.jsonl), equity curve
  control_plane.py     # Phase 6a: ControlPlane — 22 action POST /api/control/<action>, header X-Control-Who + cụm từ xác nhận, control_audit.jsonl
  config.json          # cấu hình app (port, symbols, models, risk, auto_cycle, safety, live, evolution, sources, watchlist, stream, ask)
  onchart_bridge/      # vendored từ onchart_agi/bridge @ 2cfa030 + PROVENANCE.md (memory.py mở rộng Phase 2/4, risk.py vote_alignment, council.py EVOLUTION_LESSONS)
  skills/              # 5 SKILL.md prompts của hội đồng (vendored)
  static/              # index.html, styles.css, app.js, favicon.svg (no-build, no-CDN)
  tests/test_trading_web.py    # Phase 1
  tests/test_phase2.py         # Phase 2
  tests/test_phase3.py         # Phase 3
  tests/test_phase4.py         # Phase 4 (LIVE AUTO mock + evolution)
  tests/test_chart_model.py · test_chart_series.py · test_phase4_chart_interaction.py · test_phase4_followup.py   # Phase 4 (chart)
  tests/test_phase5_execution.py    # Phase 5 (risk policy, execution engine, ledger)
  tests/test_phase6_*.py           # Phase 6a: loop_stages, chart_analysis, execution_engine, exits, freshness, performance, control_plane, failure_safety
  tests/control_helpers.py         # helper test control plane (header X-Control-Who + ánh xạ route cũ → action)
  README.md
```

State runtime mặc định ở `data/trading_web/` (gitignored): `paper.json`, `auto_config.json`, `latest_verdicts.json`, `live_audit.jsonl`, `live_day_state.json`, `ask_history.jsonl`, `logs/app.log`, `council/decisions.jsonl`, `outcomes.jsonl`, `events.jsonl`, `day_state.json`, và từ Phase 4: `live_auto_state.json` (armed/armed_at/expires_at/armed_by/note + circuit breaker), `live_performance.json` (open/closed live trades + day counters), `evolution.json`, `evolution_history.jsonl`, `council/evolution_lessons.jsonl`; từ Phase 5/6a: `trade_ledger.jsonl` + `trade_ledger.jsonl.head` (sổ giao dịch nối chuỗi hash + seal), `paper.engine.json` (broker mô phỏng: số dư, vị thế, lệnh, deal), `loop_state.json` (viết mỗi khi trạng thái vòng lặp đổi), `control_audit.jsonl` (mỗi lần gọi control plane), `control_limits.json` (giới hạn rủi ro đã đặt qua control plane), `chart_objects.json`, `chart_activity.json`, `chart_viewport.json` (lớp chart của Agent) — xem mục 5D.

---

## 9. Troubleshooting

| Triệu chứng | Nguyên nhân / cách xử lý |
|---|---|
| Badge `FCC OFFLINE` | Gateway `:8082` tắt. Kiểm tra `curl http://127.0.0.1:8082/health`. Hội đồng vẫn chạy nhưng trả WAIT fail-closed, không vào lệnh. Từ Phase 6a vòng lặp AUTO còn chuyển `SAFE_LOCK` (`loop.reason` = `agent_error: FCC OFFLINE: …`), bỏ qua chu kỳ với backoff (`auto.next_cycle_at`); chu kỳ kế tiếp chạy được đặt lại `RUNNING` ở stage OBSERVE (`agent_loop.py`), hoặc `POST /api/control/resume {"confirm":"RESUME"}`. |
| `loop.state` = `SAFE_LOCK` | Vòng lặp vẫn chạy chu kỳ nhưng cổng RISK_CHECK chặn lệnh mới (`loop_state:SAFE_LOCK`). Lý do trong `loop.reason` (`broker_disconnected: …`, `agent_error: …`, `<stage>: <lỗi>`); chi tiết ở sự kiện `LOOP_STAGE` tương ứng trong `/api/chart/activity`. Khi engine đã reconcile, chu kỳ kế tiếp tự về `RUNNING`; hoặc `POST /api/control/resume {"confirm":"RESUME"}`. |
| Nút bấm trên UI trả **403 `viewer_read_only`** | Từ Phase 6a (Only View) UI cũ gọi các route POST cũ (`/api/auto`, `/api/mode`, `/api/paper/reset`…) nên bị từ chối kèm `control_path` cho tới khi renderer được nối với control plane. Tạm thời gọi `POST /api/control/<action>` với header `X-Control-Who` + `"confirm":"<CỤM TỪ>"` (mục 6). |
| `POST /api/control/*` trả **400 `who_required`** / **403 `confirmation_required`** | Thiếu header `X-Control-Who` / sai hoặc thiếu `confirm` (body có `required_confirm`). Mọi lần gọi, kể cả bị từ chối, đều ghi `control_audit.jsonl` (`GET /api/control/audit`). Client không loopback nhận 403. |
| Muốn đổi cặp/khung mà Agent làm việc | `POST /api/control/workspace {"confirm":"SET_WORKSPACE","symbol":"XAUUSDc","timeframe":"M5"}` (header `X-Control-Who`). `GET /api/state?symbol=…` trả 403 — người xem không đổi được workspace của Agent (`chart_workspace`). |
| Badge nguồn hiện `FEED SNAPSHOT + NẾN DEMO` / `DEMO` | Không import được `MetaTrader5` hoặc terminal MT5 chưa chạy. Kiểm tra `C:\Python314\python.exe -c "import MetaTrader5"`, đặt `TRADING_WEB_MT5_PYTHON` nếu interpreter khác. App **không bao giờ** hiển thị nến demo như live (có watermark + badge). |
| Không thấy `gold_trading_system daemon` | App dò `data/autonomous_daemon_heartbeat.json` ở config/repo/sibling worktree. Đặt `GOLD_WORKSPACE_ROOT` hoặc `sources.gold_runtime_dir` trong config nếu daemon chạy nơi khác. |
| Không thấy dca-bot | Kiểm tra `sources.dca_bot_dir` (mặc định `C:\Users\khoa phan\orca\dca-bot`) hoặc env `TRADING_WEB_DCA_BOT_DIR`. Thiếu file chỉ làm trống card, không lỗi. |
| Cổng 8788 bận | Server tự thử cổng kế tiếp và in URL thực; hoặc chỉ định `--port`. |
| Hội đồng lâu / fallback WAIT (`circuit_open`, timeout) | FCC free lane trên máy có thể quá tải khi 3 analyst gọi song song. App xoay vòng model theo từng analyst (`council.py` patch), timeout 25s/model, budget 90s; nếu Execution Trader không phản hồi → fallback WAIT an toàn, thử lại sau vài chục giây. |
| Muốn dữ liệu ổn định để demo UI | `python -m trading_web.server --source demo` — nến DEMO rõ nhãn, không gọi MT5. |
| Reset trạng thái | Control plane: `POST /api/control/paper/reset {"confirm":"PAPER_RESET"}` với header `X-Control-Who` (nút `↺ Reset` của UI hiện tại nhận 403 — xem dòng trên); giới hạn rủi ro đã đặt vẫn giữ. Xoá `data/trading_web/` nếu muốn xoá cả memory hội đồng, ledger và audit. |
| Chạy test bị chiếm cổng | Test HTTP dùng cổng ngẫu nhiên `127.0.0.1:0`, không đụng server đang chạy. |
