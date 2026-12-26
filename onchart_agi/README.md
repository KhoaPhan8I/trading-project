# ON-CHART AGI — Hệ thống giao dịch tự động 100% trên biểu đồ MT5 (FCC Brain)

Hệ thống AGI auto-trading **hoàn toàn trên chart MT5**: một Expert Advisor duy nhất vẽ **trung tâm điều khiển CCanvas** (HUD, phiếu bầu hội đồng, thước đo tự tin, đường vốn, nhật ký sự kiện, nút bấm trên chart), gọi **bridge localhost** (`127.0.0.1:8099`), bridge gọi **FCC gateway** (`127.0.0.1:8082`) để chạy **Hội đồng AGI đa tác tử** (Trend/Structure, Momentum/Volatility, Context/Sentiment, Risk Manager có quyền phủ quyết, Execution Trader). Không có web/HTML dashboard. Mặc định **PAPER** (mô phỏng), **LIVE phải xác nhận kép** trên chart.

> ⚠️ Mặc định luôn là PAPER. Không tự đặt lệnh thật nếu chưa bấm xác nhận LIVE 2 bước. Hệ thống đã được test bằng unit test (46 test) + gọi FCC thật (xem `docs/evidence/`). Chưa gắn lên tài khoản live trong quá trình phát triển.

---

## 1. Kiến trúc

```text
┌──────────────────────────────── MT5 Chart (100% on-chart) ────────────────────────────────┐
│  OnChartAGI.mq5 (EA)                                                                      │
│   ├─ CCanvas panel  (HUD + hội đồng + gauge + hành động + sparkline + event log)          │
│   ├─ OBJ_BUTTON     [BẬT/TẮT AUTO] [CHẠY COUNCIL] [ĐÓNG TẤT CẢ] [PAPER/LIVE] [THU GỌN]  │
│   ├─ Overlays       OBJ_HLINE/OBJ_TEXT/OBJ_ARROW/OBJ_RECTANGLE (entry, SL, TP, zone, pos) │
│   └─ Paper engine   mô phỏng vào/đóng lệnh, báo kết quả về bridge                         │
└───────────────┬───────────────────────────────────────────────────────────────────────────┘
                │ HTTP localhost (WebRequest: POST /api/v1/context, GET /api/v1/poll, ...)
┌───────────────▼──────────────────────── onchart_agi/bridge (Python stdlib) ───────────────┐
│  server.py  (ThreadingHTTPServer 127.0.0.1:8099, job nền để EA không bị block)            │
│  council.py (Hội đồng AGI đa tác tử, vote, debate, JSON schema, fallback WAIT)            │
│  risk.py    (Giới hạn cứng deterministic: risk %, daily loss stop, spread, max pos, ...)  │
│  indicators.py (EMA/RSI/ATR/ADX/MACD/BB/swing/BOS — chỉ trên nến ĐÓNG, no lookahead)     │
│  memory.py  (Bộ nhớ có giới hạn: decisions.jsonl, outcomes.jsonl + lessons, event feed)   │
│  skills_loader.py → skills/<name>/SKILL.md (pattern cocoloop.cn)                          │
│  fcc_client.py (FCC /health + /v1/messages, xoay model, circuit breaker)                  │
└───────────────┬───────────────────────────────────────────────────────────────────────────┘
                │ HTTP (Anthropic /v1/messages)
┌───────────────▼──────────────────────── FCC Gateway :8082 (free-claude-code) ─────────────┐
│  anthropic/opencode_zen/deepseek-v4.1-flash-free → fallback flint / kilo-auto / nemotron  │
└───────────────────────────────────────────────────────────────────────────────────────────┘
```

### Luồng một chu kỳ quyết định
1. EA chờ **nến đóng mới** hoặc **timer** (`InpCycleSeconds`, mặc định 60s) → gửi snapshot: OHLC 120 nến đã đóng, bid/ask/spread, tài khoản, vị thế, trạng thái rủi ro, mode, tin tức (tuỳ chọn) → `POST /api/v1/context`.
2. Bridge trả `202 Accepted` ngay (EA không bị treo UI), chạy job nền.
3. **3 analyst** gọi FCC song song, mỗi agent nạp `SKILL.md` riêng, chỉ được dùng số liệu trong context (grounding) → trả JSON `{stance, confidence, uncertainty, rationale, key_factors}`.
4. **Vote** chuẩn hoá theo confidence → thanh TĂNG/GIẢM/TRUNG LẬP.
5. **Execution Trader** tổng hợp phiếu + bài học quá khứ (memory lessons) → JSON `{action, side, regime, entry, sl, tp, risk_pct, confidence, uncertainty, abstain, rationale}`.
6. **Risk Manager** áp giới hạn cứng deterministic (không LLM nào gỡ được veto), sau đó chạy LLM review tuỳ chọn (chỉ có thể THÊM veto). Vi phạm → `action=WAIT`, `abstain=true`, giữ `proposed.action`.
7. Verdict được validate schema, lưu vào bộ nhớ, đẩy vào feed; EA poll `GET /api/v1/poll?symbol=&tf=` nhận verdict mới → vẽ overlay + hành động:
   - **PAPER**: giả lập mở/đóng, theo dõi SL/TP theo tick, báo `POST /api/v1/outcome` → bridge tạo bài học.
   - **LIVE** (chỉ khi người dùng xác nhận kép): EA kiểm tra lại giới hạn cứng lần nữa rồi gửi lệnh thật qua `CTrade` kèm SL/TP.
   - **WAIT/HOLD**: không vào lệnh; **CLOSE**: đóng vị thế (paper + live của EA này).
8. FCC/bridge offline → verdict `WAIT` an toàn (fail-closed), panel hiển thị `BRIDGE OFFLINE` / `FCC OFFLINE`.

---

## 2. Cấu trúc thư mục

```text
onchart_agi/
├── README.md                     # tài liệu này (tiếng Việt)
├── bridge/
│   ├── config.json               # cấu hình bridge/model/risk/memory
│   ├── config.py                 # load config + env override + deep merge
│   ├── server.py                 # localhost API (127.0.0.1:8099)
│   ├── council.py                # hội đồng đa tác tử + fallback WAIT
│   ├── risk.py                   # giới hạn cứng + tính lot + veto
│   ├── indicators.py             # chỉ báo/thị trường từ nến đóng
│   ├── schema.py                 # JSON schema validate/normalize
│   ├── memory.py                 # bộ nhớ giới hạn + outcome journal + lessons
│   ├── skills_loader.py          # đọc skills/<name>/SKILL.md
│   ├── fcc_client.py             # client FCC + circuit breaker
│   └── state/                    # (runtime, gitignored) JSONL bộ nhớ + day_state
├── skills/
│   ├── market-structure/SKILL.md
│   ├── momentum-volatility/SKILL.md
│   ├── context-sentiment/SKILL.md
│   ├── risk-manager/SKILL.md
│   └── execution-trader/SKILL.md
├── mql5/
│   ├── OnChartAGI.mq5            # EA chính (panel, nút, overlay, paper/live, trading)
│   ├── AGIPanel.mqh              # CCanvas UI
│   ├── AGIBridge.mqh             # WebRequest + struct verdict + parser
│   ├── AGIJson.mqh               # JSON parser tối giản không phụ thuộc
│   ├── compile.log               # log MetaEditor (0 errors, 0 warnings)
│   └── OnChartAGI.ex5            # binary đã biên dịch (gitignored, tồn tại trên máy)
├── scripts/
│   └── live_smoke.py             # smoke test thật qua FCC (không đặt lệnh)
├── tests/
│   └── test_bridge.py            # 46 unittest (stdlib)
└── docs/
    ├── TRENDS_2026.md            # map 5 xu hướng AGI trading + pattern cocoloop.cn
    └── evidence/                 # log test, verdict smoke thật, compile
```

---

## 3. Yêu cầu môi trường
- Windows 10/11, Python 3.10+ (đã test với Python 3.14.3 — **chỉ dùng stdlib**, không cần pip install).
- MetaTrader 5 + MetaEditor64 (`C:\Program Files\MetaTrader 5 - Pro\MetaEditor64.exe` trên máy này).
- FCC gateway chạy tại `http://127.0.0.1:8082` (`GET /health` → `{"status":"healthy"}`). Không dùng API trả phí.

---

## 4. Biên dịch EA (MetaEditor)

Cách 1 — dòng lệnh (đã dùng để tạo `OnChartAGI.ex5`, kết quả **0 errors, 0 warnings**):
```powershell
& 'C:\Program Files\MetaTrader 5 - Pro\MetaEditor64.exe' `
  /compile:"C:\Users\khoa phan\orca\workspaces\trading-agents\onchart-agi\onchart_agi\mql5\OnChartAGI.mq5" `
  /log:"C:\Users\khoa phan\orca\workspaces\trading-agents\onchart-agi\onchart_agi\mql5\compile.log"
Get-Content .\onchart_agi\mql5\compile.log -Encoding Unicode | Select-String 'Result:'
# Result: 0 errors, 0 warnings, ...
```
Cách 2 — mở `OnChartAGI.mq5` trong MetaEditor → F7 (Compile).

Bản đã biên dịch + source đã được copy sẵn vào:
`C:\Program Files\MetaTrader 5 - Pro\MQL5\Experts\OnChartAGI\` (chưa gắn lên chart nào, không đụng tài khoản/tài liệu live).

---

## 5. Chạy bridge + xem trên chart MT5 (các bước chính xác)

### Bước 1 — Chạy bridge
Từ thư mục gốc repo:
```powershell
cd 'C:\Users\khoa phan\orca\workspaces\trading-agents\onchart-agi'
python -m onchart_agi.bridge.server --port 8099
# [onchart-agi] bridge listening on http://127.0.0.1:8099
# [onchart-agi] skills: context-sentiment, execution-trader, market-structure, momentum-volatility, risk-manager
# [onchart-agi] FCC http://127.0.0.1:8082 healthy=True error=None
```
Kiểm tra nhanh: `curl http://127.0.0.1:8099/health` (trả JSON `fcc.healthy: true`).
Có thể đổi cấu hình bằng `--config path\to\config.json` hoặc biến môi trường `FCC_BASE_URL`, `FCC_API_KEY`, `ONCHART_PORT`.

### Bước 2 — Cho phép WebRequest trong MT5 (bắt buộc 1 lần)
MT5 → **Tools → Options → Expert Advisors** → tick **Allow WebRequest for listed URL** → thêm:
```text
http://127.0.0.1:8099
```
(Nếu bỏ qua, panel hiện lỗi `WebRequest bị chặn (4014): thêm http://127.0.0.1:8099 vào Tools > Options > Expert Advisors`.)

### Bước 3 — Gắn EA lên chart
1. Mở chart `XAUUSDc` (hoặc bất kỳ symbol nào) khung `M5` (EA tự lấy TF chart khi `InpTF = PERIOD_CURRENT`).
2. Navigator → **Expert Advisors → OnChartAGI → OnChartAGI** kéo lên chart.
3. Hộp thoại: tab **Common** → tick *Allow Algo Trading*; bấm **OK**.
4. Bật nút **Algo Trading** trên toolbar MT5 (nếu muốn chế độ LIVE sau này; PAPER không cần).

### Bước 4 — Quan sát & điều khiển trực tiếp trên chart
- **HUD trên cùng panel**: symbol · TF, badge chế độ (`AUTO · PAPER` / `AUTO · LIVE` / `PAUSED`), đèn `● FCC LIVE · <model>` (xanh/đỏ), `Vốn <equity> · PnL <floating>`, thanh **Rủi ro ngày: x%/3.0%**.
- **Hội đồng AGI**: 3 thanh phiếu `▲ TĂNG / ▼ GIẢM / ● TRUNG LẬP` kèm % và số phiếu; cột phải: `CHẾ ĐỘ` (TĂNG/GIẢM/ĐI NGANG/BIẾN ĐỘNG/BẤT ĐỊNH), `TIN CẬY %` dạng thước 12 vạch, `Bất định %`.
- **Khối hành động**: badge lớn `▲ BUY` / `▼ SELL` / `● WAIT` / `◆ HOLD` / `✕ CLOSE`; `Entry / SL / TP`, `Lot`, `Rủi ro %`; dòng `✓ RISK OK` hoặc `✕ VETO: <lý do>` / `⚠ ABSTAIN`; lý do (tiếng Việt, tối đa 2 dòng).
- **Đường vốn**: sparkline equity + khoảng min→max; góc phải `Chu kỳ sau: mm:ss` hoặc `ĐANG PHÂN TÍCH...`.
- **Nhật ký sự kiện**: 8 dòng mới nhất (quyết định hội đồng, veto, lỗi, kết quả PAPER, latency/model).
- **Nút trên chart**:
  - `▶ BẬT AUTO` / `■ TẮT AUTO`: bật/tắt chu kỳ tự động (tắt → `PAUSED`, không tự vào lệnh mới).
  - `CHẠY COUNCIL`: chạy hội đồng ngay (kể cả khi PAUSED).
  - `ĐÓNG TẤT CẢ`: bấm lần 1 → nút đổi `XÁC NHẬN?` (6 giây), bấm lần 2 → đóng toàn bộ vị thế của EA (paper + live) và ghi outcome.
  - `LIVE` / `PAPER`: mặc định `PAPER`; bấm `LIVE` → nút đổi `CHẮC CHẮN?` trong 6s → bấm lần 2 mới bật `AUTO · LIVE` (xác nhận kép). Đang LIVE bấm `PAPER` trở về ngay.
  - `THU GỌN ▴` / `MỞ RỘNG ▾`: thu gọn panel chỉ còn HUD.
- **Overlay trên biểu đồ**: đường `ENTRY` (nét đứt), `SL` (chấm đỏ, kèm khoảng cách điểm), `TP` (chấm xanh), mũi tên ▲/▼ tại nến tín hiệu, vùng `OBJ_RECTANGLE` entry→TP (xanh) và entry→SL (đỏ); vị thế đang mở có đường giá vào, nhãn `LIVE #ticket ... PnL` hoặc `PAPER ... PnL`.
- Đổi timeframe / thu phóng / đổi kích thước chart: panel tự canh lại kích thước, số dòng nhật ký co giãn theo chiều cao chart; gỡ EA (hoặc recompile) tự xoá toàn bộ object `OAGI_*` (OnDeinit), gắn lại sẽ hiển thị verdict cũ nhưng **không tự thực thi lại tín hiệu cũ**.

### Tham số input chính của EA
| Input | Mặc định | Ý nghĩa |
|---|---|---|
| `InpBridgeURL` | `http://127.0.0.1:8099` | URL bridge localhost |
| `InpTF` | `PERIOD_CURRENT` | Khung thời gian phân tích (CURRENT = TF chart) |
| `InpCycleSeconds` | `60` | Chu kỳ hội đồng (giây) |
| `InpBars` | `120` | Số nến đã đóng gửi lên bridge |
| `InpStartAuto` | `true` | Bật AUTO khi khởi động (vẫn PAPER) |
| `InpTriggerOnNewBar` | `true` | Kích hoạt khi có nến đóng mới |
| `InpScale` | `0` | 0 = tự theo DPI màn hình |
| `InpMaxRiskPct` | `0.5` | Rủi ro tối đa mỗi lệnh (%) — bridge có config riêng |
| `InpDailyLossStopPct` | `3.0` | Dừng vào lệnh mới khi lỗ ngày ≥ ngưỡng |
| `InpMaxPositions` | `2` | Số vị thế tối đa của EA |
| `InpMaxSpreadPoints` | `60` | Lọc spread |
| `InpMagic` | `20261224` | Magic number riêng của ON-CHART AGI |
| `InpNewsNote` | `""` | Ghi chú tin tức/bối cảnh tuỳ chọn cho hội đồng |

> Lưu ý: giới hạn cứng thực thi ở **bridge** (`config.json → risk`), EA kiểm tra lại lần nữa trước khi gửi lệnh LIVE.

---

## 6. Giới hạn rủi ro cứng (deterministic — `bridge/config.json`)

```json
"risk": {
  "max_risk_pct": 0.5, "hard_max_risk_pct": 1.0,
  "daily_loss_stop_pct": 3.0, "max_positions": 2,
  "max_spread_points": 60, "max_daily_trades": 10,
  "min_confidence": 0.55, "max_uncertainty": 0.6,
  "min_rr": 1.5, "min_sl_atr": 1.0, "max_sl_atr": 3.5,
  "max_lot": 1.0, "min_lot": 0.01, "lot_step": 0.01
}
```
- Vào lệnh (`BUY`/`SELL`) bị **veto → WAIT** khi: lỗ ngày chạm ngưỡng, spread vượt ngưỡng, đủ số vị thế, đủ số lệnh ngày, `confidence < min_confidence`, `uncertainty > max_uncertainty`, hội đồng mâu thuẫn (`bull` & `bear` ≥ 0.30 và lệch < 0.20), hội đồng ngược chiều đề xuất, `abstain=true`, `risk_pct > hard_max_risk_pct`, lot không khả thi / vượt hard cap, thiếu ATR/giá.
- SL được kẹp trong `[min_sl_atr×ATR, max_sl_atr×ATR]`; TP bị chỉnh để đạt RR ≥ `min_rr`; hướng SL/TP được sửa đúng chiều; entry lệch xa market bị kéo về giá hiện tại.
- Lot = `equity × risk_pct / (SL_distance × giá trị 1 điểm / lot)`, làm tròn xuống theo `lot_step`, kẹp `[min_lot, max_lot]`; nếu lot tối thiểu vượt hard cap → veto.
- `HOLD` / `CLOSE` / `WAIT` **không bao giờ bị veto** (đóng vị thế luôn được phép kể cả khi chạm daily loss stop).
- Risk Manager LLM chỉ có thể thêm veto (`risk.llm_veto`), không thể gỡ veto deterministic.

---

## 7. Bộ nhớ & tự tiến hoá (bounded, no lookahead)
- `bridge/state/decisions.jsonl` (tối đa `max_decisions=200`): mọi quyết định (action, giá, lot, veto, rationale, model, latency).
- `bridge/state/outcomes.jsonl` (tối đa `max_outcomes=500`): kết quả lệnh đã đóng (WIN/LOSS/BE, `pnl_r`, `exit_reason`, `lesson` tự sinh tiếng Việt, ghi chú).
- `bridge/state/events.jsonl` (tối đa `max_events=300`): nhật ký sự kiện hiển thị trên chart.
- `bridge/state/day_state.json`: equity đầu ngày/đỉnh ngày để tính lỗ ngày kể cả khi restart bridge.
- Trước mỗi chu kỳ, bridge `recall` tối đa 4 bài học tương đồng (cùng symbol/side/regime, ưu tiên gần đây) và chèn vào prompt analyst + judge → khép vòng **quyết định → kết quả → bài học → quyết định sau**. Chỉ dùng outcome đã đóng; nến gửi lên đều là nến đã đóng (no lookahead).

---

## 8. API bridge (localhost 127.0.0.1:8099)
| Method | Endpoint | Mô tả |
|---|---|---|
| GET | `/health` | trạng thái bridge + FCC + memory + skills |
| POST | `/api/v1/context` | snapshot từ EA; trả `202` + `job_id` (job nền, dedupe theo symbol/tf) |
| GET | `/api/v1/poll?symbol=&tf=` | `{seq, running, fcc, decision, feed, memory}` cho EA |
| GET | `/api/v1/feed?symbol=&limit=` | feed sự kiện |
| GET | `/api/v1/decision?symbol=&tf=` | verdict mới nhất |
| GET | `/api/v1/skills` | danh sách skill đã nạp |
| POST | `/api/v1/outcome` | ghi kết quả lệnh đã đóng → tự sinh lesson |
| POST | `/api/v1/event` | ghi sự kiện từ EA (đóng tất cả, đổi mode, lỗi...) |

Bridge chỉ bind `127.0.0.1` và từ chối client không phải loopback; giới hạn body 2MB.

---

## 9. Kiểm thử & bằng chứng

Chạy unit test (stdlib, không cần pytest):
```powershell
python -m unittest discover -s onchart_agi/tests -v
# Ran 46 tests ... OK
```
Đã kiểm chứng (xem `docs/evidence/`):
- `tests_output.txt` — 46/46 test PASS: indicators, schema clamp + text LLM chuẩn hóa 1 dòng, toàn bộ risk veto/clamp/lot sizing, council success/veto/LLM-veto/offline→WAIT/all-analyst-fail/judge-fail, memory bounded + recall + day_state persist, FCC client extract_json/circuit breaker, skills loader, server integration (context → poll → outcome → feed → validation errors → offline WAIT).
- `live_smoke_output.txt` + `live_smoke_verdict.json` — gọi **FCC thật** qua bridge (inline): deepseek-v4.1-flash-free trả verdict BUY 0.03 lot, SL/TP hợp lệ, 3/3 phiếu BULL, schema PASS; 5 stage (3 analyst song song + execution + risk) tổng ~44s.
- `mt5_compile.log` — MetaEditor64 biên dịch `OnChartAGI.mq5`: **0 errors, 0 warnings** (`OnChartAGI.ex5` 160 KB).

Chạy lại smoke test sống:
```powershell
python onchart_agi/scripts/live_smoke.py --inline --timeout 100
# hoặc khi bridge đang chạy: python onchart_agi/scripts/live_smoke.py --url http://127.0.0.1:8099
```
Smoke test chỉ gửi snapshot tổng hợp và nhận verdict — **không đặt lệnh**.

---

## 10. Ghi chú vận hành & giới hạn đã biết
- **Panel chưa được xác minh bằng mắt trên chart thật.** Bản `2cfa030` được nạp 1 lần trên chart thật (`BTCUSDc,M30`, 2026-12-25 19:47, Experts journal: `loaded successfully` → `removed` sau 24s, không có lỗi runtime trong journal). Chưa có screenshot/bằng chứng hiển thị nào, nên bố cục phần thân (thanh phiếu, vùng hành động, RR) sửa trong bản này vẫn **chưa xem thật** — do Owner thực hiện theo mục 5.
- Thời gian hội đồng thật ~20–45s (phụ thuộc model/quota free của FCC). EA chạy job nền nên panel vẫn mượt, hiển thị `ĐANG PHÂN TÍCH...`; nếu model bị rate-limit, `fcc_client` tự xoay sang model kế tiếp và mở circuit breaker 180s cho model lỗi. Nếu toàn bộ model lỗi → `WAIT` an toàn.
- `InpCycleSeconds = 60` nhỏ hơn thời gian hội đồng có thể xảy ra: bridge dedupe job đang chạy nên không chồng chép; chu kỳ kế tiếp bắt đầu sau khi verdict về.
- `daily_loss_pct` EA tính từ equity đầu ngày (theo giờ server) trong bộ nhớ EA; bridge tính thêm từ `day_state.json` (persist qua restart) và lấy giá trị lớn hơn.
- Vị thế LIVE chỉ quản lý theo `InpMagic = 20261224`; không đụng lệnh của EA/daemon khác.
- File `.ex5` bị `.gitignore` của repo bỏ qua; source + `compile.log` được commit, binary có sẵn tại `mql5/OnChartAGI.ex5` và `MQL5\Experts\OnChartAGI\`.
