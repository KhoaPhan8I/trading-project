# Skills hội đồng AGI On-Chart (cocoloop pattern)

Mỗi thư mục là một vai trò agent được bridge nạp lúc chạy
(`gold_trading_system/onchart/prompts.py` → `load_role_skills`) và nhúng vào prompt gửi
FCC `http://127.0.0.1:8082/v1/messages`. Sửa `SKILL.md` là đổi hành vi hội đồng mà không
cần sửa code — đúng mẫu `skills/<name>/SKILL.md` của cocoloop.

| Skill | Vai trò trong hội đồng | Đóng góp vào state `onchart_state` |
|---|---|---|
| `skills/structure-analyst/SKILL.md` | Phân tích cấu trúc: EMA20/50, RSI14, ATR14, swing high/low → regime & stance | `council.regime`, `council.votes`, `council.roles[structure-analyst]` |
| `skills/risk-manager/SKILL.md` | Quản trị rủi ro, đề xuất abstain/WAIT khi bất định; nhắc rằng lot cứng do bridge quyết | `council.roles[risk-manager]`, ảnh hưởng `council.action` |
| `skills/execution-trader/SKILL.md` | Lập kế hoạch entry/SL/TP, R:R, `memory_note` | `proposal.entry/sl/tp`, `proposal.advisory_only`, `council.memory_note` |

## Luồng

1. `OnChartEngine.run_cycle()` dựng context JSON (giá, chỉ báo, tài khoản, vị thế, bài học memory).
2. `build_council_prompt()` nạp 3 `SKILL.md` + context + hợp đồng JSON chặt.
3. FCC trả về JSON; `validate_council_json()` kiểm tra schema & vote; nếu sai → `WAIT` an toàn.
4. `RiskManager` (port `gold_trading_system/risk.py`) áp hạn mức cứng độc lập với LLM:
   max risk %, daily loss stop, max positions, spread filter, R:R, uncertainty-aware abstain.
5. Chỉ lệnh **PAPER** được ghi vào sổ mô phỏng; kết quả TP/SL quay lại `memory.record_outcome()`
   → bài học mới được nạp vào prompt chu kỳ sau (bounded, no lookahead).

## Thêm vai trò mới

Tạo `skills/<ten-role>/SKILL.md` (frontmatter `name`, `description` + nội dung hướng dẫn),
sau đó thêm tên role vào `COUNCIL_ROLES` trong `prompts.py` và mô tả trong JSON contract.
