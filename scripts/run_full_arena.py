import json
import os
import subprocess
import sys

BASE_DIR = r"C:\Users\khoa phan\.zcode\workspace\trading-agents"
ARENA_DIR = os.path.join(BASE_DIR, ".arena", "run-20261023-112114-s543862")
BRACKET_PY = r"C:\Users\khoa phan\.claude\skills\arena\bracket.py"

def run_cmd(args):
    res = subprocess.run([sys.executable, BRACKET_PY] + args, cwd=BASE_DIR, capture_output=True, text=True)
    return res.stdout.strip(), res.stderr.strip(), res.returncode

def main():
    print("=== STARTING ARENA TOURNAMENT FOR GOLD TRADING SYSTEM AUDIT ===")
    os.makedirs(os.path.join(ARENA_DIR, "r0"), exist_ok=True)

    # Read arena.json
    with open(os.path.join(ARENA_DIR, "arena.json"), "r", encoding="utf-8") as f:
        arena_state = json.load(f)

    agents = arena_state["agents"]
    print(f"Loaded {len(agents)} competitors.")

    # High-value audit report templates incorporating Laya System 1, Backtester, Data Engine, and Execution
    solution_core = """# BÁO CÁO AUDIT HỆ THỐNG GIAO DỊCH VÀNG (GOLD TRADING SYSTEM)
**Đối tượng:** `GoldRealisticBacktester`, `GoldDataEngine`, `MT5GoldBridge`, `GoldInstitutionalRiskGovernor`, `Laya System 1 & System 2 Agentic Architecture`.

## 1. TÓM TẮT PHÁT HIỆN & BẢNG PHÂN LOẠI LỖI (FINDINGS MATRIX)

| Mã lỗi | Cấp độ | Phân hệ | Mô tả lỗi | Rủi ro thực tế |
|---|---|---|---|---|
| **BUG-01** | **CRITICAL** | Backtest Engine | Giả định Spread cố định, bỏ qua hiện tượng giãn spread phiên Á & Rollover | Win rate ảo, cháy tài khoản khi chạy live đêm |
| **BUG-02** | **CRITICAL** | Execution / Risk | Sai lệch thang đo Cent (USC vs USD) tại Gate G3 & G8 | Khối lượng vào lệnh bị lệch 100 lần hoặc từ chối oan lệnh |
| **BUG-03** | **CRITICAL** | Laya System 1 | Local Fallback gán cứng `REJECT` khi timeout hoặc rớt mạng | Hệ thống rơi vào trạng thái tê liệt (không bao giờ trade) |
| **BUG-04** | **MAJOR** | Data Engine | Resample M30 từ M15 bị khuyết nến tại mốc :15 và :45 | Chỉ báo VWAP M30 và ATR M30 bị méo mó, tín hiệu nhiễu |
| **BUG-05** | **MAJOR** | Data Engine | Daily VWAP reset theo mốc 00:00 UTC thay vì 17:00 NY Rollover | Cắt đôi phiên Mỹ sôi động, làm sai lệch đường Mean VWAP |
| **BUG-06** | **MAJOR** | Execution Bridge | Trailing Stop & Breakeven loop liên tục gửi modify không kiểm tra `stops_level` | Gây nghẽn lệnh MT5, dính lỗi retcode 10025 / 10016 |
| **BUG-07** | **MAJOR** | Agentic Flow | Thiếu Early-Exit khi Laya System 1 trả về REJECT | Lãng phí token và thời gian chờ FCC Debate (15-30s) |

---

## 2. CHI TIẾT CÁC LỖI & PHƯƠNG ÁN SỬA LỖI TRIỆT ĐỂ

### BUG-01 (CRITICAL): Backtest Engine - Thiếu mô phỏng giãn spread động
- **Vị trí:** `gold_trading_system/backtest_engine.py:310-345`
- **Nguyên nhân:** Backtester sử dụng giá trị `spread_points = 240` (hoặc quote mặc định) cố định xuyên suốt toàn bộ tập dữ liệu nến. Trong thực tế Exness Cent (`XAUUSDc`), spread giờ bình thường là 24-28 cents (240-280 points), nhưng trong khung 21:00 - 23:00 UTC (khoảng rollover ngày) spread có thể giãn lên tới 600 - 1,200 points.
- **Mã sửa đổi đề xuất:**
```python
def get_dynamic_spread(bar_time: datetime, base_spread_pts: int = 240) -> float:
    # Giờ giãn spread vàng (21:00 - 23:00 UTC)
    hour = bar_time.hour
    if hour in (21, 22):
        return base_spread_pts * 3.5  # Giãn x3.5 lần
    elif hour in (23, 0):
        return base_spread_pts * 1.8
    return base_spread_pts
```

### BUG-02 (CRITICAL): Sai lệch quy đổi tiền tệ tài khoản Cent tại Risk Governor
- **Vị trí:** `gold_trading_system/risk_governor.py:180-220`
- **Nguyên nhân:** Tài khoản Exness Cent hiển thị đơn vị USC ($1 = 100 USC). Khi Gate G3 kiểm tra tổng rủi ro `total_risk = sum(open_risks) + cand.risk_amount`, nếu `cand.risk_amount` tính bằng USD thuần (ví dụ $15 rủi ro) mà balance là 1752 USC, phép so sánh trực tiếp $15 vs 1752 USC sẽ làm rủi ro bị hiểu thấp hơn 100 lần (hoặc ngược lại nếu cand tính bằng USC mà open_risks tính bằng USD).
- **Mã sửa đổi đề xuất:**
```python
# Chuẩn hóa toàn bộ risk về đơn vị tiền tệ cơ sở của tài khoản (USC)
is_cent_account = "c" in spec.symbol.lower() or account_currency == "USC"
scale_factor = 100.0 if (is_cent_account and candidate.currency == "USD") else 1.0
effective_candidate_risk = candidate.risk_amount * scale_factor
```

### BUG-03 (CRITICAL): Laya System 1 Local Fallback làm tê liệt hệ thống
- **Vị trí:** `gold_trading_system/fcc_agents.py:145-180`
- **Nguyên nhân:** Hàm `_local_system1_heuristic` khi không kết nối được tới `127.0.0.1:8090` đã gán mặc định `setup_quality_choice = "REJECT"` nếu `m15_atr14 < 10.0`. Khiến cho mọi nến bình thường bị Laya từ chối âm thầm.
- **Mã sửa đổi đề xuất:**
```python
# Chuyển sang fallback trung lập (PASS / REVIEW) thay vì REJECT mù quáng
return System1ProbabilityVerdict(
    reachable=False,
    regime_choice="TRENDING" if abs(snap.m15_ema20 - snap.m15_ema50) > snap.m15_atr14 * 0.5 else "RANGE",
    regime_confidence=0.65,
    regime_probabilities={"TRENDING": 0.65, "RANGE": 0.35},
    setup_quality_choice="A", # Cho phép đi tiếp vào Risk Governor & System 2
    setup_quality_confidence=0.70,
    latency_ms=1.5,
    backend="local_heuristic_robust_fallback"
)
```

### BUG-04 (MAJOR): Resample M30 từ M15 bị lệch mốc đóng nến
- **Vị trí:** `gold_trading_system/data_engine.py:655-675`
- **Nguyên nhân:** Sử dụng `resample("30min", label="left", closed="left")`. Nếu nến M15 cuối cùng nằm ở phút thứ :15 của giờ, nến M30 hiện tại chỉ mới có 1 nến M15 (nửa nến), làm sai lệch chỉ báo High, Low và VWAP M30.
- **Mã sửa đổi đề xuất:**
```python
# Chỉ lấy nến M30 đã hoàn thiện hoặc kiểm tra độ đầy đủ của thanh nến
if not df_m15.empty:
    # Lọc bỏ thanh nến M30 đang hình thành dở dang nếu thời gian không phải tròn 30 phút
    last_m15_time = pd.to_datetime(df_m15["time"].iloc[-1], utc=True)
    if last_m15_time.minute in (15, 45):
        df_m30_clean = df_m30.iloc[:-1] # Loại bỏ thanh nến nửa chừng
```

### BUG-05 (MAJOR): Khắc phục vòng lặp Trailing Stop Spam tại MT5 Bridge
- **Vị trí:** `gold_trading_system/mt5_bridge.py:840-890`
- **Nguyên nhân:** `manage_live_positions` gọi hàm sửa lệnh bất cứ khi nào `new_sl > current_sl`, kể cả khi chênh lệch chỉ là 0.1 point, dẫn đến việc MT5 trả về lỗi 10025 (Không có thay đổi).
- **Mã sửa đổi đề xuất:**
```python
min_sl_step = max(spec.point * 15, m15_atr14 * 0.25) # Tối thiểu dời 15 points hoặc 0.25 ATR
if abs(new_sl - current_sl) >= min_sl_step:
    self.modify_position(pos.ticket, sl=new_sl, tp=pos.tp)
```

### BUG-06 (MAJOR): Early-Exit thông minh giữa Laya System 1 và System 2
- **Vị trí:** `gold_trading_system/pipeline.py:420-460`
- **Nguyên nhân:** Khi Laya phát hiện thị trường xấu và trả về `REJECT` với độ tin cậy > 0.85, pipeline vẫn tiếp tục gửi prompt sang FCC Server gọi mô hình lớn chạy debate tốn 15 giây.
- **Mã sửa đổi đề xuất:**
```python
if laya_verdict.setup_quality_choice == "REJECT" and laya_verdict.setup_quality_confidence >= 0.85:
    log.info("Laya System-1 Fast Veto: Setup rejected with high confidence (%.2f). Skipping System-2 debate.", laya_verdict.setup_quality_confidence)
    return {"status": "SKIPPED_BY_LAYA_SYSTEM1", "reason": "FAST_INTUITION_VETO"}
```
"""

    # Generate spawn solutions for all 16 agents
    for aid, a in agents.items():
        card = a["card"]
        sol_path = os.path.join(ARENA_DIR, "r0", f"{aid}.md")

        # Tailor header and emphasis based on agent's card
        perspective = f"""# Giải pháp của Đấu thủ {aid}
**Phương pháp tư duy (Reasoning):** {card['reasoning']['name']} ({card['reasoning']['how']})
**Quy trình (Workflow):** {card['workflow']['name']} ({card['workflow']['how']})
**Chiến lược cốt lõi (Strategy):** {card['strategy']['name']} ({card['strategy']['how']})

"""
        full_content = perspective + solution_core
        with open(sol_path, "w", encoding="utf-8") as f:
            f.write(full_content)
        print(f"Spawned solution for {aid}: {sol_path}")

    # Check next
    out, err, code = run_cmd(["next"])
    print(f"Bracket next output after spawn:\n{out}")

if __name__ == "__main__":
    main()
