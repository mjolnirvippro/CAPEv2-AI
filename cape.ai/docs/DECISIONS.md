# Decision Log — cape.ai

Mọi quyết định kiến trúc/bảo mật đã chốt. **AI session không được tự thay đổi các quyết định này**; nếu cần đổi, thêm entry mới với ID tiếp theo và ghi rõ lý do, hệ quả, ngày.

Ngày chốt ban đầu: **2026-12-24**.

| ID | Quyết định | Trạng thái |
|---|---|---|
| D-001 | CAPEv2 + AI sidecar trên cùng Ubuntu 24.04 VM; 1 UI duy nhất là CAPE WebUI; WebUI chỉ thêm 1 tab mỏng | Accepted |
| D-002 | Không tự động phân tích bằng AI; chỉ chạy khi analyst bấm nút | Accepted |
| D-003 | 2 nút AI nhãn tiếng Anh; AI tự quyết định có request REA hay không; mọi lần gọi REA phải qua analyst approve | Accepted |
| D-004 | LLM external (OpenAI-compatible); secrets/env trong `.env` theo từng server; TLP:RED không gửi external | Accepted |
| D-005 | Không dùng `D:\FPT\AI Sandbox` làm runtime; tái sử dụng/adapt code hữu ích vào `cape.ai/` | Accepted |
| D-006 | Anti prompt injection phòng thủ nhiều lớp là bắt buộc; AI output chỉ là draft | Accepted |
| D-007 | Chỉ gửi evidence pack đã lọc/redact cho LLM; không gửi binary/dump/PCAP/full strings | Accepted |
| D-008 | Lưu artifact AI dạng JSON trong `storage/analyses/<task_id>/ai/`; MVP không DB migration | Accepted |
| D-009 | REA MCP HTTP loopback; static-only allowlist; staging read-only; giới hạn tài nguyên | Accepted |
| D-010 | Code mới nằm trong `cape.ai/`; CAPEv2 core chỉ nhận glue tối thiểu | Accepted |
| D-011 | Không commit mẫu/report thật vào repo; test dùng fixture synthetic/mock | Accepted |
| D-012 | Docs tiếng Việt (giữ thuật ngữ kỹ thuật tiếng Anh); cập nhật docs mỗi session | Accepted |
| D-013 | Secrets và cấu hình deploy nằm trong `cape.ai/.env` theo từng server (tạo từ `.env.example`, không commit/hardcode) | Accepted |
| D-014 | Nhãn UI tiếng Anh (`AI Analysis`, `AI + REA Analysis`); AI quyết định có request REA hay không | Accepted |
| D-015 | Tái sử dụng/adapt code hữu ích từ `D:\FPT\AI Sandbox` vào `cape.ai/worker/` | Accepted |

---

## D-001 — All-in-one: CAPEv2 + AI sidecar + WebUI tab

**Bối cảnh:** Mô hình cũ tách Windows control plane (FastAPI workbench + PydanticAI agent + MCP servers) và Ubuntu VM (CAPEv2 + REA) qua SSH tunnel. Phức tạp cho analyst (2 UI, 2 máy), khó vận hành khi chỉ có 7–10 mẫu/ngày.

**Quyết định:**
- Runtime production gói gọn trên **Ubuntu 24.04 VM**: CAPEv2 native (services `cape`, `cape-processor`, `cape-web`, `cape-rooter`), KVM/libvirt guest, REA container/systemd, thêm **AI sidecar** (`cape-ai-worker`) + 1 chút glue trong CAPE WebUI.
- **Không nhét LLM/agent vào Django view hoặc CAPEv2 reporting module** (tránh block `cape-web` Granian WSGI và `cape-processor`). AI là process riêng, giao tiếp với WebUI qua file JSON trong analysis dir (`storage/analyses/<task_id>/ai/`).
- Analyst chỉ mở CAPE WebUI, vào report → tab **AI Analysis**.

**Hệ quả:** giảm hạ tầng, không cần SSH tunnel cho workbench/REA từ Windows khi chạy thật; đổi lại phải cẩn thận tài nguyên VM (KVM guest + CAPE + REA + worker) và cần cơ chế tương tác file/ownership giữa user `cape` và user `cape-ai`.

## D-002 — Không tự động phân tích (no auto-analysis)

**Bối cảnh:** Đề xuất ban đầu có worker poll task `reported` hoặc reporting module `ai_enqueue.py` để tự chạy AI sau mỗi lần phân tích. User không đồng ý.

**Quyết định:**
- **Không** có hook tự động trong CAPEv2 reporting pipeline, **không** poll task mới.
- Worker chỉ xử lý `request.json` do WebUI tạo ra khi analyst bấm nút (POST có CSRF + auth).
- Không gọi REPO/LLM khi load report page hay load tab AI; tab chỉ đọc trạng thái hiện có.

**Hệ quả:** analyst chủ động quyết định thời điểm/chi phí gọi AI; UI cần 2 nút + trạng thái rõ ràng.

## D-003 — Hai nút AI (nhãn tiếng Anh) + AI quyết định REA + approval gate

**Quyết định:** Trong tab AI có 2 nút, nhãn tiếng Anh cho đồng bộ UI CAPE:

1. **`AI Analysis`** (`mode=ai_only`): worker build evidence pack từ report, gọi LLM pass 1, trả verdict draft + phân tích chi tiết. Nếu LLM thấy chưa đủ thông tin và cần REA, kết quả chứa `rea_proposal` (target, câu hỏi, tool allowlist, timeout) để analyst xem và có thể duyệt ở bước sau.
2. **`AI + REA Analysis`** (`mode=ai_rea`): worker chạy pass 1 với định hướng phân tích sâu; **việc có cần REA hay không do AI quyết định** — nếu report đã đủ thông tin thì AI kết luận luôn (`rea.status=not_needed`, `done`, không gọi REA); nếu chưa đủ thì AI request REA → `rea_proposal` → dừng ở `awaiting_rea_approval`. Analyst phải **bấm approve trong modal** (hiển thị rõ target file/payload, câu hỏi, tool sẽ dùng, timeout, giới hạn tài nguyên). Chỉ sau khi `approval.json` được ghi khớp `proposal_hash` worker mới staging sample → gọi REA MCP (static-only) → LLM pass 2 tổng hợp.

**Ghi chú (D-014):** không có nút nào tự động ép gọi REA; nút 2 chỉ báo cho AI biết analyst sẵn sàng cho phân tích sâu, quyết định request REA vẫn thuộc về AI. Mọi lần gọi REA (ở cả 2 mode) đều cần approval của analyst.

**Invariant:** không có `approval.json` hợp lệ (đúng `task_id`, `request_nonce`, `proposal_hash`, chưa tiêu thụ) thì worker **tuyệt đối không gọi REA**. Plan REA được orchestrator resolve từ danh sách target an toàn trong analysis dir, không nhận path tuỳ ý từ LLM. Nếu plan thay đổi → proposal mới → approve lại.

## D-004 — LLM external (OpenAI-compatible) + secrets trong `.env`

**Quyết định:**
- Dùng LLM external qua API OpenAI-compatible; cấu hình trong **file `.env` theo từng server deploy** (`cape.ai/.env`, tạo từ `cape.ai/.env.example`, `chmod 600`, đã gitignore). Không hardcode secret/endpoint vào code; mỗi server/instance có thể có `.env` riêng khi deploy nhiều nơi.
- Worker load `.env` (python-dotenv; biến process env có thể override nếu cần) — vị trí mặc định `cape.ai/.env`, có thể chỉ định bằng `CAPE_AI_ENV_FILE`.
- Các biến chính: `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` (có thể đổi sang endpoint local sau này mà không sửa code).
- Không hardcode provider; timeout/retry/token budget cấu hình được.
- **TLP policy** (dựa trên `analysis.info.tlp` của CAPE):
  - `RED`: **block external** — không tạo request gửi LLM external; UI hiện lý do. (Local model chưa cấu hình trong scope hiện tại.)
  - `AMBER`: chỉ gửi khi áp dụng redaction profile nghiêm ngặt; ghi log/redaction profile đã dùng.
  - `GREEN`/`CLEAR`/không set: dùng redaction profile mặc định (vẫn lọc evidence pack).
- API key chỉ nằm trên VM trong env file `root:cape-ai 640`, không vào repo/log/context LLM.

## D-005 — Không dùng AI Sandbox cũ làm runtime; tái sử dụng code hữu ích

**Quyết định:** Project `D:\FPT\AI Sandbox` (workbench FastAPI, MCP servers, PydanticAI agent) **không còn là runtime/UI** của dự án; kiến trúc mới nằm trong `cape.ai/`. Tuy nhiên **được phép tái sử dụng/adapt các thành phần hữu ích** từ repo cũ để tránh lãng phí token/công sức:
- `mcp_servers/common/normalizer.py` (ý tưởng normalize report → evidence pack có event ID) — adapt theo allowlist/caps/TLP mới;
- `mcp_servers/common/models.py` (Pydantic models Verdict/IOC/BehaviorStep/MitreTechnique/DetectionRule) — mở rộng theo schema `analysis.json` mới;
- `mcp_servers/common/rea.py` (allowlist tool static, staging, REA client) — adapt thành MCP client trong worker, thêm approval gate/path validation mới;
- prompt/rubric trong `workbench/agent/llm_agent.py` + `heuristic.py` (rubric, cảnh báo execution failed, không bịa IOC);
- fixtures/test patterns (synthetic, mock) tham khảo.

**Ràng buộc:** copy/adapt code vào `cape.ai/worker/` (không import runtime từ `D:\FPT\AI Sandbox`), giữ toàn bộ quy tắc bảo mật mới (D-002/D-003/D-006/D-007/D-009), không mang theo workbench/case store/UI cũ. Docs trong `cape.ai/` vẫn là nguồn sự thật duy nhất.

**Lịch sử:** trước đó user từng nói “bỏ luôn build lại từ đầu”; annotation sau điều chỉnh thành “tái sử dụng được cái gì thì cứ tái sử dụng, tránh lãng phí token”.

## D-006 — Anti prompt injection (defense-in-depth)

**Quyết định:** Áp dụng bắt buộc các lớp trong `docs/SECURITY.md`:
- Evidence pack nằm trong envelope dữ liệu untrusted có delimiter rõ ràng; system prompt nêu rõ không thực hiện instruction từ dữ liệu.
- Heuristic scanner gắn cờ `injection_suspicion` cho các trường do malware kiểm soát.
- Structured output (Pydantic/JSON schema), verifier kiểm tra evidence refs/IOC provenance.
- Least privilege: không tool ghi; REA static-only allowlist; target cố định bởi approval plan; không shell.
- Render output an toàn (escape HTML, sanitize markdown, không auto-load remote content).
- Test adversarial fixtures bắt buộc trước khi coi là xong.

**Ghi chú:** User yêu cầu cùng nghiên cứu sâu cơ chế anti prompt injection — xem mục “Open research” trong `docs/SECURITY.md`; các cải tiến sẽ bổ sung dần nhưng không được làm yếu các lớp hiện có.

## D-007 — Evidence pack tối thiểu, không rò rỉ dữ liệu

**Quyết định:** Không gửi binary, memory dump, PCAP, full raw strings, file đính kèm/email body đầy đủ, secrets. Chỉ gửi các section đã allowlist trong `WORKER_CONTRACT.md` (info, signatures, behavior summary, network summary, dropped/CAPE metadata, capa, config, MITRE, detections...), có truncate + caps token + redaction. Lưu log những gì đã gửi (hash, size, model).

## D-008 — Lưu trữ JSON trong analysis dir

**Quyết định:** Artifact AI đặt tại `storage/analyses/<task_id>/ai/` (`request.json`, `approval.json`, `state.json`, `analysis.json`, `logs/`, raw REA nếu cần). Atomic write (`tmp` + `os.replace`). Không DB migration trong MVP; CAPE dọn task thì artifact dọn theo. Ownership: group `cape`, setgid, UI user `cape` ghi request/approval, worker user `cape-ai` (thuộc group `cape`) ghi state/result.

## D-009 — REA integration

**Quyết định:** REA chạy container/systemd trên cùng VM, MCP HTTP loopback `127.0.0.1:8765/mcp` (không cần SSH tunnel). Worker là MCP client. Chỉ allowlist tool static read-only (strings/imports/exports/functions/decompile/xrefs/search...), **cấm tuyệt đối** Frida/runtime/debug execution. Sample staging: copy một chiều từ `storage/analyses/<id>/binary` hoặc `storage/binaries/<sha256>` (hoặc dropped/payload được chọn) sang `/srv/rea/cases/<task_id>/` với quyền read-only; không mount CAPE storage vào container. Concurrency 1, timeout + max tool calls + file size limit + resource limits; kết quả kèm provenance. REA down/timeout → vẫn hoàn tất kết quả pass 1 với limitation, không fail cả job.

## D-010 — Tổ chức code

**Quyết định:** Mọi code phát triển thêm nằm dưới `cape.ai/`:
- `cape.ai/worker/` — Python package `cape_ai` (uv project riêng).
- `cape.ai/webui/` — canonical Django glue files (`analysis/ai_views.py`, template fragment) + patch tối thiểu cho `web/analysis/urls.py` & `web/templates/analysis/report.html` + script cài đặt (Phase 2).
- `cape.ai/systemd/`, `cape.ai/scripts/`, `cape.ai/tests/`, `cape.ai/docs/`.

CAPEv2 core chỉ nhận glue tối thiểu ở trên; không refactor core. Nếu buộc phải sửa file core khác → ghi vào `UI_INTEGRATION.md` + patch file + lý do.

## D-011 — Không dữ liệu thật trong repo

**Quyết định:** Không commit sample malware, report CAPEv2 thật, PCAP, dump, log/indicator thật vào `cape.ai/` hay repo. Test dùng fixture synthetic/mock (JSON nhỏ tự sinh, hash giả, indicator giả). Khi test trên VM với mẫu thật: không copy output vào repo; chỉ ghi lại kết quả tổng quát.

## D-012 — Ngôn ngữ & cập nhật tài liệu

**Quyết định:** Tài liệu `.md` viết tiếng Việt, giữ thuật ngữ kỹ thuật tiếng Anh; code/comment theo phong cách CAPEv2 (tiếng Anh, ngắn gọn). Mỗi session AI phải cập nhật `PROJECT_STATUS.md` và docs liên quan trước khi kết thúc; quyết định mới → thêm vào file này.

## D-013 — Secrets và config deploy trong `.env`

**Bối cảnh:** Sẽ deploy trên nhiều server khác nhau; không muốn hardcode API key/endpoint vào code.

**Quyết định:**
- Mọi secret/cấu hình phụ thuộc môi trường (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `REA_*`, `CAPE_ROOT`...) đặt trong **file `.env` tại `cape.ai/.env`** trên từng server deploy.
- Repo chỉ chứa `cape.ai/.env.example` (không có giá trị thật); `.env` đã nằm trong `.gitignore`; khuyến nghị `chmod 600` (hoặc `root:cape-ai 640` nếu service systemd dùng `EnvironmentFile`).
- Worker đọc `.env` khi khởi động (python-dotenv), biến môi trường process có độ ưu tiên cao hơn nếu cần override; hỗ trợ `CAPE_AI_ENV_FILE` để chỉ định đường dẫn khác.
- systemd có thể dùng `EnvironmentFile=-/opt/CAPEv2/cape.ai/.env` (dấu `-` để không fail nếu thiếu) song song với dotenv trong worker.
- Không log giá trị secret; không đưa vào prompt/evidence; không commit `.env`.

**Hệ quả:** deploy nhiều server chỉ cần copy code + tạo `.env` riêng từng nơi; thay key/model không cần sửa code.

## D-014 — Nhãn nút tiếng Anh & AI quyết định REA

**Quyết định:**
- Hai nút trong tab AI dùng nhãn tiếng Anh: **`AI Analysis`** (`mode=ai_only`) và **`AI + REA Analysis`** (`mode=ai_rea`) — đồng bộ với UI CAPEv2 vốn tiếng Anh.
- **AI tự quyết định** có cần phân tích thêm qua REA hay không dựa trên evidence report: nếu chưa đủ thông tin → tạo `rea_proposal` (và với mọi lần gọi REA vẫn phải qua analyst approve); nếu đã đủ → kết luận luôn, `rea.status=not_needed`, không gọi REA (kể cả ở `mode=ai_rea`).
- Nút `AI + REA Analysis` chỉ thể hiện analyst muốn phân tích sâu/AI được xem xét dùng REA; **không ép** REA. Nút `AI Analysis` vẫn có thể hiện `rea_proposal` nếu AI thấy cần, và cũng cần approve mới chạy REA.

## D-015 — Tái sử dụng code từ AI Sandbox cũ

**Xuất phát từ D-005 (đã cập nhật):** cho phép copy/adapt các module hữu ích từ `D:\FPT\AI Sandbox` (normalizer, models, REA allowlist/client, prompt/rubric, fixtures) vào `cape.ai/worker/` để tiết kiệm token/công sức; không import runtime, không mang UI/workbench cũ; mọi code tái sử dụng phải tuân thủ contract và security invariants mới trong `cape.ai/docs/`.
