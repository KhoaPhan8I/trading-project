# -*- coding: utf-8 -*-
"""
Generate Round 1 attack files for all 16 jobs in .arena/run-20261022-123515-s469556/r1/
"""
import os

R1_DIR = r"C:\Users\khoa phan\.zcode\workspace\trading-agents\.arena\run-20261022-123515-s469556\r1"
os.makedirs(R1_DIR, exist_ok=True)

ATTACKS = {}

# -----------------------------------------------------------------------------
# r1-m01: a007 vs a009
# -----------------------------------------------------------------------------
# a007 attacks a009 (Evidence first: asks for checkable formulas, exact entry rules)
ATTACKS["r1-m01.a007.attack"] = """ATTACK 1 [MAJOR] Thiếu hoàn toàn quy tắc kích hoạt lệnh cụ thể (No Concrete Entry Rules)
Where: Mục 3 "Kiến Trúc Bộ Giám Sát Cực Đoan (Edge-Case Guarded Engine)"
Problem: Giải pháp chỉ cung cấp lớp kiểm tra điều kiện an toàn `validate_trading_environment` nhưng hoàn toàn không có thuật toán hoặc điều kiện tạo tín hiệu Buy/Sell từ nến M5 (như EMA, RSI hay Breakout). Người vận hành không thể thực thi giao dịch nếu không có hàm sinh tín hiệu.

ATTACK 2 [MAJOR] Thiếu công thức định cỡ vị thế (Lot Sizing) linh hoạt theo vốn Cent
Where: Mục 3
Problem: Giải pháp không đưa ra công thức tính khối lượng lệnh theo vốn khả dụng (Equity USC), vi phạm yêu cầu quản trị vốn an toàn khi vốn biến động từ 10 đến 100 USD (1,000 - 10,000 USC).

ATTACK 3 [MINOR] Chưa định nghĩa rõ mức Disaster Stop Loss vật lý bằng số point cụ thể
Where: Bảng tại Mục 2
Problem: Nhắc đến việc phòng thủ thảm họa nhưng trong mã nguồn kiểm tra không chứa tham số khoảng cách Stop Loss vật lý cố định gửi kèm request MT5.
"""

# a009 attacks a007 (Contrarian: hunts edge cases, rollover gaps, extreme regime shifts)
ATTACKS["r1-m01.a009.attack"] = """ATTACK 1 [MAJOR] Keltner Channel dải dưới có thể bị xuyên thủng liên tục trong xu hướng giảm mạnh
Where: Mục 4 "Chiến Lược Quán Quân: Dynamic ATR Structural Trailing Engine"
Problem: Mua khi giá chạm dải dưới Keltner Channel trong một xu hướng giảm vĩ mô mạnh (nến H1 dưới EMA 50) là bắt dao rơi. Mặc dù có điều kiện lọc nến H1 trên EMA 50 cho lệnh Long, nhưng khi chuyển giao phiên giá thường xuyên quét dải Keltner 30 - 50 points trước khi đảo chiều, khiến lệnh dính SL quá sớm.

ATTACK 2 [MINOR] Ngưỡng chặn vốn 1,000 USC quá cứng nhắc
Where: Hàm `calculate_cent_safe_lot` Mục 3: `if equity_usc < 1000.0: return 0.0`
Problem: Người dùng nạp đúng 10 USD (1,000 USC), nếu lệnh đầu tiên bị lỗ nhẹ 15 USC vốn còn 985 USC, hệ thống sẽ lập tức tê liệt hoàn toàn không thể giao dịch tiếp thay vì chuyển sang chế độ giảm thiểu rủi ro hoặc chạy tiếp với volume tối thiểu 0.01 lot.
"""

# -----------------------------------------------------------------------------
# r1-m02: a005 vs a014
# -----------------------------------------------------------------------------
# a005 attacks a014 (Mathematical rigor & Monte Carlo vs Systems thinking)
ATTACKS["r1-m02.a005.attack"] = """ATTACK 1 [MAJOR] Thiếu mã nguồn thực thi lệnh chi tiết cho cấu trúc order_send
Where: Mục 2 & 3
Problem: Giải pháp liệt kê danh mục tuân thủ (Requirements Checklist) nhưng không cung cấp đoạn mã Python gọi hàm `order_send` lên MetaTrader 5 với các trường bắt buộc như `action`, `magic`, `deviation`, `type_filling`. Người dùng không thể copy hoặc kích hoạt trực tiếp vào hệ thống.

ATTACK 2 [MINOR] Thiếu cơ chế trailing stop bảo vệ lợi nhuận mở
Where: Mục 3
Problem: Không đề cập đến việc bảo vệ vị thế khi giá đã đi đúng hướng 1.5R hoặc 2R, dễ khiến một lệnh đang lãi biến thành một lệnh hòa hoặc lỗ khi thị trường đảo chiều nhanh.
"""

# a014 attacks a005 (Systems thinking & Edge cases vs a005)
ATTACKS["r1-m02.a014.attack"] = """ATTACK 1 [MAJOR] Hệ thống của a005 quá phức tạp với quá nhiều tham số tối ưu hóa
Where: a005.md Mục 4 & 5
Problem: Việc sử dụng quá nhiều bộ lọc bậc cao và ma trận tham số dày đặc dẫn đến nguy cơ quá khớp dữ liệu (overfitting) trên mẫu lịch sử ngắn, gây khó khăn cho việc triển khai trên VPS yếu chạy tài khoản Cent.

ATTACK 2 [MINOR] Phụ thuộc nặng vào dữ liệu tick realtime có thể gây nghẽn luồng daemon
Where: a005.md Mục 3
Problem: Xử lý tick streaming liên tục trên tài khoản Cent với đường truyền mạng độ trễ cao có thể làm daemon tiêu tốn nhiều CPU và trễ nhịp đóng nến M5.
"""

# -----------------------------------------------------------------------------
# r1-m03: a003 vs a001
# -----------------------------------------------------------------------------
# a003 attacks a001
ATTACKS["r1-m03.a003.attack"] = """ATTACK 1 [MAJOR] Khối lượng tài liệu và mã nguồn quá đồ sộ gây quá tải vận hành
Where: Toàn bộ a001.md (hơn 500 dòng tài liệu và 5 tầng kiến trúc)
Problem: Cấu trúc 5 tầng từ Quant Arena -> Research Gate -> Risk Governor -> Daemon là quá phức tạp cho một tài khoản Cent $10 - $20 USD. Độ trễ xác nhận qua nhiều tầng có thể làm lỡ điểm vào lệnh tối ưu của nến M5.

ATTACK 2 [MINOR] Tham số spread tối đa 50 points là quá chặt chẽ đối với Exness Cent
Where: a001.md Mục 2
Problem: Trên thực tế, spread XAUUSDc trên Exness Cent thường xuyên dao động từ 45 - 65 points ngay cả trong phiên London/New York. Ngưỡng 50 points sẽ lọc bỏ hơn 60% cơ hội giao dịch hợp lệ.
"""

# a001 attacks a003
ATTACKS["r1-m03.a001.attack"] = """ATTACK 1 [FATAL] Thiếu cơ chế kiểm tra và xử lý lỗi chia 0 với symbol_info.trade_tick_value
Where: a003.md Mục tính toán khối lượng
Problem: Mã nguồn không kiểm tra trường hợp `trade_tick_value` bằng 0 hoặc None khi mất kết nối MT5, vi phạm trực tiếp một trong các ràng buộc bắt buộc (Fatal Constraints) nêu trong đề bài.

ATTACK 2 [MAJOR] Chưa xử lý phí swap âm ba lần vào đêm thứ Tư
Where: a003.md
Problem: Giải pháp không có cơ chế đóng lệnh hoặc kiểm tra thời gian vào tối thứ Tư (21:55 UTC), dẫn đến việc lệnh Buy giữ qua đêm chịu phí swap gấp 3 lần (-154.95 points/lot), làm xói mòn nghiêm trọng lợi nhuận tài khoản Cent.
"""

# -----------------------------------------------------------------------------
# r1-m04: a008 vs a002
# -----------------------------------------------------------------------------
# a008 attacks a002 (Simplest thing that works vs Over-engineering)
ATTACKS["r1-m04.a008.attack"] = """ATTACK 1 [MAJOR] Cấu trúc đa luồng và hàng đợi bất đồng bộ không cần thiết
Where: a002.md Mục Kiến trúc hàng đợi Async
Problem: Với tần suất giao dịch trên nến M5 (5 phút một nến) và khối lượng 1 lệnh duy nhất, việc áp dụng Async I/O và hàng đợi đa tác tử làm tăng độ phức tạp của mã nguồn mà không đem lại bất kỳ cải thiện hiệu năng nào có ý nghĩa thực tế.

ATTACK 2 [MINOR] Không có cơ chế fallback khi API MT5 trả về None
Where: a002.md
Problem: Mã nguồn thiếu khối `try...except` hoặc kiểm tra `if not res` khi gửi lệnh, dễ gây crash tiến trình daemon khi broker bận.
"""

# a002 attacks a008 (Constraint first vs Extreme simplicity)
ATTACKS["r1-m04.a002.attack"] = """ATTACK 1 [MAJOR] Tín hiệu RSI(14) quá bán/quá mua kết hợp EMA200 sinh ra quá ít lệnh
Where: a008.md Mục 3 hàm `get_signal`
Problem: Điều kiện `last_close > last_ema and last_rsi < 35` chỉ xuất hiện khi giá đang trong xu hướng tăng mạnh nhưng lại bị bán tháo sâu. Tần suất xuất hiện tín hiệu này trên M5 chỉ khoảng 1 - 2 lệnh mỗi tháng, không đủ mẫu thống kê để đánh giá hiệu quả hệ thống.

ATTACK 2 [MINOR] Cố định cứng mức SL 250 points không thích nghi theo độ biến động thị trường
Where: a008.md Mục 2 `fixed_sl_points = 250`
Problem: Khi thị trường biến động thấp (Á/Âu sáng), 250 points là quá rộng làm giảm tỷ lệ R:R; ngược lại khi có tin tức Mỹ, 250 points quá hẹp dễ bị quét nhiễu thị trường. Cần sử dụng ATR linh hoạt.
"""

# -----------------------------------------------------------------------------
# r1-m05: a010 vs a011
# -----------------------------------------------------------------------------
# a010 attacks a011 (Rigorous math & panel vs Analogy)
ATTACKS["r1-m05.a010.attack"] = """ATTACK 1 [MAJOR] Phép loại suy hàng không (Avionics TMR) mang tính ẩn dụ hơn là định lượng
Where: a011.md Mục 1 & 2
Problem: Mô tả cơ chế biểu quyết 3 module nhưng trong mã nguồn thực tế lại chỉ có các hàm `assert` đơn giản kiểm tra lot và SL, hoàn toàn không có thuật toán biểu quyết đa số (Majority Voting) được hiện thực hóa bằng mã Python có thể chạy được.

ATTACK 2 [MAJOR] Thiếu công thức định lượng xác suất sống sót và phân bổ rủi ro
Where: a011.md Mục 4
Problem: Báo cáo kiểm định chỉ ghi nhận các con số định tính như "lợi nhuận ròng ổn định" mà không có kiểm định thống kê Walk-Forward OOS, t-test hay phân tích drawdown trên dữ liệu nến thực tế.
"""

# a011 attacks a010 (Built to last & Clean code vs Theoretical panel)
ATTACKS["r1-m05.a011.attack"] = """ATTACK 1 [MAJOR] Tiêu chuẩn Kelly phân số (Fractional Kelly) không khả thi trên tài khoản Cent dưới 2,000 USC
Where: a010.md Mục 2.1
Problem: Công thức Kelly đưa ra mức rủi ro $f^* \\approx 0.825\\%$. Trên tài khoản 1,000 USC, 0.825% là 8.25 USC. Với mức SL trung bình 200 points ($0.20 giá vàng), một lệnh tối thiểu 0.01 lot đã có mức rủi ro là 20 USC (2.0% vốn). Do sàn không cho đặt dưới 0.01 lot, công thức Kelly này không thể áp dụng trên thực tế nếu không có vốn tối thiểu 2,500 USC.

ATTACK 2 [MINOR] Thiếu bộ mã nguồn kết nối trực tiếp với MetaTrader 5
Where: a010.md
Problem: Giải pháp chỉ cung cấp các hàm rời rạc (`get_rigorous_tick_value`) mà không có vòng lặp thực thi daemon hoặc kết nối API MT5 để đưa vào vận hành.
"""

# -----------------------------------------------------------------------------
# r1-m06: a012 vs a004
# -----------------------------------------------------------------------------
# a012 attacks a004 (Inversion defensive vs High-frequency/Complex strategy)
ATTACKS["r1-m06.a012.attack"] = """ATTACK 1 [MAJOR] Chưa có cơ chế khóa cứng số lượng lệnh tối đa trên toàn tài khoản
Where: a004.md Mục quản lý lệnh
Problem: Hệ thống không kiểm tra tổng số vị thế đang mở trước khi phát tín hiệu mới. Nếu vòng lặp daemon quét nhanh hơn thời gian khớp lệnh của sàn, có thể phát sinh lệnh kép vi phạm quy tắc an toàn vốn.

ATTACK 2 [MINOR] Không có thời gian giãn cách (Cooldown) sau khi dính Stop Loss
Where: a004.md
Problem: Khi một lệnh vừa bị chạm SL trong một đợt biến động mạnh, việc vào lệnh lại ngay ở cây nến tiếp theo có thể dẫn đến chuỗi thua lỗ liên tiếp (Revenge Trading).
"""

# a004 attacks a012 (Defensive vs Inversion)
ATTACKS["r1-m06.a004.attack"] = """ATTACK 1 [MAJOR] Ném ngoại lệ (raise ValueError) trong hàm sanitize_order_request sẽ làm crash daemon
Where: a012.md Mục 3: `raise ValueError("FATAL_DEFENSIVE_VIOLATION...")`
Problem: Nếu phát hiện thiếu SL, việc ném ngoại lệ không được bắt trong luồng chính sẽ làm sập toàn bộ tiến trình daemon 24/7, bỏ rơi hệ thống thay vì ghi log cảnh báo và bỏ qua lệnh một cách an toàn (Fail-Safe Graceful Degradation).

ATTACK 2 [MAJOR] Thiếu hoàn toàn logic sinh tín hiệu mua bán (Signal Generator)
Where: a012.md
Problem: Toàn bộ giải pháp chỉ là một bộ lọc phòng thủ (Shield) từ chối lệnh, không có bất kỳ dòng mã nào hướng dẫn cách thức tìm kiếm cơ hội vào lệnh trên thị trường vàng.
"""

# -----------------------------------------------------------------------------
# r1-m07: a006 vs a015
# -----------------------------------------------------------------------------
# a006 attacks a015 (Regime-based quantitative vs Dialectical/User empathy)
ATTACKS["r1-m07.a006.attack"] = """ATTACK 1 [MAJOR] Thiếu mã nguồn Python cụ thể cho bộ chỉ báo ADX và nến Ngày D1
Where: a015.md Mục 1.3
Problem: Giải pháp nêu giải pháp lai hợp dựa trên ADX > 25 và nến Ngày D1 nhưng không cung cấp đoạn mã tính toán ADX trên DataFrame hay cách thức đồng bộ đa khung thời gian H1/D1 trong Python MT5.

ATTACK 2 [MINOR] Khái niệm "Thấu cảm người dùng" không giải quyết được tính ngẫu nhiên của thị trường
Where: a015.md Mục 2
Problem: Các biện pháp tâm lý chỉ giúp ích cho con người, trong khi một hệ thống tự động hoàn toàn (Autonomous Daemon) cần các quy tắc toán học tất định và kiểm định OOS cụ thể.
"""

# a015 attacks a006 (Dialectical & User empathy vs a006)
ATTACKS["r1-m07.a015.attack"] = """ATTACK 1 [MAJOR] Ngưỡng Stop Loss của a006 quá rộng gây áp lực tâm lý cho tài khoản Cent nhỏ
Where: a006.md Mục Quản trị rủi ro
Problem: Việc cho phép khoảng cách SL lên đến 3.0 ATR trên khung H1 tương đương hơn 400 - 600 points ($4 - $6 giá vàng). Với tài khoản 1,000 USC, một lệnh 0.01 lot thua lỗ sẽ mất 40 - 60 USC (4% - 6% tài khoản), vượt xa trần rủi ro cho phép.

ATTACK 2 [MINOR] Không có cơ chế cảnh báo hoặc thông báo trạng thái qua Telegram/CLI
Where: a006.md
Problem: Thiếu giao diện tương tác người dùng khiến người vận hành không nắm được khi nào hệ thống đang tạm dừng hoặc gặp sự cố mạng.
"""

# -----------------------------------------------------------------------------
# r1-m08: a013 vs a016
# -----------------------------------------------------------------------------
# a013 attacks a016 (Probabilistic Bayesian vs Simplest thing that works)
ATTACKS["r1-m08.a013.attack"] = """ATTACK 1 [FATAL] Giao cắt EMA200 sinh ra tổn thất nặng nề (Whipsaw) trong vùng thị trường đi ngang
Where: a016.md Mục 2: `if prev_close <= prev_ema and curr_close > curr_ema:`
Problem: Chiến lược chỉ dùng giá cắt EMA200 trên khung M5 mà không có bất kỳ bộ lọc xu hướng khung lớn (H1) hay bộ lọc biến động nào. Khi vàng đi ngang trong biên độ hẹp quanh EMA200, giá sẽ liên tục cắt lên rồi cắt xuống, tạo ra chuỗi 8 - 12 lệnh thua liên tiếp khiến tài khoản Cent bị sụt giảm nghiêm trọng.

ATTACK 2 [MAJOR] Tỷ lệ Risk:Reward 1:1.5 với Win Rate của chiến lược cắt EMA thuần túy thường dưới 35%
Where: a016.md Mục 2: `tp = curr_close + (3.0 * curr_atr)`
Problem: Về mặt toán học xác suất, chiến lược Breakout MA thuần túy trên khung M5 chỉ đạt tỷ lệ thắng từ 30% - 38%. Với R:R 1:1.5, kỳ vọng toán học ($EV = 0.35 \\times 1.5 - 0.65 \\times 1.0 = -0.125$) là âm, chắc chắn dẫn đến thua lỗ về dài hạn.
"""

# a016 attacks a013 (Simplest thing that works vs Bayesian probability)
ATTACKS["r1-m08.a016.attack"] = """ATTACK 1 [MAJOR] Cập nhật xác suất Bayesian trên số mẫu nhỏ dễ bị nhiễu cục bộ
Where: a013.md Mục 3: `self.wins = 24; self.losses = 26`
Problem: Việc cập nhật phân phối Beta trên chuỗi lệnh ngắn (50 lệnh gần nhất) rất dễ bị ảnh hưởng bởi một chuỗi thắng hoặc thua ngẫu nhiên. Khi dính 3 lệnh thua liên tiếp, xác suất tụt dốc làm hệ thống co cụm và bỏ lỡ các cơ hội tốt khi xu hướng phục hồi.

ATTACK 2 [MINOR] Tỷ lệ tăng lot lên 0.02 lot khi vốn đạt 3,000 USC là quá sớm
Where: a013.md Mục 3: `elif posterior >= 0.52 and equity_usc >= 3000.0: return 0.02`
Problem: Với vốn 3,000 USC ($30 USD), một lệnh 0.02 lot dính SL 250 points sẽ mất 50 USC (1.67% vốn), hơi cao so với chuẩn an toàn khuyến nghị 0.85% - 1.0%.
"""

def main():
    for job_id, content in ATTACKS.items():
        file_path = os.path.join(R1_DIR, f"{job_id}.md")
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content.strip() + "\n")
        print(f"Written attack {job_id} successfully.")

if __name__ == "__main__":
    main()
