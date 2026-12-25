#!/usr/bin/env bash
# Diagnostic for cape.ai worker <-> REA MCP integration on the same VM.
# Read-only except for a tiny write/read probe inside REA_INBOX_ROOT.
# Run as root: sudo bash cape.ai/scripts/rea_check.sh
set -uo pipefail

CAPE_ROOT="${CAPE_ROOT:-/opt/CAPEv2}"
ENV_FILE="${CAPE_ROOT}/cape.ai/.env"
WORKER_DIR="${CAPE_ROOT}/cape.ai/worker"
PY="${WORKER_DIR}/.venv/bin/python"
PROBE_TARGET="${1:-}"

echo "== 1. cape.ai .env (REA/CAPE vars) =="
if [ -f "$ENV_FILE" ]; then
  grep -E '^(CAPE_ROOT|REA_MCP_URL|REA_INBOX_ROOT|REA_MAX_TOOL_CALLS|REA_TIMEOUT_SECONDS|REA_MAX_TARGET_BYTES)=' "$ENV_FILE" || true
else
  echo "MISSING $ENV_FILE"
fi

echo
echo "== 2. REA service / process / port =="
systemctl list-unit-files --no-pager 2>/dev/null | grep -i rea || echo "(no rea* unit file)"
for u in rea-mcp.service rea.service; do
  if systemctl cat "$u" >/dev/null 2>&1; then
    echo "--- systemctl cat $u ---"
    systemctl cat "$u" --no-pager 2>/dev/null | sed -n '1,80p'
    systemctl status "$u" --no-pager -n 0 2>&1 | sed -n '1,12p' || true
  fi
done
command -v docker >/dev/null 2>&1 && { echo "--- docker ps (rea) ---"; docker ps --format '{{.Names}} | {{.Image}} | {{.Ports}}' 2>/dev/null | grep -i rea || true; }
echo "--- listeners :8765 ---"
ss -tlnp 2>/dev/null | grep -E ':8765\b' || echo "NO LISTENER on 8765"
echo "--- http probe 127.0.0.1:8765/mcp ---"
curl -sS -m 5 -o /dev/null -w 'GET /mcp -> HTTP %{http_code}\n' http://127.0.0.1:8765/mcp 2>&1 || true
echo "--- processes matching rea/ghidra ---"
ps -eo pid,user,args | grep -Ei 'rea|ghidra' | grep -v grep | head -20 || true

echo
echo "== 3. REA CLI / env / users / dirs =="
command -v rea || true
rea --version 2>&1 | head -5 || true
if [ -f /etc/rea/rea.env ]; then
  echo "--- /etc/rea/rea.env ---"
  sed -E 's/(KEY|TOKEN|SECRET|PASSWORD)=.*/\1=***REDACTED***/I' /etc/rea/rea.env
  PWN_PY="$(grep -E '^REA_PWNTOOLS_PYTHON=' /etc/rea/rea.env | tail -1 | cut -d= -f2-)"
  if [ -n "$PWN_PY" ]; then
    echo "REA_PWNTOOLS_PYTHON=$PWN_PY"
    if [ -x "$PWN_PY" ]; then
      "$PWN_PY" -c 'import pwn, elftools, unicorn; print("pwntools", pwn.__version__ if hasattr(pwn,"__version__") else "ok"); import importlib.metadata as m; print("versions:", m.version("pwntools"), m.version("pyelftools"), m.version("unicorn"))' 2>&1 || true
    else
      echo "REA_PWNTOOLS_PYTHON is NOT executable"
    fi
  else
    echo "REA_PWNTOOLS_PYTHON is NOT set (inspect_binary_layout/etc will fail with provider_unavailable)"
  fi
fi
ls -ld /opt/ghidra /opt/ghidra/* /opt/jdk-25 /var/lib/rea /srv/rea /srv/rea/cases 2>&1 | head -30
id rea 2>&1 || true
id cape-ai 2>&1 || true
getent group cape rea 2>&1 || true

echo
echo "== 4. Shared inbox write/read test =="
INBOX="$(grep -E '^REA_INBOX_ROOT=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2-)"
INBOX="${INBOX:-/srv/rea/cases}"
echo "inbox=$INBOX"
if [ -d "$INBOX" ]; then
  probe="$INBOX/.cape-ai-write-probe"
  if sudo -u cape-ai sh -c "printf ok > '$probe'" 2>/tmp/rea_probe.err; then
    echo "cape-ai can WRITE inbox: OK"
    chmod 444 "$probe" 2>/dev/null || true
    if id rea >/dev/null 2>&1; then
      if sudo -u rea sh -c "cat '$probe'" >/dev/null 2>&1; then
        echo "rea can READ staged file: OK"
      else
        echo "rea CANNOT read staged file"
      fi
    else
      REA_USER="$(ps -o user= -p "$(pgrep -f 'rea mcp' | head -1)" 2>/dev/null | tr -d ' ' || true)"
      echo "no 'rea' system user; REA service runs as: ${REA_USER:-unknown} (reads staged file if root/readable)"
    fi
    rm -f "$probe"
  else
    echo "cape-ai CANNOT write inbox"
    cat /tmp/rea_probe.err 2>/dev/null || true
  fi
  rm -f /tmp/rea_probe.err
else
  echo "MISSING inbox dir $INBOX"
fi

echo
echo "== 5. Worker MCP probe (fastmcp Client -> list_tools + static call) =="
if [ -x "$PY" ]; then
  sudo -u cape-ai env UV_CACHE_DIR=/tmp/uv-cache CAPE_AI_ENV_FILE="$ENV_FILE" REA_PROBE_PATH="$PROBE_TARGET" "$PY" - <<'PYEOF'
import asyncio
import json
import os
import sys

try:
    from fastmcp import Client
    from cape_ai.config import Settings
    from cape_ai.rea import PATH_BASED_TOOLS, is_tool_allowed
except Exception as exc:
    print("IMPORT_ERROR:", repr(exc))
    sys.exit(1)


async def main():
    s = Settings.load()
    print("url:", s.rea_mcp_url)
    try:
        async with Client(s.rea_mcp_url, timeout=60) as c:
            tools = await c.list_tools()
    except Exception as exc:
        print("MCP_CONNECT_ERROR:", repr(exc))
        return
    names = sorted(str(t.name) for t in tools)
    print("tool_count:", len(names))
    print("tools:", ", ".join(names))
    available = set(names)
    usable = [t for t in PATH_BASED_TOOLS if t in available and is_tool_allowed(t)]
    missing = [t for t in PATH_BASED_TOOLS if t not in available]
    print("PATH_BASED_TOOLS usable:", ", ".join(usable) if usable else "NONE")
    print("PATH_BASED_TOOLS missing:", ", ".join(missing) if missing else "none")
    for t in tools:
        if str(t.name) in ("inspect_artifact", "inspect_binary_layout", "inspect_file_strings", "inspect_pe_imports"):
            schema = getattr(t, "inputSchema", None) or getattr(t, "input_schema", None)
            print("schema", t.name, ":", json.dumps(schema, ensure_ascii=False)[:700] if schema else "?")
    probe_path = os.environ.get("REA_PROBE_PATH") or next((p for p in ("/usr/bin/true", "/bin/ls") if os.path.isfile(p)), None)
    if not probe_path or not os.path.isfile(probe_path):
        print("CALL_SKIPPED: no probe file found (pass a readable file path as $1)")
        return
    try:
        # CAPE's analyses/<id>/binary is often a symlink to storage/binaries/<sha>.bin; REA
        # rejects symlinks for some PE tools, and the worker stages a regular copy anyway.
        probe_path = os.path.realpath(probe_path)
        with open(probe_path, "rb") as fh:
            head = fh.read(4)
    except OSError as exc:
        print("CALL_SKIPPED: cannot read", probe_path, repr(exc))
        return
    if head.startswith(b"MZ"):
        probe_tools = ("inspect_artifact", "inspect_pe_imports", "inspect_pe_overlay", "inspect_byte_entropy")
    elif head.startswith(b"\x7fELF"):
        probe_tools = ("inspect_artifact", "inspect_binary_layout", "inspect_byte_entropy")
    else:
        probe_tools = ("inspect_artifact", "inspect_byte_entropy")
    print("probe_path:", probe_path)
    tried = 0
    for tool in probe_tools:
        if tool not in available:
            continue
        tried += 1
        try:
            async with Client(s.rea_mcp_url, timeout=180) as c:
                res = await c.call_tool(tool, {"path": probe_path})
            data = getattr(res, "structured_content", None)
            if data is None:
                data = getattr(res, "data", None)
            if data is None:
                data = res
            print("CALL_OK", tool, "path=" + probe_path, "->", str(data)[:200])
        except Exception as exc:
            print("CALL_ERROR", tool, ":", repr(exc)[:500])
    if tried == 0:
        print("CALL_SKIPPED: none of the probed tools are available")


asyncio.run(main())
PYEOF
else
  echo "worker python not found: $PY"
fi
