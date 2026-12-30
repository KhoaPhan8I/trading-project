# -*- coding: utf-8 -*-
"""
Generate Round 3 attack files for all 4 jobs in .arena/run-20261022-123515-s469556/r3/
"""
import os

R3_DIR = r"C:\Users\khoa phan\.zcode\workspace\trading-agents\.arena\run-20261022-123515-s469556\r3"
os.makedirs(R3_DIR, exist_ok=True)

ATTACKS = {}

# -----------------------------------------------------------------------------
# r3-m01: a007 vs a005
# -----------------------------------------------------------------------------
# a007 attacks a005
ATTACKS["r3-m01.a007.attack"] = """ATTACK 1 [MAJOR] Micro-Sync tại giây 59.8 chưa tính đến độ lệch đồng hồ máy chủ Exness và độ trễ ping
Where: a005.md Phụ lục Vòng 2
Problem: Cơ chế Micro-Sync căn chỉnh chính xác tại giây 59.8 theo đồng hồ local của máy tính chạy bot. Tuy nhiên, thời gian máy chủ MT5 của sàn Exness thường có độ lệch (Clock Drift) từ 200 - 500ms, cộng thêm độ trễ ping mạng 50 - 150ms. Việc kích hoạt lệnh trước thời điểm máy chủ đóng nến thực tế có thể khiến nến M5 chưa hoàn thiện, vi phạm ràng buộc không look-ahead bias.

ATTACK 2 [MINOR] Thiếu cơ chế giới hạn số lần thử lại (Retry Backoff) khi gặp lỗi Requote hoặc Network Timeout
Where: a005.md Mục gửi lệnh MT5
Problem: Khi sàn gửi mã phản hồi `TRADE_RETCODE_REQUOTE` hoặc `TRADE_RETCODE_CONNECTION`, hệ thống không có thuật toán Exponential Backoff có trần, dễ dẫn đến tình trạng spam request lên broker trong điều kiện nghẽn mạng.
"""

# a005 attacks a007
ATTACKS["r3-m01.a005.attack"] = """ATTACK 1 [MAJOR] Virtual Trailing Cache trong bộ nhớ RAM bị mất trạng thái khi tiến trình daemon khởi động lại
Where: a007.md Phụ lục Vòng 2
Problem: Việc lưu trữ mức giá Trailing Stop ảo trong biến bộ nhớ `Virtual Trailing Cache` khiến hệ thống mất hoàn toàn mốc bảo vệ đã dời nếu bot bị khởi động lại (do watchdog hoặc crash). Khi khởi động lại, bot sẽ tính toán lại từ đầu và có thể lùi Stop Loss về mức ban đầu, vi phạm nguyên tắc chỉ dời SL theo hướng bảo vệ vốn.

ATTACK 2 [MINOR] Keltner Channel chu kỳ cố định 20 nến thiếu khả năng thích ứng với biến động co thắt đa khung thời gian
Where: a007.md Mục 4
Problem: Vàng thường có các pha nén biến động kéo dài nhiều giờ (Volatility Squeeze) trên khung H1 trước khi bứt phá. Keltner Channel đơn khung M5 chu kỳ 20 sẽ phát sinh các tín hiệu giả (Whipsaw) liên tục khi giá chạm dải biên trong vùng nén biên độ hẹp.
"""

# -----------------------------------------------------------------------------
# r3-m02: a006 vs a001
# -----------------------------------------------------------------------------
# a006 attacks a001
ATTACKS["r3-m02.a006.attack"] = """ATTACK 1 [MAJOR] Giới hạn spread cứng 55 points có thể bỏ lỡ các cơ hội bứt phá thanh khoản lớn đầu phiên Mỹ
Where: a001.md Phụ lục Vòng 2
Problem: Khi phiên New York mở cửa (13:30 UTC), lượng thanh khoản khổng lồ đổ vào thị trường vàng thường làm giãn spread tức thời lên 58 - 68 points trong vòng 1 - 2 phút trước khi hình thành xu hướng mạnh. Bộ lọc cứng 55 points sẽ chặn toàn bộ các lệnh đón đầu sóng biến động mạnh nhất trong ngày.

ATTACK 2 [MINOR] Cửa sổ mẫu 50 lệnh cho Bayesian Performance Tracker có độ trễ pha khi thị trường chuyển trạng thái
Where: a001.md Phụ lục Vòng 2
Problem: Lấy mẫu 50 lệnh giao dịch trên nến M5 có thể kéo dài qua nhiều tuần giao dịch. Nếu đặc tính thị trường chuyển đột ngột từ xu hướng (Trend) sang đi ngang (Range), phân phối hậu nghiệm Bayesian sẽ phản ứng chậm trong 10 - 15 lệnh đầu tiên, gây áp lực lên tỷ lệ rủi ro phân bổ.
"""

# a001 attacks a006
ATTACKS["r3-m02.a001.attack"] = """ATTACK 1 [MAJOR] Phân chia phiên giao dịch cố định chưa xử lý biến động giờ mùa hè/mùa đông (DST)
Where: a006.md Phụ lục Vòng 2
Problem: Các trung tâm tài chính London và New York áp dụng quy chế đổi giờ Daylight Saving Time (DST) lệch pha với giờ GMT/UTC cố định của server MT5 Exness. Việc hardcode giờ phiên giao dịch mà không có hàm tự động nhận diện DST sẽ khiến việc mở rộng Stop Loss 2.2 ATR bị lệch 1 tiếng trong các giai đoạn chuyển mùa.

ATTACK 2 [MINOR] Chưa có cơ chế Circuit Breaker tự ngắt khi độ trượt giá thực tế (Realized Slippage) vượt ngưỡng an toàn
Where: a006.md Phụ lục Vòng 2
Problem: Mặc dù đã có dataclass `TradeLogEvent` ghi nhận tham số khớp lệnh, hệ thống chỉ ghi log thụ động mà không có logic tự động tạm ngưng giao dịch khi phát hiện độ trượt giá thực tế giữa giá đặt và giá khớp vượt quá 30 points.
"""

def main():
    for job_id, content in ATTACKS.items():
        file_path = os.path.join(R3_DIR, f"{job_id}.md")
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content.strip() + "\n")
        print(f"Written Round 3 attack {job_id} successfully.")

if __name__ == "__main__":
    main()
