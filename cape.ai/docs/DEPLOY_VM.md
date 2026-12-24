# Deploy VM Guide — cape.ai trên Ubuntu 24.04 VM

Hướng dẫn deploy/update **cape.ai** (AI sidecar + tab `AI Analysis` trong CAPE WebUI) lên Ubuntu 24.04 VM đã cài CAPEv2 + REA + KVM guest.

- Repo GitHub (private): `https://github.com/mjolnirvippro/CAPEv2-AI`
- Repo chứa: CAPEv2 snapshot + thư mục `cape.ai/` (toàn bộ phần phát triển thêm).
- **Không ghi đè CAPEv2 core trên VM bằng repo**: deploy script chỉ sync `cape.ai/` và patch 2 file WebUI tối thiểu; giữ nguyên CAPEv2/REA/config/DB/guest hiện có trên VM.

## 0. Mô hình triển khai

```text
GitHub private repo `mjolnirvippro/CAPEv2-AI`
        │ git clone / git pull
        ▼
VM: /opt/cape-ai-src/                 (repo checkout — nguồn cập nhật)
        │ sudo bash cape.ai/scripts/deploy_vm.sh
        ▼
VM: /opt/CAPEv2/                      (CAPEv2 đang chạy)
    ├── cape.ai/                      copy từ repo (giữ .env + worker/.venv)
    ├── web/analysis/ai_views.py      copy canonical
    ├── web/templates/analysis/ai/panel.html
    ├── web/analysis/urls.py           patch idempotent
    ├── web/templates/analysis/report.html  patch idempotent
    └── storage/analyses/<id>/ai/     runtime artifacts của worker
VM: systemd cape-ai.service (worker) + cape-web.service (WebUI)
VM: REA MCP 127.0.0.1:8765/mcp + /srv/rea/cases
```

Luồng update sau này: sửa code trên Windows → commit/push lên GitHub → trên VM `git pull` + chạy `deploy_vm.sh`.

## 1. Chuẩn bị trên VM

Giả định đã có (từ deploy CAPEv2/REA trước):

- CAPEv2 native tại `/opt/CAPEv2` (services `cape`, `cape-processor`, `cape-web`, `cape-rooter`), Web/API bind `127.0.0.1:8000`, truy cập qua SSH tunnel.
- KVM/libvirt guest `cuckoo1` (Win10 snapshot `clean`), routing/INetSim/Suricata/Zeek đang chạy.
- REA MCP: `127.0.0.1:8765/mcp`, inbox `/srv/rea/cases`, systemd `rea-mcp.service`.
- User `ubuntu` có sudo; `uv` ở `/usr/local/bin/uv` (CAPEv2 installer đã cài); group `cape` tồn tại.

Kiểm tra nhanh trên VM:

```bash
systemctl is-active cape cape-processor cape-web cape-rooter
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/
ss -tlnp | grep -E ':(8000|8765)\b'
id cape
ls -la /opt/CAPEv2/web/analysis/urls.py /opt/CAPEv2/web/templates/analysis/report.html
```

## 2. Lấy repo private từ GitHub lên VM

Chọn **một** trong hai cách (khuyến nghị cách A — deploy key read-only):

### Cách A — Deploy key (khuyến nghị, không lưu PAT trên VM)

Trên VM:

```bash
sudo mkdir -p /root/.ssh && sudo chmod 700 /root/.ssh
sudo ssh-keygen -t ed25519 -f /root/.ssh/id_ed25519_capeai -N '' -C 'cape-ai-vm'
sudo cat /root/.ssh/id_ed25519_capeai.pub
```

Copy public key vừa in → GitHub repo `mjolnirvippro/CAPEv2-AI` → **Settings → Deploy keys → Add deploy key** (chỉ cần read-only, không tick write).

Cấu hình SSH + clone:

```bash
cat <<'EOF' | sudo tee /root/.ssh/config.d-capeai >/dev/null
Host github-capeai
    HostName github.com
    User git
    IdentityFile /root/.ssh/id_ed25519_capeai
    IdentitiesOnly yes
EOF
sudo chmod 600 /root/.ssh/config.d-capeai
# thêm Include vào ~/.ssh/config của root nếu chưa có:
sudo grep -q 'config.d-capeai' /root/.ssh/config 2>/dev/null || echo 'Include config.d-capeai' | sudo tee -a /root/.ssh/config
sudo ssh -T -i /root/.ssh/id_ed25519_capeai -o IdentitiesOnly=yes git@github.com 2>&1 | head -2 || true

sudo git clone git@github-capeai:mjolnirvippro/CAPEv2-AI.git /opt/cape-ai-src
```

### Cách B — HTTPS bằng GitHub PAT (classic `repo` scope)

Tạo PAT tại GitHub → Settings → Developer settings → Personal access tokens → scope `repo` (chỉ dùng khi cần; không commit token). Trên VM:

```bash
sudo git clone https://github.com/mjolnirvippro/CAPEv2-AI.git /opt/cape-ai-src
# khi được hỏi: Username = mjolnirvippro, Password = PAT (không dùng mật khẩu tài khoản)
sudo git -C /opt/cape-ai-src config credential.helper 'cache --timeout=3600'
```

> Không lưu PAT trong URL/remote hoặc file commit. Nếu muốn dùng lâu dài trên VM, cách A (deploy key) gọn và an toàn hơn.

## 3. Cấu hình `.env` trên VM (bắt buộc, không commit)

File `.env` nằm tại `/opt/CAPEv2/cape.ai/.env` (deploy script giữ nguyên file này khi update). Tạo từ template:

```bash
sudo install -o root -g cape -m 640 /opt/cape-ai-src/cape.ai/.env.example /opt/CAPEv2/cape.ai/.env
sudo nano /opt/CAPEv2/cape.ai/.env
```

Các giá trị cần sửa cho server thật:

```dotenv
CAPE_ROOT=/opt/CAPEv2
LLM_BASE_URL=https://<llm-endpoint>/v1
LLM_API_KEY=<api-key-that>
LLM_MODEL=<model-name>
REA_MCP_URL=http://127.0.0.1:8765/mcp
REA_INBOX_ROOT=/srv/rea/cases
```

- `LLM_API_KEY` chỉ nằm trong `.env` trên VM (root:cape 640), không hardcode/không commit; mỗi server deploy một `.env` riêng.
- Có thể chỉnh `AI_MAX_EVIDENCE_TOKENS`, `AI_REDACTION_PROFILE`, `AI_APPROVAL_TTL_SECONDS`, `REA_MAX_TOOL_CALLS`, `REA_TIMEOUT_SECONDS`, `REA_MAX_TARGET_BYTES` nếu cần.
- **TLP:RED luôn bị block** không gửi external (D-004); TLP:AMBER tự dùng redaction `strict`.
- Nếu chưa làm bước 3 này, deploy script vẫn tạo `.env` từ template (placeholder) và cảnh báo — phải sửa key/model trước khi bấm nút AI.

## 4. Deploy / update lần đầu

```bash
sudo bash /opt/cape-ai-src/cape.ai/scripts/deploy_vm.sh
```

Script làm tuần tự:

1. **Sync `cape.ai/`** từ `/opt/cape-ai-src/cape.ai/` → `/opt/CAPEv2/cape.ai/` (rsync, giữ `.env`, `worker/.venv`; bỏ caches/pycache).
2. **Apply WebUI glue** bằng `apply_webui.py --cape-root /opt/CAPEv2` (copy `ai_views.py` + `panel.html`; patch `urls.py` + `report.html`, idempotent).
3. **Install/update worker** bằng `install_worker.sh`: tạo user `cape-ai` (group `cape`), `uv sync --extra rea --inexact` trong `/opt/CAPEv2/cape.ai/worker`, giữ `.env` hiện có, cài `/etc/systemd/system/cape-ai.service`.
4. **Restart** `cape-web.service` và `cape-ai.service` (nếu `.env` tồn tại; cảnh báo nếu key còn placeholder).

Tùy chọn:

```bash
# chỉ đồng bộ + patch WebUI, không cài worker/restart:
sudo bash /opt/cape-ai-src/cape.ai/scripts/deploy_vm.sh --skip-install --no-restart
```

Nếu `apply_webui.py` báo lỗi `anchor not found`: CAPEv2 trên VM khác version snapshot của repo → **dừng lại, gửi output lỗi** để cập nhật anchor patch (không tự sửa file core khác).

## 5. Kiểm tra sau deploy

```bash
systemctl status cape-ai cape-web --no-pager
journalctl -u cape-ai -n 80 --no-pager
journalctl -u cape-web -n 40 --no-pager

# file glue đã được cài:
ls -la /opt/CAPEv2/web/analysis/ai_views.py /opt/CAPEv2/web/templates/analysis/ai/panel.html
grep -n 'ai_views' /opt/CAPEv2/web/analysis/urls.py
grep -n 'id="ai-tab"\|id="ai"' /opt/CAPEv2/web/templates/analysis/report.html

# test nhanh worker offline (không cần request):
sudo -u cape-ai bash -lc 'cd /opt/CAPEv2/cape.ai/worker && /usr/local/bin/uv run --no-sync python -m cape_ai --once'
```

Mở CAPE WebUI qua SSH tunnel từ máy Windows:

```powershell
ssh -N -L 8000:127.0.0.1:8000 ubuntu@<VM-IP>
# trình duyệt: http://127.0.0.1:8000/ → mở một report → tab "AI Analysis"
```

Kỳ vọng trên UI:

- Tab `AI Analysis` xuất hiện cạnh `Quick Overview`; khi mở mới tải fragment (không tự gọi AI).
- Thấy banner **“AI draft — analyst must verify”**, 2 nút tiếng Anh **`AI Analysis`** và **`AI + REA Analysis`**, badge trạng thái `idle`.
- Bấm `AI Analysis` → tạo `/opt/CAPEv2/storage/analyses/<id>/ai/request.json` → worker chạy pass 1 → UI polling 2s → hiển thị verdict/summary/findings/IOCs... (hoặc card `REA proposal` nếu AI thấy cần REA).
- Nếu `awaiting_rea_approval`: xem modal target/sha256/questions/tools → **Approve & Run REA** → worker staging `/srv/rea/cases/<id>/...` → gọi REA MCP → pass 2 → `done` (hoặc lỗi REA → vẫn có kết quả pass 1 + limitation).
- File kiểm tra:

```bash
sudo ls -la /opt/CAPEv2/storage/analyses/<id>/ai/
# request.json, state.json, analysis.json, (approval.json -> approval.consumed.json), rea_raw/; staging đã được xoá sau job
sudo -u cape-ai bash -lc 'cd /opt/CAPEv2/cape.ai/worker && /usr/local/bin/uv run --no-sync python -m cape_ai --once'
sudo tail -n 100 /opt/CAPEv2/storage/analyses/<id>/ai/logs/* 2>/dev/null || true
```

Smoke test khuyến nghị theo thứ tự: **EICAR/benign trước**, sau đó mẫu thật do bạn chọn. Không copy sample/report/output thật vào repo/GitHub.

## 6. Update code sau này (từ GitHub)

Khi có sửa đổi trên repo GitHub (bạn báo mình sửa → mình commit/push lên `CAPEv2-AI`):

Trên VM:

```bash
sudo git -C /opt/cape-ai-src pull --ff-only
sudo bash /opt/cape-ai-src/cape.ai/scripts/deploy_vm.sh
```

- `.env` và `worker/.venv` trên `/opt/CAPEv2/cape.ai/` được giữ nguyên.
- `cape-web` + `cape-ai` được restart tự động; kiểm tra `journalctl -u cape-ai -n 50 --no-pager`.
- Nếu chỉ sửa docs: không cần deploy; chỉ `git pull` là đủ.
- Nếu đổi schema/contract: đọc `cape.ai/docs/WORKER_CONTRACT.md` + `PROJECT_STATUS.md` để biết breaking changes trước khi deploy.

## 7. Bảo mật & firewall (làm thủ công, không tự động đổi policy)

Không tự động sửa firewall vì VM còn dịch vụ khác của bạn. Yêu cầu tối thiểu:

- **CAPE Web/API**: giữ bind `127.0.0.1:8000` + SSH tunnel (hoặc Nginx + auth nội bộ); không mở public.
- **REA MCP**: chỉ `127.0.0.1:8765`; container REA không nối guest network `virbr1`; inbox `/srv/rea/cases` read-only với REA.
- **LLM external**: worker cần outbound HTTPS tới domain LLM API. Nếu có security group/cloud firewall: chỉ allow outbound 443 tới IP/domain LLM API từ VM (hoặc dùng proxy/allowlist của bạn); không cấp quyền khác cho worker.
- **Secrets**: `.env` mode `640 root:cape` (hoặc `600`), không commit; không đưa key vào log/prompt. Kiểm tra:
  ```bash
  sudo stat -c '%a %U:%G %n' /opt/CAPEv2/cape.ai/.env
  sudo grep -n 'LLM_API_KEY' /opt/CAPEv2/cape.ai/.env | sed 's/=.*/=<redacted>/'
  ```
- **Worker sandbox**: systemd unit đã bật `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `RestrictAddressFamilies`, `CapabilityBoundingSet=`, `MemoryMax=1G`, `CPUQuota=50%`; chỉ ghi được `/opt/CAPEv2/storage/analyses` và `/srv/rea/cases`. Kiểm tra:
  ```bash
  systemd-analyze security cape-ai.service | head -40
  ```
- **TLP**: task `TLP:RED` sẽ bị UI chặn (403) và worker block (`TLP_RED_EXTERNAL_BLOCKED`), không gửi gì ra external. `TLP:AMBER` dùng redaction strict.

## 8. Troubleshooting

| Triệu chứng | Kiểm tra / xử lý |
|---|---|
| Tab AI không có / 404 route | Chưa apply WebUI glue: chạy `sudo python3 /opt/CAPEv2/cape.ai/scripts/apply_webui.py --cape-root /opt/CAPEv2` và `systemctl restart cape-web`; kiểm tra `grep ai_views /opt/CAPEv2/web/analysis/urls.py`. |
| `apply_webui.py` báo `anchor not found` | CAPEv2 trên VM khác snapshot repo; gửi output lỗi để cập nhật anchor patch (không tự sửa core khác). |
| Bấm nút báo lỗi/không có gì xảy ra | `systemctl status cape-ai`, `journalctl -u cape-ai -n 80`; kiểm tra `storage/analyses/<id>/ai/request.json` và `state.json`; đảm bảo user `cape-ai` thuộc group `cape`, thư mục `ai/` group write (2775). |
| `state=error` `LLM_HTTP_ERROR`/`LLM_TRANSPORT_ERROR` | Kiểm tra `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` trong `/opt/CAPEv2/cape.ai/.env`; thử `curl` endpoint từ VM; xem egress/firewall; lỗi 401/403 là key/scope, 429/5xx worker tự retry theo `LLM_MAX_RETRIES`. |
| `LLM_INVALID_OUTPUT` | Model trả JSON không đúng schema; thử lại hoặc đổi model; xem log worker (không chứa key). |
| `blocked` `TLP_RED_EXTERNAL_BLOCKED` | Đúng policy D-004 (TLP:RED không gửi external); không có cách bypass trên UI/worker hiện tại. |
| `awaiting_rea_approval` nhưng bấm Approve lỗi 409 | Proposal đã đổi/stale hoặc state không còn awaiting: reload tab rồi duyệt lại; kiểm tra `analysis.json.rea.proposal.proposal_hash` khớp modal. |
| `rea.status=unavailable` hoặc `NO_ALLOWED_TOOLS` | REA MCP không chạy/không reachable: `systemctl status rea-mcp`, `ss -tlnp | grep 8765`, `curl http://127.0.0.1:8765/mcp` (hoặc check log REA); tên tool REA khác allowlist → chạy `list_tools` và cập nhật `rea.py` + test. |
| `rea.status=error` `TARGET_HASH_MISMATCH` / `TARGET_INVALID` | Sample/binary trong analysis dir đã đổi/biến mất sau khi proposal tạo; chạy lại `AI Analysis` để tạo proposal mới. |
| Worker chết/restart giữa REA | State `WORKER_RESTARTED_REA_PHASE`: approval đã consume nên không tự gọi REA lại; bấm chạy lại từ UI (tạo request/nonce mới). |
| Worker không nhặt request | Kiểm tra quyền `storage/analyses/<id>/ai` (`2775 root:cape` hoặc group `cape`), `cape-ai` trong group `cape`, `journalctl -u cape-ai`. |
| UI không poll trạng thái | Kiểm tra response `/analysis/ai/<id>/` (HTMX); đảm bảo `state.json` có `request_nonce` khớp `request.json.nonce`; reload tab. |
| Thiếu dependency `fastmcp` | `sudo -u cape-ai bash -lc 'cd /opt/CAPEv2/cape.ai/worker && /usr/local/bin/uv sync --extra rea --inexact'` rồi restart `cape-ai`. |

## 9. Rollback / gỡ nhanh

- Dừng AI: `sudo systemctl disable --now cape-ai.service`.
- Gỡ WebUI glue: xoá `web/analysis/ai_views.py`, `web/templates/analysis/ai/`, revert 2 patch (`urls.py`, `report.html`) theo git/backup của bạn, `systemctl restart cape-web`.
- Dữ liệu AI nằm trong `storage/analyses/<id>/ai/`; xoá thư mục đó nếu muốn reset task.
- Không ảnh hưởng CAPEv2/REA/guest khi tắt worker.

## 10. Checklist trước khi coi là deploy xong

- [ ] `git clone`/`git pull` từ private repo thành công trên VM.
- [ ] `/opt/CAPEv2/cape.ai/.env` có `LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL`/`REA_*` thật, mode `640`.
- [ ] `deploy_vm.sh` chạy không lỗi; `systemctl is-active cape-ai cape-web` = active.
- [ ] CAPE report page có tab `AI Analysis` + 2 nút tiếng Anh; mở tab không tự gọi AI.
- [ ] `AI Analysis` trên EICAR/benign → `done` (hoặc `awaiting_rea_approval` nếu AI request REA).
- [ ] `AI + REA Analysis` → nếu cần REA: modal hiển thị đúng target/sha256/tool → approve → `running_rea` → `done`; staging `/srv/rea/cases/<id>` được xoá sau job; `approval.consumed.json` tồn tại.
- [ ] Lỗi LLM/REA hiển thị rõ trên UI, CAPEv2 report không bị ảnh hưởng.
- [ ] Không có `.env`, sample/report thật trong repo GitHub.
