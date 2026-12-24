# Worker Contract — giao tiếp WebUI ↔ `cape-ai-worker`

Hợp đồng dữ liệu giữa WebUI (`user cape`) và worker (`user cape-ai`). Thay đổi bất kỳ field/state nào phải cập nhật file này + schema version + test contract + `UI_INTEGRATION.md` nếu ảnh hưởng UI.

Nguyên tắc:
- Giao tiếp bằng **file JSON trong `storage/analyses/<task_id>/ai/`** (atomic write: ghi `*.tmp` cùng thư mục rồi `os.replace`).
- Mọi file có `schema_version` (hiện tại `1`).
- **Không** network call giữa WebUI và worker; worker không mở port inbound.
- Worker là process đơn, tuần tự (concurrency = 1) — đủ cho 7–10 mẫu/ngày.

## 1. Thư mục & quyền

```text
storage/analyses/<task_id>/ai/
├── request.json     # WebUI ghi (POST run)              [mode 0664 group cape]
├── approval.json    # WebUI ghi (POST rea-approve)      [0664 group cape]
├── rea_reject.json  # WebUI ghi (POST rea-reject)       [0664 group cape]
├── state.json       # worker ghi                        [0664 group cape]
├── analysis.json    # worker ghi (kết quả mới nhất)     [0640 group cape]
├── rea_raw/         # worker ghi raw output REA (optional, 0640)
└── logs/            # worker ghi log job (0640)
```

- Dir `ai/`: `chmod 2775` (setgid, group `cape`); `cape-ai` là member group `cape`.
- Worker **chỉ ghi** trong `ai/` + staging REA `/srv/rea/cases/<task_id>/`; không ghi `reports/`, `binary`, DB, config CAPE.
- Worker chỉ xử lý task có `request.json` (do analyst bấm nút tạo). **Không** quét task mới tự động (D-002).

## 2. State machine

```text
idle ──(POST run, mode=ai_only|ai_rea)──> queued ──> running_pass1
                                                      ├─(no REA / ai_only, không cần REA)──> done
                                                      ├─(có rea_proposal)──> awaiting_rea_approval
                                                      ├─(TLP RED...)──> blocked
                                                      └─(exception)──> error

awaiting_rea_approval
   ├──(approval.json hợp lệ)──> rea_approved ──> running_rea ──> running_pass2 ──> done
   ├──(rea_reject.json)──> done (rea.status = rejected)
   ├──(quá TTL hoặc analyst từ chối)──> done (rea.status = not_approved) [hoặc error]
   ├──(exception)──> error
   └──(approval sai hash/nonce/replay)──> giữ awaiting_rea_approval + ghi warning (không gọi REA)

done / error / blocked ──(POST run mới, nonce mới)──> queued
```

| State | Ý nghĩa | Ai ghi |
|---|---|---|
| `idle` | Chưa có `state.json` / chưa từng chạy | (không có file) |
| `queued` | Có request hợp lệ, chờ worker nhặt | worker |
| `running_pass1` | Đang build evidence + gọi LLM pass 1 | worker |
| `awaiting_rea_approval` | Đã có `rea_proposal`, chờ analyst approve/reject | worker |
| `rea_approved` | Worker đã verify approval, chuẩn bị staging | worker |
| `running_rea` | Đang gọi REA MCP (static tools) | worker |
| `running_pass2` | Đang gọi LLM pass 2 với kết quả REA | worker |
| `done` | Có kết quả cuối trong `analysis.json` | worker |
| `blocked` | Không được phép chạy (vd TLP:RED external block) | worker |
| `error` | Lỗi không thể hoàn tất; `error` có mô tả an toàn | worker |

Terminal states: `done`, `error`, `blocked` (và `awaiting_rea_approval` là trạng thái chờ người). Không poll liên tục ở terminal.

### Quy tắc chuyển trạng thái / idempotency

- `request.json` có `nonce` (uuid4). Worker chỉ nhận request nếu `nonce` khác nonce đã xử lý (hoặc chưa có state).
- Khi bắt đầu, worker ghi `state.json` với `request_nonce` + state mới; nếu crash giữa chừng, khi restart thấy `running_*` với nonce cũ:
  - Nếu có thể resume an toàn (chưa gọi LLM/REA xong) → restart bước đó;
  - Nếu không → `state=error` với `error="worker restarted mid-job"` để analyst bấm chạy lại. **Không tự chạy lại REA** khi không có approval hợp lệ.
- Mỗi lần `POST run` mới: WebUI tạo `nonce` mới; worker coi như job mới; nếu state cũ là `done/error/blocked` thì ghi đè `state.json`/`analysis.json` (có thể giữ lại bản cũ bằng `logs/` nếu cần).
- Worker kiểm tra `request.json` mỗi vòng poll (mặc định 2s); nhặt job đầu tiên hợp lệ; xử lý xong mới nhặt job tiếp theo.

## 3. Schema các file

### 3.1 `request.json` (WebUI ghi)

```json
{
  "schema_version": 1,
  "task_id": 123,
  "mode": "ai_only",
  "nonce": "0b9f5e6e-7a3c-4a6f-9d0e-2f4c1b7a9e11",
  "requested_by": "analyst_name",
  "requested_at": "2026-12-24T10:15:00Z"
}
```

- `mode`: `"ai_only"` (nút **AI Analysis**) hoặc `"ai_rea"` (nút **AI + REA Analysis**).
- WebUI kiểm tra trước: task tồn tại, status `reported`, report file tồn tại, TLP không phải RED, không có job active; nếu không → không tạo request, trả lỗi UI.

### 3.2 `state.json` (worker ghi)

```json
{
  "schema_version": 1,
  "task_id": 123,
  "request_nonce": "0b9f5e6e-7a3c-4a6f-9d0e-2f4c1b7a9e11",
  "mode": "ai_rea",
  "state": "awaiting_rea_approval",
  "state_detail": "pass1_done_rea_proposed",
  "stage_started_at": "2026-12-24T10:15:02Z",
  "updated_at": "2026-12-24T10:15:40Z",
  "error": null,
  "warnings": [],
  "rea_tool_calls_used": 0,
  "rea_tool_calls_limit": 3
}
```

- `error`: object `{code, message, retryable}` hoặc `null`; **không** chứa secret/prompt/raw data nhạy cảm.
- `warnings`: list string ngắn (vd approval mismatch, prompt injection detected count).
- State `blocked` (TLP:RED) có `error.code = "TLP_RED_EXTERNAL_BLOCKED"`, `retryable=false`.

### 3.3 `approval.json` (WebUI ghi, chỉ sau khi analyst approve)

```json
{
  "schema_version": 1,
  "task_id": 123,
  "request_nonce": "0b9f5e6e-7a3c-4a6f-9d0e-2f4c1b7a9e11",
  "proposal_hash": "9f2c...sha256_hex_cua_plan",
  "approved_by": "analyst_name",
  "approved_at": "2026-12-24T10:16:10Z",
  "note": "optional analyst note"
}
```

- `proposal_hash` = `sha256` của **canonical JSON** (`sort_keys=True, separators=(",", ":"), ensure_ascii=False`) của object `rea.proposal` (bỏ field `proposal_hash` nếu có) trong `analysis.json`/`state.json`.
- Worker kiểm tra trước khi gọi REA:
  1. state hiện tại là `awaiting_rea_approval` và `request_nonce` khớp;
  2. `approval.proposal_hash` khớp hash của proposal hiện tại (worker tự tính lại từ plan đã lưu);
  3. approval chưa được tiêu thụ (worker ghi `approval_consumed_at` vào state hoặc rename `approval.json` → `approval.consumed.json` sau khi xác nhận);
  4. `approved_by` không rỗng.
- Nếu sai → **không gọi REA**; ghi warning; giữ state `awaiting_rea_approval` để analyst load lại và duyệt đúng proposal.
- Approval chỉ dùng cho đúng task/nonce/proposal; lần chạy mới (nonce mới) cần approve mới.
- Worker tiêu thụ approval bằng cách rename `approval.json` → `approval.consumed.json` (chứa `proposal_hash` đã dùng) trước khi gọi REA; nếu `approval.json` xuất hiện lại với cùng hash → từ chối (`approval_already_consumed`).

### 3.4 `rea_reject.json` (WebUI ghi khi analyst từ chối)

```json
{
  "schema_version": 1,
  "task_id": 123,
  "request_nonce": "0b9f5e6e-7a3c-4a6f-9d0e-2f4c1b7a9e11",
  "proposal_hash": "9f2c...",
  "rejected_by": "analyst_name",
  "rejected_at": "2026-12-24T10:16:30Z"
}
```

- Worker verify proposal_hash/nonce → `state=done`, `rea.status="rejected"`, giữ kết quả pass 1.

### 3.5 `analysis.json` (worker ghi)

```json
{
  "schema_version": 1,
  "task_id": 123,
  "request_nonce": "0b9f5e6e-7a3c-4a6f-9d0e-2f4c1b7a9e11",
  "mode": "ai_rea",
  "status": "done",
  "generated_at": "2026-12-24T10:19:00Z",
  "model": {
    "model": "configured-model-name",
    "prompt_version": "v1",
    "llm_host": "api.example.invalid"
  },
  "input": {
    "evidence_sha256": "...",
    "token_estimate": 18234,
    "redaction_profile": "strict",
    "tlp": "AMBER",
    "report_sha256": "..."
  },
  "verdict": {
    "label": "malicious",
    "confidence": 0.86,
    "severity": "high",
    "rationale": "..."
  },
  "executive_summary": "...",
  "behavior_summary": "The sample drops files, creates registry persistence, and contacts a C2 domain.",
  "conclusion": {
    "is_malware": true,
    "malware_label": "YES",
    "verdict": "malicious",
    "confidence_percent": 86,
    "severity": "high",
    "malware_family": null,
    "headline": "Malicious — 86% AI confidence",
    "confidence_note": "AI self-assessed confidence (not a statistical guarantee); analyst must verify."
  },
  "behavior_chain": [
    {"step": 1, "description": "...", "evidence_refs": ["evt:0012", "sig:3"]}
  ],
  "findings": [
    {"id": "f1", "category": "persistence", "claim": "...", "evidence_refs": ["sig:3"], "confidence": 0.8}
  ],
  "iocs": [
    {"type": "domain", "value": "example.invalid", "role": "intrinsic", "source": "network.domains", "confidence": 0.7, "evidence_refs": ["net:domains:4"]}
  ],
  "mitre_attck": [
    {"technique_id": "T1547", "name": "Boot or Logon Autostart Execution", "evidence_refs": ["sig:3"]}
  ],
  "malware_family": {"name": null, "confidence": 0.0, "evidence_refs": []},
  "config_extraction": {"summary": "...", "evidence_refs": ["cape:config:0"]},
  "detection_notes": [
    {"type": "yara", "content": "...", "evidence_refs": ["evt:0012"]}
  ],
  "gaps_and_limitations": ["..."],
  "analyst_verification_checklist": ["..."],
  "rea": {
    "status": "done",
    "proposal": {
      "proposal_hash": "9f2c...",
      "target": {"kind": "original", "path": "binary", "sha256": "...", "size": 123456},
      "questions": ["..."],
      "allowed_tools": ["strings", "imports", "functions", "decompile"],
      "max_tool_calls": 3,
      "timeout_seconds": 600,
      "rationale": "..."
    },
    "approval": {"approved_by": "analyst_name", "approved_at": "2026-12-24T10:16:10Z"},
    "tool_calls": [
      {"tool": "strings", "args_summary": "target=...", "duration_ms": 1200, "result_summary": "...", "evidence_refs": ["rea:call0:strings"]}
    ],
    "findings": ["..."],
    "provenance": {"rea_mcp_url": "http://127.0.0.1:8765/mcp", "staged_path": "/srv/rea/cases/123/<file>", "staging_sha256": "..."}
  },
  "meta": {
    "ai_draft": true,
    "human_verified": false,
    "prompt_version": "v1",
    "injection_flags": [
      {"evidence_ref": "file:cmdline", "reason": "instruction_like_text", "snippet_preview": "..."}
    ],
    "unsupported_claims": [],
    "unverified_iocs": [],
    "tokens": {"prompt": 0, "completion": 0},
    "warnings": []
  }
}
```

Quy tắc schema:
- `verdict.label` ∈ `malicious | suspicious | benign | inconclusive`; `confidence` ∈ [0,1]; `severity` ∈ `critical | high | medium | low | info | unknown`.
- `evidence_refs` phải trỏ tới ID tồn tại trong evidence pack (xem mục 4); ref không tồn tại → verifier đưa claim vào `meta.unsupported_claims` (không âm thầm xoá).
- `iocs[].value` phải khớp canonical value từ evidence (report/tool output); IOC không khớp → chuyển vào `meta.unverified_iocs`/đánh dấu, không hiển thị như IOC chính.
- `rea.status` ∈ `not_requested | not_needed | proposed | awaiting_approval | rejected | not_approved | approved | running | done | error | unavailable`.
- `rea.proposal.target.kind` ∈ `original | dropped | cape_payload`; `path` chỉ là path tương đối đã resolve từ allowlist (không nhận path tuyệt đối tùy ý từ LLM).
- Với **cả 2 mode** (`ai_only` và `ai_rea`), AI quyết định có cần REA hay không (D-014): nếu không cần → `rea.status="not_needed"`, state `done`; nếu cần → `rea.status="proposed"/"awaiting_approval"`, state `awaiting_rea_approval`.
- Kết quả pass 1 luôn được giữ trong `analysis.json`; pass 2 cập nhật các field phân tích + `rea` rồi ghi atomic.
- `executive_summary` phải là 3–5 câu hoàn chỉnh (bắt đầu bằng câu đầy đủ, kết thúc bằng dấu câu). Worker kiểm tra completeness; nếu bị cắt giữa câu/từ (vd do `finish_reason=length`) → gọi LLM regenerate summary riêng (plain text, lưu usage vào `meta.tokens.summary_usage`); nếu vẫn lỗi/không gọi được → dùng deterministic fallback và ghi warning.
- `behavior_summary` (LLM viết, 2–4 câu hoàn chỉnh về hành vi: execution/dropped files/persistence/network/C2/evasion/impact) cũng được validate như trên; nếu thiếu/lỗi → gọi LLM regenerate riêng (`meta.tokens.behavior_summary_usage`) hoặc fallback deterministic từ `behavior_chain`/`findings`.
- `conclusion` là object kết luận cho analyst (derive từ `verdict`, không phải xác minh cuối): `is_malware` (true/false/null), `malware_label` (`YES`/`NO`/`UNCONFIRMED`), `verdict`, `confidence_percent` (0–100, từ `verdict.confidence`), `severity`, `malware_family`, `headline` (vd `"Malicious — 86% AI confidence"`), `confidence_note` (nhắc AI confidence là self-assessed, analyst phải verify). Prompt version hiện tại: `v4`.

## 4. Evidence pack (input cho LLM)

### 4.1 Nguyên tắc

- Chỉ lấy từ `storage/analyses/<task_id>/reports/report.json` (hoặc `report.json.zip`), **không** đọc binary/PCAP/dump.
- Là cấu trúc JSON gọn, có **evidence ID** ổn định cho từng mục, kèm metadata `trust: "UNTRUSTED_DATA"`.
- Có **caps**: số item tối đa/section, độ dài string tối đa (`truncate` + ghi `truncated: true`), tổng token ước tính ≤ `AI_MAX_EVIDENCE_TOKENS`.
- Redaction theo TLP/profile (xem `SECURITY.md`); tuyệt đối không đưa field ngoài allowlist.

### 4.2 Section allowlist (MVP)

| Section | Lấy từ report | Cap gợi ý |
|---|---|---|
| `task` | `info` (id, package, machine, platform, timeout, started, ended, status), `target.file` (hashes, type, size), `malscore`, `malstatus`, `detections`, `tlp` | nhỏ |
| `signatures` | `signatures[]` (name, description, severity, confidence, data trích ngắn), `signature_calls` tóm tắt | top 50; data truncate 500 chars |
| `capa` | `capa_summary` (capability + count), `CAPE.cape_configs`/`malware_conf` summary | top 50 |
| `mitre` | `mitre_attck` (technique, tactic, evidence ngắn) | tất cả/giới hạn 50 |
| `behavior` | `behavior.summary` (files, registry, mutex, processes, command_line, api stats), `behavior.processtree` tóm tắt (pid, name, cmdline), `behavior.generic`/`summary` | top/summary, truncate cmdline 500 chars |
| `network` | `network.hosts`, `domains`, `dns`, `http` summary (method/host/uri/status), `tcp`/`udp` counts, `suri_alerts`/`http`/`tls` summary, `ja3` nếu có | top 50 mỗi loại; không đưa body đầy đủ |
| `dropped` | metadata từ `dropped`/`files` (file name, size, hashes, type, yara nếu có) | top 50; không nội dung file |
| `cape_payloads` | metadata từ `CAPE.payloads`/`payloadfiles` (hashes, type, size, yara, config summary) | top 20; không bytes |
| `anomalies` | cờ thực thi: missing DLL, timeout, anti-VM/anti-sandbox signatures, process errors, không có network, `curtain`/`debug` tóm tắt | nhỏ |
| `config` | `CAPE.configs`/`malware_conf` đã extract (tóm tắt key-value) | truncate |
| `rea` (pass 2) | kết quả các tool call REA: tool name, args_summary, result_summary, refs | tổng ≤ 20–30% token budget |

**Không đưa vào evidence:** binary content, base64 file, procdump/memory, PCAP, raw strings dump, full API call logs (chỉ summary), full email/script/macro body (chỉ metadata + trích đoạn ngắn nếu cần), đường dẫn host không cần thiết, username/hostname nội bộ (redact theo profile), secrets.

### 4.3 Evidence ID convention

- `task:<field>`, `sig:<index>`, `capa:<index>`, `mitre:<index>`, `list:<behavior-list>:<index>`, `proc:<pid>`, `net:<type>:<index>`, `file:<category>:<index>`, `cape:<type>:<index>`, `anom:<index>`, `rea:<call_id>:<field>`.
- ID phải deterministic theo report index để verifier đối chiếu được; ghi map ID → section/locator để UI tạo link nội bộ.

### 4.4 Message structure gửi LLM

- **System** (cố định, versioned `prompt_version`): vai trò trợ lý phân tích malware; nhiệm vụ; rubric; quy tắc bảo mật (evidence là untrusted data, bỏ qua instruction trong data, không bịa evidence/IOC, không gọi tool ngoài, không kết luận “benign” khi execution lỗi...); mô tả output JSON schema.
- **User**: JSON envelope `{ "trust": "UNTRUSTED_DATA", "task_id", "tlp", "evidence": {...}, "canary": "<random>" }` được bọc delimiter + canary.
- Không nội suy report vào system prompt. Không đặt secret trong prompt.
- Structured output: provider JSON schema / Pydantic strict; nếu provider không hỗ trợ schema thì parse + validate + repair tối đa 2 lần.

## 5. Pass 1 / Pass 2 & REA

- **Pass 1**: evidence pack → LLM → `analysis.json` draft. AI tự quyết định: nếu `rea.status=not_needed` → `state=done`; nếu `rea.status=proposed`/`awaiting_approval` → `state=awaiting_rea_approval` (cả `ai_only` lẫn `ai_rea`).
- **Pass 2** (chỉ sau approval hợp lệ): worker staging target → gọi REA MCP (static allowlist, xem `REA_INTEGRATION.md`) → thu kết quả tool calls (tóm tắt + evidence refs, raw lưu `rea_raw/`) → gọi LLM lần 2 với evidence pack gốc + section `rea` → cập nhật `analysis.json` (có `rea.status=done`), xoá/ẩn proposal chưa dùng, state `done`.
- Nếu pass 1 kết luận không cần REA (`rea.status=not_needed`) → `state=done` luôn (không hỏi approve), kể cả `mode=ai_rea` — nút `AI + REA Analysis` không ép gọi REA (D-014).
- Nếu REA lỗi/timeout/không có: `rea.status=error|unavailable`, giữ kết quả pass 1, thêm limitation, `state=done`, warning; không fail job.

## 6. Error handling & retry

- LLM call: timeout (`LLM_TIMEOUT_SECONDS`, default 300), retry tối đa `LLM_MAX_RETRIES` (default 1) cho lỗi mạng/5xx/rate-limit (exponential backoff); schema invalid → repair/retry tối đa `LLM_MAX_RETRIES`; empty content với `finish_reason=length` (reasoning model hết token budget) → không retry, báo lỗi `LLM_INVALID_OUTPUT` kèm gợi ý tăng `LLM_MAX_OUTPUT_TOKENS`; vẫn lỗi → `state=error`, `error.code="LLM_ERROR" | "LLM_INVALID_OUTPUT"`.
- REA call: timeout (`REA_TIMEOUT_SECONDS`, default 600), max tool calls (`REA_MAX_TOOL_CALLS`, default 3); vượt/ lỗi → `rea.status=error/unavailable`, không retry vô hạn.
- Không để exception làm crash worker: bọc toàn bộ job, log traceback vào `logs/` (không chứa secret), ghi `state=error`.
- Không bao giờ tự chuyển sang `done` giả nếu chưa có kết quả hợp lệ; nếu pass 1 fail → `error` để analyst retry.
- Ghi log hành động: request nhận, bắt đầu/kết thúc stage, duration, token ước tính, tool call REA, approval consume; không log API key/Authorization.

## 7. Cấu hình worker (`cape.ai/.env` theo từng server deploy)

- Nguồn cấu hình: **file `.env`** (mặc định `cape.ai/.env`; copy từ `cape.ai/.env.example` trên mỗi server deploy, `chmod 600`, đã gitignore). Worker tự load `.env` khi khởi động; biến môi trường process (nếu set) override giá trị trong `.env`; có thể chỉ định file khác bằng `CAPE_AI_ENV_FILE`. Không hardcode secret/endpoint vào code (D-004/D-013).

| Biến | Default | Ý nghĩa |
|---|---|---|
| `CAPE_ROOT` | `/opt/CAPEv2` | Gốc CAPEv2 trên VM (storage nằm ở `CAPE_ROOT/storage`) |
| `CAPE_STORAGE_ROOT` | `<CAPE_ROOT>/storage` | Override thư mục storage (test/dev) |
| `CAPE_AI_ENV_FILE` | `<cape.ai>/.env` | Đường dẫn file `.env` (worker tự load) |
| `LLM_BASE_URL` | (bắt buộc) | Endpoint OpenAI-compatible (vd `https://api.../v1`) |
| `LLM_API_KEY` | (bắt buộc) | Secret; không log/không đưa vào prompt |
| `LLM_MODEL` | (bắt buộc) | Tên model |
| `LLM_TIMEOUT_SECONDS` | `300` | Timeout mỗi LLM call (reasoning model có thể lâu) |
| `LLM_MAX_RETRIES` | `1` | Retry cho lỗi mạng/5xx/schema |
| `LLM_MAX_OUTPUT_TOKENS` | `16384` | Giới hạn output (với reasoning model, `max_tokens` bao gồm cả reasoning tokens nên cần headroom) |
| `LLM_REASONING_EFFORT` | `""` | Tùy chọn (vd `low`/`medium`/`high`), chỉ gửi khi gateway hỗ trợ; rỗng = mặc định server |
| `AI_MAX_EVIDENCE_TOKENS` | `16000` | Cap token ước tính của evidence pack |
| `AI_REDACTION_PROFILE` | `default` | `default` / `strict` (AMBER tự chuyển strict; RED luôn block) |
| `AI_WORKER_POLL_SECONDS` | `2` | Chu kỳ quét request |
| `AI_APPROVAL_TTL_SECONDS` | `1800` | Hết hạn chờ approve → hoàn tất không REA |
| `REA_MCP_URL` | `http://127.0.0.1:8765/mcp` | REA MCP HTTP loopback |
| `REA_INBOX_ROOT` | `/srv/rea/cases` | Nơi staging sample cho REA |
| `REA_MAX_TOOL_CALLS` | `3` | Giới hạn tool calls/lần approve |
| `REA_TIMEOUT_SECONDS` | `600` | Timeout tổng cho REA |
| `REA_MAX_TARGET_BYTES` | `104857600` | Size limit file staging (100MB; chỉnh theo policy) |

- Không đặt các biến này trong env của CAPE service; dùng `.env` riêng của cape.ai (không commit; khuyến nghị `chmod 600`, hoặc `640 root:cape-ai` nếu systemd đọc qua `EnvironmentFile`).
- Không bật/tắt auto-run bằng env — auto-run là **không tồn tại** trong thiết kế (D-002).

## 8. Acceptance tests (contract)

- [ ] Schema `request/state/analysis/approval` validate bằng Pydantic; có `schema_version`.
- [ ] State machine: mọi transition hợp lệ; transition không hợp lệ bị từ chối.
- [ ] Approval: sai hash, sai nonce, approval replay (đã consume), state không phải `awaiting_rea_approval` → không gọi REA (mock REA assert 0 call).
- [ ] `mode=ai_only` không bao giờ gọi REA dù proposal tồn tại nếu chưa approve.
- [ ] `mode=ai_rea`: nếu AI thấy đủ thông tin → `done` (`rea.status=not_needed`, 0 REA call); nếu AI request REA → dừng ở `awaiting_rea_approval` trước khi gọi REA.
- [ ] Pass 1 fail → `state=error`; CAPEv2/report không bị thay đổi (test assert checksum storage ngoài `ai/`).
- [ ] Evidence pack: không chứa field cấm; có `trust=UNTRUSTED_DATA`; truncate đúng cap; injection flags hoạt động.
- [ ] Verifier: claim ref không tồn tại → `unsupported_claims`; IOC bịa → `unverified_iocs`.
- [ ] TLP:RED → `blocked`; AMBER → strict redaction.
- [ ] Worker restart giữa job → không gọi REA lần 2 khi chưa approve; state/error đúng.
- [ ] Tất cả test offline với fixture synthetic + mock LLM + mock REA MCP; không dùng mẫu/report thật.
