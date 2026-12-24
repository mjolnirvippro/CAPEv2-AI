# cape.ai — AI layer cho CAPEv2

Thư mục này chứa **toàn bộ phần phát triển thêm** của dự án AI trên CAPEv2: AI analyst sidecar (worker) + phần tích hợp mỏng vào WebUI CAPEv2 + tài liệu bàn giao cho các session AI.

- Source CAPEv2 gốc nằm ở thư mục cha (`../`).
- Code mới **chỉ được thêm vào `cape.ai/`** (trừ vài file glue tối thiểu của CAPEv2 WebUI đã liệt kê trong `docs/UI_INTEGRATION.md`).
- Deploy: **all-in-one cùng CAPEv2 trên Ubuntu 24.04 VM** (CAPEv2 + KVM guest + REA container + AI worker).

## Trạng thái hiện tại (2026-12-24)

**M1 worker MVP + M2 WebUI tab/2 nút + M3 REA approval/MCP execution + M4 systemd/install script đã implement; 57 test offline pass** (mock LLM/REA, FastMCP fake server, Django test client). **Chưa live-test trên VM** (LLM/REA/CAPEv2 thật, systemd-analyze, egress firewall).
Xem chi tiết trong [`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md).

## Quyết định chính (đã chốt với user)

| ID | Quyết định |
|---|---|
| D-001 | CAPEv2 + **AI sidecar trên cùng VM**, analyst dùng **1 UI duy nhất là CAPE WebUI**; WebUI chỉ thêm 1 tab mỏng. Không còn control plane/workbench riêng trên Windows khi chạy thật. |
| D-002 | **Không tự động phân tích bằng AI.** Chỉ khi analyst bấm nút mới gọi AI (không reporting module auto-trigger, không polling task mới). |
| D-003 | **2 nút AI** trong tab AI (nhãn tiếng Anh): `AI Analysis` (`ai_only`) và `AI + REA Analysis` (`ai_rea`). **AI tự quyết định** có cần REA không; nếu cần → proposal → **analyst approve** (`approval.json` khớp `proposal_hash`) mới gọi REA. |
| D-004 | **LLM external** qua endpoint OpenAI-compatible; secrets cấu hình trong file `.env` theo từng server deploy (`cape.ai/.env`, không commit/hardcode). TLP:RED **không gửi external** (block, chờ local model sau này). |
| D-005 | Không dùng `D:\FPT\AI Sandbox` làm runtime/UI; **được tái sử dụng/adapt các thành phần hữu ích** (normalizer, models, REA allowlist, prompt/rubric, fixtures...) vào `cape.ai/` để tiết kiệm công sức. |
| D-006 | **Anti prompt injection** là yêu cầu bắt buộc, phòng thủ nhiều lớp; output AI chỉ là *draft*, analyst phải verify. Xem [`docs/SECURITY.md`](docs/SECURITY.md). |
| D-007 | Chỉ gửi **evidence pack đã lọc** cho LLM; không gửi binary/dump/PCAP/full strings; có redaction và tôn trọng TLP. |
| D-008 | Lưu kết quả AI dạng JSON trong `storage/analyses/<task_id>/ai/` (MVP không cần DB migration). |
| D-009 | REA gọi qua MCP HTTP loopback `127.0.0.1:8765/mcp`; chỉ allowlist tool static-only (không Frida/runtime); sample staging read-only vào `/srv/rea/cases/<task_id>/`; giới hạn concurrency/timeout. |
| D-010 | Code mới nằm trong `cape.ai/`; CAPEv2 core chỉ sửa glue tối thiểu (`web/analysis/urls.py`, `web/templates/analysis/report.html`, optional import view). |
| D-013 | Secrets/env nằm trong `.env` tại `cape.ai/.env` (mỗi server tự tạo từ `.env.example`); worker load dotenv, không hardcode; `.env` gitignored, permission `600`. |
| D-014 | Nhãn UI tiếng Anh (`AI Analysis`, `AI + REA Analysis`); AI quyết định có request REA hay không, không phải user hay button tự ép REA. |
| D-015 | Tái sử dụng code hữu ích từ `D:\FPT\AI Sandbox` (copy/adapt vào `cape.ai/worker/`, không import runtime, không ghi đè quy tắc bảo mật mới). |

## Cấu trúc thư mục

```text
cape.ai/
├── README.md                  # entry point (file này)
├── AGENTS.md                  # quy tắc bắt buộc cho mọi AI session làm việc trong repo
├── .env.example               # mẫu cấu hình deploy (copy thành .env trên từng server)
├── .gitignore
├── docs/
│   ├── DEPLOY_VM.md           # hướng dẫn deploy từ VM trắng Ubuntu 24.04 → CAPEv2/KVM/guest/REA/cape.ai + update từ GitHub
│   ├── ARCHITECTURE.md        # topology, components, data flow, điểm nối CAPEv2
│   ├── DECISIONS.md           # decision log (ADR) đầy đủ + lý do
│   ├── SECURITY.md            # threat model, anti prompt injection, redaction, TLP, secrets
│   ├── UI_INTEGRATION.md      # tab AI trong CAPE WebUI, endpoints, 2 nút, HTMX
│   ├── WORKER_CONTRACT.md     # schema file/job, state machine, evidence pack, output schema, env
│   ├── REA_INTEGRATION.md     # quy trình approve + staging + static-only MCP tools
│   ├── DEV_WORKFLOW.md        # quy ước dev/test/deploy, cấm dùng mẫu/report thật
│   └── PROJECT_STATUS.md      # trạng thái, milestone, TODO
├── worker/                    # [Phase 1] Python service cape-ai-worker (uv project riêng)
├── webui/                     # [Phase 1-2] Django glue (canonical) + patch CAPEv2 WebUI
├── systemd/                   # [Phase 1] cape-ai.service + hardening
├── scripts/                   # [Phase 2] script cài đặt/apply patch/dev
└── tests/                     # test hợp đồng, fixture synthetic, mock LLM/REA
```

## Đọc gì trước (bắt buộc cho AI session mới)

1. [`AGENTS.md`](AGENTS.md) — quy tắc làm việc, safety invariants, definition of done.
2. [`docs/DECISIONS.md`](docs/DECISIONS.md) — các quyết định đã chốt (không tự đổi).
3. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — kiến trúc và luồng dữ liệu.
4. [`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md) — đang ở đâu, làm gì tiếp.
5. [`docs/DEPLOY_VM.md`](docs/DEPLOY_VM.md) — deploy/update VM từ GitHub (`mjolnirvippro/CAPEv2-AI`, private).
6. Tài liệu chuyên đề theo task: `WORKER_CONTRACT.md`, `UI_INTEGRATION.md`, `SECURITY.md`, `REA_INTEGRATION.md`, `DEV_WORKFLOW.md`.

## Nguyên tắc bất biến (tóm tắt)

- Không tự động gọi AI/REA; chỉ qua click của analyst.
- Không gọi REA nếu không có `approval.json` hợp lệ khớp `proposal_hash`.
- Coi report CAPE và output REA là **untrusted data**; không bao giờ để chúng điều khiển tool/đường dẫn/lệnh.
- Không gửi binary/dump/PCAP/full raw strings ra LLM external; tôn trọng TLP.
- Không commit mẫu malware thật, report thật, log chứa dữ liệu thật vào repo; test chỉ dùng fixture synthetic/mock.
- Không nhúng LLM/REA call đồng bộ vào Django view hay CAPEv2 reporting module.
- Mọi thay đổi kiến trúc/schema phải cập nhật `.md` tương ứng + `PROJECT_STATUS.md` + `DECISIONS.md`.
