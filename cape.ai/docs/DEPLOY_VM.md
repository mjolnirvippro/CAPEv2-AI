# Deploy VM Guide — CAPEv2 + cape.ai từ VM trắng (Ubuntu 24.04)

Hướng dẫn **từ đầu** cho một **Ubuntu 24.04 LTS VM trắng** (chưa có CAPEv2, KVM, Windows guest, REA hay `cape.ai`).

Kết quả cuối cùng trên VM:

- KVM/QEMU/libvirt + isolated network `virbr1` (`192.168.1.0/24`).
- CAPEv2 cài từ repo `CAPEv2-AI` tại `/opt/CAPEv2`, services `cape`, `cape-processor`, `cape-web`, `cape-rooter` chạy được.
- Windows 10 22H2 x64 guest `cuckoo1` + CAPE Agent 0.28 + snapshot `clean`.
- REA MCP static analysis tại `127.0.0.1:8765/mcp` (cần cho `AI + REA Analysis`).
- `cape-ai` sidecar worker + tab `AI Analysis` trong CAPE WebUI (2 nút tiếng Anh).

- Repo GitHub (private): `https://github.com/mjolnirvippro/CAPEv2-AI` (branch `main`)
- Repo đã chứa: CAPEv2 snapshot + `cape.ai/` + WebUI glue đã apply sẵn (`web/analysis/ai_views.py`, `web/templates/analysis/ai/panel.html`, `web/analysis/urls.py`, `web/templates/analysis/report.html`).

> **Không giả định bất cứ thứ gì đã có trên VM.** Mỗi bước có lệnh kiểm tra; nếu check fail, xử lý xong mới đi tiếp. CAPEv2 hỗ trợ Ubuntu 24.04 LTS; nên chạy các bước cài đặt dài trong `tmux`.

## 0. Chuẩn bị VM trắng

### 0.1 Yêu cầu tài nguyên & tính năng

- Ubuntu 24.04 LTS, quyền `sudo`/root, user đăng nhập mặc định thường là `ubuntu` (guide dùng `ubuntu`; thay bằng user thật của bạn nếu khác).
- **Nested virtualization phải được bật** (cloud provider phải expose VT-x/AMD-V; nếu VM không có, KVM guest sẽ không chạy được — dừng và bật nested virtualization hoặc đổi instance type).
- Khuyến nghị: **>= 8–16 vCPU, >= 24–32 GB RAM, >= 150 GB disk trống** (Windows guest 8 GB RAM + 30–60 GB disk; CAPE + MongoDB/Postgres + REA/Ghidra + services khác). Tối thiểu 16 GB RAM nếu chạy 1 guest Windows 10; nhiều dịch vụ khác thì cần nhiều hơn.
- VM cần outbound Internet trong lúc cài (APT, GitHub, PyPI, npm, Ghidra/JDK, LLM API). Không mở port public cho CAPE/REA (xem §9).

### 0.2 Kiểm tra nền tảng & cập nhật OS

```bash
lsb_release -a
nproc
free -h
df -h /
systemd-detect-virt
lscpu | grep -i virtualization
grep -cE '(vmx|svm)' /proc/cpuinfo    # phải > 0
lsmod | grep kvm || true
```

Nếu `grep -c` = 0 / không có VT-x/AMD-V → dừng, bật nested virtualization ở nhà cung cấp rồi làm lại.

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y git tmux curl wget ca-certificates gnupg lsb-release jq unzip
```

Mở `tmux` để cài đặt dài không bị rớt SSH:

```bash
tmux new -s cape-deploy
```

## 1. Clone repo private `CAPEv2-AI` vào `/opt/CAPEv2`

Trên VM trắng chưa có gì, **clone thẳng repo vào `/opt/CAPEv2`** để CAPEv2 install dùng đúng source snapshot này (và WebUI glue khớp sẵn). Repo private nên cần auth đọc GitHub.

### Cách A — Deploy key (khuyến nghị, read-only, không lưu PAT trên VM)

```bash
sudo mkdir -p /root/.ssh && sudo chmod 700 /root/.ssh
sudo ssh-keygen -t ed25519 -f /root/.ssh/id_ed25519_capeai -N '' -C 'cape-ai-vm'
sudo cat /root/.ssh/id_ed25519_capeai.pub
```

Copy public key vừa in → GitHub repo `mjolnirvippro/CAPEv2-AI` → **Settings → Deploy keys → Add deploy key** (không tick write).

```bash
cat <<'EOF' | sudo tee /root/.ssh/config.d-capeai >/dev/null
Host github-capeai
    HostName github.com
    User git
    IdentityFile /root/.ssh/id_ed25519_capeai
    IdentitiesOnly yes
EOF
sudo chmod 600 /root/.ssh/config.d-capeai
sudo touch /root/.ssh/config && sudo chmod 600 /root/.ssh/config
sudo grep -q 'config.d-capeai' /root/.ssh/config || echo 'Include config.d-capeai' | sudo tee -a /root/.ssh/config
sudo ssh -T -i /root/.ssh/id_ed25519_capeai -o IdentitiesOnly=yes git@github.com 2>&1 | head -2 || true
```

### Cách B — HTTPS bằng GitHub PAT (scope `repo`)

```bash
# khi được hỏi: Username = mjolnirvippro, Password = PAT (không phải password tài khoản)
sudo git clone https://github.com/mjolnirvippro/CAPEv2-AI.git /opt/CAPEv2
```

### Clone (cả 2 cách)

```bash
# Cách A:
sudo git clone git@github-capeai:mjolnirvippro/CAPEv2-AI.git /opt/CAPEv2

# (Cách B: dùng lệnh clone HTTPS ở trên)
sudo git config --global --add safe.directory /opt/CAPEv2
ls /opt/CAPEv2/pyproject.toml /opt/CAPEv2/installer/cape2.sh /opt/CAPEv2/cape.ai/README.md
git -C /opt/CAPEv2 log --oneline -1
```

> Nếu bạn lỡ clone vào chỗ khác (vd `/opt/cape-ai-src`), vẫn được: cài CAPEv2 bình thường rồi dùng `deploy_vm.sh` để sync `cape.ai/` sang `/opt/CAPEv2` (xem §7).

## 2. Cài KVM/QEMU/libvirt (script của CAPEv2)

Repo có sẵn `installer/kvm-qemu.sh` (build QEMU + SeaBIOS + libvirt từ source, mất ~30–60 phút). Script có các placeholder `<WOOT>` chống anti-VM — **phải thay trước khi chạy** (lab có thể dùng cùng 1 giá trị như `DELL`; production nên dùng giá trị phần cứng thật khác nhau theo hướng dẫn trong script).

```bash
cd /opt/CAPEv2/installer
grep -n '<WOOT>' kvm-qemu.sh | wc -l          # dự kiến 9
sudo sed -i 's/<WOOT>/DELL/g' kvm-qemu.sh
grep -c '<WOOT>' kvm-qemu.sh                  # phải = 0
```

Chạy trong `tmux` (username là user đăng nhập hiện có trên VM; ở đây `ubuntu`):

```bash
cd /opt/CAPEv2/installer
sudo bash kvm-qemu.sh all ubuntu 2>&1 | tee kvm-qemu.log
```

- Chú ý cuối log `Please reboot`; script cập nhật GRUB IOMMU; reboot VM:
  ```bash
  sudo reboot
  ```
- Sau reboot, đăng nhập lại, vào `tmux` mới (`tmux new -s cape-deploy`) và kiểm tra:
  ```bash
  qemu-system-x86_64 --version
  ls -l /dev/kvm
  sudo virt-host-validate qemu
  sudo virsh version
  systemctl is-active virtqemud virtnetworkd 2>/dev/null || systemctl is-active libvirtd
  ```
- Ubuntu 24.04 dùng libvirt modular daemons (`virtqemud`, `virtnetworkd`); **không bật `libvirtd`** nếu đang dùng modular (tránh xung đột). `virsh` thường của user `ubuntu` sẽ nối `qemu:///session` — dùng `sudo virsh` hoặc `export LIBVIRT_DEFAULT_URI=qemu:///system` cho các lệnh quản lý VM/network.

### Tạo network `virbr1` isolated `192.168.1.0/24`

CAPEv2 dùng `virbr1` / `192.168.1.1` cho guest network (không NAT/forward; guest dùng IP tĩnh, không DHCP):

```bash
cat <<'EOF' | sudo tee /tmp/virbr1.xml >/dev/null
<network>
  <name>virbr1</name>
  <bridge name='virbr1' stp='on' delay='0'/>
  <ip address='192.168.1.1' netmask='255.255.255.0'/>
</network>
EOF
sudo virsh net-define /tmp/virbr1.xml
sudo virsh net-autostart virbr1
sudo virsh net-start virbr1
sudo virsh net-list --all
ip -br addr show virbr1
```

## 3. Cài CAPEv2 (dùng source repo đã clone ở `/opt/CAPEv2`)

`installer/cape2.sh` sẽ dùng luôn `/opt/CAPEv2` đã tồn tại (không clone upstream), tạo user `cape`, cài uv + Python 3.14 + dependencies + PostgreSQL + MongoDB + Suricata + systemd units + jemalloc.

```bash
cd /opt/CAPEv2
sudo bash installer/cape2.sh base 2>&1 | tee cape2.log
```

- Lưu ý: script tạo user system `cape`, cài services `cape`, `cape-processor`, `cape-web`, `cape-rooter`; có thể có race tạo schema PostgreSQL lúc boot (xem Troubleshooting §10). Có thể thêm drop-in an toàn (khuyến nghị):
  ```bash
  sudo mkdir -p /etc/systemd/system/cape-processor.service.d /etc/systemd/system/cape-web.service.d
  printf '[Unit]\nAfter=cape.service\n[Service]\nExecStartPre=/bin/sleep 10\n' | sudo tee /etc/systemd/system/cape-processor.service.d/override.conf
  printf '[Unit]\nAfter=cape.service\n[Service]\nExecStartPre=/bin/sleep 10\n' | sudo tee /etc/systemd/system/cape-web.service.d/override.conf
  sudo systemctl daemon-reload
  ```
- Reboot theo khuyến cáo của CAPEv2 docs:
  ```bash
  sudo reboot
  ```

### 3.1 Override config (dùng `custom/conf/`, không sửa `conf/`)

```bash
sudo mkdir -p /opt/CAPEv2/custom/conf

# 1) Web/API chỉ bind loopback, truy cập qua SSH tunnel
sudo tee /opt/CAPEv2/custom/conf/cape-web.env >/dev/null <<'EOF'
GRANIAN_HOST=127.0.0.1
GRANIAN_PORT=8000
EOF

# 2) KVM guest profile cuckoo1 (sẽ định nghĩa domain ở §4)
sudo tee /opt/CAPEv2/custom/conf/kvm.conf >/dev/null <<'EOF'
[kvm]
machines = cuckoo1
interface = virbr1

[cuckoo1]
label = cuckoo1
platform = windows
ip = 192.168.1.105
arch = x64
tags = win10
snapshot = clean
EOF

# 3) (Khuyến nghị) nâng giới hạn upload mẫu > 30MB
sudo tee /opt/CAPEv2/custom/conf/web.conf >/dev/null <<'EOF'
[general]
max_sample_size = 100000000
EOF

sudo systemctl restart cape-web cape cape-processor 2>/dev/null || true
```

Kiểm tra:

```bash
ss -tlnp | grep 8000                       # kỳ vọng 127.0.0.1:8000 (không phải 0.0.0.0)
systemctl status cape cape-processor cape-web cape-rooter --no-pager
```

- Lúc này `cape.service` có thể báo lỗi `Domain not found: no domain with matching name 'cuckoo1'` — **bình thường** vì chưa tạo guest; nó sẽ active sau khi tạo domain `cuckoo1` ở §4.
- Nếu `cape-web` lỗi do race PostgreSQL (`duplicate key ... status_type`), xem §10; thường tự hồi sau restart hoặc restart lại sau khi các service khác đã tạo schema.

## 4. Tạo Windows 10 22H2 x64 guest `cuckoo1`

Cần ISO Windows 10 22H2 x64 (tải từ Microsoft; đặt tại `/var/lib/libvirt/images/win10.iso`). Các bước tham khảo thêm trong repo: `docs/book/src/installation/guest/` (requirements, creation, agent, additional_configuration, saving).

### 4.1 Tạo disk + domain XML

```bash
sudo mkdir -p /var/lib/libvirt/images
# copy Windows ISO của bạn vào:
#   /var/lib/libvirt/images/win10.iso  (chmod 644)
sudo qemu-img create -f qcow2 /var/lib/libvirt/images/cuckoo1.qcow2 30G
sudo chmod 644 /var/lib/libvirt/images/win10.iso

sudo tee /tmp/cuckoo1.xml >/dev/null <<'EOF'
<domain type='kvm'>
  <name>cuckoo1</name>
  <memory unit='GiB'>8</memory>
  <vcpu placement='static'>4</vcpu>
  <os>
    <type arch='x86_64' machine='q35'>hvm</type>
    <boot dev='cdrom'/>
    <boot dev='hd'/>
  </os>
  <features><acpi/><apic/><hap disabled='no'/></features>
  <cpu mode='host-passthrough' check='none'>
    <feature policy='disable' name='hypervisor'/>
  </cpu>
  <clock offset='localtime'/>
  <on_poweroff>destroy</on_poweroff>
  <on_reboot>restart</on_reboot>
  <on_crash>destroy</on_crash>
  <devices>
    <emulator>/usr/bin/qemu-system-x86_64</emulator>
    <disk type='file' device='disk'>
      <driver name='qemu' type='qcow2' cache='writeback' io='threads'/>
      <source file='/var/lib/libvirt/images/cuckoo1.qcow2'/>
      <target dev='sda' bus='sata'/>
    </disk>
    <disk type='file' device='cdrom'>
      <driver name='qemu' type='raw'/>
      <source file='/var/lib/libvirt/images/win10.iso'/>
      <target dev='sdb' bus='sata'/>
      <readonly/>
    </disk>
    <interface type='network'>
      <source network='virbr1'/>
      <model type='e1000e'/>
      <mac address='52:54:00:1a:2b:3c'/>
    </interface>
    <serial type='pty'><target port='0'/></serial>
    <console type='pty'/>
    <graphics type='vnc' port='5901' autoport='no' listen='127.0.0.1'/>
    <video><model type='qxl' ram='65536' vram='65536' vgamem='16384' heads='1'/></video>
    <input type='tablet' bus='usb'/>
    <input type='mouse' bus='ps2'/>
    <input type='keyboard' bus='ps2'/>
  </devices>
</domain>
EOF
sudo virsh define /tmp/cuckoo1.xml
sudo virsh start cuckoo1
sudo virsh domstate cuckoo1
sudo virsh vncdisplay cuckoo1        # kỳ vọng 127.0.0.1:1 (port 5901)
```

Từ máy Windows của bạn, mở SSH tunnel VNC rồi kết nối bằng VNC viewer (MobaXterm/TigerVNC):

```powershell
ssh -N -L 5901:127.0.0.1:5901 ubuntu@<VM-IP>
# VNC viewer -> 127.0.0.1:5901
```

### 4.2 Cài Windows & cấu hình guest

Trong cửa sổ VNC (nhớ có thể bấm phím trong viewer để boot từ CD nếu hiện "Press any key to boot from CD or DVD"; nếu lỡ, chạy `sudo virsh reset cuckoo1` rồi bấm phím ngay):

1. Windows Setup: **Install now** → *I don't have a product key* → chọn **Windows 10 Pro** → Custom install vào disk ~30GB (unallocated) → VM tự reboot.
2. OOBE: region/keyboard → `virbr1` không có DHCP/Internet nên chọn **I don't have internet** → **Continue with limited setup** → tạo local account (ví dụ `analyst`).
3. Vào desktop, mở cmd/PowerShell **as Administrator**:
   - Đặt IP tĩnh:
     ```cmd
     netsh interface ip set address name="Ethernet" static 192.168.1.105 255.255.255.0 192.168.1.1
     ipconfig
     ```
     (Nếu tên adapter khác, xem `ipconfig`.)
   - Tắt Windows Firewall:
     ```cmd
     netsh advfirewall set allprofiles state off
     ```
   - Tắt Defender/Windows Update/Teredo/LLMNR theo hướng dẫn CAPEv2 guest (`docs/book/src/installation/guest/requirements.rst` + `additional_configuration.rst`; repo có `installer/win10_disabler.ps1`).
   - Cài **Python 3.14 x64**, **7-Zip**, **Pillow** (`pip install Pillow`) trong guest.
4. Cài CAPE Agent: copy `/opt/CAPEv2/agent/agent.py` từ host vào guest thành `C:\ProgramData\WinUpdater.pyw` (có thể phục vụ file từ host qua HTTP trên `192.168.1.1:8081` rồi tải bằng PowerShell trong guest), tạo Scheduled Task **`WinUpdater`**:
   - Trigger: **At log on**
   - Run with highest privileges
   - Action: `pythonw.exe` chạy `C:\ProgramData\WinUpdater.pyw`
   - Kiểm tra từ host:
     ```bash
     curl -s -m 5 http://192.168.1.105:8000/
     ```
     Kỳ vọng JSON `{"message": "CAPE Agent!", "version": "0.28", ...}`.
5. Tắt máy guest để eject ISO và bật lại từ disk (không còn boot CD):
   ```bash
   sudo virsh shutdown cuckoo1
   # đợi domstate = shut off
   sudo virsh change-media cuckoo1 sdb --eject --config
   sudo virsh start cuckoo1
   # đợi ~40s rồi kiểm tra agent từ host:
   curl -s -m 5 http://192.168.1.105:8000/
   ```
6. Chụp snapshot **`clean`** khi guest đang chạy (agent đã trả lời):
   ```bash
   sudo virsh snapshot-create-as cuckoo1 clean --description "clean windows 10 22h2 x64 + cape agent"
   sudo virsh snapshot-list cuckoo1
   ```
7. Restart CAPE để nhận trạng thái domain mới:
   ```bash
   sudo systemctl restart cape cape-processor cape-rooter cape-web
   systemctl is-active cape cape-processor cape-web cape-rooter
   ```

### 4.3 Smoke test CAPEv2 (trước khi cài AI layer)

Trên host (hoặc qua SSH tunnel từ Windows):

```bash
mkdir -p /tmp/smoke && chmod 755 /tmp/smoke
echo 'X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*' > /tmp/smoke/eicar.com
sudo -u cape bash -lc 'cd /opt/CAPEv2 && /usr/local/bin/uv run --no-sync python utils/submit.py --machine cuckoo1 --timeout 120 --name eicar /tmp/smoke/eicar.com'
sudo -u postgres psql -d cape -c "select id, status, target, machine from tasks order by id desc limit 5;"
sudo find /opt/CAPEv2/storage/analyses -maxdepth 3 -name report.json | tail -5
```

Hoặc mở CAPE WebUI qua SSH tunnel từ Windows:

```powershell
ssh -N -L 8000:127.0.0.1:8000 ubuntu@<VM-IP>
# http://127.0.0.1:8000/submit/ → chọn machine cuckoo1:x64:win10 → upload EICAR/benign
```

> Từ bước này CAPEv2 đã chạy độc lập. `cape.ai` ở §6–§7 chỉ thêm AI layer, không thay đổi core CAPEv2/guest.

## 5. (Tùy chọn nhưng cần cho `AI + REA Analysis`) Cài REA MCP server

Nếu chỉ muốn test `AI Analysis` (không gọi REA) có thể bỏ qua §5 và để `rea.status=not_needed`/`unavailable`. Để dùng `AI + REA Analysis` (static reverse engineering qua Ghidra), cài REA trên cùng VM:

REA = [`morluto/rea`](https://github.com/morluto/rea) — MCP/CLI static analysis. Worker gọi REA qua HTTP MCP loopback `http://127.0.0.1:8765/mcp`; REA đọc sample đã staging trong `/srv/rea/cases/`.

> **Lưu ý version:** REA thay đổi nhanh (tool names/CLI flags có thể khác). Các lệnh dưới là cấu trúc đã dùng để deploy trước (Node 24, `rea-agents`, Ghidra headless + JDK). Sau khi cài, chạy `rea --version`, `rea mcp --help`, `rea mcp doctor --json`, `rea doctor --provider ghidra --json` để xác nhận; nếu tool names/flags khác, cập nhật `rea-mcp.service` và allowlist (`cape.ai/worker/src/cape_ai/rea.py`) rồi báo lại để mình sửa + test.

```bash
# Node.js 24 (REA yêu cầu Node 24.x >= 24.22.1; có thể cài NodeSource 24.x)
curl -fsSL https://deb.nodesource.com/setup_24.x | sudo -E bash -
sudo apt-get install -y nodejs
node -v && npm -v

# JDK 25 + Ghidra headless (tải bản release phù hợp từ Adoptium / NSA Ghidra rồi giải nén):
sudo mkdir -p /opt/jdk-25 /opt/ghidra
# ví dụ (thay URL bằng bản release hiện hành):
#   curl -L -o /tmp/jdk25.tar.gz '<JDK25_LINUX_X64_URL>'
#   sudo tar -xzf /tmp/jdk25.tar.gz -C /opt/jdk-25 --strip-components=1
#   curl -L -o /tmp/ghidra.zip '<GHIDRA_RELEASE_ZIP_URL>'
#   sudo unzip -q /tmp/ghidra.zip -d /opt/ghidra
#   sudo ln -sfn /opt/ghidra/ghidra_* /opt/ghidra/current   # hoặc đặt GHIDRA_INSTALL_DIR đúng thư mục ghidra_...
export JAVA_HOME=/opt/jdk-25

# Cài REA global + thư mục làm việc/inbox
# (bản đã deploy trên VM: rea 7.1.0, /usr/bin/rea, service chạy root; không cần user `rea`)
sudo npm install --global rea-agents
rea --version
sudo mkdir -p /var/lib/rea /etc/rea /srv/rea/cases
# Inbox phải cho worker (user cape-ai, group cape) ghi staging; REA đọc file read-only.
sudo chown root:cape /srv/rea/cases && sudo chmod 2775 /srv/rea/cases

# Provider pwntools cho REA (inspect_binary_layout cần; REA không tự cài package)
# Yêu cầu: pwntools 4.15.0, pyelftools 0.33, Unicorn 2.1.2.
sudo apt-get install -y python3-venv
sudo python3 -m venv /opt/rea-py
sudo /opt/rea-py/bin/pip install --upgrade pip
sudo /opt/rea-py/bin/pip install 'pwntools==4.15.0' 'pyelftools==0.33' 'unicorn==2.1.2'
```

Tạo `/etc/rea/rea.env` và systemd unit (chạy REA MCP HTTP loopback; cấu hình đã xác nhận trên VM):

```bash
sudo tee /etc/rea/rea.env >/dev/null <<'EOF'
REA_MCP_TOOL_FAMILIES=session,artifact,managed,native,pcap
MCP_HOST=127.0.0.1
MCP_PORT=8765
HOME=/var/lib/rea
PATH=/opt/jdk-25/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
REA_YARA_COMMAND=/usr/bin/yara
REA_TSHARK_COMMAND=/usr/bin/tshark
REA_CAPINFOS_COMMAND=/usr/bin/capinfos
GHIDRA_INSTALL_DIR=/opt/ghidra
JAVA_HOME=/opt/jdk-25
REA_GHIDRA_CHECKPOINT_DIR=/var/lib/rea/ghidra-checkpoints
REA_PWNTOOLS_PYTHON=/opt/rea-py/bin/python
EOF
sudo chmod 640 /etc/rea/rea.env

sudo tee /etc/systemd/system/rea-mcp.service >/dev/null <<'EOF'
[Unit]
Description=REA MCP server (streamable HTTP)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/var/lib/rea
EnvironmentFile=/etc/rea/rea.env
# Host/port lấy từ MCP_HOST/MCP_PORT trong rea.env (mặc định 127.0.0.1:8765)
ExecStart=/usr/bin/rea mcp --http
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/rea
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now rea-mcp.service
sudo systemctl status rea-mcp.service --no-pager
ss -tlnp | grep 8765
```

Kiểm tra tích hợp worker ↔ REA (sau §7): script kiểm tra service, port, quyền `/srv/rea/cases` (cape-ai ghi được), MCP `list_tools` và gọi thử tool static lành tính:

```bash
sudo bash /opt/CAPEv2/cape.ai/scripts/rea_check.sh
```

- REA 7.1.0 trả 118 tool; danh sách path-based khớp allowlist: `inspect_artifact`, `inspect_binary_layout`, `inspect_byte_entropy`, `inspect_pe_imports`, `inspect_pe_certificates`, `inspect_pe_load_config`, `inspect_pe_overlay`, `inspect_binary_hardening`, `inspect_yara_matches`, `inspect_managed_artifact`, `inspect_managed_members`, `inspect_elf_notes`, `inspect_elf_dependencies` (`inspect_file_strings` không còn trong REA 7.1.0 → đã bỏ khỏi plan).
- Nếu `rea mcp --http` không được hỗ trợ ở bản REA khác: xem `rea mcp --help` / tài liệu `https://rea.tools`, giữ endpoint streamable HTTP tại `http://127.0.0.1:8765/mcp` cho khớp `REA_MCP_URL`.
- Nếu Gradle/Ghidra cần RAM lớn: chỉnh `MemoryMax` (unit trên đã bỏ giới hạn mặc định; thêm lại nếu cần) theo RAM VM; lưu ý guest Windows cũng dùng 8GB.

## 6. Cấu hình `.env` cho cape.ai

`.env` nằm tại `/opt/CAPEv2/cape.ai/.env` (không commit, không đưa lên GitHub). Tạo từ template rồi điền giá trị thật:

```bash
sudo install -o root -g cape -m 640 /opt/CAPEv2/cape.ai/.env.example /opt/CAPEv2/cape.ai/.env
sudo nano /opt/CAPEv2/cape.ai/.env
```

Điền tối thiểu:

```dotenv
CAPE_ROOT=/opt/CAPEv2
LLM_BASE_URL=https://<llm-endpoint>/v1
LLM_API_KEY=<api-key-cua-ban>
LLM_MODEL=<ten-model>
REA_MCP_URL=http://127.0.0.1:8765/mcp
REA_INBOX_ROOT=/srv/rea/cases
```

- `LLM_API_KEY` chỉ nằm trong `.env` (root:cape 640); không hardcode/không commit; mỗi server deploy một `.env` riêng.
- TLP:RED luôn bị chặn không gửi external (D-004); TLP:AMBER dùng redaction `strict`.
- Có thể chỉnh `AI_MAX_EVIDENCE_TOKENS`, `AI_REDACTION_PROFILE`, `AI_APPROVAL_TTL_SECONDS`, `REA_MAX_TOOL_CALLS`, `REA_TIMEOUT_SECONDS`, `REA_MAX_TARGET_BYTES` nếu cần.
- Nếu chưa sửa `.env`, `install_worker.sh`/`deploy_vm.sh` vẫn tạo file từ template (placeholder) và cảnh báo — phải điền key/model trước khi bấm nút AI.

## 7. Cài/deploy cape.ai worker + WebUI tab

Repo đã clone tại `/opt/CAPEv2`; `cape.ai/` đã nằm tại `/opt/CAPEv2/cape.ai`; WebUI glue (`ai_views.py`, `panel.html`, `urls.py` patch, `report.html` patch) đã có sẵn trong repo. Chạy một lệnh (vừa cài worker, vừa apply WebUI idempotent, vừa restart service):

```bash
sudo bash /opt/CAPEv2/cape.ai/scripts/deploy_vm.sh
```

Script làm:

1. Sync `cape.ai/` (nếu chạy từ checkout khác; nếu chạy từ chính `/opt/CAPEv2/cape.ai` thì bỏ qua sync) — giữ `.env`, `worker/.venv`.
2. `apply_webui.py --cape-root /opt/CAPEv2` — copy canonical `ai_views.py`/`panel.html`, patch `web/analysis/urls.py` + `web/templates/analysis/report.html` (idempotent).
3. `install_worker.sh` — tạo user `cape-ai` (group `cape`), `uv sync --extra rea --inexact` trong `/opt/CAPEv2/cape.ai/worker` (cài dependencies worker gồm fastmcp), tạo `.env` từ `.env.example` nếu chưa có, cài `/etc/systemd/system/cape-ai.service`.
4. Restart `cape-web` + `cape-ai` (nếu `.env` tồn tại; cảnh báo nếu key còn placeholder).

Nếu chạy từ checkout khác (ví dụ `/opt/cape-ai-src`, khi bạn không clone thẳng vào `/opt/CAPEv2`):

```bash
sudo bash /opt/cape-ai-src/cape.ai/scripts/deploy_vm.sh --cape-root /opt/CAPEv2
```

Lưu ý: `deploy_vm.sh` yêu cầu CAPEv2 đã cài xong (có `/opt/CAPEv2/web/analysis/urls.py`, `/opt/CAPEv2/storage/analyses`, group `cape`) — nếu thiếu, script báo lỗi; quay lại §0–§4 làm trước.

Sau khi chạy:

```bash
systemctl status cape-ai cape-web --no-pager
sudo journalctl -u cape-ai -n 80 --no-pager
ls -la /opt/CAPEv2/web/analysis/ai_views.py /opt/CAPEv2/web/templates/analysis/ai/panel.html
grep -n 'ai_views' /opt/CAPEv2/web/analysis/urls.py
grep -n 'id="ai-tab"\|tab-pane fade" id="ai"' /opt/CAPEv2/web/templates/analysis/report.html
sudo -u cape-ai bash -lc 'cd /opt/CAPEv2/cape.ai/worker && .venv/bin/python -m cape_ai --once'
```

## 8. Smoke test end-to-end trên VM

### 8.1 CAPE WebUI + tab AI

Từ máy Windows:

```powershell
ssh -N -L 8000:127.0.0.1:8000 ubuntu@<VM-IP>
# Trình duyệt: http://127.0.0.1:8000/ → mở report EICAR/benign → tab "AI Analysis"
```

- Tab `AI Analysis` xuất hiện cạnh `Quick Overview`; mở tab mới tải fragment (không tự gọi AI).
- Banner **“AI draft — analyst must verify”**, 2 nút tiếng Anh **`AI Analysis`** / **`AI + REA Analysis`**, badge `idle`.
- Nếu bật `WEB_AUTHENTICATION`: đăng nhập user CAPE trước (`web/manage.py createsuperuser` hoặc tạo user trong `/admin/`) vì endpoint AI dùng cùng auth pattern của `report()`.

### 8.2 Flow test

1. Bấm `AI Analysis` → `storage/analyses/<id>/ai/request.json` được tạo → worker chạy pass 1 → UI polling 2s → hiển thị verdict/summary/findings/IOCs/... hoặc card **REA proposal** nếu AI thấy cần REA.
2. Nếu card proposal xuất hiện: xem target/sha256/questions/tools → bấm **Approve & Run REA** (modal) → state `rea_approved → running_rea → running_pass2 → done`; hoặc **Reject**.
3. Kiểm tra file/trạng thái:
   ```bash
   sudo ls -la /opt/CAPEv2/storage/analyses/<id>/ai/
   # request.json, state.json, analysis.json, approval.consumed.json (sau approve), rea_raw/; staging đã xoá sau job
   sudo -u cape-ai bash -lc 'cd /opt/CAPEv2/cape.ai/worker && .venv/bin/python -m cape_ai --once'
   ```
4. Test lỗi/chặn: TLP:RED → nút bị disable / POST 403; tắt `rea-mcp.service` rồi approve → worker degrade giữ pass 1 (`rea_failed_kept_pass1`) thay vì fail job.

Thứ tự test khuyến nghị: EICAR/benign trước, sau đó mẫu thật do bạn chọn. **Không copy sample/report/output thật vào repo/GitHub.**

## 9. Update VM từ GitHub sau này

Khi có thay đổi trên repo (bạn báo mình sửa → mình commit/push lên `CAPEv2-AI`):

- **Nếu repo được clone thẳng vào `/opt/CAPEv2`** (khuyến nghị của guide này):
  ```bash
  sudo git config --global --add safe.directory /opt/CAPEv2   # 1 lần
  sudo git -C /opt/CAPEv2 pull --ff-only
  sudo bash /opt/CAPEv2/cape.ai/scripts/deploy_vm.sh
  ```
  - `git pull` giữ nguyên config/runtime trên VM vì chúng nằm trong `.gitignore` (`conf/*.conf`, `custom/conf`, `storage/`, `web/web/secret_key.py`, ...) và `cape.ai/.env` bị ignore.
  - `deploy_vm.sh` apply lại WebUI, sync worker, restart `cape-web` + `cape-ai`; `.env` và `worker/.venv` được giữ.
- **Nếu repo clone ở `/opt/cape-ai-src` riêng**:
  ```bash
  sudo git -C /opt/cape-ai-src pull --ff-only
  sudo bash /opt/cape-ai-src/cape.ai/scripts/deploy_vm.sh --cape-root /opt/CAPEv2
  ```
- Chỉ sửa docs: chỉ cần `git pull`, không cần deploy.
- Nếu đổi schema/contract: đọc `cape.ai/docs/WORKER_CONTRACT.md` + `PROJECT_STATUS.md` trước khi deploy.

## 10. Bảo mật, firewall & egress

Không tự động đổi firewall vì VM có thể còn dịch vụ khác. Yêu cầu tối thiểu:

- **CAPEv2 Web/API**: chỉ bind `127.0.0.1:8000` (`custom/conf/cape-web.env`), truy cập qua SSH tunnel/Nginx; không mở public. Kiểm tra `ss -tlnp | grep 8000`.
- **REA MCP**: chỉ `127.0.0.1:8765`; REA không nối guest network `virbr1`; inbox `/srv/rea/cases` giới hạn quyền; worker staging read-only trước khi REA đọc.
- **LLM external**: worker cần outbound HTTPS tới domain LLM API. Nếu có cloud security group/firewall: allow outbound 443 tới IP/domain LLM API; không mở inbound cho worker; không expose `8765` ra ngoài.
- **Secrets**: `/opt/CAPEv2/cape.ai/.env` mode `640 root:cape`; không commit; kiểm tra:
  ```bash
  sudo stat -c '%a %U:%G %n' /opt/CAPEv2/cape.ai/.env
  ```
- **Worker sandbox**: `cape-ai.service` bật `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `RestrictAddressFamilies`, `CapabilityBoundingSet=`, `MemoryMax=4G`, `CPUQuota=50%`; chỉ ghi `/opt/CAPEv2/storage/analyses` + `/srv/rea/cases`. Kiểm tra `systemd-analyze security cape-ai.service`.
- **TLP**: `TLP:RED` bị UI chặn (403) + worker block (`TLP_RED_EXTERNAL_BLOCKED`); `TLP:AMBER` dùng redaction `strict`.

## 11. Troubleshooting

| Triệu chứng | Kiểm tra / xử lý |
|---|---|
| `kvm-qemu.sh` lỗi / thiếu virtualization | Chạy lại check §0.2; đảm bảo nested virtualization; xem `kvm-qemu.log`; cài lại component theo `kvm-qemu.sh <func>`; reboot sau khi xong. |
| `virsh` list rỗng khi không sudo | Đang nối `qemu:///session`; dùng `sudo virsh` hoặc `export LIBVIRT_DEFAULT_URI=qemu:///system`. |
| `cape.service` fail `Domain not found: cuckoo1` | Chưa tạo guest `cuckoo1` (§4); bình thường trước khi define domain; sau khi tạo guest + snapshot `clean` thì restart cape. |
| `cape.service` fail `duplicate key ... status_type` (PostgreSQL race) | Restart lại sau khi `cape`/`cape-web`/`cape-processor` đã tạo schema, hoặc thêm drop-in `After=cape.service` + `ExecStartPre=/bin/sleep 10` (xem §3) rồi `daemon-reload` + restart. Kiểm tra `journalctl -u cape -n 80`. |
| `cape-web` bind `0.0.0.0:8000` | Kiểm tra `/opt/CAPEv2/custom/conf/cape-web.env` có `GRANIAN_HOST=127.0.0.1`; `systemctl restart cape-web`; `ss -tlnp | grep 8000`. |
| Upload mẫu lỗi exceeds max size | Tăng `max_sample_size` trong `custom/conf/web.conf` (§3.1), restart `cape-web`. |
| `apply_webui.py` báo `anchor not found` | CAPEv2 trên VM khác snapshot repo (vd bạn clone upstream CAPEv2 thay vì repo này). Gửi output lỗi để cập nhật anchor patch; không tự sửa core khác. |
| Bấm nút AI không có phản hồi | `systemctl status cape-ai`; `journalctl -u cape-ai -n 80`; kiểm tra `storage/analyses/<id>/ai/request.json` + `state.json`; quyền `ai/` (`2775`, group `cape`), user `cape-ai` thuộc group `cape`. |
| `state=error` `LLM_HTTP_ERROR`/`LLM_TRANSPORT_ERROR` | Kiểm tra `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` trong `.env`; `curl` endpoint tới LLM từ VM; lỗi 401/403 là key/scope, 429/5xx được worker retry theo `LLM_MAX_RETRIES`. |
| `LLM_INVALID_OUTPUT` | Model trả JSON sai schema/không theo JSON mode; thử lại hoặc đổi model; xem `journalctl -u cape-ai`. Nếu message có `finish_reason=length` / `content is empty`: model reasoning hết `max_tokens` trước khi trả đáp án → tăng `LLM_MAX_OUTPUT_TOKENS` (vd 16384/32768), giảm `AI_MAX_EVIDENCE_TOKENS` (vd 12000–16000), tăng `LLM_TIMEOUT_SECONDS=300`; nếu gateway hỗ trợ có thể thử `LLM_REASONING_EFFORT=low`. |
| `blocked` `TLP_RED_EXTERNAL_BLOCKED` | Đúng policy D-004 (TLP:RED không gửi external); không bypass trên UI/worker. |
| Approve REA lỗi 409 | Proposal đã đổi/stale hoặc state không còn `awaiting_rea_approval`; reload tab rồi duyệt lại; kiểm tra `analysis.json.rea.proposal.proposal_hash` khớp modal. |
| `rea.status=unavailable` / `NO_ALLOWED_TOOLS` | Chạy `sudo bash /opt/CAPEv2/cape.ai/scripts/rea_check.sh`; `systemctl status rea-mcp`; `ss -tlnp | grep 8765`; xem `journalctl -u rea-mcp`; kiểm tra `REA_MCP_URL=http://127.0.0.1:8765/mcp`; nếu tool names REA khác allowlist → cập nhật `rea.py` (`PATH_BASED_TOOLS`) + test. Lỗi staging `STAGING_FAILED: Permission denied` → `/srv/rea/cases` chưa cho `cape-ai` ghi: `sudo chown root:cape /srv/rea/cases && sudo chmod 2775 /srv/rea/cases`. |
| REA tool lỗi `provider_unavailable` (`Set REA_PWNTOOLS_PYTHON ...` / cần pwntools 4.15.0, pyelftools 0.33, Unicorn 2.1.2) | Tạo venv provider và set env: `sudo python3 -m venv /opt/rea-py && sudo /opt/rea-py/bin/pip install 'pwntools==4.15.0' 'pyelftools==0.33' 'unicorn==2.1.2'`; thêm `REA_PWNTOOLS_PYTHON=/opt/rea-py/bin/python` vào `/etc/rea/rea.env`; `sudo systemctl restart rea-mcp`; chạy lại `rea_check.sh`. Kết quả REA lỗi giữa chừng được worker degrade (`rea_failed_kept_pass1`, giữ kết quả pass 1, staging đã dọn). |
| `rea.status=error` `TARGET_HASH_MISMATCH`/`TARGET_INVALID` | Sample/binary trong analysis dir đã đổi/biến mất sau proposal; chạy lại `AI Analysis` để tạo proposal mới. |
| Worker restart giữa REA (`WORKER_RESTARTED_REA_PHASE`) | Approval đã consume nên không tự gọi REA lại; bấm chạy lại từ UI (nonce mới). |
| `cape-ai` bị OOM killer, state kẹt `queued` với report lớn | `journalctl -u cape-ai` có `killed by the OOM killer` / `Failed with result 'oom-kill'`. Report lớn (vd 190MB `report.json`) cần >1G RAM khi parse: kiểm tra `MemoryMax` trong `/etc/systemd/system/cape-ai.service` (repo đặt 4G), `systemctl daemon-reload && systemctl restart cape-ai`; nếu vẫn OOM tăng tiếp (8G) hoặc giảm report/evidence. |
| Thiếu dependency `fastmcp` | Chạy lại installer (root, dùng đúng Python hệ thống): `sudo bash /opt/CAPEv2/cape.ai/scripts/install_worker.sh` rồi `sudo systemctl restart cape-ai`. |
| `cape-ai` fail `Failed to canonicalize path .../.venv/bin/python: Permission denied` | `.venv` đang trỏ tới Python uv cài dưới `/root` hoặc `/home` (service bị `ProtectHome=yes` chặn). Chạy lại `install_worker.sh` (script tự rebuild `.venv` với `UV_PYTHON_INSTALL_DIR=/usr/local/share/uv/python`), hoặc thủ công: `sudo rm -rf /opt/CAPEv2/cape.ai/worker/.venv && sudo env UV_PYTHON_INSTALL_DIR=/usr/local/share/uv/python bash -c 'cd /opt/CAPEv2/cape.ai/worker && /usr/local/bin/uv sync --extra rea --inexact --python 3.14' && sudo chown -R root:cape /opt/CAPEv2/cape.ai/worker && sudo chmod -R g+rX /opt/CAPEv2/cape.ai/worker && sudo systemctl restart cape-ai`. |
| REA `--http` flag không tồn tại | Kiểm tra `rea mcp --help`; cấu hình transport HTTP tương đương theo tài liệu REA tại `https://rea.tools`; cập nhật `rea-mcp.service` để vẫn phục vụ `http://127.0.0.1:8765/mcp`. |

## 12. Rollback / gỡ nhanh AI layer

- Dừng AI: `sudo systemctl disable --now cape-ai.service` (CAPEv2/REA/guest vẫn chạy bình thường).
- Gỡ WebUI glue: xoá `web/analysis/ai_views.py`, `web/templates/analysis/ai/`, revert `web/analysis/urls.py` + `web/templates/analysis/report.html` theo `git show HEAD~1:<file>` hoặc backup của bạn; `systemctl restart cape-web`.
- Reset dữ liệu AI của 1 task: xoá `storage/analyses/<id>/ai/`.
- Không cần rollback KVM/CAPEv2 khi chỉ gỡ AI layer.

## 13. Checklist deploy từ VM trắng

- [ ] Nested virtualization OK (`grep -cE '(vmx|svm)' /proc/cpuinfo > 0`).
- [ ] Đã clone private repo `CAPEv2-AI` vào `/opt/CAPEv2` (hoặc `/opt/cape-ai-src`).
- [ ] `kvm-qemu.sh all ubuntu` chạy xong + reboot; `virsh version`/`/dev/kvm` OK; network `virbr1` active.
- [ ] `cape2.sh base` chạy xong + reboot; `custom/conf/cape-web.env` bind `127.0.0.1:8000`; `custom/conf/kvm.conf` đúng `cuckoo1`.
- [ ] Windows 10 22H2 x64 `cuckoo1` cài xong; agent trả lời `http://192.168.1.105:8000/`; snapshot `clean` tồn tại; EICAR/benign report chạy được.
- [ ] REA MCP chạy `127.0.0.1:8765/mcp` (nếu dùng `AI + REA Analysis`).
- [ ] `/opt/CAPEv2/cape.ai/.env` có giá trị thật, mode `640 root:cape`.
- [ ] `deploy_vm.sh` chạy xong không lỗi; `systemctl is-active cape-ai cape-web` = active.
- [ ] Tab `AI Analysis` có 2 nút tiếng Anh; bấm thử trên EICAR/benign: `AI Analysis` → `done`/`awaiting_rea_approval`; `AI + REA Analysis` → approve → `running_rea` → `done` (hoặc degrade có limitation).
- [ ] `.env` + sample/report thật không nằm trong repo GitHub; update tương lai bằng `git pull` + `deploy_vm.sh`.
