# Hướng dẫn Vận hành, Kiểm thử & Quản trị An toàn (`OPERATIONS_GUIDE.md`)

## 1. Yêu cầu Môi trường & Kiểm tra Kết nối

Hệ thống sử dụng trực tiếp môi trường Python và các dịch vụ sẵn có trên máy:
- **Python**: `C:\Python314\python.exe` (đã cài sẵn `MetaTrader5`, `numpy`, `pandas`, `pytest`).
- **MetaTrader 5**: `C:\Program Files\MetaTrader 5 - Pro\terminal64.exe` (Tài khoản `184131385`, máy chủ `Exness-MT5Real25`, ký hiệu `XAUUSDc`).
- **Laya System-1**: `http://127.0.0.1:8090/v1/systemone` (`llama.cpp` tại `:8091`).
- **FCC Server System-2**: `http://127.0.0.1:8082/v1/messages` (`Bearer public`).
- **TradingView Desktop**: `TradingView.exe` (`v3.4.1.0`) + mã nguồn Pine Script v6 tại `pine/xauusd_unified_gold_suite.pine`.

Kiểm tra nhanh toàn bộ trạng thái kết nối:
```powershell
python -X utf8 -m gold_trading_system.cli status
```

---

## 2. Các Chế độ Thực thi (`ExecutionMode`) & Cơ chế Bảo vệ Tài khoản Live

Hệ thống hỗ trợ 4 chế độ trong `gold_trading_system/config.py`:
1. **`READ_ONLY_LIVE` (Mặc định khuyến nghị)**:
   - Đọc dữ liệu giá `XAUUSDc` (`Bid`, `Ask`, `Spread`, `Swap`, nến `M5`/`M15`/`H1`/`H4`/`D1`) và trạng thái tài khoản `184131385` trực tiếp từ MT5 theo thời gian thực.
   - **Tuyệt đối không gửi lệnh thật** lên `Exness-MT5Real25`. Mọi tín hiệu vượt qua 10 cổng quản trị rủi ro đều được khớp và theo dõi trên **Shadow Paper Ledger (`data/gold_trading_state.db`)** với vốn giả lập `1,000.0 USC`.
2. **`SIMULATION`**:
   - Chạy hoàn toàn ngoại tuyến trên bộ đệm lịch sử Exness `.npz` (`C:\Users\khoa phan\orca\dca-bot\research_tracks\trackD\bars_cache`).
3. **`DEMO_ONLY`**:
   - Chỉ cho phép gửi lệnh nếu tài khoản MT5 đang đăng nhập là tài khoản Demo (`TRADE_ACCOUNT_TRADE_MODE_DEMO`). Tự động chặn ở cổng `G10` nếu phát hiện tài khoản Real (`184131385`).
4. **`LIVE_UNLOCKED`**:
   - Bị khóa cứng trừ khi đồng thời thỏa mãn: (a) người vận hành chủ động đổi cấu hình sang `LIVE_UNLOCKED`, (b) truyền biến môi trường xác nhận rõ ràng, và (c) `broker_equity >= 20.0 USC`.

---

## 3. Vận hành Hàng ngày (Daily Workflow)

### 3.1. Quét Thị trường & Đánh giá Tín hiệu Vàng (`scan`)
```powershell
# Quét tín hiệu đầy đủ (MT5 Live + 3 Chiến lược + 10 Cổng Risk + Laya System-1 + FCC System-2)
python -X utf8 -m gold_trading_system.cli scan

# Quét nhanh không gọi LLM System-2 (chỉ dùng Toán học + Laya System-1 < 500ms)
python -X utf8 -m gold_trading_system.cli scan --no-ai
```

### 3.2. Tích hợp với Ứng dụng TradingView Desktop
1. Mở ứng dụng **TradingView Desktop** trên máy và mở biểu đồ `XAUUSD` (khung `15m`).
2. Mở tab **Pine Editor**, dán nội dung file `pine/xauusd_unified_gold_suite.pine` và nhấn **Add to chart**.
3. Chỉ báo sẽ hiển thị:
   - Khung thanh khoản phiên Á (`Asian Session Box 00:00–09:00`).
   - Dải băng `Session VWAP ±1.5σ / ±2.0σ`.
   - Đường xu hướng `EMA 50 / EMA 200` và bảng thông tin trực quan (`Regime`, `ATR(14)`, `RSI(14)`, trạng thái tín hiệu).
4. Để kiểm thử luồng cảnh báo JSON từ TradingView vào hệ thống:
```powershell
python -X utf8 -m gold_trading_system.cli webhook-sim --action BUY
python -X utf8 -m gold_trading_system.cli webhook-sim --action SELL
```

### 3.3. Kiểm thử Chiến lược & Walk-Forward / Monte Carlo Backtest
```powershell
# Backtest hợp nhất 3 chiến lược trên 3,500 nến M15 thực tế từ Exness
python -X utf8 -m gold_trading_system.cli backtest --bars 3500 --strategy unified_consensus

# Backtest riêng từng chiến lược thành phần
python -X utf8 -m gold_trading_system.cli backtest --bars 3500 --strategy gold_session_breakout_v4_1
python -X utf8 -m gold_trading_system.cli backtest --bars 3500 --strategy gold_vwap_volatility_fader
python -X utf8 -m gold_trading_system.cli backtest --bars 3500 --strategy gold_trend_pullback_harvest_v44
```

---

## 4. Kiểm thử Tự động & Xử lý Sự cố (Testing & Troubleshooting)

### 4.1. Chạy Bộ Kiểm thử Đơn vị & Tích hợp (`pytest`)
> **Lưu ý trên Python 3.14**: Thư viện toàn cục `langsmith` trên máy có plugin `pytest11` không tương thích với Pydantic v1 trên Python 3.14. Hãy bật `PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"` khi chạy `pytest`:
```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"
python -X utf8 -m pytest tests/test_gold_trading_system.py -v
```

### 4.2. Chạy Kiểm chứng Toàn trình (`scripts/system_test.py`)
```powershell
python -X utf8 scripts/system_test.py
```
Kết quả chi tiết được lưu tự động tại `data/latest_verification_report.json`.

### 4.3. Khôi phục & Sao lưu Sổ cái (`ShadowLedgerDB`)
- Toàn bộ vị thế giả lập (`shadow_positions`), lịch sử tín hiệu (`signal_audit_log`) và trạng thái ngày giao dịch được lưu trong `data/gold_trading_state.db` (chế độ `SQLite WAL` chống hỏng dữ liệu).
- Để đặt lại sổ cái giả lập về trạng thái ban đầu (`1,000.0 USC`), chỉ cần sao lưu hoặc xóa file `data/gold_trading_state.db`; hệ thống sẽ tự động khởi tạo lại schema sạch ở lần chạy tiếp theo.
