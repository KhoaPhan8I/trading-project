# -*- coding: utf-8 -*-
"""
Generate Round 4 attack files for the Grand Finals (r4-m01: a007 vs a001).
"""
import os

R4_DIR = r"C:\Users\khoa phan\.zcode\workspace\trading-agents\.arena\run-20261022-123515-s469556\r4"
os.makedirs(R4_DIR, exist_ok=True)

ATTACKS = {}

# a007 attacks a001
ATTACKS["r4-m01.a007.attack"] = """ATTACK 1 [MAJOR] Chuỗi kiểm tra 5 tầng tuần tự tiềm ẩn rủi ro trễ nhịp vi mô trong các thời khắc biến động cực độ
Where: a001.md Mục Kiến trúc 5 tầng
Problem: Trong các thời điểm công bố tin tức vĩ mô (CPI/Non-Farm), mỗi 50 miligiây trễ nhịp có thể khiến giá dịch chuyển 15 - 30 points. Việc kiểm tra tuần tự qua Tầng 1 (Data), Tầng 2 (Strategy), Tầng 3 (RiskGovernor), Tầng 4 (Arena Gate), Tầng 5 (MT5 Bridge) cần được gom nhóm và kiểm tra song song trước (Pre-flight validation) để thời gian từ lúc nhận tick nến đóng đến khi phát lệnh ra socket luôn duy trì dưới 10ms.

ATTACK 2 [MINOR] Chưa có cơ chế bảo vệ file trạng thái Bayesian trước nguy cơ tranh chấp I/O trên Windows
Where: a001.md Phụ lục Vòng 3
Problem: Khi daemon cập nhật trọng số Bayesian có hệ số phân rã lambda=0.94 vào tệp lưu trữ, việc ghi đè trực tiếp mà không có khóa tệp nguyên tử (Atomic File Lock) có thể gây lỗi PermissionError hoặc file rỗng nếu Windows Search Indexer hay phần mềm diệt virus đọc tệp cùng thời điểm.
"""

# a001 attacks a007
ATTACKS["r4-m01.a001.attack"] = """ATTACK 1 [MAJOR] Cơ chế lưu checkpoint JSON nguyên tử `trailing_state.json` tiềm ẩn nghẽn I/O ổ đĩa khi dời Stop Loss liên tục
Where: a007.md Phụ lục Vòng 3
Problem: Khi thị trường vàng bước vào con sóng xu hướng dốc đứng, nến M5 liên tục tạo đỉnh mới và trailing stop được kích hoạt dời lệnh liên tiếp. Việc ghi file JSON đồng bộ mỗi lần dời có thể tạo độ trễ disk I/O, gây chậm trễ cho chu kỳ kiểm tra nến tiếp theo. Cần áp dụng mô hình Write-Behind hoặc bộ nhớ đệm kép (Dual-Buffer In-Memory with Periodic Flush).

ATTACK 2 [MINOR] Bộ lọc H1 Bollinger Squeeze có thể triệt tiêu quá mức số lượng giao dịch trong các tuần biến động thấp
Where: a007.md Phụ lục Vòng 3
Problem: Ngưỡng co thắt cố định 15% biên độ 20 ngày trên khung H1 có thể khóa cứng hệ thống trong 2 - 3 tuần liên tục khi vàng tích lũy trước kỳ họp Fed, khiến tài khoản không phát sinh giao dịch nào dù các sóng nhỏ M5 vẫn có biên độ $3 - $5 đủ sinh lợi.
"""

def main():
    for job_id, content in ATTACKS.items():
        file_path = os.path.join(R4_DIR, f"{job_id}.md")
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content.strip() + "\n")
        print(f"Written Round 4 attack {job_id} successfully.")

if __name__ == "__main__":
    main()
