# AGI On-Chart — 100% giao diện trên biểu đồ MT5 (thay thế website dashboard)

Module `gold_trading_system/onchart` + Expert Advisor `gold_trading_system/mql5/AGI_OnChart.mq5`
đưa toàn bộ hệ thống giao dịch AGI lên **trực tiếp biểu đồ MetaTrader 5**: HUD, hội đồng
đa tác tử (vote bars), regime, độ tin cậy/bất định, đề xuất entry/SL/TP/lot/rủi ro,
đường vốn, nhật ký quyết định, overlay lệnh trên chart và nút bấm điều khiển — **không cần
website/HTML dashboard**. `dashboard.py` cũ được giữ nguyên, không bị xoá; bridge mới không
phục vụ HTML.

> **An toàn:** mặc định **PAPER**. Không có lệnh thật nào được gửi trong module này hay trong
> EA (`AGI_OnChart.mq5` không hề gọi `OrderSend`). Chế độ LIVE chỉ là trạng thái hiển thị
> có khóa, yêu cầu xác nhận 2 lần trên chart + token `CONFIRM_LIVE`, và vẫn bị khóa thực thi
> vì bridge không gắn live executor.

---

## 1. Kiến trúc

```
┌───────────────────────── MetaTrader 5 chart ─────────────────────────┐
│  AGI_OnChart.mq5 (EA, CCanvas + OBJ_* + ChartEvent)                  │
│   HUD bar · Panel hội đồng · Buttons · Dialog xác nhận · Overlays    │
└───────────────▲───────────────────────────────┬──────────────────────┘
                │ GET /state (1s)                │ POST /action
                │ (hoặc đọc MQL5\Files\          │ (hoặc ghi MQL5\Files\
                │  agi_onchart_state.json)       │  agi_onchart_cmd.json)
┌───────────────┴───────────────────────────────▼──────────────────────┐
│  gold_trading_system/onchart/bridge.py  (127.0.0.1:8787)             │
│   GET /health · GET /state · GET /skills · POST /action · POST /cycle│
│   File IPC: ghi state file + poll command file (khi --ipc-dir)       │
│                                                                      │
│  engine.py  OnChartEngine (RLock, timer/bar-close/manual cycle)      │
│   ├─ fcc.py        FCCClient  -> http://127.0.0.1:8082 (/health,     │
│   │                 /v1/messages; dùng FCCAgentConfig từ config.py)  │
│   ├─ prompts.py    nạp skills/<role>/SKILL.md + prompt JSON chặt    │
│   ├─ risk.py       RiskManager: hạn mức cứng + veto (độc lập LLM)    │
│   ├─ paper.py      PaperBroker: sổ mô phỏng, MTM, SL/TP, close-all   │
│   ├─ memory.py     OnChartMemory: journal + lessons (bounded,        │
│   │                 no lookahead)                                    │
│   ├─ market.py     MT5MarketSource (MetaTrader5) | MockMarketSource  │
│   ├─ mock.py       MockFCCClient cho --mock (demo đầy đủ, offline)   │
│   └─ schema.py     onchart_state v1 (versioned + validator)          │
│                                                                      │
│  tái sử dụng cấu hình: config.py (SystemConfig, FCCAgentConfig,      │
│  RiskGovernorConfig — hạn mức on-chart chỉ siết chặt hơn, không nới) │
└──────────────────────────────────────────────────────────────────────┘
        │ (tùy chọn) thư mục MQL5\Files  <── file IPC fallback
        └── skills/{structure-analyst,risk-manager,execution-trader}/SKILL.md
```

### Các file mới

| Đường dẫn | Vai trò |
|---|---|
| `gold_trading_system/onchart/schema.py` | Schema `onchart_state` v1 + `validate_state()` |
| `gold_trading_system/onchart/risk.py` | `RiskLimits`, `RiskManager`, `RiskDecision` (veto cứng) |
| `gold_trading_system/onchart/memory.py` | `OnChartMemory` — journal + lessons có giới hạn |
| `gold_trading_system/onchart/prompts.py` | Nạp skills, dựng prompt, trích/kiểm JSON chặt |
| `gold_trading_system/onchart/fcc.py` | `FCCClient` gọi `/health` + `/v1/messages` |
| `gold_trading_system/onchart/market.py` | Nguồn dữ liệu MT5 thật + mock bars + chỉ báo thuần Python |
| `gold_trading_system/onchart/paper.py` | `PaperBroker` mô phỏng PAPER |
| `gold_trading_system/onchart/mock.py` | `MockFCCClient` cho demo `--mock` |
| `gold_trading_system/onchart/engine.py` | `OnChartEngine` — chu kỳ hội đồng, risk gate, actions |
| `gold_trading_system/onchart/bridge.py` | HTTP server + file IPC + CLI |
| `gold_trading_system/mql5/AGI_OnChart.mq5` | Expert Advisor hiển thị/điều khiển trên chart |
| `skills/*/SKILL.md`, `skills/README.md` | Định nghĩa 3 vai trò hội đồng (cocoloop pattern) |
| `tests/test_onchart.py` | 35 test: schema, risk, skills, memory, engine, actions, HTTP/IPC |

---

## 2. Schema `onchart_state` (v1, ổn định)

- `schema: "onchart_state"`, `schema_version: 1` — tăng version nếu đổi phá vỡ tương thích.
- Top-level keys (đều được `validate_state()` kiểm tra):

| Key | Nội dung chính |
|---|---|
| `seq`, `generated_at` | Số tăng dần mỗi lần publish, thời điểm UTC ISO |
| `mode`, `auto`, `paused`, `agi_mode` | `PAPER|LIVE`, bật/tắt auto, tạm dừng, `AUTO|PAPER|PAUSED|LIVE` (suy ra) |
| `symbol`, `timeframe` | `XAUUSDc`, `M15` |
| `fcc` | `status LIVE|OFFLINE`, `base_url`, `model`, `latency_ms`, `checked_at`, `error` |
| `account` | `equity`, `balance`, `floating_pnl`, `daily_pnl`, `daily_pnl_pct`, `daily_risk_used_pct` (0..100), `daily_loss_limit_pct`, `day_start_equity`, `currency` |
| `council` | `round_id`, `timestamp`, `trigger`, `regime`, `votes {bull,bear,neutral}`, `roles[3]` (`role`, `stance BULL|BEAR|NEUTRAL`, `confidence`, `summary`), `confidence`, `uncertainty`, `action` (thô từ hội đồng), `rationale`, `lessons_used[]`, `memory_note`, `model`, `latency_ms` |
| `proposal` | `proposed_action` (thô), `action` (hiệu lực sau veto), `entry`, `sl`, `tp`, `lot`, `risk_pct`, `risk_amount`, `rr`, `sl_distance`, `tp_distance`, `veto`, `veto_reasons[]`, `advisory_only`, `executed`, `ticket` |
| `positions[]` | `ticket`, `symbol`, `side BUY|SELL`, `lot`, `entry`, `sl`, `tp`, `pnl`, `opened_ts`, `opened_at`, `regime`, `memory_note` |
| `equity_curve[]` | Điểm equity gần nhất (tối đa 60 điểm — sparkline) |
| `events[]` | Tối đa 20 sự kiện gần nhất (`ts`, `ts_epoch` UTC, `level INFO|WARN|ERROR|TRADE|VETO`, `msg`), cũ → mới |
| `cycle` | `interval_sec`, `next_cycle_ts`, `seconds_to_next`, `last_cycle_ts`, `cycle_count`, `last_trigger` (`timer|bar_close|manual|startup|once`) |
| `safety` | `paper_only`, `live_armed`, `live_execution_enabled`, `kill_switch`, `max_risk_pct`, `max_risk_per_trade_pct`, `max_positions`, `max_daily_loss_pct`, `max_spread`, `min_confidence`, `max_uncertainty` |
| `health` | `bridge:"ok"`, `version`, `mock` |

State được validate trước khi ghi file/trả HTTP; lỗi schema sẽ raise (không bao giờ phát
state hỏng cho EA). EA kiểm `schema == "onchart_state"` khi parse; JSON lỗi → EA hiện
panel **BRIDGE OFFLINE** + WAIT, không có lệnh nào.

---

## 3. Cài đặt

Yêu cầu: Windows, Python 3.10+ (đã chạy 3.14), MT5 (`C:\Program Files\MetaTrader 5 - Pro`),
FCC gateway local (tùy chọn cho `--mock`; bắt buộc cho dữ liệu thật).

```powershell
# 1) Chạy test (không cần mạng, trừ 1 test tự skip nếu FCC không bật)
python -m pytest tests/test_onchart.py -q

# 2) Biên dịch EA (MetaEditor64 có sẵn trong bản cài MT5)
$ea = "C:\Users\khoa phan\orca\workspaces\trading-agents\onchart-agi-2\gold_trading_system\mql5\AGI_OnChart.mq5"
& "C:\Program Files\MetaTrader 5 - Pro\MetaEditor64.exe" /compile:"$ea" /log:"$env:TEMP\agi_onchart_compile.log"
```

Kết quả biên dịch thực tế đã chạy: **`0 errors, 0 warnings`** (log tại
`%TEMP%\agi_onchart_compile.log`, sinh `AGI_OnChart.ex5`; `*.ex5` nằm trong `.gitignore`).

### Cài EA vào MT5

Copy `AGI_OnChart.mq5` vào `MQL5\Experts\` (hoặc `MQL5\Experts\Advisors\`) của terminal
đang dùng (bản cài đặt tại `C:\Program Files\MetaTrader 5 - Pro\MQL5\Experts\`, hoặc thư
mục dữ liệu terminal nếu chạy portable), rồi trong MT5 nhấn **F4** (MetaEditor) →
mở file → **Compile (F7)**, hoặc copy luôn file `AGI_OnChart.ex5` đã compile.

---

## 4. Chạy bridge

### 4.1 Demo hoàn chỉnh không cần MT5/FCC — `--mock`

```powershell
python -m gold_trading_system.onchart.bridge --mock --port 8787 --ipc-dir "$env:APPDATA\MetaQuotes\Terminal\<TERMINAL_ID>\MQL5\Files"
```

- `MockFCCClient` + `MockMarketSource` sinh bars XAUUSD tất định, hội đồng 3 vai trò
  (2 phiếu theo xu hướng, 1 neutral), confidence 0.74, regime `TREND_UP`, mở ngay 1 vị thế
  **PAPER** để chart có đủ overlay entry/SL/TP/zone/arrow + event log + equity curve.
- `--ipc-dir` trỏ tới thư mục `MQL5\Files` thật của terminal (xem đường dẫn trong MT5:
  File → Open Data Folder → `MQL5\Files`). Bridge ghi `agi_onchart_state.json` tại đó và
  đọc `agi_onchart_cmd.json` do EA ghi.
- Không truyền `--ipc-dir` cũng chạy được nếu dùng HTTP WebRequest.

### 4.2 Chế độ thật (FCC + MT5)

```powershell
python -m gold_trading_system.onchart.bridge --port 8787 --ipc-dir "<...>\MQL5\Files" --cycle-sec 60
```

- FCC: `http://127.0.0.1:8082` (lấy từ `config/system_config.json` → `fcc`), gọi
  `GET /health` và `POST /v1/messages` (model `anthropic/opencode_zen/deepseek-v4.1-flash-free`
  rồi lane dự phòng; timeout theo `FCCAgentConfig.request_timeout_sec`).
- Dữ liệu giá: `MT5MarketSource` cần package Python `MetaTrader5` và terminal đang chạy
  (`pip install MetaTrader5`). Nếu thiếu → engine ghi event `ERROR MARKET OFFLINE` và trả
  `WAIT` (an toàn), không tự bịa giá. Dùng `--mock` để demo không cần MT5.
- Chạy thử 1 chu kỳ rồi in state: `python -m gold_trading_system.onchart.bridge --once`
  (thêm `--mock` để thử offline). State mặc định lưu ở `data/onchart/onchart_state.json`
  (đã gitignore), memory ở `data/onchart/onchart_memory.json`.
- Khởi động lại bridge luôn về **PAPER**, `kill_switch=false` (không khôi phục LIVE).

### 4.3 HTTP API

| Method + path | Kết quả |
|---|---|
| `GET /health` | `{"status":"ok","service":"agi-onchart-bridge","version","schema_version","mock","mode","agi_mode","seq","uptime_sec"}` |
| `GET /state` | Toàn bộ `onchart_state` v1 |
| `GET /skills` | Danh sách vai trò skills đã nạp |
| `POST /action` | `{"action": ...}` → `200 {"ok":true,"action","state"}` hoặc `400 {"ok":false,"error","message"}` |
| `POST /cycle` | Alias của `{"action":"run_council"}` |

Actions hỗ trợ:

| Action | Tham số | Ghi chú |
|---|---|---|
| `run_council` (alias `run_cycle`) | — | Chạy hội đồng ngay (kể cả khi auto tắt); kết quả advisory nếu auto tắt/tạm dừng |
| `toggle_auto` | — | Đảo `auto` |
| `set_auto` | `value: bool` | |
| `set_paused` | `value: bool` | |
| `close_all` | `confirm: true` | Thiếu `confirm` khi đang có vị thế → `400 CONFIRM_REQUIRED` |
| `set_mode` | `mode: "PAPER"` | Trực tiếp |
| `set_mode` | `mode:"LIVE", confirm_token:"CONFIRM_LIVE", double_confirm:true` | Thiếu/sai → `400 LIVE_CONFIRM_REQUIRED`; dù armed thì `live_execution_enabled=false` vì không có live executor |
| `kill_switch` | `value: true|false` (bỏ trống = toggle) | Bật kill → `kill_switch=true`, `paused=true`, veto mọi entry (`KILL_SWITCH`) |

### 4.4 File IPC fallback (khi không muốn/cấu hình được WebRequest)

- Bridge ghi `agi_onchart_state.json` vào `--ipc-dir` sau mỗi tick/action.
- EA ghi `agi_onchart_cmd.json` vào `MQL5\Files` (cùng tên input `InpCmdFile`); bridge poll
  mỗi `--tick-sec` (mặc định 1s), thực thi action, xoá file lệnh và ghi lại state.
- Nội dung file lệnh giống hệt body của `POST /action`. EA luôn thử HTTP trước
  (`InpUseWebRequest=true`) rồi fallback ghi file (`InpUseFileFallback=true`).

---

## 5. Gắn EA lên chart & cấu hình MT5

1. **Whitelist WebRequest** (bắt buộc nếu dùng HTTP):
   MT5 → `Tools → Options → Expert Advisors` → tick **Allow WebRequest for listed URL** →
   thêm `http://127.0.0.1:8787` (khớp chính xác scheme/host/port; nếu đổi `--port` phải thêm
   URL mới). Không whitelist → WebRequest trả `-1` (err 4014), EA tự chuyển sang file IPC
   nếu bridge có `--ipc-dir`; event log hiện hướng dẫn.
2. Mở chart **XAUUSDc** (hoặc `XAUUSDm`/`XAUUSD`), chọn timeframe M15 (EA chỉ đọc state,
   timeframe hiển thị lấy từ bridge; overlay dùng time theo chart hiện tại).
3. Kéo `AGI_OnChart` từ Navigator → Expert Advisors → thả lên chart → OK.
   Trong tab **Common** nên tick *Allow Algo Trading* nếu muốn (EA không giao dịch nên không
   bắt buộc, nhưng WebRequest/timer hoạt động bình thường khi algo trading bật).
4. Tham số EA chính:
   - `InpBridgeUrl = http://127.0.0.1:8787`
   - `InpUseWebRequest`, `InpUseFileFallback`, `InpStateFile`, `InpCmdFile`
   - `InpPollSeconds = 1`, `InpTimeoutMs = 1500`
   - `InpHideOHLC = true` (ẩn dòng OHLC gốc để HUD không đè; tự khôi phục khi gỡ EA)
   - `InpHudY = 20`, `InpPanelY = 56`, `InpPanelX = 12`, `InpCanvasWidth = 450`
   - `InpThemeMode = 0` (auto theo màu nền chart), `1` dark, `2` light
   - `InpStartCollapsed = false`, `InpShowTradeLines = true`, `InpFontSize = 12`
5. Khi bridge mock chạy, chart hiện ngay: HUD (symbol/TF, FCC LIVE 9ms, AGI AUTO [PAPER],
   vốn/PnL/rủi ro), panel hội đồng (vote bars, regime, gauge tin cậy, đề xuất BUY kèm
   entry/SL/TP/lot/rủi ro, bài học, equity sparkline, event log), 6 nút điều khiển + nút thu
   gọn, overlay xanh/đỏ (zone TP/SL, đường entry/SL/TP, mũi tên, nhãn khoảng cách).
6. Khi gỡ EA/đổi timeframe/compile lại: `OnDeinit` xoá canvas + **toàn bộ** object tiền tố
   `AGIOC_` và khôi phục `CHART_SHOW_OHLC`; `OnInit` dọn lại lần nữa rồi vẽ mới theo kích
   thước chart (kể cả sau khi đổi timeframe).

### Bảng nút trên chart

| Nút | Chức năng |
|---|---|
| `▲ THU GỌN` / `▼ MỞ RỘNG` | Thu gọn panel, chỉ còn dòng tóm tắt |
| `■ TẮT AUTO` / `▶ BẬT AUTO` | Bật/tắt chu kỳ tự động (timer + nến đóng) |
| `CHẠY COUNCIL` | Chạy hội đồng ngay (manual) |
| `PAPER → LIVE` / `LIVE → PAPER` | PAPER→LIVE mở **dialog 2 bước** (xác nhận lần 1 → lần 2 → gửi token `CONFIRM_LIVE`); LIVE→PAPER đổi ngay |
| `II TẠM DỪNG` / `▶ TIẾP TỤC` | Pause/resume chu kỳ tự động |
| `ĐÓNG TẤT CẢ` | Dialog xác nhận → gửi `close_all confirm=true` (chỉ đóng vị thế PAPER) |
| `○ KILL: TẮT` / `● KILL: BẬT` | Kill switch (dừng khẩn: khoá mọi entry mới + pause) |
| Dialog `HỦY` / `XÁC NHẬN` | Huỷ hoặc thực hiện hành động đang chờ |

---

## 6. Vòng lặp AGI, hạn mức & 5 xu hướng AGI trading (Dec 2026)

Chu kỳ hội đồng chạy khi: **timer** (`--cycle-sec`, mặc định 60s) **hoặc** **nến đóng**
(đổi bar theo `timeframe` của state) khi `auto=true`, `paused=false`, `kill_switch=false`;
hoặc bấm **CHẠY COUNCIL** / gọi `POST /action`.

Mỗi chu kỳ:
1. Kiểm tra FCC `/health` — offline → `WAIT` + event `ERROR FCC OFFLINE` (không gọi LLM).
2. Lấy context có giới hạn: 24 nến gần nhất + chỉ báo (EMA20/50, RSI14, ATR14, high/low20,
   momentum) + tài khoản + vị thế + lessons/journal gần nhất (tối đa 4) → prompt chứa 3
   `SKILL.md` + JSON contract chặt.
3. Gọi FCC `/v1/messages` (model chính + lane dự phòng); cập nhật `fcc.latency_ms`, `model`.
4. Trích JSON (bỏ markdown fence/văn xuôi), validate schema + levels; sai → `WAIT` +
   `ERROR FCC JSON INVALID` / `FCC SCHEMA VETO`.
5. **Risk Manager cứng** (không phụ thuộc LLM):
   - risk/trade 0.5% equity, trần 1.0% và tối đa 50 USD/lệnh;
   - lot tính từ **giá khớp thực tế** (ask cho BUY, bid cho SELL) để rủi ro thực ≤ trần:
     `lot = floor(budget / (|fill - SL| × 100) / 0.01) × 0.01`, kẹp `[min_lot, max_lot]`;
     dưới `min_lot` → veto `LOT_BELOW_MIN`;
   - daily loss stop 3% (`DAILY_LOSS_STOP`, gồm cả floating), tối đa 3 entry/ngày;
   - tối đa 1 vị thế đồng thời (`MAX_POSITIONS`), spread ≤ 0.60 USD (`SPREAD_FILTER`);
   - abstain khi `confidence < 0.55` hoặc `uncertainty > 0.55` (`LOW_CONFIDENCE`/`HIGH_UNCERTAINTY`);
   - level sanity: BUY `SL < entry < TP`, SELL `TP < entry < SL`, SL cách 0.5–50 USD,
     entry lệch tối đa 5 USD so với bid/ask, R:R ≥ 1.2 (tính cả spread);
   - `kill_switch` → `KILL_SWITCH`; mọi veto → `proposal.action="WAIT"`, giữ
     `proposed_action` để minh bạch.
   `RiskLimits.from_system_config()` chỉ **siết** hơn mặc định on-chart (config legacy 5%/18%/3
   vị thế không bao giờ lọt lên chart).
6. Kết quả: PAPER mở vị thế giả lập tại ask/bid, ghi journal + event `TRADE`; SL/TP được
   mark-to-market mỗi tick → đóng ở giá SL/TP, ghi outcome + lesson mới vào memory (bounded,
   chỉ dùng cho chu kỳ sau, lọc `as_of_ts` chống lookahead); nếu auto tắt/tạm dừng → chỉ
   `advisory_only`; nếu `mode=LIVE` mà không có live executor → `LIVE_LOCKED` + advisory.
   `CLOSE` từ hội đồng chỉ đóng vị thế PAPER.

### 5 xu hướng AGI trading (Dec 2026) hiển thị trên chart

| Xu hướng | Hiện thực trong module | Thấy ở đâu trên chart |
|---|---|---|
| Investment committee đa tác tử, tranh luận/bỏ phiếu | 3 skills `structure-analyst`, `risk-manager`, `execution-trader` → FCC trả `roles` + `stance`; bridge tự đếm `votes` | 3 thanh vote BULL/BEAR/NEUTRAL + regime header |
| Bộ nhớ/journal lâu dài + phản hồi kết quả | `OnChartMemory`: journal quyết định/outcome + lessons (caps 200/50), nạp ≤4 bài học vào prompt, lọc thời gian | dòng “Bài học ghi nhớ” + “Kinh nghiệm dùng” |
| Hook tự tiến hoá chiến lược | `memory_note`/lessons phản hồi vòng kín sau mỗi lần TP/SL; điểm tích hợp sẵn với `self_improving_coordinator`/`trade_reflector` của repo (cùng định dạng lesson/outcome) | event `TRADE` WIN/LOSS + lessons lũy kế |
| Uncertainty-aware: confidence/abstain | Council trả `confidence`+`uncertainty`; Risk Manager ép `WAIT` dưới 0.55 / trên 0.55 | gauge “Độ tin cậy / Bất định” có vạch ngưỡng abstain |
| Observability + guardrailed execution | Event log phân cấp INFO/WARN/ERROR/TRADE/VETO + `fcc.latency_ms` + kill switch + `safety` + audit `proposal.veto_reasons` | “Nhật ký quyết định”, dòng veto đỏ, nút KILL, FCC latency trên HUD/panel |

### Mapping skills ↔ agents (cocoloop)

`prompts.py` nạp `skills/<role>/SKILL.md` mỗi chu kỳ (không cache code) và nhúng vào prompt;
sửa skill = đổi hành vi agent, không cần sửa Python. Chi tiết bảng mapping: `skills/README.md`.

---

## 7. Chế độ & an toàn

| Chế độ | Khi nào | Hành vi |
|---|---|---|
| `AUTO [PAPER]` | mặc định (`auto=true`, `mode=PAPER`, không pause/kill) | Hội đồng tự chạy theo timer/nến, lệnh **mô phỏng** mở trên `PaperBroker` |
| `PAPER` | `auto=false`, không pause | Chỉ chạy khi bấm CHẠY COUNCIL / `run_council`; kết quả `advisory_only` |
| `PAUSED` | `paused=true` hoặc `kill_switch=true` | Không tự chạy chu kỳ; vẫn xem state |
| `LIVE` | cần 2 xác nhận trên chart + token `CONFIRM_LIVE` + `double_confirm=true` | `live_armed=true`, `paper_only=false`; **`live_execution_enabled=false`** (không có live executor) → mọi đề xuất BUY/SELL thành `advisory_only` + event `LIVE_LOCKED` |
| `KILL` | nút KILL | Khoá entry (`KILL_SWITCH`), pause; tắt KILL để mở lại |

Các bảo đảm:
- EA **không** có `OrderSend`, không import Trade; bridge không tạo kết nối order MT5.
- Không thay đổi tài khoản/bot đang chạy trong `dca-bot` hay thiết lập MT5 live.
- Restart bridge → luôn về `PAPER`, `kill_switch=false`.
- Mọi action/state đều strict JSON; lỗi parse → EA offline/WAIT, bridge trả 400.

---

## 8. Troubleshooting

| Hiện tượng | Nguyên nhân / cách xử lý |
|---|---|
| Panel **BRIDGE OFFLINE** | Bridge chưa chạy hoặc sai port. Chạy `python -m gold_trading_system.onchart.bridge --mock --port 8787` và kiểm `http://127.0.0.1:8787/health` |
| WebRequest lỗi `-1` (4014) | Chưa whitelist `http://127.0.0.1:8787` trong Tools → Options → Expert Advisors → Allow WebRequest for listed URL (hoặc dùng `--ipc-dir` + file IPC) |
| HUD/pin đè lên chữ symbol gốc | Giữ `InpHideOHLC=true` hoặc tăng `InpHudY`/`InpPanelY` |
| Panel bị cắt trên chart nhỏ | Kéo giãn chart; panel tự co (min 300px) và ẩn bớt equity/log; hoặc bấm `▲ THU GỌN`, giảm `InpCanvasWidth` |
| Trạng thái `FCC OFFLINE` | FCC gateway `:8082` chưa chạy. Kiểm `http://127.0.0.1:8082/health` → `{"status":"healthy"}`; `--mock` không cần FCC |
| `FCC CALL FAILED` / chậm | Model bận/429/timeout; client tự thử model kế tiếp trong lane; nếu tất cả lỗi → `WAIT`; tăng timeout trong `config/system_config.json` → `fcc.request_timeout_sec` |
| `FCC JSON INVALID` / `SCHEMA VETO` | Model trả văn xuôi/sai levels; bridge giữ `WAIT` an toàn, chu kỳ sau thử lại; kiểm tra skill/contract nếu tái diễn |
| `MARKET OFFLINE ... MetaTrader5 python package unavailable` | Chế độ thật cần `pip install MetaTrader5` + terminal đang chạy; hoặc dùng `--mock` |
| `LIVE_CONFIRM_REQUIRED` (HTTP 400) | Gửi đủ `confirm_token:"CONFIRM_LIVE"` + `double_confirm:true` (EA tự gửi sau 2 dialog) |
| `CONFIRM_REQUIRED` khi close_all | Gửi kèm `confirm:true`; trên chart bấm ĐÓNG TẤT CẢ → dialog → XÁC NHẬN |
| Event lặp `PAPER BUY ...` rồi ngay `MAX_POSITIONS` | Bình thường: on-chart chỉ cho 1 vị thế; chu kỳ sau bị veto `MAX_POSITIONS` cho tới khi đóng |
| Không thấy overlay lệnh | Chưa có `positions` hoặc `proposal.action` không phải BUY/SELL; bật `InpShowTradeLines`; đảm bảo chart có đủ dữ liệu giá |
| Test `test_live_fcc_health_probe_or_skip` bị skip | FCC không chạy trên máy — các test còn lại độc lập; bật FCC rồi chạy lại để thấy test pass |
| Đổi timeframe/compile lại bị sót object | EA dọn `AGIOC_*` trong `OnInit`/`OnDeinit`; nếu MT5 bị kill cứng, xoá thủ công object list (F7?) hoặc mở lại chart |

---

## 9. Kiểm thử & bằng chứng

```powershell
python -m pytest tests/test_onchart.py -q
# 35 passed
```

Bao gồm: schema valid/invalid, 12 mã veto + passthrough, sizing/risk caps từ config,
skills/prompt/JSON contract, memory bounded + no lookahead, mock engine cycle + paper trade,
SELL, FCC offline / bad JSON / call failure, timer + bar-close trigger, toàn bộ actions
(auto/mode LIVE 2 bước/pause/close-all confirm/kill switch), SL/TP outcome feedback,
market error, HTTP endpoints + file IPC, CLI `--once --mock`, và probe `/health` FCC thật
(tự skip nếu FCC tắt). Xem `tests/test_onchart.py`.

Biên dịch EA: `0 errors, 0 warnings` bằng `MetaEditor64.exe` (log trong `%TEMP%`).
Ghi chú: chưa chạy EA trong terminal MT5 thật vì máy đang không mở terminal và không được
đụng tài khoản live; luồng HTTP + file IPC đã được chạy thử end-to-end bằng Python
(`--mock` trên cổng 8791 → `/health`, `/state`, `/action`, file IPC).
