# Project Status — cape.ai

**Cập nhật:** 2026-12-24
**Phase hiện tại:** Phase 3 — **M1 + M2 + M3 + M4 (scripts/unit) implemented; 74 tests offline pass.** VM đã deploy và chạy thử; bản sửa executive summary + thêm `behavior_summary`/`conclusion` (LLM-written, prompt v4) đang chờ pull/deploy trên VM.

## 1. Đã chốt (xem `DECISIONS.md`)

- D-001: CAPEv2 + AI sidecar cùng Ubuntu VM; 1 UI CAPE WebUI; tab AI mỏng.
- D-002: Không auto-analysis; chỉ chạy khi analyst bấm nút.
- D-003: 2 nút nhãn tiếng Anh (`AI Analysis` = `ai_only`, `AI + REA Analysis` = `ai_rea`); AI tự quyết định có request REA hay không; mọi lần gọi REA phải qua analyst approve (bind `proposal_hash`).
- D-004: LLM external OpenAI-compatible; secrets trong `cape.ai/.env` theo từng server; TLP:RED block external, AMBER strict redaction.
- D-005: Không dùng `D:\FPT\AI Sandbox` làm runtime/UI; được tái sử dụng/adapt code hữu ích vào `cape.ai/` (D-015).
- D-006: Anti prompt injection defense-in-depth bắt buộc.
- D-007: Evidence pack lọc; không gửi binary/dump/PCAP/full strings.
- D-008: Artifact JSON trong `storage/analyses/<task_id>/ai/`; MVP không DB migration.
- D-009: REA MCP HTTP loopback static-only; staging read-only; limits.
- D-010: Code mới trong `cape.ai/`; CAPEv2 core chỉ glue tối thiểu.
- D-011: Không dữ liệu thật trong repo; test dùng fixture synthetic/mock.
- D-012: Docs tiếng Việt + cập nhật mỗi session.
- D-013: Secrets/config deploy trong `cape.ai/.env` (tạo từ `.env.example`, không commit/hardcode).
- D-014: Nhãn UI tiếng Anh + AI quyết định REA.
- D-015: Tái sử dụng/adapt code hữu ích từ AI Sandbox cũ.

## 2. Đã hoàn thành

### Phase 0 — Docs & scaffold (2026-12-24) — DONE

- [x] Thư mục `cape.ai/`, `.env.example`, `.gitignore`, `README.md`, `AGENTS.md`, bộ docs `docs/*.md`, README từng thư mục.

### M1 — Worker MVP (2026-12-24) — DONE

`cape.ai/worker/` (uv project riêng, Python 3.14; package `cape_ai`):

- [x] `config.py` — load `cape.ai/.env` + process env override; `Settings.validate_for_llm()`.
- [x] `schemas.py` — Pydantic models (`request/state/approval/rea_reject/analysis`, `LLMDraft`, `ReaProposal`, ...), `schema_version=1`.
- [x] `storage.py` — atomic JSON trong `storage/analyses/<task_id>/ai/`, validate schema, permission setgid/0640.
- [x] `report_reader.py` — đọc `reports/report.json` hoặc `report.json.zip`, `report_sha256`.
- [x] `evidence.py` — allowlist + evidence IDs + caps/truncate + token budget trim + `evidence_sha256`; loại binary/dump/PCAP/raw strings.
- [x] `redaction.py` — TLP normalize/policy (RED block, AMBER strict, missing→AMBER), redaction default/strict.
- [x] `injection_scan.py` — heuristic flags + strip hidden unicode/control chars.
- [x] `prompts.py` — system prompt v1 chống injection, schema output, rubric, REA decision; envelope canary random; pass2 template.
- [x] `llm.py` — OpenAI-compatible client (httpx), structured JSON validate, retry/backoff, fallback `response_format`, không log key.
- [x] `verifier.py` — evidence refs (`unsupported_claims`) + IOC provenance (`unverified_iocs`).
- [x] `rea.py` (phần M1) — static allowlist, target resolution, proposal hash, `verify_approval`.
- [x] `worker.py` + `__main__.py` — file-driven job loop, state machine pass 1, TLP block, AI quyết định REA, CLI `python -m cape_ai [--once]`.

### M2 — WebUI tab + 2 nút tiếng Anh (2026-12-24) — DONE (offline tested)

- [x] `cape.ai/webui/analysis/ai_views.py` — GET panel (read-only, không gọi AI), POST run/rea-approve/rea-reject; auth theo `WEB_AUTHENTICATION` (dùng `conditional_login_required` nếu có); atomic write; TLP check; proposal hash verify.
- [x] `cape.ai/webui/templates/analysis/ai/panel.html` — banner “AI draft — analyst must verify”, 2 nút `AI Analysis` / `AI + REA Analysis`, trạng thái + polling HTMX 2s khi active/waiting, card proposal + modal Approve & Run REA / Reject, render đầy đủ verdict/summary/behavior chain/findings/IOCs/MITRE/config/detection notes/gaps/checklist/REA/tool calls/meta; Django autoescape toàn bộ, không `|safe`.
- [x] `cape.ai/scripts/apply_webui.py` (idempotent, `--dry-run`) — copy `ai_views.py` + `panel.html`, patch `web/analysis/urls.py` (import + 4 routes) và `web/templates/analysis/report.html` (nav pill + tab pane).
- [x] **Đã apply vào local `D:\FPT\CAPEv2-master`**: thêm `web/analysis/ai_views.py`, `web/templates/analysis/ai/panel.html`; sửa `web/analysis/urls.py`, `web/templates/analysis/report.html`.

### M3 — REA approval + MCP execution (2026-12-24) — DONE (offline tested)

- [x] `rea.py` (phần M3):
  - `ReaMcpClient` (fastmcp Client lazy import, list_tools/call_tool, parse structured content, allowlist check trước khi gọi; test với FastMCP server giả lập).
  - `select_tools` — chỉ chọn path-based static tools ∈ `proposal.allowed_tools` ∩ allowlist ∩ available, bounded bởi `REA_MAX_TOOL_CALLS`.
  - `stage_target_for_rea` — resolve target an toàn (chặn path traversal/absolute/symlink dropped), check size/hash/size khớp proposal, copy một chiều vào `REA_INBOX_ROOT/<task_id>/<sha12>-<name>` (read-only 0444), verify hash sau copy; `cleanup_staged` xoá staging sau job.
  - `execute_rea_plan` — list_tools → bounded static tools với `{"path": staged}` → timeout deadline; lưu `tool_calls` + `evidence_refs` (`rea:<idx>:<tool>`) + raw vào `ai/rea_raw/` (0640) + provenance (`rea_mcp_url`, `staged_path`, `staging_sha256`, `target`) → cleanup trong `finally`.
- [x] `worker.py` (phần M3):
  - `_handle_awaiting_rea`: xử lý `rea_reject.json` (verify task/nonce/hash → done `rea_rejected`), `approval.json` (verify đầy đủ; từ chối sai hash/nonce/replay/consumed; consume bằng rename `approval.json` → `approval.consumed.json`), TTL expiry (`AI_APPROVAL_TTL_SECONDS` → `not_approved`).
  - `_run_rea_flow`: state `rea_approved` → `running_rea` → gọi REA → `running_pass2` → build evidence + `rea` section → LLM pass 2 → verifier (với combined evidence) → `analysis.json` final (`rea.status=done`, approval summary, tool_calls, findings, provenance) → state `done` `rea_done`.
  - Degradation: REA unavailable/timeout/tool error → giữ pass 1, `rea.status=unavailable|error`, warning, state `done` `rea_failed_kept_pass1`; pass 2 LLM fail → state `error` + `rea.status=error`; worker restart giữa phase REA → `WORKER_RESTARTED_REA_PHASE` (không tự gọi REA lại khi approval đã consume).
- [x] Test với `FakeReaClient`: approval sai hash/replay → 0 REA call; reject → không REA; valid approval → bounded tool calls, staging đúng nội dung/tồn tại trong lúc gọi + cleanup sau job, approval consumed, pass 2 nhận REA results; forbidden tools bị lọc; timeout/TTL; unavailable/tool error degrade; pass2 fail error.

### M4 — Hardening & deploy artifacts (2026-12-24) — DONE (chưa live-test trên VM)

- [x] `systemd/cape-ai.service` — user `cape-ai` group `cape`, `EnvironmentFile=-/opt/CAPEv2/cape.ai/.env`, `ReadWritePaths=-/opt/CAPEv2/storage/analyses -/srv/rea/cases`, hardening (`NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `ProtectKernel*`, `RestrictAddressFamilies`, `CapabilityBoundingSet=`, `MemoryMax=4G`, `CPUQuota=50%`, `TasksMax=128`).
- [x] `scripts/install_worker.sh` — tạo user `cape-ai` (group `cape`), `uv sync --extra rea`, giữ nguyên `.env` hiện có / tạo từ `.env.example` (640 root:cape), cài unit + enable; đã check cú pháp `bash -n`.
- [x] Cập nhật `docs/DEV_WORKFLOW.md` quy trình deploy + egress/firewall thủ công; `docs/SECURITY.md` §7 đánh dấu các test đã pass.
- [ ] Live trên VM (chưa làm): sync repo, chạy `apply_webui.py`/`install_worker.sh`, `systemd-analyze security`, cấu hình egress allowlist, test LLM thật, test REA MCP thật, E2E với EICAR/benign/mẫu thật (không copy output thật về repo).

## 3. Test results (offline)

Lần chạy gần nhất (2026-12-24): **74 passed** (`pytest -q`), `ruff check src tests`: **All checks passed!**, `bash -n scripts/install_worker.sh`: OK, CLI smoke `python -m cape_ai --once` (storage rỗng): processed 0 request(s).

Phân bổ:
- M1: config/storage/report/evidence/redaction/injection/verifier/LLM/worker/REA policy + `test_summary.py` / `test_summary_llm.py` (executive summary + behavior summary validation/regeneration/fallback, conclusion mapping).
- `test_webui.py` — M2 Django views/template/escape/conclusion card/apply script.
- `test_worker_rea.py` — M3 approval/REA/pass2/degradation/staging/timeout.
- `test_rea_mcp.py` — M3 FastMCP fake server (`importorskip("fastmcp")`).

Chạy test:

```bash
cd D:/FPT/CAPEv2-master/cape.ai/worker
python -m venv .venv
.venv/Scripts/python.exe -m pip install "pydantic>=2,<3" "httpx>=0.27,<1" "python-dotenv>=1,<2" "pytest>=8,<10" "Django>=5.2,<6" "fastmcp>=2"
.venv/Scripts/python.exe -m pytest -q
```

Trên VM (uv): `cd /opt/CAPEv2/cape.ai/worker && uv sync --extra rea --all-groups && uv run pytest -q` (pyproject đã khai báo `dependency-groups.dev` gồm pytest/ruff/Django/fastmcp).

## 4. Việc cần làm ngay (Next)

1. **Live deploy/test trên VM** theo `docs/DEPLOY_VM.md`: clone private repo `mjolnirvippro/CAPEv2-AI` lên VM (`/opt/cape-ai-src`), tạo `.env` thật (không commit), chạy `cape.ai/scripts/deploy_vm.sh`, `systemctl enable --now cape-ai`, restart `cape-web`. Update sau này: `git pull` + `deploy_vm.sh`.
2. Chốt danh sách tool REA thực tế trên VM (`list_tools`) với allowlist trong `rea.py`; nếu tên tool khác → cập nhật `PATH_BASED_TOOLS`/`DEFAULT_ALLOWED_TOOLS` + test.
3. Live test LLM endpoint + UI flow: `AI Analysis` (done), `AI + REA Analysis` (proposal → approve → `running_rea` → `done`); kiểm tra file `approval.consumed.json`, staging cleanup, `rea_raw`.
4. `systemd-analyze security cape-ai.service`, kiểm tra egress allowlist; test failure modes (LLM down, REA down).
5. Cân nhắc bổ sung: lịch sử nhiều lần chạy AI (hiện ghi đè `analysis.json` mới nhất + `rea_raw`/logs), retention `ai/`/`rea_raw`, test UI thêm trên CAPE WebUI thật với `WEB_AUTHENTICATION=true`.

## 5. Open questions / cần chốt khi deploy

- Model LLM thật + context window/token budget (`LLM_MODEL`, `AI_MAX_EVIDENCE_TOKENS`) — set trong `.env` trên VM.
- Danh sách tool static chính xác của REA MCP trên VM (query `list_tools` trong M3 live test).
- Policy cleanup staging REA: hiện worker **xoá** staging sau mỗi job (provenance vẫn ghi `staged_path` đã xoá).
- Retention `ai/logs/`, `rea_raw/`.
- Có cần lưu lịch sử nhiều lần chạy AI không (MVP: kết quả mới nhất + raw REA).

## 6. Ghi chú môi trường (từ deploy CAPEv2/REA trước)

- CAPEv2 snapshot 2026-12-23 (không `.git`), `.python-version=3.14`, services `cape`/`cape-processor`/`cape-web` (Granian WSGI)/`cape-rooter`; CAPE Web/API bind `127.0.0.1:8000` (SSH tunnel/Nginx).
- VM: KVM/libvirt guest `cuckoo1` Win10 22H2 x64 (8GB RAM, snapshot `clean`), network virbr1 `192.168.1.1/24`, INetSim/FakeNet + Suricata/Zeek; REA MCP `127.0.0.1:8765/mcp`, inbox `/srv/rea/cases/`.
- Không đụng dịch vụ khác trên VM; theo dõi RAM/disk khi thêm worker/REA.
