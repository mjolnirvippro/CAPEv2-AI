#!/usr/bin/env bash
# cape.ai worker installer for the Ubuntu VM.
#
# PREREQUISITE: CAPEv2 must already be installed (default /opt/CAPEv2, user/group cape, uv installed).
# For a completely blank Ubuntu 24.04 VM, follow cape.ai/docs/DEPLOY_VM.md sections 0-4 first.
# This script only installs the cape.ai worker service; it does not install CAPEv2/KVM/REA.
# Creates the service user, syncs the worker venv (uv), installs systemd unit and .env template.
# Does NOT overwrite an existing cape.ai/.env and never contains secrets itself.
set -euo pipefail

CAPE_ROOT="${CAPE_ROOT:-/opt/CAPEv2}"
SERVICE_NAME="cape-ai"
SERVICE_USER="cape-ai"
CAPE_GROUP="cape"
CAPE_AI_ROOT="${CAPE_ROOT}/cape.ai"
WORKER_DIR="${CAPE_AI_ROOT}/worker"
ENV_FILE="${CAPE_AI_ROOT}/.env"
ENV_EXAMPLE="${CAPE_AI_ROOT}/.env.example"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CAPE_AI_SRC="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: run as root (sudo bash $0)" >&2
  exit 1
fi

if [[ ! -d "${CAPE_ROOT}/web" ]]; then
  echo "ERROR: CAPE_ROOT=${CAPE_ROOT} does not look like an installed CAPEv2 checkout." >&2
  echo "       For a blank Ubuntu 24.04 VM, follow cape.ai/docs/DEPLOY_VM.md sections 0-4 first." >&2
  exit 1
fi

if [[ ! -f "${WORKER_DIR}/pyproject.toml" ]]; then
  echo "ERROR: worker project not found at ${WORKER_DIR}; sync cape.ai/ into ${CAPE_ROOT} first (see docs/DEPLOY_VM.md)." >&2
  exit 1
fi

UV_BIN="${UV_BIN:-/usr/local/bin/uv}"
if [[ ! -x "${UV_BIN}" ]]; then
  UV_BIN="$(command -v uv || true)"
fi
if [[ -z "${UV_BIN}" || ! -x "${UV_BIN}" ]]; then
  echo "ERROR: uv not found (expected /usr/local/bin/uv or on PATH)" >&2
  exit 1
fi

# Use the same system-wide uv-managed Python that cape2.sh installs. Without this, running
# as root makes uv pick /root/.local/share/uv/python, which the cape-ai service cannot
# traverse (ProtectHome=yes) -> "failed to canonicalize path .../.venv/bin/python".
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-/usr/local/share/uv/python}"

if ! getent group "${CAPE_GROUP}" >/dev/null 2>&1; then
  echo "ERROR: group ${CAPE_GROUP} not found (CAPEv2 must be installed first; see docs/DEPLOY_VM.md sections 0-4)." >&2
  exit 1
fi

if ! id "${SERVICE_USER}" >/dev/null 2>&1; then
  echo "[+] creating system user ${SERVICE_USER} (group ${CAPE_GROUP})"
  useradd --system --no-create-home --shell /usr/sbin/nologin --gid "${CAPE_GROUP}" "${SERVICE_USER}"
fi

VENV_PY="${WORKER_DIR}/.venv/bin/python"
if [[ -e "${VENV_PY}" ]]; then
  VENV_PY_REAL="$(readlink -f "${VENV_PY}" 2>/dev/null || true)"
  case "${VENV_PY_REAL}" in
    /root/*|/home/*)
      echo "[i] rebuilding ${WORKER_DIR}/.venv (interpreter ${VENV_PY_REAL} is not readable by ${SERVICE_USER})"
      rm -rf "${WORKER_DIR}/.venv"
      ;;
  esac
fi

echo "[+] syncing worker environment (uv sync --extra rea)"
(cd "${WORKER_DIR}" && "${UV_BIN}" sync --extra rea --inexact --python 3.14)
# Ensure the service user can read the project/venv (files are created by root or rsync owner).
chown -R root:"${CAPE_GROUP}" "${WORKER_DIR}"
chmod -R g+rX "${WORKER_DIR}"
chown root:"${CAPE_GROUP}" "${ENV_FILE}" 2>/dev/null || true
if [[ -f "${ENV_FILE}" ]]; then
  chmod 640 "${ENV_FILE}"
fi

if [[ ! -f "${ENV_FILE}" ]]; then
  if [[ -f "${ENV_EXAMPLE}" ]]; then
    echo "[+] creating ${ENV_FILE} from .env.example (edit secrets before enabling AI!)"
    install -o root -g "${CAPE_GROUP}" -m 640 "${ENV_EXAMPLE}" "${ENV_FILE}"
  else
    echo "WARN: ${ENV_EXAMPLE} not found; create ${ENV_FILE} manually" >&2
  fi
else
  echo "[i] keeping existing ${ENV_FILE} (not overwritten)"
fi

install -d -m 2775 -o root -g "${CAPE_GROUP}" "${CAPE_ROOT}/storage/analyses"

UNIT_SRC="${CAPE_AI_SRC}/systemd/cape-ai.service"
UNIT_DST="/etc/systemd/system/${SERVICE_NAME}.service"
if [[ ! -f "${UNIT_SRC}" ]]; then
  echo "ERROR: missing unit source ${UNIT_SRC}" >&2
  exit 1
fi
echo "[+] installing ${UNIT_DST}"
install -m 644 "${UNIT_SRC}" "${UNIT_DST}"
systemctl daemon-reload
systemctl enable "${SERVICE_NAME}.service"

echo "[+] done."
echo "    Next:"
echo "      1. Edit ${ENV_FILE} (LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, REA_*; chmod 640 root:${CAPE_GROUP})."
echo "      2. Apply WebUI glue if not done: python3 ${CAPE_AI_ROOT}/scripts/apply_webui.py --cape-root ${CAPE_ROOT}"
echo "      3. Start service: systemctl enable --now ${SERVICE_NAME}.service && systemctl status ${SERVICE_NAME}.service"
echo "      4. Restart cape-web if templates/urls changed: systemctl restart cape-web"
echo "    Note: this script does not configure firewall/egress allowlist; see cape.ai/docs/DEV_WORKFLOW.md."
