# HỒ SƠ NGHIÊN CỨU HỆ THỐNG & REPOSITORY (EMPIRICAL RESEARCH DOSSIER)

> **Cập nhật lần cuối**: `2026-10-19`
> **Workspace trung tâm**: `C:\Users\khoa phan\.zcode\workspace\trading-agents`
> **Phương pháp**: Kiểm chứng thực nghiệm từ mã nguồn, lịch sử Git, tiến trình đang chạy, kết nối MT5 live (`Read-Only`), FCC Server (`127.0.0.1:8082`), Laya Service (`127.0.0.1:8090`) và dữ liệu lịch sử Exness (`2024–2026`).

---

## 1. BẢN ĐỒ MÔI TRƯỜNG THỰC TẾ TRÊN MÁY (VERIFIED ENVIRONMENT MAP)

### 1.1. MetaTrader 5 & Tài khoản Exness (Đã xác minh Live Read-Only)
| Hạng mục | Giá trị xác minh thực tế | Ghi chú kỹ thuật & Rủi ro |
|---|---|---|
| **Terminal Path** | `C:\Program Files\MetaTrader 5 - Pro\terminal64.exe` | Build `6230` (`25 Sep 2026`), chạy chế độ Portable (`PID 64944`, port `22346`). |
| **Sandbox Terminal** | `C:\Users\khoa phan\orca\dca-bot\bt_sandbox` | Instance MT5 độc lập dùng cho Strategy Tester headless (`Model=2` real ticks), không ảnh hưởng terminal chính. |
| **Tài khoản & Máy chủ** | Login `184131385` — `Exness-MT5Real25` | Tài khoản **Real Cent (`USC`)**, đòn bẩy `1:2000000000` (Unlimited), `margin_so_call = 60%`, `margin_so_so = 0%`. |
| **Trạng thái số dư hiện tại** | `Balance = 0.03 USC`, `Equity = 0.03 USC` | Đang có `0` vị thế mở, `0` lệnh chờ. Với `0.03 USC`, tài khoản không đủ ký quỹ/rủi ro an toàn cho lệnh live `0.01 lot` -> Hệ thống bắt buộc chặn lệnh live và chuyển sang **Shadow/Paper Execution** trên dữ liệu giá thật. |
| **Ký hiệu Vàng (Symbol)** | **`XAUUSDc`** (trên `Exness-MT5Real25`) | `XAUUSD` không tồn tại trên server Cent; các tài khoản Standard/Trial (`Exness-MT5Trial17`, `Exness-MT5Real36`) dùng `XAUUSDm`. |
| **Thông số hợp đồng `XAUUSDc`** | `digits = 3`, `point = 0.001`, `contract_size = 1.0` | `1.0 lot` = 1 oz = `100 USC` cho mỗi `$1.00` biến động giá. `0.01 lot` = `1.0 USC` cho mỗi `$1.00` biến động giá. |
| **Lỗi Broker cực kỳ nguy hiểm** | `symbol_info("XAUUSDc").trade_tick_value == 0.0` | **Phát hiện thực nghiệm quan trọng**: Nếu tính khối lượng lệnh bằng công thức chuẩn `risk / (sl_ticks * tick_value)` sẽ bị chia cho `0`! Phải dùng `mt5.order_calc_profit()` hoặc công thức `contract_size * price_move`. |
| **Chi phí giao dịch thực tế** | `Spread ~ 240 pts ($0.24)`, `Swap Long = -516.5 pts/ngày`, `Swap Short = 0.0` | Lệnh **BUY** giữ qua đêm chịu phí swap âm rất nặng (đặc biệt tối thứ Tư nhân 3 ngày: `swap_rollover3days = 3`). Lệnh **SELL** được miễn swap (`0.0`). |

### 1.2. Hạ tầng AI Local: FCC Server & Laya System-1 (Đã xác minh Live)
| Dịch vụ | Endpoint | Xác thực | Trạng thái & Độ trễ thực tế | Vai trò trong kiến trúc hợp nhất |
|---|---|---|---|---|
| **FCC Server v7.0.0** (`free-claude-code`) | `http://127.0.0.1:8082/v1/messages` | `Bearer public` | `GET /health` -> `200 {"status":"healthy"}`. Có 28 model trong `/v1/models`. | **System-2 Multi-Agent Reasoning**: Phân tích cấu trúc thị trường đa khung, đánh giá tín hiệu, kiểm toán rủi ro. |
| **FCC Lane: `zcode/glm-5.3-flash`** | `http://127.0.0.1:8082/v1/messages` | `Bearer public` | **HTTP 200 — `0.98s`** | **Primary Fast Analyst Lane** (phân tích nhanh, độ trễ <1s). |
| **FCC Lane: `antigravity/claude-sonnet-4-6`** | `http://127.0.0.1:8082/v1/messages` | `Bearer public` | **HTTP 200 — `1.94s`** | **Primary Deep Strategy & Risk Auditor Lane** (độ chính xác lập luận cao nhất). |
| **FCC Lane: `opencode_zen/big-pickle`** | `http://127.0.0.1:8082/v1/messages` | `Bearer public` | **HTTP 200 — `2.86s`** | **Default Fallback Lane** (`MODEL=opencode_zen/big-pickle` trong `.fcc/.env`). |
| **FCC Lane: `intern/glm-5.3`** | `http://127.0.0.1:8082/v1/messages` | `Bearer public` | **HTTP 200 — `3.17s`** | **Secondary Fallback Lane**. |
| **FCC Lane: `antigravity/gemini-3.8-flash-low`** | `http://127.0.0.1:8082/v1/messages` | `Bearer public` | **HTTP 200 — `3.80s`** | **Tertiary Fast Fallback Lane**. |
| **FCC Lane lỗi: `intern/deepseek-v4-flash-0731`** | `http://127.0.0.1:8082/v1/messages` | `Bearer public` | **HTTP 502 (`ConnectTimeout`) sau `16.27s`** | **Bị loại khỏi danh sách route ưu tiên** nhờ cơ chế Circuit Breaker tự động. |
| **Laya System-1 Decision Service** (`laya_service.py`) | `http://127.0.0.1:8090/v1/systemone` | Local | **HTTP 200 — `0.68s`** (backend `llama.cpp` `:8091` + LRU cache 2048) | **System-1 Calibrated Probability Gate**: Phân loại nhanh chế độ thị trường (`trending_up`, `trending_down`, `ranging`, `volatile_crash`) với xác suất hiệu chuẩn. |

### 1.3. Ứng dụng TradingView Desktop trên máy
- **Đường dẫn cài đặt**: `C:\Program Files\WindowsApps\31178TradingViewInc.TradingView_3.4.1.0_x64__q4jpyh43s5mv6\TradingView.exe` (Version `3.4.1.0`, đang chạy).
- **Giới hạn kỹ thuật thực tế**:
  1. TradingView Desktop là ứng dụng Electron đóng gói dạng MSIX của Windows Store, mặc định **không mở cổng lắng nghe TCP/HTTP/CDP** (`ports = []` qua kiểm tra `psutil.net_connections`).
  2. TradingView **không cung cấp API đặt lệnh trực tiếp sang MetaTrader 5**.
  3. Việc dùng kịch bản tự động hóa chuột/bàn phím (UI clicking) lên cửa sổ TradingView rất dễ gãy khi đổi layout và có nguy cơ kích hoạt nhầm lệnh.
- **Phương án tích hợp chuẩn xác, an toàn và bền vững**:
  1. **Pine Script v6 Unified Gold Suite (`pine/xauusd_unified_gold_suite.pine`)**: Chạy trực tiếp trên biểu đồ XAUUSD của TradingView Desktop, đồng bộ 100% công thức toán học với hệ thống Python/MT5 (Asian Session Box `00:00–09:00`, H4 EMA200, Session VWAP ±1.5σ/2.0σ, RSI14, ATR14) và xuất chuỗi JSON chuẩn qua `alert()`.
  2. **Local TradingView Webhook & Alert Gateway (`gold_trading_system/tradingview_bridge.py`)**: Nhận tín hiệu từ TradingView Alert/Webhook hoặc CLI/Local Relay, xác thực chữ ký HMAC, kiểm tra độ trễ tín hiệu (`max_signal_age_sec`), đối chiếu với dữ liệu thực từ MT5 `XAUUSDc` và bắt buộc đi qua **10-Stage Risk Governor** trước khi vào Shadow/MT5 Execution.
  3. **Optional Read-Only CDP Inspector**: Hỗ trợ đọc trạng thái tiêu đề/symbol biểu đồ nếu người dùng mở TradingView kèm cờ `--remote-debugging-port=9222`, hoàn toàn không can thiệp trái phép vào bộ nhớ hay cơ chế bảo vệ của ứng dụng.

---

## 2. ĐÁNH GIÁ CÁC REPOSITORY LOCAL & GITHUB (REPOSITORY AUDIT MATRIX)

### 2.1. Các dự án & Repository đã có trên máy (`C:\Users\khoa phan\repos`, `orca`, `C:\makemoney`, `Documents`)

| # | Tên dự án / Repo | Nguồn / Commit | Mức độ hoàn thiện & Bằng chứng | Giá trị tái sử dụng thực tế | Quyết định hợp nhất |
|---|---|---|---|---|---|
| 1 | **`forex-gold`** (`MooreSi/forex-gold`) | `44c557c7` (`2026-10-07`) | **Rất cao** (~2,000 unit tests, đang vận hành XAUUSD trên MT5 thật). | - **Risk Governor** (`governor.py`): dừng lỗ ngày, dừng chuỗi thua, khóa mục tiêu lợi nhuận ngày (`schedule.py`).<br>- **3-State Broker Check (`FOUND` / `ABSENT` / `UNKNOWN`)** chống nhân đôi lệnh khi mất kết nối.<br>- **Safe Fill Walker (`mt5_fill.py`)**: chỉ thử lại `IOC -> RETURN -> FOK` khi mã lỗi `10030`. | **HỢP NHẤT CỐT LÕI** vào `risk_governor.py` và `mt5_bridge.py`. |
| 2 | **`orca/dca-bot`** (`C:\Users\khoa phan\orca\dca-bot`) | Local R&D (`2026-10`) | **Rất cao** (80+ lượt chạy MT5 Strategy Tester `Model=2` real ticks trên 41–91 tuần dữ liệu Exness). | - Post-mortem thực tế tài khoản `184131385`.<br>- Phát hiện sai lệch `Model=1` (OHLC) và `Model=2` (Tick) đối với Martingale.<br>- Chỉ số `regime8` (8-week trailing MAE, ngưỡng nguy hiểm `$88–$90`).<br>- Bản port chuẩn `gold_session_breakout_v4.py`.<br>- Kho dữ liệu M1 Exness (`Exness-MT5Real25_2024..2026.npz`, `weeks_41_bars.npz`). | **HỢP NHẤT CỐT LÕI** vào `data_engine.py`, `strategies.py`, `backtest_engine.py`. |
| 3 | **`mql5_trading_suite`** (`C:\makemoney\projects\mql5_trading_suite`) | Local R&D (`2026-08..10`) | **Cao** (Đã kiểm toán 110 EAs, chọn lọc 4 EA đạt chuẩn OOS 2024–2026). | - `Gold_Session_Breakout_Master_EA_v4_1.mq5` (PF `1.85`, DD `3.39%`).<br>- `Gold_VWAP_Volatility_Fader_EA.mq5`.<br>- `DCA_V10_ControlledHarvesting.mq5`.<br>- `FillWick_Champion_EA.mq5`.<br>- `Include/TradingSuite.mqh` & `mcp/mt5_mcp_extended.py` (WFO + Monte Carlo). | **HỢP NHẤT CỐT LÕI** vào `strategies.py`, `mql5/`, và `backtest_engine.py`. |
| 4 | **`Backtest Gold ML`** (`Documents\Backtest Gold ML`) | Local R&D (`2026-08`) | **Trung bình - Cao** (Hệ thống tiến hóa tham số `variant_v43`, `variant_v44`). | - Bộ lọc xu hướng H1 EMA30 + điểm vào pullback M1 EMA10/30.<br>- Cơ chế SL/TP/Trailing động co giãn theo `ATR(14)` có trần/sàn (`clamp`).<br>- Cơ chế hot-reload cấu hình không gián đoạn (`reload_trigger.json`). | **TÁI SỬ DỤNG THUẬT TOÁN** trong `GoldControlledHarvestStrategy` và dynamic ATR clamping. |
| 5 | **`Vibe-Trading`** (`HKUDS/Vibe-Trading`) | `2620a396` (`2026-10-08`), MIT | **Rất cao** (v0.1.16, hàng trăm PR kiểm thử định lượng). | - **Evidence Grounding Gate**: bắt buộc AI Agent phải gắn số liệu phân tích với dữ liệu quan sát thực tế (`observed` vs `derived`), loại bỏ hiện tượng LLM bịa giá.<br>- **Shadow Account** & Run Card có mã băm (`SHA-256`). | **HỢP NHẤT MẪU THIẾT KẾ** vào `fcc_agents.py` (Evidence Grounding) và `pipeline.py` (Shadow Account). |
| 6 | **`TradingAgents`** (`TauricResearch/TradingAgents`) | `1394a3f` (`2026-10-03`), Apache-2.0 | **Trung bình - Cao** (v0.6.0, multi-agent LangGraph). | - Kiến trúc hội đồng đa tác tử: `Market Analyst` -> `Bull/Bear Researcher` -> `Risk Manager` -> `Trader`.<br>- Nhược điểm: Mặc định thiết kế cho cổ phiếu Mỹ (Yahoo Finance/Finnhub), tốn nhiều vòng gọi LLM gây trễ cao nếu không tối ưu. | **CHỌN LỌC Ý TƯỞNG**: Tinh gọn thành pipeline 2 tầng (`Laya System-1` + `FCC System-2 Analyst & Risk Auditor`) chuyên biệt cho `XAUUSDc`. |
| 7 | **`ex5-backtest`** (`hungpixi/ex5-backtest`) | `d2c53f5` (`2026-04-24`), MIT | **Cao** (PowerShell + INI generator + HTML report parser). | - Công thức chấm điểm Quant: $Score = RecoveryFactor \times \sqrt{TotalTrades} \times ProfitFactor$.<br>- Tự động phát hiện lỗi `Zero-Trade` khi sai tên symbol (`XAUUSD` vs `XAUUSDc`). | **HỢP NHẤT CÔNG THỨC CHẤM ĐIỂM** vào `backtest_engine.py`. |
| 8 | **`StrategyTester5`** (`MegaJoctan/StrategyTester5`) | `45e2a23` (`2026-08-08`), MIT | **Trung bình** | - Ý tưởng `VirtualMetaTrader5` có cùng chữ ký hàm với `MetaTrader5` để code chiến lược chạy được cả backtest lẫn live. | **HỢP NHẤT KIẾN TRÚC ADAPTER** trong `mt5_bridge.py`. |
| 9 | **`metatrader-mcp-server`** & **`mt5-quant`** | `bd2ff59` / `62987f0`, MIT | **Trung bình - Cao** | - Cung cấp giao diện MCP cho MT5. Tuy nhiên `metatrader-mcp-server` gốc thiếu cổng chặn rủi ro (cho phép AI gửi lệnh trực tiếp từ ngôn ngữ tự nhiên — quá rủi ro cho tài khoản thật). | **KHÔNG DÙNG TRỰC TIẾP CHO ĐẶT LỆNH**: Mọi lệnh bắt buộc phải qua `GoldRiskGovernor` của hệ thống trung tâm. |
| 10 | **`QuantDinger`** (`OpenByteInc/QuantDinger`) | `ba8cd66` (`2026-10-07`) | **Cao** (Full-stack Flask + Kafka + Postgres + Docker). | - Quy tắc tách biệt quyền sở hữu tiến trình, idempotency key và lease/fencing.<br>- Nhược điểm: Quá nặng (yêu cầu Kafka/Postgres/Docker) so với nhu cầu chạy trực tiếp cùng MT5 Desktop. | **CHỈ LẤY NGUYÊN TẮC IDEMPOTENCY & AUDIT**, dùng SQLite WAL nhẹ và bền vững tại chỗ. |
| 11 | **Scaffold cũ trong `trading-agents`** (`04_SHARED_RESOURCES/common/trading_utils.py`) | Local (`2026-10-18`) | **Thấp / Mock** | - Dùng mã giả lập (`AAPL`, `binance`, `np.random.random() > 0.5`), không kết nối MT5, không hỗ trợ `XAUUSDc`. | **THAY THẾ HOÀN TOÀN** bằng hệ thống thật `gold_trading_system/`. |

### 2.2. Các Repository GitHub bên ngoài vừa khảo sát (`2026-10-19`)
Qua truy vấn GitHub API trực tiếp ngày `2026-10-19`:
- **`francomascareloai/EA_SCALPER_XAUUSD`** (★264, cập nhật `2026-10-19`): Kết hợp MQL5 + Python/NautilusTrader cho XAUUSD, nhưng giấy phép `NOASSERTION` và đang ở trạng thái WIP.
- **`codedpro/mt5-trade-split-manager`** (★86, cập nhật `2026-10-14`): Quản lý chia nhỏ lệnh và partial TP trên MT5 — ý tưởng chia bậc TP/breakeven đã có sẵn và hoàn thiện hơn trong `forex-gold` và `Gold_Session_Breakout_Master_EA_v4_1`.
- **`niiisho/TradingView-MT5-Bridge`** (★73, MIT, cập nhật `2026-10-19`) & **`AbdulWasay13/TradingView-Pipe-Executor`** (★129, cập nhật `2026-10-13`): Chuyển tiếp thẳng webhook TradingView vào `mt5.order_send()` mà **không có** bộ lọc spread, không kiểm tra `trade_tick_value == 0`, không có 3-state broker check và không có giới hạn lỗ ngày. Do đó, tự xây dựng `gold_trading_system/tradingview_bridge.py` gắn chặt với `GoldRiskGovernor` an toàn hơn vượt trội.
