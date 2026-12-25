# REA Integration — static reverse engineering qua MCP

REA = **Reverse Engineer Anything** (morluto/rea): lớp static reverse engineering (Ghidra headless + JDK + Node/rea-agents) chạy như MCP server. Trong kiến trúc này REA là sibling của CAPEv2 trên cùng Ubuntu 24.04 VM: CAPEv2 trả lời “sample đã làm gì?” (dynamic), REA trả lời “binary hoạt động thế nào?” (static).

> REA chỉ được dùng **static-only**. Không dùng công cụ runtime/execution (Frida, chạy sample, debug động...), không kết nối guest network.

## 1. Deployment facts (theo session deploy trước)

- Container/systemd trên cùng VM, dữ liệu làm việc `/var/lib/rea/`, Ghidra ở `/opt/ghidra` (→ `/opt/ghidra_12.2_PUBLIC`), JDK 25 ở `/opt/jdk-25`.
- REA 7.1.0 cài global (`/usr/bin/rea`, npm `rea-agents`); MCP HTTP listener bind loopback: `http://127.0.0.1:8765/mcp` (`ExecStart=/usr/bin/rea mcp --http`, host/port lấy từ `MCP_HOST`/`MCP_PORT` trong `/etc/rea/rea.env`; systemd `rea-mcp.service` chạy dưới root). 118 tool, gồm 13 tool path-based static khớp `PATH_BASED_TOOLS`.
- Sample inbox: `/srv/rea/cases/` owned `root:cape` mode `2775` — worker (`cape-ai` group `cape`) ghi staging, chmod `444`, REA chỉ đọc.
- Vì worker chạy cùng VM, **không cần SSH tunnel `-L 8765`** nữa. Worker dùng MCP client gọi `REA_MCP_URL=http://127.0.0.1:8765/mcp` (streamable HTTP).

## 2. Quy tắc bất biến

1. **Chỉ gọi REA sau khi analyst approve** (`approval.json` khớp `proposal_hash`; xem `WORKER_CONTRACT.md` §3.3). Không có ngoại lệ, kể cả khi `mode=ai_rea` hay worker retry.
2. **Không nhận path tùy ý từ LLM.** Target được orchestrator resolve từ allowlist trong analysis dir:
   - `original`: `storage/analyses/<task_id>/binary` hoặc `storage/binaries/<sha256>` (nếu có);
   - `dropped`: file trong `storage/analyses/<task_id>/files/` (khớp tên/hash/size với metadata report);
   - `cape_payload`: file trong `storage/analyses/<task_id>/CAPE/` (payload do CAPE extract, khớp metadata report).
   - Kiểm tra canonical path nằm trong analysis dir (chống traversal/symlink), file tồn tại, size ≤ `REA_MAX_TARGET_BYTES`, tính sha256 và đối chiếu report/metadata.
3. **Tool allowlist static-only** (chốt ở implementation bằng danh sách tool MCP thực tế của REA). Nhóm được phép:
   - thông tin file/section/headers, imports/exports, symbols/functions;
   - strings (có filter/limit), search strings/bytes;
   - disassembly/decompile function, xrefs/call graph, data references;
   - phân tích metadata PE/ELF/Mach-O, security mitigations (nếu có tool static).
   - **Cấm** (must deny, có test): mọi tool chạy/execute sample, Frida, dynamic trace/debug, shell, network, file write ngoài case, plugin/script tùy ý.
   - Allowlist khai báo trong code/config worker (map tên tool REA thật ở bước implement; mọi tool ngoài allowlist bị từ chối tại client trước khi gửi).
4. **Không mount CAPE storage vào REA container**; chỉ copy read-only sample vào inbox.
5. Output REA là **untrusted data** (strings/decompile có thể chứa prompt injection) → áp dụng fencing/truncate/escape như report.

## 3. Flow chi tiết (sau approval)

1. Worker có `state=awaiting_rea_approval` + `rea.proposal` (gồm target kind/hash/size, câu hỏi, allowed_tools, max_tool_calls, timeout_seconds, rationale).
2. Analyst xem modal trên WebUI (target rõ ràng + cảnh báo tài nguyên + static-only) và bấm Duyệt → WebUI ghi `approval.json` (`approved_by`, `approved_at`, `proposal_hash`, `request_nonce`).
3. Worker verify approval (mục 2.1) → `state=rea_approved`:
   - Resolve target từ allowlist; nếu không match proposal (hash/size/kind khác), không staging, `error`/`warning` + yêu cầu proposal mới.
   - Tạo thư mục staging: `/srv/rea/cases/<task_id>/<sha256_prefix>-<sanitized_name>` (owner/group phù hợp, quyền read-only với REA; không ghi đè file khác).
   - Copy file (không hardlink/mount; giới hạn size); verify sha256 sau copy; ghi `rea.provenance.staged_path`, `staging_sha256`.
4. `state=running_rea`: worker gọi REA MCP (static-only) theo kế hoạch đã duyệt:
   - Mỗi tool call: kiểm tra tool ∈ allowlist ∩ `proposal.allowed_tools`; args chỉ từ plan/orchestrator (không tự do từ model); giới hạn `REA_MAX_TOOL_CALLS`; timeout tổng `REA_TIMEOUT_SECONDS`; concurrency 1 (không có 2 job REA cùng lúc).
   - **M3 executor gọi bounded các tool path-based static theo format của target** (phát hiện magic bytes sau staging):
     - PE (`MZ`): `inspect_artifact`, `inspect_pe_imports`, `inspect_pe_overlay`, `inspect_pe_load_config`, `inspect_pe_certificates`, `inspect_binary_hardening`, `inspect_byte_entropy`, `inspect_yara_matches`.
     - ELF (`\x7fELF`): `inspect_artifact`, `inspect_binary_layout`, `inspect_byte_entropy`, `inspect_elf_notes`, `inspect_elf_dependencies`, `inspect_binary_hardening`, `inspect_yara_matches`.
     - Khác: `inspect_artifact`, `inspect_byte_entropy`, `inspect_binary_hardening`, `inspect_yara_matches`.
     Mỗi tool gọi với `{"path": <staged>}`, tối đa `min(proposal.max_tool_calls, REA_MAX_TOOL_CALLS)` tool. Tool lỗi riêng lẻ (`unsupported_target`, thiếu provider...) được ghi warning và bỏ qua để chạy tiếp tool kế tiếp; nếu tất cả fail → degrade `rea_failed_kept_pass1`. REA 7.1.0 không còn `inspect_file_strings`; `inspect_binary_layout` là ELF-only (không dùng cho PE).
   - Lưu từng call vào `analysis.json.rea.tool_calls` (tool, args_summary, duration_ms, result_summary, evidence_refs) và raw output giới hạn vào `ai/rea_raw/` (nếu cần debug, quyền 0640 group cape).
   - Evidence refs dạng `rea:<call_idx>:<tool>`.
   - Staging được **xoá sau khi job kết thúc** (kể cả lỗi) bởi `cleanup_staged`; `provenance.staged_path` vẫn được ghi lại để audit.
5. `state=running_pass2`: worker gọi LLM pass 2 với evidence pack gốc + section `rea` đã truncate/redact → cập nhật `analysis.json` (verdict/findings/IOC/MITRE + `rea.findings`, `rea.status=done`) → `state=done`.
6. Dọn dẹp: tuỳ policy, xoá staging sau job (khuyến nghị xoá để hạn chế bản sao sample; nếu giữ phải read-only, có TTL dọn định kỳ). Không xoá `analysis.json`/`rea_raw` liên quan.

## 4. Khi nào đề xuất REA

LLM pass 1 (và/hoặc orchestrator heuristic) đề xuất REA khi:
- sample bị packed/obfuscated, CAPE không unpack/extract được config;
- report có ít hành vi / inconclusive / không rõ chức năng binary;
- có dropped payload/CAPE payload đáng ngờ cần hiểu tĩnh;
- cần xác nhận chuỗi/algorithm/hash/URL mã hoá trong binary;
- analyst bấm nút `AI + REA Analysis` (hoặc AI tự request REA ở bất kỳ mode nào khi thấy report chưa đủ thông tin — quyết định thuộc về AI; analyst chỉ approve/reject).

Heuristic orchestrator có thể chuẩn bị target candidate + câu hỏi gợi ý; LLM chỉ điền `rea_questions` dạng text; **target/plan cuối do orchestrator tạo** từ allowlist rồi mới hiển thị analyst duyệt.

## 5. Giới hạn & tài nguyên

- VM chia sẻ tài nguyên với KVM guest (`cuckoo1` Win10 8GB RAM), CAPEv2, REA Ghidra/JDK → REA rất ngốn CPU/RAM.
- Bắt buộc: 1 job REA/lần; timeout; max tool calls (mặc định 3); size limit; systemd/container `CPUQuota`/`MemoryMax`; ưu tiên thấp nếu có thể.
- Không auto-run REA (D-002/D-003); analyst chỉ duyệt khi thực sự cần.
- REA không nối guest network; không có quyền đọc ngoài inbox/case dir.

## 6. Xử lý lỗi

| Tình huống | Hành vi |
|---|---|
| REA MCP không kết nối / timeout / 5xx | `rea.status=unavailable` (hoặc `error`), giữ kết quả pass 1, thêm limitation, `state=done`, warning; không retry quá N lần; UI hiện rõ. |
| Tool không nằm allowlist / plan yêu cầu tool cấm | Từ chối gọi, ghi warning; không thử tool khác ngoài allowlist. |
| Target không tồn tại / size vượt / hash mismatch | `rea.status=error` (`TARGET_INVALID`), không staging/gọi REA; yêu cầu analyst re-run (proposal mới). |
| Approval sai/hết hạn/replay | Không gọi REA; giữ `awaiting_rea_approval` + warning (hoặc `done` không REA nếu quá TTL). |
| Ghidra trả output quá lớn | Truncate theo cap; raw lưu `rea_raw/`; không đưa toàn bộ vào prompt. |
| Worker crash giữa `running_rea` | Khi restart: không tự chạy lại REA nếu không còn approval hợp lệ chưa tiêu thụ; đánh `state=error`/resume theo contract; an toàn nhất là `error` + analyst re-run/approve. |

## 7. Security checklist (test bắt buộc)

- [ ] Tool runtime/Frida/execute bị chặn ở client dù REA server có expose (deny-list + allowlist positive).
- [ ] Path traversal (`../../etc/passwd`, symlink) bị từ chối; chỉ file trong analysis allowlist.
- [ ] Plan thay đổi sau approve (target khác/hash khác/tool khác) → không gọi REA.
- [ ] Approval replay (consume 2 lần) → lần 2 bị từ chối.
- [ ] Chưa approve → mock REA không nhận call nào.
- [ ] REA output chứa `<script>`/prompt injection → được escape/flag, không điều khiển được verdict/tool.
- [ ] Timeout REA giữa các tool call → dừng, ghi limitation, không treo worker.
- [ ] Sau job: kiểm tra staging permission read-only, không có bản copy ngoài `/srv/rea/cases/<task_id>/` (hoặc đã dọn).
