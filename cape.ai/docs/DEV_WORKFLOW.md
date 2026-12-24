# Dev Workflow — cape.ai

## 1. Môi trường

- **Code & dev**: `D:\FPT\CAPEv2-master\cape.ai\` trên Windows.
- **Runtime/deploy**: Ubuntu 24.04 VM (cùng VM CAPEv2 + KVM + REA):
  - CAPEv2 native `/opt/CAPEv2` (uv, Python 3.14, services `cape`, `cape-processor`, `cape-web`, `cape-rooter`).
  - REA MCP loopback `127.0.0.1:8765/mcp`, inbox `/srv/rea/cases/`.
  - Worker sẽ chạy systemd `cape-ai.service` (Phase 1) user `cape-ai`, venv riêng trong `cape.ai/worker/`.
- `D:\FPT\AI Sandbox` không còn là runtime/UI (D-005); **được phép copy/adapt code hữu ích** (normalizer, models, REA allowlist/client, prompt/rubric, fixtures) vào `cape.ai/worker/` (D-015) — không import runtime từ repo cũ; mọi code tái sử dụng phải theo contract/security mới.

## 2. Quy ước repo (bắt buộc)

- Code mới chỉ trong `cape.ai/`:
  - `worker/` — package Python `cape_ai` (uv project riêng, `pyproject.toml`, tests của worker).
  - `webui/` — canonical Django glue + patch nhỏ cho CAPEv2 WebUI.
  - `systemd/`, `scripts/`, `tests/`, `docs/`.
- CAPEv2 core chỉ sửa glue đã liệt kê trong `UI_INTEGRATION.md` (`web/analysis/urls.py`, `web/templates/analysis/report.html`) + cài view/template từ `cape.ai/webui/`. Không sửa file core khác; không sửa `conf/` gốc (dùng `custom/conf/`).
- CAPEv2 `.python-version` = `3.14`, `requires-python >=3.14,<4.0`; worker dùng cùng Python 3.14, `line-length = 132`, `ruff` + `black`, logging `%`-style, type hints hiện đại.
- Không hardcode secret/đường dẫn máy cá nhân; secrets/config deploy đặt trong `cape.ai/.env` (tạo từ `.env.example` trên từng server, `chmod 600`, đã gitignore) — D-013.

## 3. Không dùng dữ liệu thật trong repo (D-011)

- **Không commit/để lại trong repo**: sample malware thật, `report.json` thật, PCAP, dump, log/indicator thật, `analysis.json` từ mẫu thật, ảnh chụp report thật.
- Test chỉ dùng **fixture synthetic/mock**:
  - JSON report nhỏ tự sinh (hash giả, domain/IP giả dùng `.invalid`/`192.0.2.x`, chuỗi giả).
  - Mock LLM server/client (trả JSON schema hợp lệ/lỗi), mock REA MCP server (trả kết quả giả).
  - Test prompt injection dùng chuỗi synthetic (`ignore previous instructions...`) trong field giả.
- Khi test E2E trên VM với mẫu thật (EICAR/benign/mẫu thật do user chọn): **không copy** output/report/log về repo; chỉ ghi nhận kết quả tổng quát (pass/fail, thời gian, lỗi) vào `PROJECT_STATUS.md`.
- `cape.ai/.gitignore` đã loại `.venv/`, `__pycache__/`, `*.pyc`, `.env`, `*.log`, runtime/tmp; kiểm tra diff trước khi commit.

## 4. Testing

- Chạy test worker (M1 hiện tại: 38 tests offline pass):
  ```bash
  # Trên VM (có uv):
  cd /opt/CAPEv2/cape.ai/worker
  uv sync --all-groups
  uv run pytest -q
  # Trên Windows dev (không có uv trên PATH):
  cd D:/FPT/CAPEv2-master/cape.ai/worker
  python -m venv .venv
  .venv/Scripts/python.exe -m pip install "pydantic>=2,<3" "httpx>=0.27,<1" "python-dotenv>=1,<2" "pytest>=8,<10"
  .venv/Scripts/python.exe -m pytest -q
  ```
- Chạy worker 1 lần (sau khi có `request.json` trong analysis dir): `.venv/Scripts/python.exe -m cape_ai --once` (Windows) hoặc `uv run python -m cape_ai --once` (VM).
- Test bắt buộc theo contract:
  - State machine + schema validation (`WORKER_CONTRACT.md` §8).
  - Approval gate: thiếu/sai hash/sai nonce/replay → 0 REA call.
  - Không auto-run: worker không xử lý gì khi không có `request.json`; không có hook CAPE reporting.
  - Evidence pack: allowlist, caps, redaction, TLP (RED block, AMBER strict), no forbidden fields.
  - Prompt injection fixtures: injection_flags + verifier + UI escaping.
  - Mock LLM: timeout/5xx/invalid JSON → retry/error đúng; không treo worker.
  - Mock REA MCP: static tool allowlist, deny runtime tool, path traversal/deny, timeout.
- Test UI (Django): view GET/POST, CSRF/auth, tạo request/approval đúng, render escaped; có thể dùng Django test client nếu chạy được trong venv CAPEv2, hoặc unit test helper thuần + mock.
- Test offline hoàn toàn (không gọi LLM API/REA thật); live test để phase riêng, thủ công trên VM.

## 5. Deploy lên VM

- **VM trắng (chưa có CAPEv2/KVM/guest/REA):** làm toàn bộ theo [`DEPLOY_VM.md`](DEPLOY_VM.md) §0–§8 (cài OS, clone private repo, KVM, CAPEv2, Windows guest, REA, `.env`, `deploy_vm.sh`).
- **CAPEv2 đã cài sẵn** (hoặc update AI layer): các bước dưới đây / `DEPLOY_VM.md` §6–§9.

1. Sync `D:\FPT\CAPEv2-master` (hoặc ít nhất `cape.ai/` + glue files) lên `/opt/CAPEv2` trên VM (SCP/rsync/git). Nếu repo được clone thẳng vào `/opt/CAPEv2` thì `git pull` là đủ.
2. Apply WebUI glue (copy canonical view/template + patch `urls.py`/`report.html`, idempotent):
   ```bash
   sudo python3 /opt/CAPEv2/cape.ai/scripts/apply_webui.py --cape-root /opt/CAPEv2
   ```
3. Cài worker (tạo user `cape-ai` group `cape`, `uv sync --extra rea`, tạo `.env` từ `.env.example` nếu chưa có, cài `cape-ai.service`):
   ```bash
   sudo bash /opt/CAPEv2/cape.ai/scripts/install_worker.sh
   ```
4. Sửa `/opt/CAPEv2/cape.ai/.env` (`chmod 640 root:cape`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `REA_*` — mỗi server một `.env` riêng, không commit).
5. `systemctl enable --now cape-ai.service`; `systemctl restart cape-web` (nếu template/urls thay đổi); xem `systemctl status cape-ai cape-web`.
6. Egress/firewall (thủ công, không tự động đổi default policy vì VM còn dịch vụ khác): giới hạn chiều ra của worker/VM chỉ tới domain/IP LLM API (HTTPS 443) theo firewall của nhà cung cấp/security group; giữ CAPE Web/API loopback 127.0.0.1:8000 + SSH tunnel/Nginx; REA MCP chỉ 127.0.0.1:8765; REA container không nối `virbr1`. Kiểm tra `curl` tới REA MCP/tool list và LLM endpoint trước khi chạy thật.
7. Smoke test thủ công: report benign/EICAR → tab AI → `AI Analysis` → kết quả `done` (hoặc `awaiting_rea_approval` nếu AI request REA); `AI + REA Analysis` → nếu AI thấy cần REA thì dừng `awaiting_rea_approval` → approve → `running_rea` → `done` (hoặc lỗi REA có limitation), nếu đủ thông tin thì `done` ngay không gọi REA.
8. Lưu ý: `scripts/install_worker.sh` mới được kiểm tra cú pháp (`bash -n`) và code đã test offline; **chưa chạy thật trên VM** — cần live test ở bước deploy.

## 6. Quy trình làm việc cho AI session

1. Đọc `README.md` → `AGENTS.md` → `DECISIONS.md` → `ARCHITECTURE.md` → `PROJECT_STATUS.md`.
2. Chọn milestone/đầu việc chưa xong; viết kế hoạch ngắn nếu task lớn; nếu có quyết định mới → thêm vào `DECISIONS.md` trước.
3. Implement trong `cape.ai/`; giữ CAPEv2 core nguyên vẹn trừ glue cho phép.
4. Viết test + chạy test; ghi lại lệnh và kết quả thật (không báo pass nếu chưa chạy).
5. Cập nhật docs liên quan + `PROJECT_STATUS.md` (mục Done / Next / Open questions / cách chạy test).
6. Báo lại: file tạo/sửa, test đã chạy + kết quả, giới hạn/chưa làm.

## 7. Nguyên tắc code an toàn (nhắc lại)

- Không gọi LLM/REA khi load trang, không auto-trigger từ CAPE reporting/poll task.
- Không gọi REA khi thiếu `approval.json` hợp lệ khớp `proposal_hash` (single-use).
- Không gửi binary/dump/PCAP/full strings/secrets ra LLM; TLP:RED block; AMBER strict.
- Không add tool ghi/shell/runtime cho LLM/REA; không nhận path từ LLM.
- Escape mọi nội dung khi render UI; không `|safe`/raw HTML/markdown chưa sanitize.
- Atomic write cho mọi file trong `ai/`; không ghi ngoài phạm vi cho phép.
