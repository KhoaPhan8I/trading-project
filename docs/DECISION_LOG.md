# NHẬT KÝ QUYẾT ĐỊNH KỸ THUẬT & KIẾN TRÚC (TECHNICAL DECISION LOG)

> Tài liệu này ghi lại các quyết định kỹ thuật quan trọng, nguyên nhân gốc rễ, các giả thuyết đã bác bỏ và bằng chứng kiểm chứng trong quá trình xây dựng **Unified Gold Trading Agent System**.

---

## ADR-001: Loại bỏ Scaffold Mock cũ và xây dựng Core `gold_trading_system` chuyên biệt cho XAUUSD
- **Ngày**: `2026-10-19`
- **Bối cảnh**: Workspace `trading-agents` ban đầu chứa `04_SHARED_RESOURCES/common/trading_utils.py` và `scripts/system_test.py` sử dụng dữ liệu giả (`AAPL`, `binance`, `np.random.random()`), yêu cầu Redis/Postgres không chạy trên máy, và không có bất kỳ kết nối nào tới MetaTrader 5 (`Exness-MT5Real25`), FCC Server (`127.0.0.1:8082`) hay TradingView.
- **Quyết định**: Giữ nguyên các thư mục cũ để bảo toàn lịch sử, đồng thời xây dựng package trung tâm `gold_trading_system/` hoàn toàn không phụ thuộc dịch vụ rác bên ngoài, sử dụng SQLite WAL nội bộ, kết nối trực tiếp MT5, dữ liệu `.npz` Exness, FCC Server, Laya System-1 và TradingView Bridge.

## ADR-002: Xử lý lỗi `trade_tick_value == 0.0` trên `Exness-MT5Real25` (`XAUUSDc`)
- **Ngày**: `2026-10-19`
- **Bằng chứng thực nghiệm**: Khi truy vấn `mt5.symbol_info("XAUUSDc")` trên tài khoản `184131385` (`Exness-MT5Real25`), trường `trade_tick_value`, `trade_tick_value_profit` và `trade_tick_value_loss` đều trả về `0.0`. Trong khi đó, `mt5.order_calc_profit(ORDER_TYPE_BUY, "XAUUSDc", 0.01, 4150.0, 4160.0)` trả về chính xác `10.0 USC` (`contract_size = 1.0`, tài khoản Cent `USC`: `0.01 lot` biến động `$1.00` = `1.0 USC`).
- **Quyết định**: Cấm tuyệt đối việc chia trực tiếp cho `symbol_info.trade_tick_value`. Hàm tính khối lượng lệnh (`calculate_safe_lot_size`) bắt buộc ưu tiên gọi `mt5.order_calc_profit()` cho khoảng cách `1.0 USD` (hoặc khoảng cách SL thực tế), và nếu chạy chế độ offline backtest thì dùng công thức chuẩn đã đối chiếu (`lot * contract_size * sl_distance * account_cent_factor`).

## ADR-003: Cơ chế 3 trạng thái Broker (`FOUND` / `ABSENT` / `UNKNOWN`) và Chế độ khóa Thực thi Live (`ExecutionMode`)
- **Ngày**: `2026-10-19`
- **Bối cảnh**:
  1. Tài khoản `184131385` hiện đang là tài khoản `Exness-MT5Real25` (Real Cent) với số dư `0.03 USC` (`0` vị thế mở).
  2. Lịch sử tài khoản từng bị cháy ở mức `500 USC` do vào lệnh tay `0.60 lot` BUY không đặt Stop-Loss khi giá vàng giảm `-$8.4`.
- **Quyết định**:
  1. Mặc định hệ thống chạy ở chế độ `READ_ONLY_LIVE` (đọc giá/nến/tài khoản thời gian thực từ MT5 `184131385`, nhưng mọi lệnh được khớp và theo dõi trên **Shadow Paper Account** nội bộ).
  2. Mọi lệnh đều bắt buộc có Stop-Loss cứng (`sl > 0`), giới hạn trần khối lượng `0.01 lot` trên mỗi `10.0 USC/USD` equity, và kiểm tra trạng thái broker theo 3 giá trị (`FOUND`, `ABSENT`, `UNKNOWN` — nếu `UNKNOWN` thì khóa đặt lệnh để chống nhân đôi lệnh).

## ADR-004: Kiến trúc AI 2 tầng (`Laya System-1 :8090` + `FCC Server System-2 :8082`) kèm Circuit Breaker
- **Ngày**: `2026-10-19`
- **Bằng chứng thực nghiệm**:
  - Dịch vụ `laya_service.py` đang chạy tại `http://127.0.0.1:8090/v1/systemone` phản hồi trong `0.68s` với phân phối xác suất hiệu chuẩn.
  - FCC Server đang chạy tại `http://127.0.0.1:8082/v1/messages` (`Bearer public`). Qua kiểm thử thực tế từng tuyến:
    - `anthropic/zcode/glm-5.3-flash`: `200 OK` (`0.98s`)
    - `anthropic/antigravity/claude-sonnet-4-6`: `200 OK` (`1.94s`)
    - `anthropic/opencode_zen/big-pickle`: `200 OK` (`2.86s`)
    - `anthropic/intern/glm-5.3`: `200 OK` (`3.17s`)
    - `anthropic/antigravity/gemini-3.8-flash-low`: `200 OK` (`3.80s`)
    - `anthropic/intern/deepseek-v4-flash-0731`: `502 Bad Gateway (ConnectTimeout)` (`16.27s`)
- **Quyết định**:
  - Tầng 1 (`System 1`): Gọi `LayaSystem1Client` (`127.0.0.1:8090`) để phân loại nhanh chế độ thị trường và chất lượng tín hiệu với chi phí bằng 0.
  - Tầng 2 (`System 2`): Bộ định tuyến `FCCModelRouter` (`127.0.0.1:8082`) ưu tiên `zcode/glm-5.3-flash` cho tác vụ nhanh và `antigravity/claude-sonnet-4-6` (fallback sang `opencode_zen/big-pickle` -> `intern/glm-5.3`) cho tác vụ thẩm định sâu; tự động cách ly (`circuit-break`) các model bị lỗi `502/timeout` như `intern/deepseek-v4-flash-0731`.
  - Áp dụng **Evidence Grounding Gate**: Kiểm tra chéo mọi con số trong phản hồi của AI với snapshot dữ liệu thực.

## ADR-005: Audit live 2026-10-19 — chặn lệnh lặp theo tick và buộc dừng lỗ thảm họa
- **Ngày**: `2026-10-19`
- **Bằng chứng**: Daemon `PID 61576` chạy `LIVE_UNLOCKED` trên `184131385`. Sau 7 chu kỳ không có lỗi và không mở lệnh mới vì cổng `G3` chặn `SELL` khi còn `BUY` thủ công. Hai lỗ hổng vẫn có thể kích hoạt ngay khi vị thế đó đóng:
  1. `signal_id` băm cả giá vào lệnh và phút của tick. Mỗi lần giá nhích `0.1` là một id mới, nên daemon 25 giây/lần có thể gửi lệnh live lặp lại.
  2. Vị thế thủ công `#4298702235` (`BUY 0.30 lot`) có `TP` nhưng `SL = 0`. Guardian chỉ khóa hòa vốn khi đã lãi, nên lúc đang lỗ vị thế không có dừng lỗ.
- **Quyết định**:
  1. `signal_id` chỉ gồm `symbol + direction + nến M15 UTC`. Cùng một chiều trong một nến M15 chỉ được gửi một lần.
  2. Guardian gắn dừng lỗ thảm họa cách giá vào ít nhất `max(2.2 × H1 ATR, 15 USD)` và luôn nằm ngoài giá hiện tại, nên không cắt ngay vị thế đang lỗ nhẹ.
  3. `python -m gold_trading_system.cli scan` mặc định `READ_ONLY_LIVE`. Chỉ `--live` mới được gửi lệnh thật. Daemon vẫn là tiến trình live.
  4. Mỗi vòng quét chỉ gọi guardian một lần.
- **Kiểm chứng**: `pytest` 9/9 pass, gồm test id ổn định trong một nến M15, test disaster SL trên MT5 giả, và test `READ_ONLY_LIVE` không gọi `order_send`.
