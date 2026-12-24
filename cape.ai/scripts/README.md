# scripts/ — Script dev/deploy

**Trạng thái: đã có script (2026-12-24); `apply_webui.py` đã test offline + apply vào local repo; `install_worker.sh` mới check syntax, chưa chạy trên VM.**

- `apply_webui.py` — idempotent, `--dry-run`; copy `webui/analysis/ai_views.py` → `web/analysis/ai_views.py`, `webui/templates/analysis/ai/panel.html` → `web/templates/analysis/ai/panel.html`; patch `web/analysis/urls.py` (import `ai_views` + 4 routes) và `web/templates/analysis/report.html` (nav pill `AI Analysis` + tab pane `#ai`, lazy-load HTMX). Có test trong `worker/tests/test_webui.py::test_apply_webui_script_is_idempotent`.
  ```bash
  # local (đã chạy):
  python cape.ai/scripts/apply_webui.py --dry-run
  python cape.ai/scripts/apply_webui.py
  # VM:
  sudo python3 /opt/CAPEv2/cape.ai/scripts/apply_webui.py --cape-root /opt/CAPEv2
  ```
- `install_worker.sh` — chạy root trên VM: kiểm tra `CAPE_ROOT`/group `cape`; tạo user `cape-ai` (group `cape`); `uv sync --extra rea --inexact` trong worker; chown/chmod để service đọc được; giữ nguyên `.env` hiện có hoặc tạo từ `.env.example` (640 root:cape); cài `/etc/systemd/system/cape-ai.service` + enable (không tự start nếu `.env` chưa có key); in hướng dẫn tiếp theo. Không cấu hình firewall/egress (làm thủ công theo `docs/DEV_WORKFLOW.md` §5).
  ```bash
  sudo bash /opt/CAPEv2/cape.ai/scripts/install_worker.sh
  ```
- `deploy_vm.sh` — deploy/update AI layer một lệnh trên VM **sau khi CAPEv2 đã cài** (VM trắng: làm `../docs/DEPLOY_VM.md` §0–§4 trước): sync `cape.ai/` từ repo checkout vào `${CAPE_ROOT}/cape.ai` (giữ `.env`, `worker/.venv`), chạy `apply_webui.py`, chạy `install_worker.sh`, restart `cape-web` + `cape-ai` (cảnh báo nếu `.env` còn placeholder). Hỗ trợ `--cape-root`, `--skip-install`, `--no-restart`. Đã check cú pháp `bash -n`; live test trên VM chưa chạy. Chi tiết từ VM trắng: `../docs/DEPLOY_VM.md`.
- Chưa có script tự động sửa firewall/egress vì VM còn dịch vụ khác — xem hướng dẫn thủ công trong `docs/DEV_WORKFLOW.md` / `docs/DEPLOY_VM.md`.

Tham chiếu: `../docs/DEV_WORKFLOW.md` §5, `../docs/UI_INTEGRATION.md`.
