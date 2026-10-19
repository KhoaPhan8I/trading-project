# Kiến trúc Hệ thống Agent Trading Vàng Thống nhất (`UNIFIED_TRADING_AGENT_ARCHITECTURE.md`)

## 1. Triết lý Thiết kế (Evidence-Driven Architecture)

Kiến trúc của `gold_trading_system` không được xây dựng từ giả định lý thuyết mà xuất phát trực tiếp từ **bằng chứng khám phá thực nghiệm** trên máy tính của bạn:

1. **Sự thật thực nghiệm từ MT5 & Exness (`184131385` / `Exness-MT5Real25`)**:
   - Ký hiệu giao dịch vàng thực tế là **`XAUUSDc`** (tài khoản Real Cent `USC`, `digits = 3`, `point = 0.001`).
   - Lỗi nghiêm trọng của broker: `mt5.symbol_info("XAUUSDc").trade_tick_value` trả về **`0.0`**. Mọi EA hoặc script chia trực tiếp cho `tick_value` sẽ gặp lỗi chia cho 0 hoặc tính sai khối lượng lệnh gấp 100 lần. Do đó, `MT5GoldBridge` bắt buộc sử dụng **`mt5.order_calc_profit(ORDER_TYPE_BUY, "XAUUSDc", 0.01, price, price + 1.0)`** (xác minh chính xác `1.0 USC` cho mỗi `$1.00` biến động giá với `0.01 lot`).
   - Chi phí qua đêm bất đối xứng: **`swap_long = -516.5 points/ngày`** (`-$0.5165 / 0.01 lot`, nhân 3 vào tối Thứ Tư = `-$1.55`), trong khi **`swap_short = 0.0`**.
   - Số dư hiện tại trên tài khoản `184131385` là **`0.03 USC`**, không đủ ký quỹ mở lệnh `0.01 lot` thật (`margin ~ 2.08 USC`). Vì vậy, hệ thống đọc dữ liệu live từ `Exness-MT5Real25` nhưng định tuyến thực thi sang **Shadow Paper Ledger (`SQLite WAL`)** với vốn giả lập `1,000.0 USC`.

2. **Sự thật thực nghiệm từ Hạ tầng AI Nội bộ (`FCC Server :8082` + `Laya :8090`)**:
   - Máy tính đang chạy **2 tầng AI bổ trợ**:
     - **System 1 (`http://127.0.0.1:8090/v1/systemone`)**: Dịch vụ `laya_service.py` chạy `llama.cpp` (`:8091`), ép xác suất logit cho phân loại chế độ thị trường (`trending_up`, `trending_down`, `ranging`, `volatile_crash`) và chất lượng tín hiệu trong `~300–650 ms` với chi phí bằng 0.
     - **System 2 (`http://127.0.0.1:8082/v1/messages`)**: `FCC Server` (`free-claude-code v7.0.0`) cung cấp 28 model. Do FCC đặt `REASONING_POLICY=max`, các model có `thinking` dài sẽ cắt cụt JSON nếu `max_tokens` nhỏ; `anthropic/antigravity/claude-sonnet-4-6`, `anthropic/antigravity/gemini-3.8-flash-low`, `anthropic/opencode_zen/big-pickle`, và `anthropic/intern/glm-5.3` phản hồi JSON sạch và nhanh nhất (`2–7s`), trong khi `deepseek-v4-flash-0731` bị `HTTP 502` và được tự động đưa vào danh sách ngắt mạch (`circuit_breaker`).

3. **Sự thật thực nghiệm từ TradingView Desktop (`3.4.1.0`)**:
   - Ứng dụng `TradingView.exe` là gói MSIX (`WindowsApps`), đang chạy 14 tiến trình nhưng **không mở cổng lắng nghe cục bộ (`listening_ports = []`)** và không bật `--remote-debugging-port` mặc định.
   - Phương thức tích hợp chính thống, ổn định và không dễ gãy (non-brittle) là **Pine Script v6 (`pine/xauusd_unified_gold_suite.pine`) + JSON Webhook/Alert Validator (`tradingview_bridge.py`)** kết hợp kiểm tra chéo chênh lệch giá với MT5 (`<= 4.0 USD`).

---

## 2. Sơ đồ Luồng Giao tiếp Toàn Hệ thống

```
+-----------------------------------------------------------------------------------+
|                         DATA & SIGNAL INGESTION LAYER                             |
|                                                                                   |
|  [MetaTrader 5: Exness-MT5Real25]          [TradingView Desktop v3.4.1.0]         |
|   - Account: 184131385 (XAUUSDc)            - Pine v6: xauusd_unified_gold_suite  |
|   - Live Tick + M5/M15/H1/H4/D1 Bars        - Alert JSON / Local Webhook Bridge   |
|   - Exness .npz Historical Cache            - HMAC Secret + MT5 Basis Check       |
+-------------------+-------------------------------------------+-------------------+
                    |                                           |
                    v                                           v
+-----------------------------------------------------------------------------------+
|                   MULTI-TIMEFRAME FEATURE & REGIME ENGINE                         |
|                         (gold_trading_system/data_engine.py)                      |
|  - Wilder ATR(14) & Wilder RSI(14) across M5, M15, H1, D1                         |
|  - Session-Anchored VWAP + ±1.5σ / ±2.0σ Bands (from forex-gold)                  |
|  - Asian Session Liquidity Box (00:00-09:00 High/Low, max 22 USD range)           |
|  - Regime8 Trailing 8-Week MAE Volatility Sensor (from Backtest Gold ML)          |
+-----------------------------------------+-----------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                THREE-STRATEGY GOLD ENSEMBLE & CONSENSUS COORDINATOR               |
|                        (gold_trading_system/strategies.py)                        |
|  1. GoldSessionBreakoutStrategy (v4.1): London/NY breakout of Asian Box           |
|  2. GoldVWAPVolatilityFaderStrategy: ±1.5σ/2.0σ band exhaustion mean-reversion    |
|  3. GoldTrendPullbackHarvestStrategy (v44): H1/M15 EMA trend pullback continuation|
+-----------------------------------------+-----------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                     DUAL-SYSTEM AI COGNITIVE & GROUNDING GATE                     |
|                        (gold_trading_system/fcc_agents.py)                        |
|  - System 1 (Laya :8090): Fast llama.cpp logit regime & conviction calibration    |
|  - System 2 (FCC :8082): Structured JSON tactical audit (claude-sonnet-4-6)       |
|  - Evidence Grounding Gate (from Vibe-Trading): Rejects hallucinated Gold prices  |
+-----------------------------------------+-----------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                   10-STAGE DETERMINISTIC GOLD RISK GOVERNOR                       |
|                       (gold_trading_system/risk_governor.py)                      |
|  G1: Circuit Breakers (Daily Loss 3%, Max DD 8%, Loss Streak 3, Profit Lock 2.5%) |
|  G2: SHA-256 Signal Idempotency Deduplication                                     |
|  G3: 3-State Broker Check (FOUND/ABSENT/UNKNOWN) + Anti-Hedge + Max 2 Positions   |
|  G4: Live Spread Filter (<= 350 points = $0.35)                                   |
|  G5: Hard Stop-Loss Required + Max ATR Stop Multiple                              |
|  G6: Minimum Reward:Risk Ratio (>= 1.15)                                          |
|  G7: Wednesday 3x Negative Swap-Long Rollover Guard (-516.5 pts/day)              |
|  G8/G9: order_calc_profit Safe Lot Sizing + Regime8 0.5x Dimmer + 0.01/$10 Cap    |
|  G10: Execution Mode Lock (SHADOW_PAPER when equity < 20 USC or READ_ONLY_LIVE)   |
+-----------------------------------------+-----------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                    EXECUTION, SHADOW LEDGER & VALIDATION LAYER                    |
|        (gold_trading_system/pipeline.py & gold_trading_system/backtest_engine.py) |
|  - SQLite WAL Shadow Ledger (data/gold_trading_state.db)                          |
|  - Realistic Intrabar Backtester (SL-first, 240pt spread, 50pt slippage, WFO, MC) |
+-----------------------------------------------------------------------------------+
```

---

## 3. Phân định Ranh giới: MT5/MQL5 vs. Tầng Agent Python

| Chức năng | Chạy tại MT5 / MQL5 | Chạy tại Tầng Python (`gold_trading_system`) | Lý do kỹ thuật |
| :--- | :--- | :--- | :--- |
| **Cung cấp giá Tick, Spread, Bar lịch sử & `order_calc_profit`** | **Có (Chính)** | Gọi qua thư viện `MetaTrader5` IPC | MT5 giữ kết nối trực tiếp tới máy chủ `Exness-MT5Real25` với độ trễ mili-giây. |
| **Tính toán Đa khung thời gian (`M5`–`D1`), `Regime8`, Hợp nhất 3 Chiến lược** | Không (tránh phân mảnh nhiều EA) | **Có (Chính)** | Dễ kiểm thử đơn vị (`pytest`), tái sử dụng chung một bộ logic cho cả Live Scan và Walk-Forward Backtest. |
| **Phân tích AI (`Laya :8090` + `FCC :8082`) & Kiểm chứng Grounding** | Không | **Có (Chính)** | Gọi HTTP bất đồng bộ, quản lý circuit breaker và kiểm tra chống ảo giác số liệu. |
| **Quản trị Rủi ro 10 Cổng & Sổ cái Shadow Paper (`SQLite WAL`)** | Kiểm tra trạng thái thực (`positions_get`) | **Có (Chính)** | Đảm bảo không bao giờ gửi lệnh thật khi chưa được phép hoặc khi `broker_check_state == UNKNOWN`. |

---

## 4. Hợp nhất Tinh hoa từ các Repository trên Máy

Hệ thống đã chắt lọc và hợp nhất những thành phần có giá trị thực tế cao nhất từ 11 dự án rời rạc trên máy:
- Từ **`repos/forex-gold`**: Quy tắc an toàn tính khối lượng lệnh khi `tick_value = 0`, kiểm tra broker 3 trạng thái (`FOUND` / `ABSENT` / `UNKNOWN`), dải băng `Session VWAP` và kỷ luật kiểm thử không chạm lệnh thật.
- Từ **`orca/dca-bot`**: Kho dữ liệu lịch sử Exness `.npz` (`XAUUSDm_M15.npz`, `M5`, `M1`) và cơ chế chống vào lệnh ngược chiều (Anti-Hedge).
- Từ **`C:\makemoney\projects\mql5_trading_suite`**: Chiến lược `GoldSessionBreakout v4.1` (Asian Box Breakout + Progressive Profit Lock + Daily Target Lock) và công thức chấm điểm `QuantScore`.
- Từ **`Documents\Backtest Gold ML`**: Bộ lọc biến động vĩ mô `Regime8` (giảm 50% rủi ro khi MAE 8 tuần vượt ngưỡng) và quy tắc bảo toàn vốn `0.01 lot / $10 equity`.
- Từ **`repos/Vibe-Trading`**: Cổng kiểm chứng bằng chứng số học (**Evidence Grounding Gate**) đối với mọi nhận định từ LLM.
