# Architecture Record · Day 24 · Track 3

## 1. System overview

CLI đọc input và gọi solve_case. Coordinator giao việc cho specialist có phạm vi tool riêng. Evidence qua ResilientGateway được ghi tool_result_consumed trước khi sử dụng. Coordinator ghép draft theo policy MCP; verifier kiểm invariant, CLI kiểm schema rồi ghi output và finalize.

Input → Coordinator → Specialists → MCP → Evidence + Policy → Draft → Verifier → Output.
Trace liên kết toàn bộ luồng bằng case_id.

## 2. Agent ownership

| Actor | Input | Tool được phép | Output/handoff |
|---|---|---|---|
| Coordinator | case, kết quả specialist | Không | Chọn nhánh, ghép draft |
| Order/item | order_id từ input, entity từ evidence | get_order, get_order_items, get_seller, get_product, get_customer | Trạng thái, item, seller và giá trị đơn |
| Payment | order_id | get_payments | Capture, authorization, số tiền |
| Shipment | order_id | get_shipment | Bàn giao, hạn và ngày giao |
| Refund | order_id | get_refunds | Trạng thái, thời gian hoàn tiền |
| Policy | topic nghiệp vụ | get_policy | Quy tắc quyết định và ưu tiên nguồn |
| Verifier | Draft, evidence của case | Không | PASS hoặc hạ cấp |

agents.OWNERS kiểm quyền trước mỗi lời gọi. Agent là các vai trò trong workflow Python xác định, không phải tiến trình hoặc mô hình LLM độc lập.

## 3. Giao tiếp giữa các agent

Envelope quan sát được gồm case_id, actor, target, decision_code và evidence_refs. Mỗi nhiệm vụ có task_assigned; response được dùng có tool_result_consumed; specialist trả handoff. Verifier được giao nhiệm vụ riêng. ID lấy từ input hoặc evidence cùng case. Luồng hữu hạn, không có vòng lặp tự giao việc. Gateway giới hạn từng attempt ở 60 giây, tối đa 3 attempt.

## 4. Evidence lifecycle

MCP client kiểm envelope theo public contract. Investigation giữ evidence riêng cho case; output chỉ trích ref nhận trong case đó, có event consumption. Evidence found=false chứng minh sự vắng mặt. CLI gọi forget_case khi kết thúc. Audit và đóng gói do công cụ có sẵn quản lý; code nghiệp vụ không đọc file server.

## 5. Failure policy

| Failure | Retry | Hành vi | Trace |
|---|---|---|---|
| Timeout, 5xx, 429 | 3 attempt, exponential backoff + jitter | Hết lượt: thiếu evidence, hoàn 0 | SOURCE_UNAVAILABLE |
| Entity found=false | Không | Trích evidence vắng mặt, confidence thấp | EVIDENCE_READY |
| Tool not found / invalid request | Không; negative cache | Hạ cấp, không đoán dữ liệu | SOURCE_UNAVAILABLE |
| Response sai contract | Không | Không dùng response | SOURCE_UNAVAILABLE |
| Source conflict | Không | Hỏi data_sources, ghi nguồn được chọn | Policy consumption |
| Draft sai invariant | Không | insufficient_evidence, hoàn 0 | DOWNGRADED_INVALID_DRAFT |

Không dùng LLM trong bản bắt buộc. Lỗi lập trình không bị bắt chung thành thiếu evidence.

## 6. Verification invariants

- Case ID khớp input; ref thuộc evidence nhận cho case hiện tại.
- Tổng dòng hoàn tiền bằng số đề xuất; Decimal làm tròn 2 chữ số.
- Confidence trong [0, 1]; thiếu evidence tối đa 0.4 và hoàn 0.
- no_action không hoàn tiền; action_required có hành động.
- Coordinator dựng entity từ evidence, không dựa vào lời khai.
- CLI kiểm output và từng trace event theo JSON Schema.

## 7. Reproducibility

Python 3.13.2, .venv, dependency theo pyproject.toml. Không dùng LLM. CLI xử lý case tuần tự, không thêm retry ngoài gateway. Fault injection và jitter ngẫu nhiên nên số retry có thể thay đổi; CLI ghi mọi lần chạy với workflow SHA và note.

Lệnh: python -m pytest -q; day26 simulate; day26 mock-server --fault-rate F; day26 run --note "fault=F" cho F = 0, 0.05, 0.2. Sau cùng chạy server không lỗi, day26 run --note "final", day26 validate, day26 package, day26 verify --mssv 2A202603360.

Kiểm thử nền Windows có một lỗi có sẵn: test yêu cầu dấu / trong thông báo đường dẫn, pathlib trả dấu ngược. Không sửa tests hoặc submission.py vì đề khóa các file này. Ghi kết quả thật trong báo cáo.
