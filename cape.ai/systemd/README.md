# systemd/ — Service unit cho AI worker

**Trạng thái: `cape-ai.service` đã tạo (M4); chưa chạy live trên VM.**

`cape-ai.service`:

- `User=cape-ai`, `Group=cape` (group `cape` sẵn có của CAPEv2; user `cape-ai` do `scripts/install_worker.sh` tạo).
- `WorkingDirectory=/opt/CAPEv2/cape.ai/worker`
- `EnvironmentFile=-/opt/CAPEv2/cape.ai/.env` (dấu `-`: không fail nếu thiếu; worker cũng tự load dotenv; file `.env` theo từng server, `chmod 640 root:cape`).
- `ExecStart=/usr/local/bin/uv run --no-sync python -m cape_ai`
- Hardening: `NoNewPrivileges=yes`, `PrivateTmp=yes`, `PrivateDevices=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `ProtectKernelTunables=yes`, `ProtectKernelModules=yes`, `ProtectControlGroups=yes`, `ProtectClock=yes`, `ProtectHostname=yes`, `RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, `RestrictRealtime=yes`, `RestrictSUIDSGID=yes`, `LockPersonality=yes`, `CapabilityBoundingSet=`, `AmbientCapabilities=`.
- Giới hạn tài nguyên: `MemoryMax=4G`, `CPUQuota=50%`, `TasksMax=128` (report lớn vd 190MB `report.json` cần vài GB khi parse/sanitize).
- `ReadWritePaths=-/opt/CAPEv2/storage/analyses -/srv/rea/cases` — chỉ các thư mục này ghi được (storage/analyses cho `ai/` artifacts; `/srv/rea/cases` cho staging REA; worker tự xoá staging sau job).
- `Restart=on-failure`, `RestartSec=10`, `TimeoutStopSec=30`.
- Không mở port inbound; worker chỉ gọi ra REA loopback (`127.0.0.1:8765`) + LLM HTTPS.

Cài đặt: `sudo bash ../scripts/install_worker.sh` (copy unit vào `/etc/systemd/system/`, `daemon-reload`, `enable`; sau khi sửa `.env`: `systemctl enable --now cape-ai`).

Kiểm tra sau deploy: `systemctl status cape-ai`, `journalctl -u cape-ai -n 50 --no-pager`, `systemd-analyze security cape-ai.service`.

Tham chiếu: `../docs/ARCHITECTURE.md` §7-8, `../docs/SECURITY.md` §4, `../docs/WORKER_CONTRACT.md` §7, `../docs/DEV_WORKFLOW.md` §5.
