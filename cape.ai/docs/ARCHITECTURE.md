# Architecture — cape.ai

## 1. Mục tiêu & phạm vi

- Analyst nhận **7–10 mẫu/ngày**, tự import thủ công vào CAPEv2.
- Sau khi CAPEv2 phân tích xong và có report, analyst có thể bấm nút để AI **suy luận, verdict draft, phân tích report chi tiết** để analyst chỉ cần verify lại.
- Khi report chưa đủ thông tin (packed, chưa extract config, payload đáng ngờ, hành vi inconclusive), AI có thể **đề xuất** dùng REA (static reverse engineering qua Ghidra MCP) — nhưng **chỉ gọi REA sau khi analyst approve**.
- Không tự động chạy AI; không có control plane/workbench riêng ngoài CAPE WebUI ở môi trường thật.
- **Không phải** mục tiêu: auto-ingest mẫu, auto verdict không có người duyệt, thay thế signature engine, cluster/auto-scale.

## 2. Topology (all-in-one trên Ubuntu 24.04 VM)

```text
┌──────────────────────── Ubuntu 24.04 cloud VM (analysis plane) ─────────────────────┐
│                                                                                      │
│  Analyst ──SSH tunnel/Nginx──> CAPEv2 WebUI (Django/Granian 127.0.0.1:8000)          │
│                                   │  report page + tab "AI Analysis" (HTMX lazy)     │
│                                   │    GET  /analysis/ai/<task_id>/                  │
│                                   │    POST /analysis/ai/<task_id>/run/              │
│                                   │    POST /analysis/ai/<task_id>/rea-approve/      │
│                                   ▼                                                  │
│                    storage/analyses/<task_id>/ai/                                    │
│                      request.json / approval.json  (UI user `cape` ghi)              │
│                      state.json  / analysis.json   (worker user `cape-ai` ghi)       │
│                                   ▲ read/write                                       │
│                                   │                                                  │
│  CAPEv2 core (không sửa)          │                                                  │
│  cape / cape-processor / rooter ──┴─> storage/analyses/<task_id>/reports/report.json │
│  cape-web (Granian WSGI :8000)        storage/analyses/<task_id>/binary (sample)     │
│  KVM/libvirt guest cuckoo1            storage/analyses/<task_id>/CAPE/, files/       │
│                                       storage/binaries/<sha256>                      │
│                                   ▲ read                                             │
│  cape-ai-worker (systemd, user cape-ai, venv riêng)                                  │
│         │                              │                                             │
│         │ HTTPS (egress allowlist)     │ MCP HTTP 127.0.0.1:8765/mcp                 │
│         ▼                              ▼                                             │
│   External LLM API (OpenAI-compat)   REA container/systemd (Ghidra + JDK)            │
│   hoặc endpoint local (sau này)      inbox read-only /srv/rea/cases/<task_id>/       │
│                                                                                      │
│  (Network guest CAPEv2: virbr1 192.168.1.1/24 + INetSim/FakeNet + Suricata/Zeek     │
│   giữ nguyên; REA không nối vào guest network.)                                      │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

**Không còn** (D-005): Windows workbench FastAPI, PydanticAI agent trên Windows, local MCP servers `static_mcp`/`case_mcp`/`report_mcp`/`sandbox_mcp`, SSH tunnel `-L 8000 -L 8765` cho các thành phần này, project `D:\FPT\AI Sandbox` như runtime/UI (code hữu ích của repo cũ được copy/adapt vào `cape.ai/worker/` — D-015).

## 3. Components & trách nhiệm

| Component | Vị trí | Trách nhiệm |
|---|---|---|
| CAPEv2 core | `/opt/CAPEv2` (VM) | Phân tích mẫu, tạo `report.json`, WebUI report, auth, storage. **Không sửa** ngoài glue UI. |
| CAPE WebUI glue | `web/analysis/` + template (canonical trong `cape.ai/webui/`) | Tab AI, render trạng thái/kết quả, 2 nút, modal approve REA, đọc/ghi file JSON trong `ai/`. Không gọi LLM/REA trực tiếp. |
| AI worker | `cape.ai/worker/` → systemd `cape-ai.service`, user `cape-ai` | Nhận `request.json`, build evidence pack, gọi LLM pass 1, tạo REA proposal, chờ approve, staging sample, gọi REA MCP, LLM pass 2, verify & ghi `analysis.json`/`state.json`. |
| REA | container/systemd trên cùng VM | Static reverse engineering qua MCP HTTP loopback `127.0.0.1:8765/mcp`; đọc inbox read-only; không runtime/Frida. |
| External LLM | Ngoài VM | Suy luận report, structured JSON output; không nhận binary/raw dump/PCAP. |

## 4. Luồng hoạt động

### 4.1 Nút 1 — **AI Analysis** (`mode=ai_only`)

1. Analyst mở báo cáo CAPE → click tab **AI Analysis** → thấy nút + trạng thái hiện tại (tab lazy-load, **không** gọi AI/worker).
2. Analyst bấm **AI Analysis** → WebUI POST `/analysis/ai/<task_id>/run/` (`mode=ai_only`) → kiểm tra auth/CSRF/task/report/TLP → ghi `ai/request.json` (nonce mới). **Không gọi LLM trong Django view.**
3. Worker thấy request → `state=queued` → `running_pass1`:
   - Đọc `storage/analyses/<task_id>/reports/report.json` (hoặc `.zip` nếu `store_compressed`).
   - Build evidence pack đã lọc/redact; tính hash; áp TLP policy (RED → dừng, `state=blocked`).
   - Gọi LLM external (structured output, timeout/retry).
   - Verify schema + evidence refs/IOC provenance + prompt-injection flags.
4. Worker ghi `analysis.json` + `state.json`:
   - Nếu LLM không cần REA → `state=done`.
   - Nếu LLM thấy cần REA → `state=awaiting_rea_approval` kèm `rea.proposal` (proposal_id = hash canonical JSON của plan). WebUI hiện card proposal + nút **Duyệt & chạy REA** / **Từ chối**.
5. Nếu analyst approve (kể cả từ flow nút 1) → WebUI POST `/analysis/ai/<task_id>/rea-approve/` → ghi `ai/approval.json` (bind `proposal_hash`, `approved_by`, `approved_at`, `request_nonce`). Worker verify → staging sample → gọi REA MCP (static-only, giới hạn) → LLM pass 2 → `state=done` với kết quả cuối.
6. Nếu analyst reject → WebUI ghi trạng thái reject (hoặc worker đánh dấu `rea.status=rejected`) → giữ kết quả pass 1, `state=done`, không gọi REA.

### 4.2 Nút 2 — **AI + REA Analysis** (`mode=ai_rea`)

1. Analyst bấm nút 2 → WebUI POST `mode=ai_rea` → `request.json`.
2. Worker chạy pass 1 với prompt định hướng phân tích sâu; **AI tự quyết định** có cần REA hay không:
   - Nếu report đã đủ thông tin → `rea.status=not_needed`, `state=done`, **không gọi REA**;
   - Nếu chưa đủ thông tin → tạo `rea_proposal` → `state=awaiting_rea_approval`.
3. WebUI mở modal duyệt: target sample/payload (tên, sha256, loại), câu hỏi cho REA, danh sách tool static sẽ dùng, max tool calls, timeout, cảnh báo tài nguyên.
4. Analyst bấm **Duyệt** → `approval.json` → worker staging sample read-only vào `/srv/rea/cases/<task_id>/` → gọi REA MCP → LLM pass 2 → `state=done`.
5. Analyst bấm **Từ chối** → không gọi REA; hoàn tất với kết quả pass 1 + ghi chú.

> Bất biến: **worker không bao giờ gọi REA nếu thiếu `approval.json` hợp lệ**. Xem `WORKER_CONTRACT.md` và `REA_INTEGRATION.md`.

### 4.3 Kết quả hiển thị

Tab AI hiển thị: banner “AI draft — analyst phải verify”, verdict/severity/confidence, executive summary, behavior chain, findings kèm evidence refs, IOCs kèm provenance, MITRE ATT&CK, malware family/config, gaps & limitations, checklist verify cho analyst, kết quả REA (tool calls, findings, provenance), meta (model, thời gian, token, redaction profile, injection flags). Chi tiết UI: `UI_INTEGRATION.md`.

## 5. Điểm nối với CAPEv2 source (đã kiểm tra trong snapshot 2026-12-23)

- Report page view: `web/analysis/views.py:2898` `def report(request, task_id)` (decorator `@require_safe`, `@conditional_login_required(login_required, settings.WEB_AUTHENTICATION)`; class decorator ở `:375`), render template `analysis/report.html` tại `web/analysis/views.py:3290`.
- Routes: `web/analysis/urls.py` (Django `re_path`; route task report là `^(?P<task_id>\d+)/$`).
- Template: `web/templates/analysis/report.html` — dùng Bootstrap tabs (`ul.nav-pills#reportTabs`) và đã có HTMX lazy-load pattern (tab strace: `hx-get="/analysis/load_files/{{analysis.info.id}}/strace/"`, `hx-trigger="click once"`, `data-bs-toggle="tab"`). → Thêm tab AI theo đúng pattern này.
- Report JSON: `storage/analyses/<task_id>/reports/report.json`, ghi bởi `modules/reporting/jsondump.py:55` (`self.reports_path = <analysis_path>/reports`; có thể có `report.json.zip` nếu bật `store_compressed`).
- Sample gốc: `storage/analyses/<task_id>/binary` và/hoặc `storage/binaries/<sha256>` (tham khảo `web/submission/static_preview.py:resolve_sample_file_path`); dropped files: `storage/analyses/<task_id>/files/`; CAPE extracted payloads: `storage/analyses/<task_id>/CAPE/`; self-extracted: `selfextracted/`.
- Task status: `TASK_REPORTED = "reported"` tại `lib/cuckoo/core/data/task.py:36`.
- Services: `systemd/cape.service` (`cuckoo.py`), `systemd/cape-processor.service` (`utils/process.py`), `systemd/cape-web.service` (Granian WSGI, 4 workers, `web/static_collected`, bind mặc định `0.0.0.0:8000` — trên VM đã bind `127.0.0.1:8000` qua env), `systemd/cape-rooter.service`.
- Config: không sửa `conf/default/*`; override bằng `custom/conf/*` (hoặc env). API/Web UI hiện bind loopback và truy cập qua SSH tunnel/Nginx — giữ nguyên.

**Lưu ý đọc report:** worker đọc trực tiếp `report.json` trên disk (đầy đủ mọi section), không dùng WebUI projection / CAPE API, nên không phụ thuộc MongoDB/ES đang bật hay không; cũng không cần `CAPE_API_TOKEN`, không cần CAPE-mcp upstream.

## 6. Storage, ownership & quyền

Runtime data nằm trong analysis dir (D-008):

```text
storage/analyses/<task_id>/ai/
├── request.json       # UI user `cape` ghi (POST run)
├── approval.json      # UI user `cape` ghi (POST rea-approve)
├── state.json         # worker user `cape-ai` ghi
├── analysis.json      # worker user `cape-ai` ghi (kết quả mới nhất)
├── rea_raw/           # worker ghi raw kết quả REA (nếu cần, quyền hạn chế)
└── logs/              # worker ghi log tác vụ (không chứa secret)
```

- Dir `ai/`: group `cape`, mode `2775` (setgid) để cả `cape` và `cape-ai` (thành viên group `cape`) đọc/ghi.
- File do UI ghi: `0644` (hoặc `0664` group `cape`); file worker ghi: `0664` group `cape` (không world-readable nếu có dữ liệu nhạy cảm; `0640` + group `cape` cho `analysis.json`/`logs/`).
- Không cho phép `chmod 777`; không để worker ghi ra ngoài `ai/` (trừ staging REA `/srv/rea/cases/<task_id>/`) và không ghi vào `reports/`, `binary`, DB.
- Khi CAPE xoá task, analysis dir bị xoá theo → artifact tự dọn.

## 7. Network & egress

- WebUI ↔ worker: **không qua network** — trao đổi bằng file JSON trong `ai/` (worker scan nhẹ các `request.json`/`approval.json`; tần suất thấp, 7–10 mẫu/ngày).
- Worker → REA: `http://127.0.0.1:8765/mcp` (loopback, không cần tunnel; REA systemd `rea-mcp.service` đã bind `127.0.0.1:8765`).
- Worker → LLM external: HTTPS ra ngoài, egress firewall allowlist chỉ domain LLM API (cấu hình ở VM); không expose port mới ra ngoài.
- Analyst → CAPE WebUI: giữ nguyên SSH tunnel/Nginx + CAPE auth như hiện tại; endpoint AI dùng cùng auth/CSRF/permission với report view.
- REA container không nối vào guest network `virbr1`; chỉ đọc inbox `/srv/rea/cases/<task_id>/`.

## 8. Cô lập lỗi & suy giảm (failure isolation)

| Tình huống | Hành vi mong đợi |
|---|---|
| LLM timeout / 5xx / trả JSON sai | Worker retry theo cấu hình (max 2); vẫn lỗi → `state=error`, `error` có thông điệp; WebUI hiện lỗi + nút thử lại. CAPEv2 không ảnh hưởng. |
| REA down / timeout / lỗi tool | `rea.status=unavailable/error`, kết quả pass 1 vẫn được giữ, `state=done` kèm limitation; không tự retry vô hạn. |
| Analyst không approve | Worker giải phóng job; `awaiting_rea_approval` quá TTL (vd 30 phút) → `state=done` với `rea.status=not_approved` (giữ kết quả pass 1). Không gọi REA. |
| Approval hết hạn/không khớp proposal | Worker từ chối gọi REA, ghi warning. |
| Worker bị restart giữa chừng | Job `queued`/`running_*` được phát hiện lại (nonce/idempotency); nếu không resume được → `state=error` cho analyst retry; không chạy song song 2 lần. |
| TLP:RED | WebUI chặn từ đầu (`state=blocked`, lý do TLP); worker cũng kiểm tra lại trước khi gọi LLM. |
| WebUI không load được file AI | Tab hiển thị lỗi/không có dữ liệu; báo cáo CAPE vẫn bình thường. |
| LLM trả output chứa HTML/script | WebUI escape toàn bộ; không thực thi; xem `SECURITY.md`. |

## 9. Ngoài phạm vi (non-goals)

- Không tự động submit mẫu, không auto-ingest, không tự động phân tích.
- Không dùng `D:\FPT\AI Sandbox` như runtime/dependency; chỉ copy/adapt code hữu ích vào `cape.ai/worker/` (D-005/D-015).
- Không dùng `CAPE-mcp` upstream cho luồng này (không cần; đó là chiều agent ngoài gọi CAPE).
- Không cấp quyền cho LLM gọi CAPE API (submit/delete/restart), không cấp shell, không chạy Frida/runtime tool trong REA.
- Không triển khai local LLM trong scope hiện tại (nhưng code phải provider-agnostic qua `LLM_BASE_URL`); TLP:RED chưa dùng được AI cho tới khi có local model.
- Không auto-scale/cluster; 1 VM, 1 worker, 1 job AI/lần là đủ.
