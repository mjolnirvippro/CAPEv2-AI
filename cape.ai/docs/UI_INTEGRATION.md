# UI Integration — tab "AI Analysis" trong CAPE WebUI

Mục tiêu: thêm 1 tab mỏng vào report page của CAPEv2, **không gọi AI khi load trang**, chỉ gọi khi analyst bấm nút, hiển thị trạng thái/kết quả từ `storage/analyses/<task_id>/ai/`.

## 1. Điểm nối trong CAPEv2 (glue tối thiểu)

| File CAPEv2 | Thay đổi |
|---|---|
| `web/analysis/urls.py` | Thêm import `ai_views` (từ `cape.ai/webui/`, xem cơ chế wiring bên dưới) và các route ở mục 2. |
| `web/templates/analysis/report.html` | Thêm 1 `<li>` nav pill "AI Analysis" + 1 `<div class="tab-pane ..." id="ai">` vào `ul#reportTabs` và vùng tab content. |
| (optional) `web/analysis/views.py` | **Không sửa** nếu dùng file view riêng; `report()` hiện ở `web/analysis/views.py:2898`, render template tại `:3290`. |

Template gốc (snapshot 2026-12-23) đã dùng Bootstrap tabs + HTMX lazy-load (ví dụ tab Linux strace: `hx-get="/analysis/load_files/{{analysis.info.id}}/strace/"`, `hx-target="#strace"`, `hx-trigger="click once"`, `data-bs-toggle="tab"`). Tab AI làm theo đúng pattern đó:

```html
<li class="nav-item">
  <a class="nav-link" id="ai-tab" href="#ai"
     hx-get="/analysis/ai/{{ analysis.info.id }}/"
     hx-target="#ai"
     hx-trigger="click once"
     data-bs-toggle="tab" role="tab" aria-controls="ai" aria-selected="false">
    <i class="fas fa-robot me-2"></i>AI Analysis
  </a>
</li>
...
<div class="tab-pane fade" id="ai" role="tabpanel" aria-labelledby="ai-tab">
  <div class="text-muted p-3">Đang tải…</div>
</div>
```

- `hx-trigger="click once"` → chỉ tải fragment khi analyst mở tab; **không** tự chạy AI.
- Fragment trả về thay thế toàn bộ nội dung `#ai`; các lần polling sau (khi job đang chạy) target vào một container con (vd `#ai-panel`) để không thay mất modal/JS state.

### Wiring file Django vào CAPEv2 (canonical nằm trong `cape.ai/`)

- Canonical source:
  - `cape.ai/webui/analysis/ai_views.py`
  - `cape.ai/webui/templates/analysis/ai/panel.html` (và partial nếu có)
  - `cape.ai/webui/patches/` chứa diff/mô tả patch cho `urls.py` + `report.html` và script apply (Phase 1-2).
- Khi deploy lên VM (Linux), `scripts/` sẽ cài bằng symlink/copy vào CAPEv2 tree:
  - view: `web/analysis/ai_views.py` → symlink/copy từ `cape.ai/webui/analysis/ai_views.py`
  - template: `web/templates/analysis/ai/` → symlink/copy từ `cape.ai/webui/templates/analysis/ai/`
  - `urls.py` và `report.html` nhận patch tối thiểu (idempotent script, có kiểm tra).
- Local Windows (dev không chạy server CAPEv2): giữ canonical trong `cape.ai/webui/`, test UI bằng Django test client/mock; khi cần sync VM thì chạy script apply.
- **Không sửa** file core nào khác.

## 2. Endpoints

Tất cả dùng auth theo pattern của `report()` (`@conditional_login_required(login_required, settings.WEB_AUTHENTICATION)`, `@require_safe`/`@require_POST`), kiểm tra quyền xem task theo cơ chế hiện có của CAPE WebUI (kể cả tenancy hook nếu bật), CSRF cho POST.

| Method & path | Chức năng | Ghi chú |
|---|---|---|
| `GET /analysis/ai/<task_id>/` | Render panel HTML từ `state.json`/`analysis.json` (+ thông tin task, TLP) | **Read-only**. Không gọi LLM/REA, không ghi file. Nếu chưa có request → trạng thái `idle` + 2 nút. |
| `POST /analysis/ai/<task_id>/run/` | Tạo `ai/request.json` (`mode=ai_only` hoặc `ai_rea`) | Chỉ nhận khi task `reported`, `report.json` tồn tại, không có job đang chạy, TLP cho phép. Tạo `nonce` mới (uuid4); ghi atomic; trả fragment trạng thái `queued`. **Không gọi LLM.** |
| `POST /analysis/ai/<task_id>/rea-approve/` | Analyst approve REA proposal | Body: `proposal_hash`. Kiểm tra proposal hiện tại khớp `proposal_hash`, state `awaiting_rea_approval`, task/nonce khớp; ghi `ai/approval.json` (gồm `approved_by` = username, `approved_at`, `request_nonce`, `proposal_hash`, note optional). Single-use. |
| `POST /analysis/ai/<task_id>/rea-reject/` | Analyst từ chối REA | Ghi `rea_reject.json` hoặc cập nhật request state để worker hoàn tất pass 1 với `rea.status=rejected`; không gọi REA. |
| (Phase sau) `POST /analysis/ai/<task_id>/cancel/` | Huỷ job đang chạy | Chỉ khi cần; worker kiểm tra giữa các bước. |

Quy tắc bắt buộc khi tạo request:
- Kiểm tra task status `reported` (`TASK_REPORTED`, `lib/cuckoo/core/data/task.py:36`) và `storage/analyses/<task_id>/reports/report.json` (hoặc `.zip`) tồn tại.
- Kiểm tra TLP: nếu `RED` → không tạo request, trả panel `blocked` kèm lý do.
- Nếu state hiện tại là `queued`/`running_pass1`/`running_rea`/`running_pass2` → từ chối tạo request mới (hiển thị “đang chạy”); nếu `done`/`error`/`blocked` → cho phép re-run (nonce mới, ghi đè request hợp lệ; giữ backup/log nếu cần).
- `requested_by`: username CAPE WebUI (hoặc `anonymous` nếu auth tắt); `requested_at` UTC ISO8601.
- Ghi file atomic (`tmp` cùng dir + `os.replace`), tạo thư mục `ai/` nếu chưa có với permission đúng (xem mục 5).

## 3. Hai nút AI (hành vi UI)

| Nút (label tiếng Anh) | Mode | Điều kiện enable | Hành vi |
|---|---|---|---|
| **AI Analysis** | `ai_only` | Task `reported`, report tồn tại, TLP không phải RED, không có job active | Tạo request `ai_only`. Worker chạy pass 1 (LLM đọc report) → `done`, hoặc nếu AI thấy chưa đủ thông tin và cần REA → `rea_proposal` → `awaiting_rea_approval` để analyst xem/duyệt. |
| **AI + REA Analysis** | `ai_rea` | Như trên; nếu đã có kết quả pass 1 thì dùng lại/hiển thị rõ | Tạo request `ai_rea`. Worker chạy/đọc pass 1 với định hướng phân tích sâu; **AI tự quyết định** có cần REA không: đủ thông tin → `done` (`rea.status=not_needed`, không gọi REA); chưa đủ → `rea_proposal` → **dừng ở `awaiting_rea_approval`**. UI hiện modal duyệt plan; analyst bấm **Duyệt** mới ghi `approval.json`; worker mới staging + gọi REA + pass 2. |

Trạng thái nút:
- `idle`/`done`/`error`/`blocked`: hiện 2 nút (nếu không bị block TLP/thiếu report).
- `queued`/`running_pass1`/`running_rea`/`running_pass2`: disable cả 2 nút; hiện spinner + stage.
- `awaiting_rea_approval`: hiện card `REA proposal` + nút **Approve & Run REA** (mở modal xác nhận lần cuối) / **Reject**; không cho chạy lại AI khi đang chờ.
- Ghi chú D-014: AI quyết định có request REA hay không; nút `AI + REA Analysis` không ép gọi REA — nếu AI thấy đủ thông tin thì kết thúc `done` ngay.
- Sau khi approve: state chuyển `rea_approved` → `running_rea` → `running_pass2` → `done` (hoặc `error`); UI polling tiếp tục.

**Modal duyệt REA phải hiển thị rõ:**
- Target: loại (`sample gốc` / `dropped` / `CAPE payload`), tên file, sha256, size.
- Danh sách câu hỏi sẽ hỏi REA.
- Tool static sẽ dùng (allowlist) + max tool calls + timeout.
- Cảnh báo: “Thao tác này sẽ chạy Ghidra headless trên VM, tốn CPU/RAM; chỉ phân tích static, không chạy mẫu.”
- Nút **Approve** gửi `proposal_hash` hiện tại; nếu proposal đã đổi (worker cập nhật) → server từ chối (409/không tìm thấy proposal) và yêu cầu load lại.

## 4. Nội dung panel & trạng thái hiển thị

Header luôn có banner: **“AI draft — analyst phải verify. Nội dung có thể chứa dữ liệu do malware kiểm soát.”**

Các state (`state.json.state`):

| State | Hiển thị |
|---|---|
| `idle` (chưa có state file) | Mô tả ngắn + 2 nút + ghi chú TLP/không auto |
| `queued` | Pending badge, “Đang xếp hàng…” |
| `running_pass1` | Spinner, stage “AI đang phân tích report…” |
| `awaiting_rea_approval` | Kết quả pass 1 (nếu có) + card proposal + nút Approve/Reject |
| `rea_approved` | “Đã duyệt — chuẩn bị staging sample…” |
| `running_rea` | Spinner, stage “REA đang phân tích static…” (hiện tool call count nếu có) |
| `running_pass2` | Spinner, stage “AI tổng hợp kết quả REA…” |
| `done` | Kết quả đầy đủ (xem dưới) |
| `blocked` | Lý do (vd TLP:RED external bị chặn), không có nút chạy |
| `error` | Thông báo lỗi thân thiện + thời điểm + nút thử lại (2 nút) |

Kết quả `done` hiển thị (đọc từ `analysis.json`):
- Verdict badge: `malicious` / `suspicious` / `benign` / `inconclusive` + confidence + severity + rationale.
- Executive summary.
- Behavior chain (bước + evidence refs).
- Findings table: claim, evidence refs, confidence; claim `unsupported` được highlight.
- IOCs table: type, value, role (intrinsic/environmental/infrastructure), source, confidence; IOC `unverified` bị đánh dấu.
- MITRE ATT&CK table: technique_id, name, evidence refs.
- Malware family & config extraction summary.
- Detection notes (nếu có; chỉ là gợi ý cho analyst).
- Gaps & limitations; analyst verification checklist.
- REA section (nếu có): status, proposal đã duyệt, tool calls (tool, args_summary, duration, result_summary), findings + provenance.
- Meta footer: model, prompt_version, generated_at, tokens, redaction_profile, TLP, `ai_draft: true`, injection_flags (nếu có → cảnh báo màu vàng: “Phát hiện nội dung giống prompt injection trong evidence — đã bỏ qua khi phân tích”).

Tương tác:
- Evidence refs: hiển thị dạng badge/link nội bộ tới section report CAPE (vd `#signatures`, `#behavior`, `#network`, `#dropped`, hoặc text locator); không render URL/HTML từ dữ liệu untrusted.
- Nút “Re-run” sau `done`/`error` tạo request nonce mới; giữ lịch sử tối thiểu (analysis.json cũ có thể ghi đè; log giữ lịch sử).
- Nhãn nút cố định tiếng Anh: `AI Analysis`, `AI + REA Analysis` (D-014).
- Không có ô chat tự do trong MVP (nếu thêm sau, phải tuân thủ cùng security model + approval).

### Polling / HTMX

- Chỉ poll khi state đang active (`queued`, `running_*`, `rea_approved`): container `#ai-panel` có `hx-get="/analysis/ai/<task_id>/"`, `hx-trigger="every 2s"`, `hx-swap="outerHTML"` (hoặc tương đương), dừng khi state terminal (`done`/`error`/`blocked`/`awaiting_rea_approval`).
- Khi `awaiting_rea_approval`: không cần poll liên tục (hoặc poll chậm 5–10s để bắt proposal update); tránh reload modal khi đang mở.
- `GET /analysis/ai/<task_id>/` khi state active trả fragment có polling; khi idle không có polling.
- Tận dụng HTMX + Bootstrap đã có trong CAPE WebUI; không thêm JS framework.

## 5. Ownership & ghi file giữa WebUI (`cape`) và worker (`cape-ai`)

- `storage/analyses/<task_id>/ai/` tạo bởi UI (hoặc worker) với `chmod 2775` (group `cape`); worker user `cape-ai` thuộc group `cape`.
- UI ghi: `request.json`, `approval.json`, `rea_reject.json` (atomic, mode `0664` group `cape` hoặc `0644`).
- Worker ghi: `state.json`, `analysis.json`, `rea_raw/`, `logs/` (mode `0664`/`0640` group `cape`, không world-readable với dữ liệu nhạy cảm).
- Không ghi vào `reports/`, `binary`, DB của CAPE; không xoá file của CAPE.
- Nếu file không đọc được do permission → UI hiển thị lỗi rõ ràng; không `chmod 777`.

## 6. File & patch (đã implement — M2 DONE)

```text
cape.ai/webui/
├── README.md
├── analysis/ai_views.py            # GET panel, POST run/approve/reject; đọc/ghi file ai/; auth; atomic write
├── templates/analysis/ai/panel.html # fragment (autoescape; 2 nút tiếng Anh; modal approve; polling HTMX)
├── patches/README.md               # mô tả 2 file CAPEv2 được sửa
└── static/                         # (không cần hiện tại)
```

- `ai_views.py` **không** import thư viện LLM/MCP; chỉ dùng stdlib + Django. Không có secret trong file.
- Tất cả template dùng Django autoescape; không `|safe` với dữ liệu AI/evidence.
- Đã apply vào local `D:\FPT\CAPEv2-master` bằng `scripts/apply_webui.py` (idempotent): `web/analysis/ai_views.py`, `web/templates/analysis/ai/panel.html` được copy; `web/analysis/urls.py` + `web/templates/analysis/report.html` được patch.

## 7. Test (đã implement — 7 tests trong `worker/tests/test_webui.py`)

- GET `/analysis/ai/<id>/`: idle → có 2 nút tiếng Anh + không polling; task không tồn tại → 404.
- POST run: tạo `request.json` đúng schema/nonce; từ chối mode sai (400), TLP:RED (403), state active (409); polling xuất hiện khi queued.
- POST approve/reject: chỉ chấp nhận đúng `proposal_hash`/state `awaiting_rea_approval`; ghi `approved_by`/`approved_at`/`note`; hash sai → 409, không ghi file.
- Render `analysis.json` chứa `<script>alert(1)</script>` → HTML bị escape (`&lt;script&gt;`), raw payload không xuất hiện.
- `apply_webui.py`: dry-run không ghi; apply copy + patch; chạy lần 2 idempotent (`up-to-date`).
- Không test với dữ liệu/report thật; fixture synthetic; live test trên CAPE WebUI thật pending trên VM.
