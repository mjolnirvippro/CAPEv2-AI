#!/usr/bin/env bash
# cape.ai VM deploy/update script.
#
# PREREQUISITE: CAPEv2 must already be installed at ${CAPE_ROOT:-/opt/CAPEv2}.
# For a completely blank Ubuntu 24.04 VM (no KVM/CAPEv2/Windows guest/REA), first follow
# cape.ai/docs/DEPLOY_VM.md sections 0-4 (host, KVM, CAPEv2, Windows guest, REA), then run this script.
# This script only deploys/updates the cape.ai layer (it never installs CAPEv2 itself).
#
# What it does:
#   1. Syncs cape.ai/ from this repo checkout into ${CAPE_ROOT}/cape.ai (preserves .env, worker/.venv).
#   2. Applies WebUI glue into ${CAPE_ROOT} (ai_views.py, panel.html, urls.py + report.html patches).
#   3. Runs install_worker.sh (user, uv sync, .env template, systemd unit).
#   4. Restarts cape-web and (re)starts cape-ai when possible.
#
# It deliberately does NOT copy the repo's CAPEv2 core files over ${CAPE_ROOT}; only cape.ai and the
# two documented WebUI glue files are touched. Works for first deploy and subsequent updates.
set -euo pipefail

CAPE_ROOT="${CAPE_ROOT:-/opt/CAPEv2}"
SKIP_INSTALL=0
NO_RESTART=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --cape-root) CAPE_ROOT="$2"; shift 2 ;;
    --skip-install) SKIP_INSTALL=1; shift ;;
    --no-restart) NO_RESTART=1; shift ;;
    -h|--help)
      echo "Usage: sudo bash cape.ai/scripts/deploy_vm.sh [--cape-root /opt/CAPEv2] [--skip-install] [--no-restart]"
      exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: run as root (sudo bash $0)" >&2
  exit 1
fi

if [[ ! -d "${CAPE_ROOT}/web" ]] || [[ ! -f "${CAPE_ROOT}/web/analysis/urls.py" ]]; then
  echo "ERROR: ${CAPE_ROOT} does not look like an installed CAPEv2 (missing web/analysis/urls.py)." >&2
  echo "       This script only deploys the cape.ai layer on top of a running CAPEv2." >&2
  echo "       For a blank Ubuntu 24.04 VM, follow cape.ai/docs/DEPLOY_VM.md sections 0-4 first." >&2
  exit 1
fi
if [[ ! -d "${CAPE_ROOT}/storage/analyses" ]]; then
  echo "ERROR: ${CAPE_ROOT}/storage/analyses not found; CAPEv2 is not installed/initialized yet." >&2
  echo "       Follow cape.ai/docs/DEPLOY_VM.md sections 0-4 first." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CAPE_AI_SRC="$(cd "${SCRIPT_DIR}/.." && pwd)"
CAPE_AI_DST="${CAPE_ROOT}/cape.ai"

echo "[1/4] syncing cape.ai -> ${CAPE_AI_DST} (preserving .env and worker/.venv)"
mkdir -p "${CAPE_AI_DST}"
if [[ "${CAPE_AI_SRC}" != "${CAPE_AI_DST}" ]]; then
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
      --exclude '.env' \
      --exclude 'worker/.venv/' \
      --exclude 'worker/.pytest_cache/' \
      --exclude 'worker/.ruff_cache/' \
      --exclude '__pycache__/' \
      --exclude '*.pyc' \
      "${CAPE_AI_SRC}/" "${CAPE_AI_DST}/"
  else
    echo "WARN: rsync not found, using cp (stale files may remain)" >&2
    cp -a "${CAPE_AI_SRC}/." "${CAPE_AI_DST}/"
  fi
else
  echo "    (already running from deployed cape.ai; skipping copy)"
fi

echo "[2/4] applying WebUI glue into ${CAPE_ROOT}"
python3 "${CAPE_AI_DST}/scripts/apply_webui.py" --cape-root "${CAPE_ROOT}"

if [[ "${SKIP_INSTALL}" -eq 0 ]]; then
  echo "[3/4] installing/updating worker service"
  CAPE_ROOT="${CAPE_ROOT}" bash "${CAPE_AI_DST}/scripts/install_worker.sh"
else
  echo "[3/4] skipped install_worker.sh (--skip-install)"
fi

if [[ "${NO_RESTART}" -eq 0 ]]; then
  echo "[4/4] restarting services"
  # NB: avoid `systemctl list-unit-files | grep -q` under `set -o pipefail`: grep -q exits
  # early, systemctl can die with SIGPIPE (141) and the condition silently fails.
  if systemctl cat cape-web.service >/dev/null 2>&1; then
    systemctl restart cape-web.service
  fi
  if [[ -f "${CAPE_AI_DST}/.env" ]]; then
    if grep -q 'replace-with-your-api-key' "${CAPE_AI_DST}/.env" 2>/dev/null; then
      echo "WARN: ${CAPE_AI_DST}/.env still has placeholder LLM_API_KEY; edit it before testing AI."
    fi
    if systemctl cat cape-ai.service >/dev/null 2>&1; then
      systemctl enable cape-ai.service
      systemctl restart cape-ai.service
    fi
  else
    echo "WARN: ${CAPE_AI_DST}/.env not found; create it from .env.example, then: systemctl enable --now cape-ai.service"
  fi
else
  echo "[4/4] skipped service restart (--no-restart)"
fi

echo "[+] deploy/update completed."
echo "    Check: systemctl status cape-ai cape-web --no-pager"
echo "           journalctl -u cape-ai -n 50 --no-pager"
echo "           tail -n 50 /var/log/nginx/error.log 2>/dev/null || true"
