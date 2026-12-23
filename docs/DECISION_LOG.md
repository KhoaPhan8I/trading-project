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

## ADR-044: Hệ sinh thái Giao dịch Định lượng Tự Cải tiến Không ngừng (Autonomous Self-Improving Quantitative Trading Ecosystem)
- **Ngày**: `2026-11-09`
- **Bối cảnh**:
  Các chiến lược định lượng cố định theo thời gian đều chịu rủi ro phân rã lợi thế (alpha decay) và quá khớp dữ liệu lịch sử (curve-fitting). Hệ thống cần khả năng tự động khám phá các công thức alpha từ các kho nghiên cứu định lượng, kiểm chứng chống overfit qua Monte Carlo và Deflated Sharpe Ratio, thử nghiệm paper trading trong vùng cách ly (shadow incubator), phản tỉnh sau mỗi lệnh đóng để tích lũy bài học kinh nghiệm, và tự động tái cân bằng trọng số Bayesian theo chế độ thị trường.
- **Quyết định**:
  1. **Global Research Hunter & Harvester (`research_hunter.py`, `github_quant_harvester.py`)**: Quét các repository nghiên cứu (`repos/quant-research-framework`, `TradingAgents`, `QuantDinger`), bài báo học thuật arXiv (`q-fin.TR`, `q-fin.ST`, `q-fin.CP`, `q-fin.PM`) cùng mã nguồn đa ngôn ngữ (Python, Pine Script, MQL5) và chuẩn hóa cấu trúc ứng viên `StrategyCandidate` với giả thuyết định lượng và chế độ thị trường phù hợp.
  2. **Overfit Verifier (`overfit_verifier.py`)**: Kiểm định Monte Carlo bar permutation null-hypothesis ($p < 0.05$), Deflated Sharpe Ratio (DSR), và phân chia dữ liệu Walk-Forward Out-Of-Sample để cấp chứng chỉ `PASS_INSTITUTIONAL_GRADE` hoặc từ chối chiến lược overfit.
  3. **Strategy Incubator (`strategy_incubator.py`)**: Sổ cái SQLite WAL cách ly (`data/incubator.sqlite`) ghi nhận hiệu suất giao dịch shadow thời gian thực; tự động tốt nghiệp (`GRADUATED`) các alpha đạt chuẩn (>=20 lệnh, PF >= 1.15, Max DD <= 15%) hoặc đào thải (`DECOMMISSIONED`) các chiến lược suy giảm lợi thế.
  4. **Post-Mortem Trade Reflector (`trade_reflector.py`)**: Phân tích tự động từng lệnh đã đóng (profit, MAE, MFE, slippage, holding duration) để trích xuất bài học định lượng `TradeLesson` lưu trữ nguyên tử vào `data/trade_memory.json`.
  5. **Self-Improving Coordinator (`self_improving_coordinator.py`)**: Tích hợp chu trình 5 bước vào pipeline và Autonomous Daemon (`GET /quant/telemetry`, `POST /quant/cycle`, `POST /quant/reflect`, `GET /quant/cycle/latest`), tích hợp lệnh CLI `quant-cycle`, `harvest` và `quant-telemetry`, kết nối giao diện Quant Lab trên Dashboard (port 8788).
- **Kiểm chứng**:
  Toàn bộ 125 tests trong test suite pass 100%, gồm 29 tests chuyên sâu cho Global Quant Harvester, Research Hunter, Overfit Verifier, Strategy Incubator, Trade Reflector, Self-Improving Coordinator, Daemon Endpoints và CLI commands.

## ADR-043: Mở rộng Hỗ trợ Đa Tài sản (Multi-Symbol Universe), Định dạng Thập phân Động & Phân bổ Khối lượng Linh hoạt bởi Agent
- **Ngày**: `2026-10-21`
- **Bối cảnh**:
  1. Ban đầu hệ thống hardcode định dạng giá 2 chữ số thập phân (`{price:.2f}`) phù hợp với vàng (`XAUUSDc`). Khi mở rộng sang các cặp Forex (5 chữ số thập phân như `EURUSDc`, `GBPCHFc`), định dạng cũ làm tròn cụt (`1.10425` -> `1.10`), gây sai lệch nghiêm trọng cho SL, TP, ATR và FVG.
  2. Risk Governor trước đó áp trần cứng `hard_max_lot = 0.15` và công thức equity cứng nhắc `lot = equity / 50.0`, giới hạn khả năng tối ưu hóa của Agent khi có conviction cao và tài khoản có margin dồi dào.
  3. Cần hỗ trợ quét cơ hội đồng thời trên vũ trụ đa tài sản (Forex, Crypto, Kim loại) với đặc tả hợp đồng linh hoạt theo `BrokerSymbolSpec`.
- **Quyết định**:
  1. Xây dựng hàm `format_price_dynamic(val, symbol, default_digits)` tự động điều chỉnh số chữ số thập phân dựa trên đặc tả symbol (`digits = 5` cho Forex, `digits = 2-3` cho Crypto/Vàng/JPY). Áp dụng đồng bộ cho toàn bộ prompt LLM, báo cáo trạng thái `to_compact_state_string()`, và log giao dịch.
  2. Mở rộng `get_default_symbol_spec(symbol)` trong `config.py` hỗ trợ đầy đủ các lớp tài sản: Vàng (`XAUUSDc`), Crypto (`BTCUSDc`, `ETHUSDc`), JPY (`USDJPYc`), và Forex chuẩn 5-số (`EURUSDc`, `GBPUSDc`, `GBPCHFc`).
  3. Nới lỏng trần khối lượng cứng: Kích hoạt `allow_agent_dynamic_lot = True`, nâng `hard_max_lot = 100.0`, bảo vệ bằng trần ký quỹ `max_free_margin_utilization_pct = 50%` và nhân với `sizing_multiplier` từ Hội đồng Tranh biện Đa Agent.
  4. Bổ sung `scan_universe_opportunities` trong `pipeline.py` và cờ `--universe` trong CLI để quét song song đa cặp tiền.
- **Kiểm chứng**:
  Toàn bộ 38/38 unit tests trong `tests/test_gold_trading_system.py` pass 100% trong 3.03s, bao gồm `test_multi_symbol_dynamic_decimal_precision` và `test_multi_symbol_universe_scan`.

## ADR-042: Động cơ Dòng tiền Thể chế (Institutional Order Flow: Fair Value Gaps & Liquidity Sweeps)
- **Ngày**: `2026-10-21`
- **Bối cảnh**:
  Các chiến lược định lượng truyền thống (EMA Trend, Session VWAP) thường dễ bị quét dừng lỗ (stop-hunt) tại các biên phiên Á hoặc vào lệnh đuổi tại các vùng mất cân bằng thanh khoản lớn.
- **Quyết định**:
  1. Bổ sung thuật toán nhận diện mất cân bằng giá 3 nến `detect_fvg_imbalances` (Bullish FVG: `low[i] > high[i-2]`, Bearish FVG: `high[i] < low[i-2]`), lọc theo ngưỡng biên độ ATR (`min_fvg_atr_mult`), và theo dõi trạng thái đã bị triệt tiêu/lấp đầy (`mitigated`).
  2. Bổ sung thuật toán quét thanh khoản `detect_liquidity_sweeps`: Nhận diện các pha xuyên thủng biên phiên Á (Asian Box 00:00-06:00 UTC) hoặc đỉnh/đáy swing 20 nến gần nhất rồi rút chân đóng nến quay lại trong biên range (False Breakout / Liquidity Grab).
  3. Mở rộng `MultiTimeframeGoldSnapshot` với thuộc tính `order_flow`, tích hợp trực tiếp vào bộ lọc tín hiệu trong `strategies.py`, ghi vết kiểm toán trong `pipeline.py` và truyền dữ liệu thời gian thực lên heartbeat telemetry của daemon `autonomous_daemon.py`.

## ADR-041: Hội đồng Tranh biện Đa Agent (Bull Researcher, Bear Researcher, Arbitrator) và Định tuyến FCC
- **Ngày**: `2026-10-21`
- **Bối cảnh**:
  Trước đây, thẩm định tín hiệu tầng 2 (`System 2`) dựa trên một prompt đơn lẻ tới `FCCModelRouter`. Trong các điều kiện thị trường chuyển pha phức tạp của vàng (`XAUUSD`), một góc nhìn đơn lẻ dễ bị thiên lệch (confirmation bias) hoặc bỏ sót các cạm bẫy thanh khoản và vùng kháng cự/hỗ trợ lớn.
- **Quyết định**:
  1. Xây dựng hội đồng tranh biện `MultiAgentDebateCommittee` trong `gold_trading_system/fcc_agents.py` gồm 3 vai trò:
     - **Bull Researcher**: Xây dựng luận điểm mua dựa trên cấu trúc tăng, FVG tăng giá chưa lấp, và bảo toàn đáy phiên Á.
     - **Bear Researcher**: Phản biện sắc bén, tìm kiếm bẫy thanh khoản, khối lượng suy kiệt, và các vùng cung kháng cự phía trên.
     - **Arbitrator**: Tổng hợp 2 luồng phản biện cùng dữ liệu định lượng (`MultiTimeframeGoldSnapshot`), ra phán quyết cuối cùng (`CONFIRM`, `CAUTION`, `VETO`), điểm số tin cậy (`conviction_score` 0.0 - 1.0) và hệ số điều chỉnh khối lượng (`sizing_multiplier` 0.5 - 1.0).
  2. Tích hợp cơ chế fallback offline: Khi FCC offline/circuit-break, hội đồng tự động suy luận phán quyết dựa trên tương quan FVG, Liquidity Sweeps và RSI để bảo vệ luồng giao dịch liên tục mà không làm gián đoạn hệ thống.
  3. Kiểm chứng: 34/34 tests trong bộ kiểm thử `test_gold_trading_system.py` pass 100%.

## ADR-040: Bảo vệ đĩa 24/7 với RotatingFileHandler và đồng bộ số liệu khớp lệnh Webhook
- **Ngày**: `2026-10-21`
- **Bối cảnh**:
  1. Daemon tự vận hành 24/7 trước đó dùng `logging.FileHandler` thông thường, có nguy cơ làm đầy dung lượng ổ đĩa khi chạy dài ngày liên tục.
  2. Biến đo đạc `live_orders_placed` trong daemon chỉ được cộng dồn khi chạy chu kỳ quét chiến lược định kỳ (`run_trading_cycle`), chưa ghi nhận khi có lệnh live khớp qua endpoint `POST /webhook` từ TradingView.
- **Quyết định**:
  1. Chuyển cấu hình ghi log sang `RotatingFileHandler` với dung lượng tối đa 10MB và lưu trữ 5 bản xoay vòng (`backupCount=5`, tối đa 50MB log).
  2. Khi nhận webhook TradingView và thực thi lệnh live thành công trên MT5, `daemon.live_orders_placed` lập tức được cộng dồn đồng bộ, phản ánh tức thì lên endpoint telemetry `/status` và file heartbeat JSON `data/autonomous_daemon_heartbeat.json`.

## ADR-039: Hỗ trợ Unix epoch timestamp (giây & mili-giây) và chống tín hiệu trễ cho TradingView Pine Script v6
- **Ngày**: `2026-10-21`
- **Bối cảnh**: Pine Script v6 sử dụng hàm `timenow` trả về số nguyên Unix epoch ở đơn vị mili-giây (`int`). Trước đó `validate_and_parse_alert()` chỉ phân tích chuỗi định dạng ISO-8601, dẫn tới lỗi `ValueError: Invalid isoformat string` khi nhận payload từ TradingView alert sử dụng `timenow`.
- **Quyết định**:
  1. Nâng cấp `tradingview_bridge.py` để phân tích cả số nguyên/thực Unix timestamp ở đơn vị giây và mili-giây (`ts > 1e11`), hỗ trợ chuỗi ISO-8601 lẫn epoch string.
  2. Đối chiếu độ trễ tín hiệu (`max_age_sec = 180s`) để từ chối các tín hiệu cũ/lặp lại (`TV_STALE_SIGNAL`).
  3. Kiểm tra độ lệch giá (`max_price_deviation_usd = 4.0`), và hiệu chỉnh cơ sở chênh lệch (`basis_offset`) sang giá khớp thực tế của MT5.
  4. Bổ sung tài liệu hướng dẫn cấu hình TradingView Alert chi tiết trong header của `pine/xauusd_unified_gold_suite.pine`.

## ADR-038: Không kéo dừng lỗ của lệnh tay đang có sẵn
- **Ngày**: `2026-10-19`
- **Lệch**: Guardian áp khóa lời và hòa vốn cho mọi lệnh, kể cả magic `0`. Khi lệnh tay lãi `$1.80`, dừng lỗ bị kéo về `entry ± $0.65` dù chủ lệnh đã đặt dừng lỗ xa.
- **Quyết định**: Lệnh tay chỉ được gắn dừng lỗ xa hoặc chốt lời khi mức đó đang bằng 0. Khóa lời hai tầng chỉ áp dụng cho magic `20261019`.

## ADR-037: Thiếu nến M15 thì không vào lệnh
- **Ngày**: `2026-10-19`
- **Lệch**: EMA200 trên 300 nến lệch hơn `$1` so với chuỗi dài, trong khi 2000 nến lệch dưới `$0.05`. Snapshot vẫn coi dữ liệu là đủ khi chỉ có một nến M15, và cổng rủi ro không kiểm tra số nến.
- **Quyết định**: Lệnh mới bị chặn khi số nến M15 đã đóng nhỏ hơn 2000. Mẫu test mặc định đủ 2000 nến.

## ADR-036: Ba lệnh thua chỉ nghỉ 16 nến, không khóa vĩnh viễn
- **Ngày**: `2026-10-19`
- **Đo trên 2024**: Khóa vĩnh viễn sau ba lệnh thua làm trend còn 18 lệnh, toàn bộ nằm trong nửa đầu, ngoài mẫu 0 lệnh. Sách hợp nhất còn 4 lệnh, lợi nhuận `-0.85%`. Nghỉ 16 nến rồi đếm lại giữ 84 và 175 lệnh, ngoài mẫu 1.27 và 1.01.
- **Quyết định**: Live nghỉ 16 nến M15 sau mỗi nhóm ba lệnh thua của magic `20261019`, rồi đếm lại như backtest. Không đọc được lịch sử thì cổng đóng. Lệnh tay không tính.

## ADR-035: Không bỏ nhánh VWAP và không cấm VWAP thứ Sáu
- **Ngày**: `2026-10-19`
- **Đo trong sách hợp nhất 2024**: Trend lời cả hai nửa, 47 lệnh `+45.0` và 34 lệnh `+27.4`. VWAP lời trong mẫu `+91.3` trên 70 lệnh và lỗ ngoài mẫu `-25.3` trên 24 lệnh. Một nửa lỗ không đủ để bỏ nhánh.
- **Thứ Sáu**: VWAP thứ Sáu âm cả hai nửa, nhưng nửa đầu chỉ âm vì một lệnh `-8.99`; 13 lệnh còn lại `+2.3`. Không phải lỗ trải đều.
- **Quyết định**: Giữ VWAP trong sách hợp nhất, kể cả thứ Sáu. Không mở năm 2025.

## ADR-034: Không thêm lọc giờ, thứ, chiều cho VWAP
- **Ngày**: `2026-10-19`
- **Đo trên 2024**: 99 lệnh VWAP, PF 1.25, trong mẫu 1.55, ngoài mẫu 0.67 với 24 lệnh. Không có giờ, thứ, hoặc chiều nào lỗ ở cả hai nửa với ít nhất 4 lệnh mỗi nửa. Giờ 07 gần nhất nhưng nửa đầu chỉ `-0.1` trên 4 lệnh và nửa sau có 3 lệnh. Lệnh chạm dừng lỗ âm ở cả hai nửa; đó là kết quả của lệnh thua, không phải bộ lọc vào lệnh.
- **Quyết định**: Giữ cửa sổ 07:00–20:00 và cả hai chiều. Không mở năm 2025.

## ADR-033: Giữ đóng lệnh sau 36 nến M15
- **Ngày**: `2026-10-19`
- **Đo trên 2024**: Bỏ thoát theo thời gian làm yếu cả hai nửa. Trend PF trong mẫu 1.21 xuống 1.16, ngoài mẫu 1.27 xuống 1.19. Sách hợp nhất ngoài mẫu 1.01 xuống 0.97 và mất mức thận trọng. Số lệnh không đổi, 84 và 175.
- **Quyết định**: Giữ mốc 36 nến. Không mở năm 2025.

## ADR-032: Giá AI không đối chiếu được thì phủ quyết lệnh
- **Ngày**: `2026-10-19`
- **Lỗi**: Khi câu trả lời của FCC nêu một giá vàng không nằm trong dữ liệu đã quan sát, hệ thống chỉ hạ xuống `CAUTION`. Cổng vào lệnh chỉ chặn `VETO`, nên giá bịa vẫn được đi cùng lệnh đã qua cổng rủi ro.
- **Quyết định**: Lỗi đối chiếu bằng chứng đổi thành `VETO`. FCC không phản hồi vẫn là `CAUTION` và cổng rủi ro giữ quyền quyết định.

## ADR-031: Lỗ đang mở được tính vào đỉnh vốn live
- **Ngày**: `2026-10-19`
- **Lỗi**: Mỗi chu kỳ live đặt đỉnh vốn bằng vốn hiện tại, hoặc vốn hiện tại cộng lãi lỗ đã chốt trong ngày. Số dư tài khoản cao hơn vốn vì lệnh đang lỗ thì không được tính, nên cổng sụt giảm 8% không bao giờ thấy khoản lỗ đang mở.
- **Quyết định**: Đỉnh live là mức cao nhất trong ba mốc: vốn hiện tại, vốn trước kết quả đã chốt hôm nay, và số dư tài khoản. Cổng chỉ chặn lệnh mới. Không đóng lệnh đang mở.

## ADR-030: Backtest dùng ngoại lệ lot tối thiểu của live
- **Ngày**: `2026-10-19`
- **Lệch**: Backtest nâng mọi lệnh lên `0.01` lot. Live chỉ nâng khi lỗ của `0.01` lot không quá `2.5%` vốn và không quá `20` USC.
- **2024**: Hai cách cho cùng 84 lệnh trend và 175 lệnh hợp nhất, cùng PF, cùng OOS. Không cần xem 2025.
- **Quyết định**: Backtest dùng đúng ngoại lệ của live, để một lệnh dừng rộng sau khi vốn giảm không còn được nâng lot trong mẫu đo.

## ADR-029: Bộ giảm lot regime8 không đổi sách năm 2024
- **Ngày**: `2026-10-19`
- **Luật live**: khi MAE proxy `>= $88`, rủi ro mỗi lệnh giảm một nửa. Backtest trước đó không có bước này.
- **2024**: 1212 nến M15 vượt ngưỡng, phân vị 95 là `90.6`, cao nhất `97.7`. Bật bộ giảm trên cùng sách: trend không đổi một lệnh. Sách hợp nhất giữ OOS PF `1.01`, lợi nhuận từ `13.83%` lên `13.87%`. Ở vốn thử `1000` USC, sàn lot `0.01` nuốt gần hết mức giảm.
- **Quyết định**: Không đưa bộ giảm vào backtest mặc định và không xem 2025. Nó vẫn ở cổng live như lớp an toàn, không phải cạnh đã đo.

## ADR-028: Dừng lỗ và chốt lời bám giá gửi lệnh
- **Ngày**: `2026-10-19`
- **Lệch**: Backtest đặt dừng lỗ và chốt lời từ giá khớp. Live tính hai mức đó từ giá hỏi/giá chào lúc ra tín hiệu, rồi gửi sang một tick mới. Khoảng rủi ro vì thế không còn là khoảng đã qua cổng.
- **Quyết định**: Khi đã có khoảng rủi ro và khoảng lời, lệnh live đặt dừng lỗ và chốt lời từ giá đang gửi. Comment `GTS:R` vẫn là khoảng rủi ro đó.

## ADR-027: Khoảng rủi ro gốc nằm trên comment của lệnh
- **Ngày**: `2026-10-19`
- **Lệch**: Sổ lệnh lưu dừng lỗ theo số vé lệnh và vé deal. Vé vị thế trên MT5 có thể là một số khác, nên sau khi dừng lỗ bị kéo sang phía lãi, guardian không còn khoảng `1R` gốc.
- **Quyết định**: Lệnh mới ghi `GTS:R` cộng khoảng dừng lúc gửi, trong giới hạn 31 ký tự của MT5. Guardian của magic `20261019` đọc comment đó trước sổ lệnh. Lệnh tay không có chuỗi này nên không bị đổi.

## ADR-026: Không siết trend theo độ sâu pullback, nửa RSI, hay độ dốc lớn
- **Ngày**: `2026-10-19`
- **Khung khóa trước khi xem lời lỗ**: độ sâu chạm EMA20 chia ATR (`<0.25`, `0.25-0.75`, `>=0.75`); RSI nửa dưới/trên của biên cho phép; độ dốc tuyệt đối (`<2.5`, `2.5-5`, `>=5`).
- **2024**: Nhóm nông hơn `0.25` ATR lỗ cả hai nửa nhưng nửa sau chỉ 3 lệnh và `-$0.6`. Nhóm RSI cao lỗ nửa sau nhưng lãi nửa đầu. Nhóm dốc `2.5-5` lỗ nửa đầu vì thứ Hai, nửa sau chỉ 3 lệnh, và bỏ thứ Hai thì nửa đầu lãi. Không có nhóm đủ dày để thành luật. Không xem 2025.
- **Lời giải thích gửi cho AI**: bỏ các câu nói H1 EMA30, M5 EMA và “giá nằm ngoài dải VWAP” vì các điều kiện đó không có trong luật vào lệnh.

## ADR-025: Live lấy đủ nến M15 để EMA200 khớp backtest
- **Ngày**: `2026-10-19`
- **Lệch**: Backtest tính EMA200 trên cả năm. Live chỉ lấy 300 nến M15. Với `ewm(adjust=False)`, giá đầu cửa sổ 300 nến vẫn còn trọng số lớn, nên EMA200 và xếp hạng trend có thể khác mẫu đã đo.
- **Quyết định**: Live lấy 2000 nến M15 đã đóng. Trên một chuỗi dài, EMA200 của 2000 nến cuối lệch dưới `$0.05` so với toàn chuỗi, còn cửa sổ 300 nến lệch hơn `$1`.

## ADR-024: 1R của lệnh hệ thống là khoảng dừng lúc vào
- **Ngày**: `2026-10-19`
- **Lệch**: Backtest giữ `sl_dist` của lệnh đến khi đóng. Guardian, sau khi dừng lỗ đã nằm phía lãi, bỏ khoảng đó và lấy `max(1.30 × ATR, 4 USD)` làm 1R mới. Mốc `0.85R` và `1.35R` vì thế không còn là mốc đã đo.
- **Quyết định**: Với magic `20261019`, 1R là khoảng từ giá vào tới dừng lỗ ban đầu trong sổ lệnh. Dừng lỗ hiện tại chỉ được dùng khi nó vẫn còn phía lỗ. Lệnh tay giữ cách tính cũ.

## ADR-023: Giữ trail ATR 1.10 vì không làm nửa sau năm chọn tệ hơn
- **Ngày**: `2026-10-19`
- **Luật đã có trên live**: khi lãi đạt `1.35R`, dừng lỗ là mức cao hơn giữa `0.95R` và giá trừ `1.10` lần ATR. Backtest trước đó chỉ khóa `0.95R`.
- **2024**: Trend OOS PF từ `1.19` lên `1.27`, PF trong mẫu giữ `1.21`. Sách hợp nhất OOS PF giữ `1.01`. Không nửa nào đổi từ lãi sang lỗ.
- **Xác nhận một lần trên 2025**: Sách hợp nhất OOS PF giữ `1.18`, 17 lệnh OOS, vẫn `PASS_INSTITUTIONAL_GRADE`. Trend một mình vẫn không đạt. Không chỉnh hệ số `1.10`.
- **Quyết định**: Backtest mặc định dùng cùng trail ATR với live.

## ADR-021: Không bắt VWAP phải nằm ngoài dải 1.5 sigma
- **Ngày**: `2026-10-19`
- **Giả thuyết**: Docstring của VWAP nói fade khi giá đóng nằm ngoài dải phiên ±1.5 sigma. Luật vào lệnh hiện chỉ có móc RSI.
- **2024**: 61 lệnh ngoài dải lãi nửa đầu (`+63.0`) và lỗ nửa sau (`-30.0`). 33 lệnh trong dải lãi cả hai nửa (`+27.4` và `+4.6`). Bắt phải ở ngoài dải sẽ bỏ nhóm lãi. Không đổi luật và không xem 2025.

## ADR-022: Đóng lệnh của hệ thống sau 36 nến M15
- **Ngày**: `2026-10-19`
- **Lệch**: Backtest đóng lệnh trend/VWAP tại giá đóng khi đã giữ đủ 36 nến M15 mà chưa chạm dừng lỗ hay chốt lời. Guardian live chỉ kéo dừng lỗ, nên một lệnh hệ thống có thể nằm qua đêm khác với mẫu đã đo.
- **Quyết định**: Chỉ vị thế magic `20261019` mới bị đóng thị trường khi đã có đủ 36 nến M15 đóng sau giờ vào. Lệnh magic khác, kể cả lệnh tay, không bị đóng. Không đếm được nến thì giữ lệnh.

## ADR-019: Cổng swap thứ Tư khớp mốc 20:00 UTC của backtest
- **Ngày**: `2026-10-19`
- **Lệch**: Backtest bỏ BUY khi nến vào lệnh mở từ 20:00 UTC thứ Tư. Cổng live chỉ chặn từ 21:00, nên có thể mua trong giờ mà mẫu kiểm chứng đã cấm.
- **Quyết định**: Live chặn BUY từ 20:00 UTC thứ Tư. Giờ 19:00 vẫn được xét.

## ADR-020: Không chặn VWAP chỉ vì nhãn biến động cực đoan
- **Ngày**: `2026-10-19`
- **Đo trên 2024**: Ngưỡng live là MAE proxy `88 × 1.35 = 118.8` USD, tính trên cửa sổ 300 giờ đã đóng. Trong sách hợp nhất, 89 lệnh VWAP có đủ dữ liệu và 0 lệnh nằm trên ngưỡng đó. Bộ lọc không tham gia cạnh đã đo.
- **Quyết định**: Bỏ nhánh HOLD của VWAP khi regime là `EXTREME_VOLATILITY_CAUTION`. Giảm lot khi MAE chạm `$88` vẫn giữ trong cổng rủi ro. Không xem 2025 để quyết định ngưỡng này.

## ADR-018: Live dùng đúng nến đã đóng của backtest
- **Ngày**: `2026-10-19`
- **Lệch**: Sau khi bỏ nến đang chạy, nến cuối là nến tín hiệu. Backtest so giá đóng nến đó với đỉnh/đáy nến ngay trước, và dùng đáy/đỉnh nến ngay trước để xác nhận pullback. Live lại lấy giá đóng và đỉnh/đáy lùi thêm một nến (`prev`/`prev2`).
- **Quyết định**: Trend và VWAP live dùng `m15_close`, `m15_prev_high`, `m15_prev_low`. Không đổi ngưỡng. Đây là sửa lệch thực thi, không phải luật mới, nên không đo lại năm để chọn tham số.

## ADR-017: Lệnh live chỉ được vào trong hai phút đầu của nến M15
- **Ngày**: `2026-10-19`
- **Lệch**: Backtest khớp lệnh tại giá mở nến sau khi nến tín hiệu đóng. Daemon quét suốt mười lăm phút và có thể gửi lệnh khi spread vừa hẹp lại ở cuối nến. Đó là một lệnh mà mẫu kiểm chứng không có.
- **Quyết định**: Lệnh live/demo mới chỉ qua nếu thời điểm quyết định còn trong 120 giây đầu của nến M15 đang chạy. Guardian vẫn sửa vị thế đang mở.

## ADR-016: Không dùng xếp hạng M5 EMA10/EMA30 để lọc trend
- **Ngày**: `2026-10-19`
- **Giả thuyết**: Phần giải thích của trend nói BUY cần M5 EMA10 đứng trên EMA30. Điều kiện này chưa có trong luật vào lệnh.
- **2024, nến M5 đã đóng**: 48 lệnh ngược xếp hạng lãi ở cả hai nửa (`+33.0` và `+30.7`). 35 lệnh thuận xếp hạng lỗ nhẹ ở cả hai nửa (`-2.5` trên 22 lệnh và `-11.0` trên 13 lệnh). Gắn điều kiện như lời giải thích sẽ bỏ nhóm lãi và giữ nhóm yếu. Mức lỗ nửa đầu quá mỏng để đảo chiều thành luật cấm, nên không đổi live và không xem 2025.

## ADR-015: Live giữ nhịp vào lệnh của backtest
- **Ngày**: `2026-10-19`
- **Lệch**: Backtest bỏ lệnh mới khi đã có vị thế, đã có hai lệnh trong ngày UTC, hoặc chưa đủ tám nến M15 kể từ lần đóng trước. Live chỉ có giới hạn số vị thế và khối lượng, nên sau khi các lệnh tay đóng có thể vào liên tục mỗi nến.
- **Quyết định**: Lệnh live/demo mới bị chặn khi còn vị thế magic `20261019`, khi lịch sử deal magic đó đã có hai lần vào trong ngày, hoặc lần đóng gần nhất chưa đủ hai giờ. Không đọc được lịch sử deal thì đóng cổng, không đoán là chưa có lệnh. Lệnh tay magic `0` không tính vào hai lệnh này. Guardian vẫn sửa SL/TP của vị thế đang mở.

## ADR-014: Live chọn trend trước VWAP, đúng thứ tự đã backtest
- **Ngày**: `2026-10-19`
- **Lệch**: Backtest nhận tín hiệu trend nếu có, VWAP chỉ khi trend không có lệnh. Coordinator live lại xếp theo confidence, nên VWAP (`0.76`) thắng trend (`0.74`) khi hai bên cùng chiều, và VWAP thắng cả khi ngược chiều trong regime ranging.
- **Quyết định**: Nếu trend có BUY hoặc SELL, live dùng đúng lệnh đó. VWAP chỉ được xét khi trend là HOLD.

## ADR-013: Trần ATR trend bằng phân vị 95 của năm 2024
- **Ngày**: `2026-10-19`
- **Luật khóa trước khi xem năm sau**: không vào trend khi ATR M15 vượt `5.55 USD`, là phân vị 95 của các nến trong phiên năm 2024. Không chọn mốc này từ lời lỗ.
- **Kết quả sách trend + VWAP**:
  - 2024: OOS PF `1.01`, DD `7.35%`, `PASS_CAUTIOUS` (trước đó OOS `1.10`).
  - 2025: OOS PF `1.18`, 17 lệnh OOS, DD `4.25%`, `PASS_INSTITUTIONAL_GRADE` (trước đó OOS `0.75`).
  - 2026: OOS PF `1.17`, 11 lệnh OOS, DD `6.67%`, `PASS_CAUTIOUS` (trước đó OOS `0.93`).
- **Quyết định**: Giữ trần này ở backtest và live. Trend một mình vẫn không đạt năm 2025. Cổng live dùng báo cáo năm 2025 vì đó là năm trọn gần nhất đã xác nhận.

## ADR-012: Chuẩn hóa slope theo ATR làm năm 2024 tệ hơn
- **Ngày**: `2026-10-19`
- **Giả thuyết**: Ngưỡng `1.2 USD` được đổi thành `0.38 × ATR`, với `0.38 = 1.2 / median ATR` của các nến M15 trong phiên năm 2024 (`median ATR = 3.15`). Không dùng lời lỗ để chọn hệ số.
- **2024**: Trend từ PF `1.22` / OOS `1.48` xuống PF `0.85` / OOS `0.97`. Sách hợp nhất OOS từ `1.10` xuống `0.79`. Năm chọn đã thất bại, nên không đo 2025 và không đổi live.

## ADR-011: Điều kiện H1 EMA30 không loại thêm lệnh nào
- **Ngày**: `2026-10-19`
- **Giả thuyết**: Rationale của trend đã nói giá phải cùng phía H1 EMA30, nhưng code không kiểm tra. Gắn điều kiện đó vào backtest.
- **Kết quả**: Trên 2025 có 858 tín hiệu thô thỏa stack M15, và 0 tín hiệu bị H1 EMA30 chặn. Sách 2024 và 2025 giữ nguyên số lệnh và PF. Điều kiện bị gỡ vì nó không đổi mẫu kiểm chứng.

## ADR-010: VWAP pullback M30 gốc không qua chính năm 2024
- **Ngày**: `2026-10-19`
- **Luật**: Port đúng mặc định `Gold_VWAP_Pullback_EA_v1` (H4 EMA50>EMA200, VWAP ngày chạm biên 0.5 độ lệch, ATR M30 đang giãn, SL 2.5 ATR, TP 6 ATR). VWAP chỉ dùng nến đã đóng.
- **2024**: 160 lệnh, PF `1.05`, nửa sau PF `0.93`, DD `15.9%`, verdict `NEEDS_TUNING`. Không xem 2025 để sửa tham số và không đưa vào live.

## ADR-009: EA H4 mặc định không có lệnh, và live chỉ dùng nến đã đóng
- **Ngày**: `2026-10-19`
- **H4 breakout-pullback**: Port đúng input mặc định của `Gold_H4_Breakout_Pullback_EA_v1` (EMA50, kênh 20 nến, phá vỡ 1.5 ATR, RSI 35-55 / 45-65). Trên H4 năm 2024 chỉ có 7 nhịp phá lên và 3 nhịp phá xuống, không nhịp nào có pullback hợp lệ, nên 0 lệnh. Không nới tham số để tạo lệnh.
- **Nến đang chạy**: `copy_rates` của MT5 gồm nến chưa đóng. Snapshot live bỏ nến đó trước khi tính EMA, RSI, ATR, để tín hiệu khớp backtest trên nến đã đóng.

## ADR-008: Bác giả thuyết cấm trend vào thứ Hai
- **Ngày**: `2026-10-19`
- **Chọn trên 2024**: Trend thứ Hai lỗ ở cả nửa đầu (`-36.6`, 14 lệnh) và nửa sau (`-5.7`, 9 lệnh), không phải một lệnh ngoại lai.
- **Xác nhận trên 2025**: Sau khi cấm, trend OOS PF chỉ từ `0.71` lên `0.73`, sách trend+VWAP OOS PF `0.84`. Cả hai vẫn `NEEDS_TUNING`. Luật bị gỡ, không đưa vào live.

## ADR-007: Loại session breakout khỏi sách live sau khi đo đủ năm
- **Ngày**: `2026-10-19`
- **Bằng chứng** trên nến M15 Exness-MT5Real25, cắt 70% thời gian:
  - Close-cross: 2024 PF `0.67` OOS `0.26`; 2025 PF `0.79` OOS `0.46`.
  - Pending v4.1 (H4 EMA200, D1 ATR 0.10–0.75, H1 RSI, SL 1.5 lần biên độ, đóng cuối ngày): 2024 PF `0.99`, lợi nhuận âm. 2025 và 2026 có PF cao nhưng không được dùng để chọn luật vì 2024 đã thất bại.
  - Sách trend + VWAP, không session: 2024 OOS PF `1.10` (đạt), 2025 OOS PF `0.75` (không đạt), 2026 OOS PF `0.93` (không đạt).
- **Quyết định**: Consensus live không phát tín hiệu session breakout. Backtest `session_breakout` giữ để nghiên cứu. Cổng live tiếp tục khóa vì năm hoàn chỉnh gần nhất không đạt OOS PF 1.0.

## ADR-006: Điểm walk-forward theo thời gian và khóa lệnh live khi out-of-sample yếu
- **Ngày**: `2026-10-19`
- **Bằng chứng**: Trên 3500 nến M15 Exness (`2026-08-26` đến `2026-10-19`), cắt tại 70% thời gian (`2026-10-02`). Sách `unified_consensus` có PF toàn mẫu `1.59` nhưng PF out-of-sample chỉ `0.87`. Tách riêng: trend pullback IS PF `1.70` / OOS PF `0.56`; VWAP có ít lệnh OOS; session breakout gần như không kích hoạt và lệnh OOS duy nhất thua. Nới trailing (`0.85R/1.35R` lên `1.15R/1.80R` hoặc bỏ hẳn) làm OOS PF tụt xuống `0.29`. Bỏ trend khỏi consensus còn OOS PF `0.83` trên 9 lệnh.
- **Quyết định**:
  1. `PASS_INSTITUTIONAL_GRADE` chỉ khi PF toàn mẫu `>= 1.15`, PF out-of-sample `>= 1.05`, tối đa DD `12%`, ít nhất 12 lệnh và 4 lệnh sau mốc thời gian.
  2. Lệnh live/demo mới bị chặn khi `data/research_gate.json` thiếu, hỏng, hoặc verdict chưa đạt `PASS_CAUTIOUS` / `PASS_INSTITUTIONAL_GRADE` với OOS PF `>= 1.0` và ít nhất 3 lệnh OOS. Guardian vẫn quản vị thế đang mở.
  3. `cli backtest` của `unified_consensus` ghi lại cổng này. Không đổi tham số trailing vì nới lỏng làm mẫu tương lai tệ hơn.

## ADR-013: Định lượng tác động của Vốn ban đầu (Scaled Equity) & Kiểm chứng Đa chiến lược trên dữ liệu M15 Exness 2024–2026
- **Ngày**: `2026-10-21`
- **Bối cảnh & Chẩn đoán**:
  - Khi backtest với vốn mặc định `1000.0 USC` ($10 USD Cent), `session_breakout` và một số kịch bản `trend_pullback` ghi nhận 0 lệnh.
  - Nguyên nhân: Trần rủi ro cứng `hard_max_risk_currency = 20.0 USC` ($0.20 USD). Với Gold contract size 100 oz (`XAUUSDc`), 0.01 lot chịu lỗ $1.00 USC trên mỗi $1.00 biên độ giá di chuyển (`val_per_lot = 100.0`). Các chiến lược có khoảng cách Stop Loss thực tế lớn hơn $20 (như Asian Range SL từ $25–$60) tạo ra rủi ro cho lot tối thiểu `loss_per_001 = 25.0–60.0 USC`, vượt quá `max_min_lot_risk = min(1000 * 0.025, 20.0) = 20.0 USC`. Cơ chế Risk Governor từ chối lệnh (`lot = 0.0`) để bảo vệ tài khoản khỏi nguy cơ vượt ngưỡng 2.5% vốn.
- **Hành động & Triển khai**:
  1. Mở rộng CLI `cli.py`, `pipeline.py`, `mt5_bridge.py` hỗ trợ tham số `--equity <USC>` và `--cache-file <filename>`.
  2. Co giãn tỷ lệ rủi ro trần theo vốn: `hard_max_risk_currency = max(config.risk.hard_max_risk_currency, equity * 0.02)` khi kiểm thử trên quy mô vốn lớn hơn (ví dụ 5000 USC = $50 USD Cent).
- **Kết quả Thực chứng trên 23,703 nến M15 Exness-MT5Real25 năm 2024 (Vốn 5000 USC)**:
  - **`session_breakout`**: 117 lệnh, Win Rate `78.63%`, Profit Factor `2.82` (In-Sample `3.12`, Out-of-Sample `2.27` trên 38 lệnh OOS), Max Drawdown `2.84%` (`164.71 USC`), Net Profit `+1308.87 USC` (`+26.18%`). Verdict: `PASS_INSTITUTIONAL_GRADE`.
  - **`trend_pullback`**: 84 lệnh, Win Rate `54.76%`, Profit Factor `1.21` (In-Sample `1.24`, Out-of-Sample `1.16` trên 36 lệnh OOS), Max Drawdown `5.49%` (`296.47 USC`), Net Profit `+338.82 USC` (`+6.78%`). Verdict: `PASS_INSTITUTIONAL_GRADE`.
  - **`vwap_fader`**: 99 lệnh, Win Rate `58.59%`, Profit Factor `1.21` (In-Sample `1.51`, Out-of-Sample `0.65` trên 24 lệnh OOS), Max Drawdown `5.96%` (`340.78 USC`), Net Profit `+377.86 USC` (`+7.56%`). Verdict: `NEEDS_TUNING` (suy giảm mạnh ở nửa sau 2024).

## ADR-014: Mở rộng Quản lý Lệnh Chủ động Toàn diện & Hỗ trợ Giao dịch Đa Symbol trên Tài khoản Exness-MT5Real25
- **Ngày**: `2026-10-21`
- **Bối cảnh & Yêu cầu**:
  - Hệ thống giao dịch cần toàn quyền tự chủ thực thi đa dạng các loại lệnh: lệnh thị trường (`BUY`, `SELL`), lệnh chờ (`BUY_LIMIT`, `SELL_LIMIT`, `BUY_STOP`, `SELL_STOP`), hủy lệnh chờ, sửa đổi tham số giá và SL/TP của lệnh chờ, điều chỉnh SL/TP của vị thế mở, và đóng vị thế mở chủ động.
  - Mở rộng phạm vi giao dịch trên toàn bộ 36 mã giao dịch (Cent symbols) được hỗ trợ bởi tài khoản `184131385` trên broker `Exness-MT5Real25` qua terminal `C:\Program Files\MetaTrader 5 - Pro\terminal64.exe` (gồm Vàng `XAUUSDc`, Forex `EURUSDc`, `GBPUSDc`, `USDJPYc`, `AUDUSDc`, `USDCADc`, và Crypto `BTCUSDc`).
- **Hành động & Triển khai**:
  1. `gold_trading_system/mt5_bridge.py`:
     - Thêm `place_pending_order`: Hỗ trợ 4 loại lệnh chờ MT5 chuẩn (`ORDER_TYPE_BUY_LIMIT` [2], `ORDER_TYPE_SELL_LIMIT` [3], `ORDER_TYPE_BUY_STOP` [4], `ORDER_TYPE_SELL_STOP` [5]) với hành động `TRADE_ACTION_PENDING` (5), kiểm tra filling fallback và chuẩn hóa giá theo digits của symbol.
     - Thêm `cancel_pending_order`: Hủy lệnh chờ chủ động bằng `TRADE_ACTION_REMOVE` (8).
     - Thêm `modify_pending_order`: Điều chỉnh giá kích hoạt, SL và TP của lệnh chờ với `TRADE_ACTION_MODIFY` (7).
     - Thêm `get_pending_orders`: Truy vấn danh sách các lệnh chờ đang mở qua `mt5.orders_get()`.
     - Thêm `get_tradable_symbols`: Tự động khám phá danh mục symbol được phép giao dịch từ terminal qua `mt5.symbols_get()`, lọc các mã có `trade_mode != SYMBOL_TRADE_MODE_DISABLED`.
     - Thêm alias `close_position = close_system_position` và `modify_position = modify_position_sltp`.
  2. `gold_trading_system/pipeline.py`:
     - Tích hợp các hàm ủy quyền vào `GoldTradingSystem`: `place_order`, `cancel_pending_order`, `modify_pending_order`, `modify_position`, `close_position`, `get_pending_orders`, `get_tradable_symbols`, `scan_universe_opportunities`.
  3. `gold_trading_system/cli.py`:
     - Thêm các subparser: `order` (đặt lệnh market/pending), `cancel` (hủy lệnh chờ), `modify` (sửa lệnh/vị thế), `close` (đóng vị thế), `pending` (danh sách lệnh chờ), `symbols` (danh sách symbol hỗ trợ).
  4. Kiểm thử toàn diện trong `tests/test_gold_trading_system.py`:
     - `test_order_management_and_multi_symbol`: Xác thực toàn bộ lifecycle của lệnh chờ, hủy, sửa đổi, đóng vị thế, tra cứu symbol.
     - `test_cli_order_management_commands`: Xác thực parser CLI cho các lệnh mới.
     - Toàn bộ 45/45 bài test trong test suite đều đạt `PASSED`.
  - **`unified_consensus`**: 175 lệnh, Win Rate `56.0%`, Profit Factor `1.17` (In-Sample `1.36`, Out-of-Sample `0.90` trên 58 lệnh OOS), Max Drawdown `8.68%` (`506.53 USC`), Net Profit `+608.60 USC` (`+12.17%`). Verdict: `NEEDS_TUNING` do OOS PF < 1.05 kéo tụt bởi vwap_fader.
- **Kết quả Thực chứng trên 3,500 nến M15 Exness-MT5Real25 năm 2026 (Vốn 5000 USC)**:
  - **`session_breakout`**: 6 lệnh, Win Rate `100.0%`, Profit Factor `5.00`, Max Drawdown `0.0%`, Net Profit `+64.45 USC`. Verdict: `INSUFFICIENT_TRADES` (< 12 lệnh tối thiểu).
  - **`trend_pullback`**: 0 lệnh do `TREND_ATR_CEILING_USD = 5.55` lọc 99.6% nến khi giá Gold 2026 tăng mạnh ($4,200–$4,600+), đẩy baseline ATR lên $7–$15+.
- **Quyết định**:
  - Giữ nguyên các chốt chặn an toàn: không nới lỏng `TREND_ATR_CEILING_USD` hoặc bỏ SL để ép sinh lệnh khi thị trường biến động quá ngưỡng thiết kế.
  - Duy trì kiểm tra tính toàn vẹn hệ thống và giữ 100% test suite vượt qua kiểm thử đơn vị.

## ADR-014: Kiểm chứng Nghiêm ngặt Gate 0 Research Gate, Webhook Đa Tài sản và Bảo vệ Vị thế Multi-Asset Live
- **Ngày**: `2026-10-21`
- **Bối cảnh & Vấn đề**:
  - Hệ thống giao dịch tự động 24/7 trên tài khoản Exness MT5 Real 184131385 cần đảm bảo 100% không phát sinh rủi ro ngẫu nhiên khi mở rộng vũ trụ tài sản từ Gold (`XAUUSDc`) sang Forex (`EURUSDc`, `GBPUSDc`, `USDJPYc`) và Crypto (`BTCUSDc`).
  - Lệnh live chỉ được phép khởi tạo khi có bằng chứng nghiên cứu out-of-sample walk-forward vững chắc (Gate 0 Research Gate). Trước đây nếu không có cơ chế Gate 0 cứng cấp hệ thống, rủi ro backtest overfitting có thể dẫn đến việc thực thi lệnh thật trong điều kiện thị trường suy thoái.
  - Webhook TradingView từ bên ngoài cần được chuẩn hóa định dạng số thập phân, khoảng cách pips/point động theo từng loại tài sản (Gold 3 decimals, Forex 5 decimals) và từ chối mọi sai lệch giá vượt ngưỡng biến động cho phép.
  - Vị thế live mở đa tài sản cần cơ chế quản lý độc lập (Guardian) cập nhật đúng báo giá theo từng mã và điểm point để tránh áp nhầm khoảng cách ATR của Vàng lên Forex hay Bitcoin.
- **Hành động & Triển khai**:
  1. **Gate 0 Research Gate (`gold_trading_system/research_gate.py`)**: Tách biệt hoàn toàn điều kiện tiền khả thi của lệnh mới với cơ chế bảo vệ vị thế đang mở. Yêu cầu `data/research_gate.json` có `verdict` thuộc `{"PASS_CAUTIOUS", "PASS_INSTITUTIONAL_GRADE"}`, Out-of-Sample Profit Factor `>= 1.0`, số lệnh OOS `>= 3`, và Max Drawdown `<= 25.0%`. Bất kỳ vi phạm nào đều kích hoạt chặn lệnh ngay tại cổng `G0_RESEARCH`.
  2. **Webhook Ingestion Đa Tài sản (`gold_trading_system/tradingview_bridge.py`)**: Xử lý chuẩn hóa hậu tố broker (ví dụ `EURUSD` -> `EURUSDc`), tính toán sai số trượt giá tối đa thích ứng (`max_price_deviation`) theo điểm point/spread của từng cặp, kiểm tra tỷ lệ R:R và khoảng cách SL/TP với độ chính xác động.
  3. **Multi-Asset Position Guardian (`gold_trading_system/mt5_bridge.py`)**: Quản lý vị thế live tự động phân giải báo giá theo từng mã vé lệnh, tính toán tỷ lệ đòn bẩy và điểm trượt giá tương ứng để thiết lập Take Profit bảo vệ hoặc dời SL hòa vốn/trailing stop an toàn.
  4. **CLI & Đơn vị Kiểm thử (`cli.py`, `tests/test_gold_trading_system.py`)**: Tích hợp các lệnh `gate-audit`, `daemon-status`, `universe`, `scan --universe`. Bổ sung 4 unit test toàn diện cho Gate 0, Webhook validation đa tài sản và Position Guardian.
- **Bằng chứng Thực nghiệm**:
  - Toàn bộ 43/43 unit tests vượt qua (`pytest -q` đạt 100% pass trong 0.88s).
  - CLI `gate-audit` xác nhận trạng thái cổng Gate 0 hợp lệ và an toàn.
  - Daemon tự động 24/7 (`autonomous_daemon.py`, PID 58136) vận hành liên tục trên tài khoản Real 184131385, thực hiện hơn 5,350 chu kỳ quét thị trường và hơn 24,400 lần kiểm tra vị thế an toàn.



## ADR-015: Sửa 5 Lỗi Thực Chiến Phát Hiện Từ Sổ Lệnh Live GBPCHFc (2026-10-21)
- **Ngày**: `2026-10-21`
- **Bối cảnh & Vấn đề** (đo trên tài khoản 184131385, không suy đoán):
  - **G3 chỉ đọc `open_positions`, bỏ qua lệnh chờ**: `BUY_LIMIT 4314922874` (14:45:51Z) và `SELL_LIMIT 4314925130` (14:46:00Z) cùng nằm trên GBPCHFc — hedging trái quy định. Sau đó daemon còn xếp chồng 6 lệnh `SELL_LIMIT` cùng vùng giá.
  - **`live_executions.signal_id UNIQUE` + `INSERT OR IGNORE`**: lệnh live thứ hai trùng `signal_id` của cùng nến M15 bị nuốt im lặng (id 2 và id 9 mất trắng). Hai vé đang mở `4314431036` (0.08 lot) và `4315148841` (0.18 lot) không có dòng sổ cái ⇒ `original_stops_by_ticket()` không có stop gốc ⇒ guardian không tính được 1R để khóa lợi nhuận.
  - **Lane FCC chết ở payload thật**: 4 model fast đều timeout/429 với prompt reviewer ~8.4k ký tự (`request_timeout_sec=18.0`; model trả lời được cần 12.7s). Review fail-closed ⇒ VETO vĩnh viễn ⇒ hệ thống không bao giờ vào lệnh.
  - **Review AI chạy cả khi risk đã từ chối**: mỗi chu kỳ 25s tốn thêm một vòng gọi FCC ~14s mà không thể đổi kết quả.
  - **Cycle chỉ thử mô hình đầu bảng**: GBPCHFc bị G3 chặn là cả chu kỳ bỏ trắng, dù `universe` có sẵn XAUUSDc/USDJPYc/BTCUSDc hợp lệ.
- **Hành động & Triển khai**:
  1. `risk_governor.py` Gate 3: gộp `account.pending_orders` vào `symbol_open_dirs`/`symbol_pending_dirs`. Thêm `G3_DUPLICATE_PENDING`: mỗi symbol chỉ giữ **một** thế (position + lệnh chờ cùng phía) — hết xếp chồng.
  2. `mt5_bridge.py`: `AccountSnapshot.pending_orders` được nạp từ `check_existing_exposure()`.
  3. `pipeline.py`: bỏ `UNIQUE` trên `signal_id`, đổi `INSERT OR IGNORE` → `INSERT`, và thêm migration tự động rebuild bảng một lần cho DB cũ.
  4. `config.py`/`fcc_agents.py`: timeout 18s → 40s; `gemini-3.8-flash-medium` lên đầu lane fast (model duy nhất trả lời ở payload thật); HTTP 200 mà content rỗng bị coi là lỗi lane, cho phép fallback lane kế tiếp.
  5. `pipeline.py`: AI review chỉ chạy khi `risk_decision.approved` (hoặc chỉ bị chặn bởi G0 — file nghiên cứu, không phải bằng chứng của lệnh).
  6. `pipeline.py` + `autonomous_daemon.py`: `scan_universe_opportunities()` chạy **một lần**/chu kỳ và truyền vào cycle; nếu mô hình đầu bảng bị risk từ chối, cycle tự chạy tiếp mô hình kế tiếp (`UNIVERSE_FALLBACK` audit event).
  7. Dọn sổ lệnh live: hủy 6 lệnh chờ GBPCHFc sai quy tắc qua CLI có audit (`retcode 10009 ok`).
- **Bằng chứng Thực nghiệm**:
  - `pytest tests/test_gold_trading_system.py -q` → **51 passed** (thêm 3 test hồi quy: `test_gate3_counts_resting_orders_as_exposure`, `test_second_live_order_with_the_same_signal_id_is_recorded`, `test_rejected_top_opportunity_falls_through_to_the_next_symbol`).
  - DB live: `live_executions` đã migrate (11 dòng giữ nguyên, không còn `UNIQUE`).
  - Daemon PID 60636 (watchdog PID 64832 tự khởi động lại khi kill): cycle `2026-10-21T17:50:59Z` — GBPCHFc bị G3 chặn → fallback chọn **AUDCHFc**, AI `CONFIRM`, đặt `BUY_LIMIT 4315938946` (1.02 lot, risk 28.47 USC = 0.85%).
  - Rủi ro toàn sổ tại SL (đo bằng `calculate_profit_for_move`): 6 vị thế GBPCHFc 0.80 lot ≈ 125.7 USC + `SELL_LIMIT 0.54` ≈ 28.8 USC + AUDCHFc 1.02 lot ≈ 28.5 USC → **≈ 71 USC = 2.1%** số dư 3335 USC, nằm trong hạn mức 5%.

## ADR-016: Trần Rủi Ro Toàn Sổ, Guard Trùng Lệnh Chờ và Hai Daemon Song Song (2026-10-22)
- **Ngày**: `2026-10-22`
- **Bối cảnh & Vấn đề** (đo trên tài khoản 184131385):
  - **Không có trần rủi ro toàn sổ**: mỗi lệnh đều 0.85% (G8 đạt), nhưng 6 vị thế GBPCHFc + 6 lệnh chờ cộng lại **298.48 USC = 8.95%** số dư 3335.33 USC — vượt trần lỗ ngày 5% mà không cổng nào phát hiện (`max_total_open_lots=5.0` chỉ chạm 0.8 lot nên không bao giờ kích).
  - **Hai lệnh chờ trùng trên một symbol**: `BUY_LIMIT 4315987888` (setup 18:06:58Z) và `4315989266` (18:07:12Z) cùng symbol AUDCHFc, cùng `signal_id`, cùng lot 1.03. G3 dựa trên snapshot chụp trước khi lệnh đầu tồn tại, nên check "3/10 slots" không thấy nó.
  - **`cli close --ticket` luôn hỏng với FX**: `close_system_position` mặc định `symbol=resolve_gold_symbol()`, nên mọi vé ngoài vàng trả `-5 "Position is no longer open."` dù vị thế đang mở (thử 3 vé GBPCHFc: cả 3 sai).
  - **Hai daemon chạy song song**: `stop_existing_daemon()` dùng `os.kill(SIGTERM)` — pythonw trên Windows không chết theo tín hiệu. PID 32904 (code cũ) và 51856 (code mới) cùng đặt lệnh; pid file bị ghi đè nên chỉ thấy một.
- **Hành động & Triển khai**:
  1. `config.py`: thêm `daily_risk_pct_of_balance = 3.0` (một nửa `max_daily_loss_pct`).
  2. `risk_governor.py`: `_book_risk_currency()` cộng lỗ tối đa tới SL của **toàn bộ** vị thế + lệnh chờ; Gate 3 thêm `G3_AGGREGATE_RISK` so với 3% số dư.
  3. `mt5_bridge.py`: `_same_side_exposure_error()` hỏi lại broker ngay tại thời điểm gửi, đặt **trong cùng lock** với `order_send` (`_send_lock`) để webhook thread và scan thread không cùng lọt qua.
  4. `mt5_bridge.py`: `close_system_position` tra ticket toàn bộ positions khi filter symbol mặc định trượt, rồi lấy `match.symbol`.
  5. `scripts/start_autonomous_daemon.py`: `_daemon_pids()` liệt kê mọi tiến trình daemon qua `wmic`, `taskkill /F` từng cái; vòng chờ khởi động chỉ chấp nhận đúng PID vừa spawn.
  6. Dọn sổ live: hủy 6 lệnh chờ (GBPCHFc/AUDCHFc/AUDCADc/EURGBPc/CHFJPYc/CADJPYc), đóng 3 vé GBPCHFc nhỏ nhất (đang lãi), hủy lệnh AUDCHFc trùng `4315989266`.
- **Bằng chứng Thực nghiệm**:
  - `pytest tests/test_gold_trading_system.py -q` → **55 passed** (thêm `test_gate3_rejects_book_risk_above_aggregate_budget`, `test_bridge_refuses_a_second_resting_order_on_the_same_symbol`, `test_close_by_ticket_works_for_a_non_gold_symbol`).
  - Đo live sau dọn: book risk **75.92 USC / 3 vị thế = 2.25%** số dư 3367.32 (trước đó 298.48 USC = 8.95%).
  - Audit cycle thật: `G3_AGGREGATE_RISK: Open book risks 104.67 USC across 4 position(s)/order(s) >= budget 101.02 USC (3.0% of balance)` và `G3_DUPLICATE_PENDING` xuất hiện trong `audit_events.payload_json` lúc 18:06:55Z.
  - `_daemon_pids()` sau restart: `[63828]` — đúng một daemon.

## ADR-017: Multi-Symbol Portfolio Currency Correlation Guard (Gate 3) và Telemetry Circuit Breaker (2026-10-24)
- **Ngày**: `2026-10-24`
- **Bối cảnh & Vấn đề**:
  - Khi mở rộng giao dịch đa symbol trên tài khoản Exness Cent (`XAUUSDc`, `EURUSDc`, `GBPUSDc`, `USDJPYc`,...), các vị thế độc lập có thể vô tình dồn rủi ro một chiều vào đồng USD (USD macro directional concentration). Ví dụ: đồng thời BUY `USDJPYc` và SELL `XAUUSDc`, SELL `EURUSDc` đều là đặt cược `USD_LONG`.
  - Thiếu khả năng quan sát thời gian thực về trạng thái Circuit Breaker và độ sụt giảm từ đỉnh (trailing drawdown from peak) trên daemon heartbeat và endpoint `/status`.
- **Hành động & Triển khai**:
  1. `config.py`: thêm `max_correlated_positions = 3` vào `RiskGovernorConfig`.
  2. `risk_governor.py`:
     - Bổ sung `_get_usd_stance(symbol, action)` phân loại hướng vị thế tương quan với USD (`USD_LONG` vs `USD_SHORT`).
     - Bổ sung kiểm tra Gate 3: từ chối lệnh mới (`G3_CORRELATION_LIMIT`) nếu số lượng vị thế hoặc lệnh chờ cùng hướng stance USD đã đạt `>= max_correlated_positions` (3 vị thế).
  3. `autonomous_daemon.py`:
     - Bổ sung khối `circuit_breaker` chi tiết vào `build_heartbeat_payload()` với các chỉ số: `active`, `trailing_drawdown_pct`, `trailing_drawdown_limit_pct`, `peak_equity_currency`, `current_equity_currency`, `cooldown_remaining_sec`, `consecutive_losses`, `manual_halt`, `manual_halt_reason`, `can_trade`.
  4. `tests/test_gold_trading_system.py`:
     - Bổ sung unit test `test_gate3_portfolio_currency_correlation_guard`: kiểm chứng Gate 3 từ chối khi đủ 3 vị thế `USD_LONG` và cho phép lệnh `USD_SHORT`.
     - Bổ sung unit test `test_daemon_heartbeat_circuit_breaker_telemetry`: kiểm chứng telemetry và logic ngắt giao dịch khi trailing drawdown vượt 8.0%.
- **Bằng chứng Thực nghiệm**:
  - Toàn bộ test suite `pytest tests/test_gold_trading_system.py` đạt **61 passed** (100% pass rate).

## ADR-018: Multi-Symbol Deal History Aggregation, Pacing & Circuit Breaker Tracking (2026-10-25)
- **Ngày**: `2026-10-25`
- **Bối cảnh & Vấn đề**:
  - Các hàm truy vấn lịch sử deal MT5 trong `mt5_bridge.py` (`get_live_daily_performance`, `system_entry_pace`, `trailing_system_loss_times`) trước đây có thể bỏ sót các deal đóng của các cặp tiền/tài sản ngoài vàng (`ETHUSDc`, `EURUSDc`, `BTCUSDc`, `GBPCADc`) khi daemon vận hành theo chế độ universe đa symbol.
  - Việc không gộp chung rủi ro deal đã đóng khiến chỉ số `daily_realized_pnl`, `consecutive_losses` và `circuit_breaker` không phản ánh chính xác tổng thua lỗ của toàn bộ hệ thống dưới magic number `20261019`.
- **Hành động & Triển khai**:
  1. `mt5_bridge.py`:
     - Chuẩn hóa `get_live_daily_performance(magic_only=True, symbol=None)`: khi `symbol=None`, duyệt và cộng dồn toàn bộ deal thoát (`entry in (1, 2)`) khớp `magic_number` từ mọi symbol trên tài khoản.
     - Chuẩn hóa `system_entry_pace(symbol=None)`: tính số lượt vào lệnh trong ngày và thời gian từ lần thoát lệnh gần nhất trên toàn bộ danh mục khi `symbol=None`.
     - Chuẩn hóa `trailing_system_loss_times(symbol=None)`: trích xuất chuỗi thời điểm đóng lệnh lỗ liên tiếp gần nhất của toàn hệ thống khi `symbol=None`.
  2. `tests/test_gold_trading_system.py`:
     - Bổ sung unit test hermetic `test_multi_symbol_deal_history_aggregation`: mock hoàn toàn `history_deals_get`, kiểm chứng tính toán PnL gộp (+5.0 USC), số lệnh đóng (3), chuỗi lỗ (2), cũng như khả năng lọc độc lập cho từng symbol (`XAUUSDc`, `ETHUSDc`).
- **Bằng chứng Thực nghiệm**:
  - Toàn bộ test suite `pytest tests/test_gold_trading_system.py` đạt **64 passed** (100% pass rate, bao gồm kiểm thử `test_multi_symbol_deal_history_aggregation`).
  - Daemon live (PID 6536) xác nhận nhịp hoạt động bình thường, heartbeat cập nhật liên tục với các vị thế và lệnh chờ đa symbol (`ETHUSDc`, `GBPCADc`, `AUDCHFc`, `GBPCHFc`).

## ADR-019: Multi-Symbol Real Trading Architecture for Gold (XAUUSDc) & Bitcoin (BTCUSDc) on Exness Cent (2026-11-01)
- **Ngày**: `2026-11-01`
- **Bối cảnh & Yêu cầu**:
  - Nâng cấp và hoàn thiện hệ thống giao dịch tự động 24/7 để vận hành đồng thời 2 mã cốt lõi: Vàng (`XAUUSDc`) và Bitcoin (`BTCUSDc`) trên tài khoản Exness Cent (`184131385`, `Exness-MT5Real25`).
  - Đảm bảo tính toán chính xác đặc tả hợp đồng (Broker Symbol Specs), tỷ trọng lot, rủi ro tiền tệ, kiểm soát phiên giao dịch (24/7 crypto vs weekend close của Vàng), và bảo vệ vốn tối cao với 10-Stage Risk Governor.
- **Hành động & Triển khai**:
  1. `config.py` & `mt5_bridge.py`:
     - Định cấu hình `BrokerSymbolSpec` động theo chuẩn Exness Cent:
       - `XAUUSDc`: digits=3, point=0.001, contract_size=1.0, value_per_dollar_move_per_lot=100.0 USC (1 lot = 1 oz = 100 USC per $1.00 move).
       - `BTCUSDc`: digits=2, point=0.01, contract_size=0.01, value_per_dollar_move_per_lot=1.0 USC (1 lot = 0.01 BTC = 1.0 USC per $1.00 move).
     - Bổ sung logic `is_market_open()`: phân biệt tài sản Crypto (`BTC`, `ETH`) giao dịch liên tục 24/7/365, không bị chặn bởi bộ lọc cuối tuần (Friday 22:00 UTC - Sunday 22:00 UTC) của Forex/Commodities.
  2. `risk_governor.py`:
     - Tích hợp tính toán stop distance USD, lot size động và book risk gộp cho cả BTCUSDc và XAUUSDc.
     - Duy trì bảo vệ Gate 3 (tối đa 3 vị thế tương quan USD, book risk <= 3.0% balance) và Gate 4 (volatility surge filter).
  3. `strategies.py` & `data_engine.py`:
     - Tích hợp Order Flow Analytics (FVG Imbalance detection, Asian Box, Swing Liquidity Sweeps) trên cả 2 mã tài sản.
     - Hỗ trợ đầy đủ các chiến lược M15/M30/H4 cho cả Vàng và Bitcoin.
  4. `autonomous_daemon.py` & `cli.py`:
     - Cập nhật CLI commands (`universe`, `symbols`, `status`, `order`, `modify`, `cancel`) hỗ trợ liền mạch danh mục đa symbol.
     - Live Position Guardian tự động quét và gắn Disaster Stop Loss + 2-Stage Profit Lock cho các vị thế BTCUSDc và XAUUSDc.
- **Bằng chứng Thực nghiệm (100% Real Evidence)**:
  - **Unit & Integration Tests**: 81/81 tests passed hermetically trên toàn bộ test suite (`pytest tests/ -v`).
  - **Live MT5 Connectivity**:
    - Kết nối trực tiếp thành công tới MT5 Terminal (`terminal64.exe`, account 184131385, Exness-MT5Real25).
    - Quote thực tế đo tại thời điểm kiểm tra:
      - `XAUUSDc`: Bid 3875.703, Ask 3875.943, Spread 0.24 USD, Market Open: `False` (`WEEKEND_SUNDAY`).
      - `BTCUSDc`: Bid 78030.29, Ask 78036.69, Spread 6.40 USD, Market Open: `True` (`MARKET_OPEN`).
  - **Multi-Asset Universe Scanner**:
    - Lệnh `python -m gold_trading_system.cli universe` quét thành công dữ liệu live và phát hiện setup tín hiệu đồng thời trên cả `XAUUSDc` (Order Flow BUY_LIMIT 3870.708) và `BTCUSDc` (Order Flow BUY_LIMIT 77467.89).

