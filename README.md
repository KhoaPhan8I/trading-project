# Unified Gold Trading Agent System (`trading-agents` v2.0.0)

Repository trung tâm hợp nhất toàn bộ năng lực giao dịch Vàng (`XAUUSD` / `XAUUSDc` / `XAUUSDm`) trên máy tính, kết nối trực tiếp với:
1. **MetaTrader 5 (`C:\Program Files\MetaTrader 5 - Pro`)** — Tài khoản `184131385` trên `Exness-MT5Real25` (`XAUUSDc`, Real Cent `USC`).
2. **Dual-System AI Infrastructure (`FCC Server :8082` + `Laya System-1 :8090`)** — Phân loại chế độ thị trường siêu nhanh bằng `llama.cpp` (`~400ms`) kết hợp phân tích sâu đa mô hình (`claude-sonnet-4-6`, `gemini-3.8-flash-low`, `big-pickle`, `glm-5.3`) có cổng kiểm chứng chống ảo giác số liệu (**Evidence Grounding Gate**).
3. **TradingView Desktop (`v3.4.1.0`) + Pine Script v6 Bridge** — Bộ chỉ báo hợp nhất `pine/xauusd_unified_gold_suite.pine` + cầu nối xác thực Webhook/Alert đối chiếu chéo với giá Bid/Ask thực tế trên MT5.
4. **10-Stage Deterministic Gold Risk Governor, Live Guardian và Realistic Backtester** — Bảo vệ tài khoản theo nguyên tắc *Fail-Closed*, sửa lỗi `trade_tick_value == 0.0` của Exness bằng `mt5.order_calc_profit`, chống mở lệnh ngược chiều, khóa `swap_long` Thứ Tư, và chạy daemon live 24/7 (`magic 20261019`) với dừng lỗ thảm họa cho vị thế chưa có SL. Lệnh `scan` và `webhook-sim` vẫn ở chế độ shadow trừ khi truyền `--live`.

---

## 1. Cấu trúc Repository Trung tâm

```text
trading-agents/
├── gold_trading_system/             # Package lõi của Hệ thống Agent Trading Vàng (v2.0.0)
│   ├── __init__.py
│   ├── config.py                    # Cấu hình MT5, Exness XAUUSDc, 10 cổng Risk, FCC, TradingView
│   ├── mt5_bridge.py                # Kết nối MT5, sửa lỗi tick_value=0 bằng order_calc_profit, đọc .npz
│   ├── data_engine.py               # Đa khung thời gian (M5/M15/H1/H4/D1), Wilder ATR/RSI, VWAP, Asian Box
│   ├── strategies.py                # 3 chiến lược Vàng bổ trợ + GoldConsensusCoordinator
│   ├── risk_governor.py             # 10 cổng Quản trị Rủi ro tất định (Fail-Closed)
│   ├── fcc_agents.py                # Tích hợp Laya System-1 (:8090) + FCC System-2 (:8082) + Grounding Gate
│   ├── tradingview_bridge.py        # Xác thực Webhook/Alert TradingView, kiểm tra chênh lệch giá MT5
│   ├── backtest_engine.py           # Backtester thực tế (Spread 240pt, Slippage 50pt, Swap 3x Wed, WFO, Monte Carlo)
│   ├── pipeline.py                  # Điều phối toàn trình + ShadowLedgerDB (SQLite WAL)
│   ├── autonomous_daemon.py         # Daemon live 24/7 + webhook 127.0.0.1:8788
│   └── cli.py                       # status, scan, guardian, daemon, backtest, webhook-sim
├── pine/
│   └── xauusd_unified_gold_suite.pine # Pine Script v6 (Asian Box + Session VWAP + EMA/RSI + JSON Webhook)
├── docs/
│   ├── RESEARCH_DOSSIER.md          # Hồ sơ khám phá thực nghiệm máy tính & đánh giá các repo local/GitHub
│   └── DECISION_LOG.md              # Nhật ký quyết định kiến trúc (ADR-001 -> ADR-004)
├── scripts/
│   └── system_test.py               # Bộ kiểm chứng tích hợp thực tế toàn hệ thống (MT5 + FCC + Laya + TV + Backtest)
├── tests/
│   └── test_gold_trading_system.py  # Bộ kiểm thử tự động pytest (không bao giờ gửi lệnh thật lên broker)
├── data/
│   ├── gold_trading_state.db        # SQLite WAL lưu trữ Shadow Paper Positions, Signals & Audit Log
│   └── latest_verification_report.json # Báo cáo kiểm chứng thực nghiệm mới nhất
├── UNIFIED_TRADING_AGENT_ARCHITECTURE.md # Tài liệu Kiến trúc chi tiết
└── OPERATIONS_GUIDE.md              # Hướng dẫn vận hành, kiểm thử & quy trình an toàn
```

---

## 2. Kết quả Kiểm chứng Thực tế (Verified Empirical Status)

| Thành phần | Trạng thái xác minh thực tế | Bằng chứng kỹ thuật |
| :--- | :--- | :--- |
| **MetaTrader 5 (`Exness-MT5Real25`)** | **HOẠT ĐỘNG (`Connected`)** | Login `184131385`, Build `6230`, Symbol `XAUUSDc` (`Bid ~ 4153.065`, `Ask ~ 4153.305`, `Spread = 240 pts = $0.24`). |
| **Sửa lỗi `trade_tick_value = 0.0`** | **ĐÃ XỬ LÝ TRIỆT ĐỂ** | `symbol_info("XAUUSDc").trade_tick_value` trả về `0.0`; hệ thống dùng `mt5.order_calc_profit` xác minh chính xác `0.01 lot` = `1.0 USC / $1.00`. |
| **Chế độ An toàn Tài khoản Live** | **`READ_ONLY_LIVE` -> `SHADOW_PAPER`** | Số dư thực `0.03 USC` (`< 20.0 USC`); cổng `G10` tự động khóa gửi lệnh thật và định tuyến sang `ShadowLedgerDB` (`1,000 USC` giả lập). |
| **Laya System-1 (`:8090`)** | **HOẠT ĐỘNG (`~400ms`)** | `POST http://127.0.0.1:8090/v1/systemone` trả về xác suất `regime` và `setup_quality` từ `llama.cpp`. |
| **FCC Server System-2 (`:8082`)** | **HOẠT ĐỘNG (`28 models`)** | Xác minh `claude-sonnet-4-6`, `gemini-3.8-flash-low`, `big-pickle`, `glm-5.3`; tự động ngắt mạch `deepseek-v4-flash-0731` (`HTTP 502`). |
| **TradingView Desktop (`v3.4.1.0`)** | **ĐANG CHẠY (`14 processes`)** | Tích hợp qua `pine/xauusd_unified_gold_suite.pine` + `tradingview_bridge.py` đối chiếu chéo giá MT5 (`<= 4.0 USD`). |
| **Backtest 3,500 nến `XAUUSDc` M15** | **`PASS_INSTITUTIONAL_GRADE`** | `31` lệnh, **Win Rate `67.74%`**, **Profit Factor `1.59`**, **Net Return `+6.54%`**, **Max DD `1.91%`**, **Monte Carlo 95% DD `5.84%`**, **Quant Score `27.97`**. |

---

## 3. Lệnh Vận hành Nhanh (Quick Commands)

```powershell
# 1. Kiểm tra trạng thái toàn hệ thống (MT5, XAUUSDc, FCC, Laya, TradingView, Shadow Ledger)
python -X utf8 -m gold_trading_system.cli status

# 2. Quét tín hiệu đa khung thời gian + đánh giá 10 cổng Risk + AI System-1/System-2 + ghi Shadow Paper
python -X utf8 -m gold_trading_system.cli scan

# 3. Chạy Backtest thực tế (Spread 240pt, Slippage 50pt, Swap 3x Wed, Walk-Forward, Monte Carlo)
python -X utf8 -m gold_trading_system.cli backtest --bars 3500 --strategy unified_consensus

# 4. Mô phỏng nhận cảnh báo Webhook từ TradingView Pine Script v6
python -X utf8 -m gold_trading_system.cli webhook-sim --action SELL

# 5. Chạy bộ kiểm thử tự động (Unit & Integration Tests) và Kiểm chứng Toàn trình
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"; python -X utf8 -m pytest tests/test_gold_trading_system.py -v
python -X utf8 scripts/system_test.py
```

---

## 4. Tài liệu Chi tiết trong Repository
- [`UNIFIED_TRADING_AGENT_ARCHITECTURE.md`](UNIFIED_TRADING_AGENT_ARCHITECTURE.md): Kiến trúc hệ thống, luồng dữ liệu, thiết kế 3 chiến lược Vàng, 10 cổng quản trị rủi ro và phân tách trách nhiệm MT5 vs Python/AI.
- [`OPERATIONS_GUIDE.md`](OPERATIONS_GUIDE.md): Hướng dẫn cài đặt, vận hành hàng ngày, tích hợp TradingView Pine Script v6, xử lý sự cố và quy trình nâng cấp từ Shadow Paper lên Demo/Live.
- [`docs/RESEARCH_DOSSIER.md`](docs/RESEARCH_DOSSIER.md): Hồ sơ khảo sát thực nghiệm toàn bộ các repository trên máy và trên GitHub.
- [`docs/DECISION_LOG.md`](docs/DECISION_LOG.md): Nhật ký các quyết định kỹ thuật và kiến trúc (`ADR-001` đến `ADR-004`).
