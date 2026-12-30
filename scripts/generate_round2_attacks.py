# -*- coding: utf-8 -*-
"""
Generate Round 2 attack files for all 8 jobs in .arena/run-20261022-123515-s469556/r2/
"""
import os

R2_DIR = r"C:\Users\khoa phan\.zcode\workspace\trading-agents\.arena\run-20261022-123515-s469556\r2"
os.makedirs(R2_DIR, exist_ok=True)

ATTACKS = {}

# -----------------------------------------------------------------------------
# r2-m01: a005 vs a004
# -----------------------------------------------------------------------------
# a005 attacks a004
ATTACKS["r2-m01.a005.attack"] = """ATTACK 1 [MAJOR] Bộ lọc nến M5 Bollinger Bands và EMA50 thiếu kiểm định tính dừng (Stationarity Test)
Where: a004.md Mục tín hiệu Mean Reversion
Problem: Chiến lược Mean Reversion trên khung M5 với Bollinger Bands dễ bị thua lỗ nặng khi thị trường vàng bước vào giai đoạn đơn hướng (Strong Trend Momentum). Không có chỉ số định lượng đo lường độ bền xu hướng (như Hurst Exponent hay ADX > 30) để ngắt tín hiệu Mean Reversion.

ATTACK 2 [MINOR] Cooldown 3 nến M5 (15 phút) là quá ngắn sau một đợt biến động tin tức lớn
Where: a004.md Phụ lục Vòng 1
Problem: Sau các sự kiện tin tức vĩ mô (CPI, NFP, FOMC), độ biến động cao và spread giãn rộng thường kéo dài từ 30 - 60 phút. Khoảng dừng 15 phút chưa đủ để bảo vệ tài khoản khỏi các đợt rung lắc thứ cấp.
"""

# a004 attacks a005
ATTACKS["r2-m01.a004.attack"] = """ATTACK 1 [MAJOR] Polling nến 5 giây một lần vẫn có thể bị trễ giá trong thời khắc mở nến có thanh khoản mỏng
Where: a005.md Mục vòng lặp thực thi
Problem: Khi nến M5 đóng, giá mở cửa của nến tiếp theo có thể dịch chuyển 20 - 40 points trong vòng 500 miligiây đầu tiên. Polling chu kỳ 5 giây có thể khớp lệnh ở mức trượt giá (Slippage) bất lợi.

ATTACK 2 [MINOR] Thiếu cơ chế tự động ghi log lỗi vào cơ sở dữ liệu hoặc file JSON có cấu trúc
Where: a005.md
Problem: Hệ thống chỉ in log ra màn hình console tiêu chuẩn, thiếu cơ chế lưu vết lịch sử lỗi mạng để phân tích ngoại vi phục vụ bảo trì tự động.
"""

# -----------------------------------------------------------------------------
# r2-m02: a006 vs a010
# -----------------------------------------------------------------------------
# a006 attacks a010
ATTACKS["r2-m02.a006.attack"] = """ATTACK 1 [MAJOR] Tiêu chuẩn Kelly phân số (f*) phụ thuộc vào giả định phân phối chuẩn của lợi nhuận
Where: a010.md Mục 2.1
Problem: Phân phối lợi nhuận của vàng XAUUSD có đuôi béo (Fat-tailed / Leptokurtic). Áp dụng công thức Kelly tiêu chuẩn mà không có hệ số trừng phạt độ lệch (Skewness/Kurtosis adjustment) sẽ định cỡ rủi ro quá lớn khi xảy ra sự kiện thiên nga đen.

ATTACK 2 [MINOR] Thiếu bộ lọc chế độ biến động D1 để chặn giao dịch trong ngày nghỉ lễ
Where: a010.md
Problem: Trong các ngày thanh khoản mỏng hoặc kỳ nghỉ lễ quốc tế (Bank Holiday), chênh lệch giá bid/ask giãn rộng nhưng Kelly vẫn có thể phát tín hiệu giao dịch nếu không có lịch kiểm tra ngày giao dịch.
"""

# a010 attacks a006
ATTACKS["r2-m02.a010.attack"] = """ATTACK 1 [MAJOR] Thu hẹp Stop Loss xuống 1.5 ATR M5 làm giảm tỷ lệ thắng trong phiên Mỹ
Where: a006.md Phụ lục Vòng 1
Problem: Mức 1.5 ATR trên nến M5 vàng thường chỉ khoảng 120 - 180 points ($1.2 - $1.8 giá). Trong phiên Mỹ (13:30 - 17:00 UTC), độ nhiễu ngẫu nhiên của mỗi cây nến M5 thường vượt quá 1.5 ATR, dẫn đến việc lệnh bị quét SL trước khi giá đi đúng xu hướng D1.

ATTACK 2 [MINOR] Định dạng JSON logging chưa có chuẩn schema kiểm chứng tự động
Where: a006.md
Problem: Log xuất ra dạng văn bản chưa được gắn schema Pydantic hoặc dataclass, gây khó khăn cho việc phân tích cú pháp tự động từ các agent giám sát khác.
"""

# -----------------------------------------------------------------------------
# r2-m03: a007 vs a002
# -----------------------------------------------------------------------------
# a007 attacks a002
ATTACKS["r2-m03.a007.attack"] = """ATTACK 1 [MAJOR] Kiến trúc Async Queue thêm sự phức tạp không cần thiết cho ứng dụng đơn tài khoản MT5
Where: a002.md Mục Kiến trúc hàng đợi Async
Problem: Thư viện MetaTrader5 chính thức trên Python hoạt động theo cơ chế đồng bộ (blocking C-binding). Việc bọc async trên luồng đồng bộ này không làm tăng tốc độ xử lý mạng của broker mà chỉ làm tăng nguy cơ race condition giữa các task async.

ATTACK 2 [MINOR] Không có quy tắc bảo vệ lợi nhuận tích lũy (Profit Protection Lock)
Where: a002.md
Problem: Khi tài khoản đạt được mức lợi nhuận mục tiêu trong ngày (ví dụ +2% vốn), hệ thống vẫn tiếp tục tìm lệnh mới thay vì khóa lãi và dừng giao dịch trong ngày để bảo toàn thành quả.
"""

# a002 attacks a007
ATTACKS["r2-m03.a002.attack"] = """ATTACK 1 [MAJOR] Keltner Channel dải động kết hợp ATR Trailing Stop cần kiểm tra độ trễ trượt giá khi rời lệnh
Where: a007.md Mục 4
Problem: Khi dời Stop Loss liên tục theo từng nến M5, nếu broker Exness từ chối yêu cầu sửa lệnh (`trade_action_deal_modify`) do bận mạng, vị thế sẽ không được bảo vệ kịp thời. Cần có cơ chế cache mức trailing nội bộ (Virtual Trailing Stop).

ATTACK 2 [MINOR] Chế độ Low-Risk Safety Mode cho vốn 500 USC vẫn chưa có kiểm soát số lệnh thua tối đa liên tiếp
Where: a007.md Phụ lục Vòng 1
Problem: Nếu gặp chuỗi 5 lệnh thua liên tiếp ở 0.01 lot (mỗi lệnh mất 15 USC), vốn 500 USC sẽ giảm còn 425 USC. Cần có quy tắc ngắt mạch cứng khi chuỗi thua chạm 3 lệnh liên tiếp.
"""

# -----------------------------------------------------------------------------
# r2-m04: a001 vs a013
# -----------------------------------------------------------------------------
# a001 attacks a013
ATTACKS["r2-m04.a001.attack"] = """ATTACK 1 [FATAL] Cập nhật Bayesian Beta(12, 8) không phân biệt được các chế độ thị trường khác nhau
Where: a013.md Mục 3 & Phụ lục Vòng 1
Problem: Tỷ lệ thắng của chiến lược thay đổi căn bản giữa chế độ Có Xu Hướng (Trending) và Đi Ngang (Chop/Range). Gộp chung tất cả các lệnh vào một phân phối Beta duy nhất làm mất đi tính đặc hiệu theo chế độ (Regime-specific posterior), khiến mô hình đưa ra xác suất sai lệch khi thị trường chuyển pha.

ATTACK 2 [MAJOR] Thiếu kiến trúc Research Gate ngăn chặn Overfitting trước khi nạp chiến lược
Where: a013.md
Problem: Giải pháp không có cổng thẩm định chất lượng chiến lược độc lập (Research Gate) với các tiêu chí OOS, Monte Carlo và Walk-Forward trước khi cho phép thuật toán can thiệp vào tài khoản live.
"""

# a013 attacks a001
ATTACKS["r2-m04.a013.attack"] = """ATTACK 1 [MAJOR] Kiến trúc 5 tầng của a001 thiếu cơ chế cập nhật trọng số động theo thời gian thực
Where: a001.md Mục Kiến trúc hệ thống
Problem: Cấu trúc các tầng được định nghĩa tĩnh theo luật và quy tắc cứng. Sau khi triển khai, nếu điều kiện thị trường vĩ mô thay đổi dài hạn, hệ thống không có khả năng tự động học hỏi hoặc cập nhật xác suất thành công từ dữ liệu giao dịch thực tế gần nhất như mô hình Bayesian.

ATTACK 2 [MINOR] Giới hạn spread 75 points vẫn có thể khiến phí vào lệnh chiếm tỷ lệ cao trên khung M5
Where: a001.md Phụ lục Vòng 1
Problem: Với biên độ mục tiêu 150 - 200 points trên M5, spread 75 points chiếm tới 37.5% - 50% lợi nhuận tiềm năng của lệnh. Cần hạ trần spread tối đa xuống 60 points để bảo vệ biên lợi nhuận.
"""

def main():
    for job_id, content in ATTACKS.items():
        file_path = os.path.join(R2_DIR, f"{job_id}.md")
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content.strip() + "\n")
        print(f"Written Round 2 attack {job_id} successfully.")

if __name__ == "__main__":
    main()
