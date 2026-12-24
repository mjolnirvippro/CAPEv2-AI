"""Django views for the CAPEv2 WebUI 'AI Analysis' tab (cape.ai M2).

Self-contained: Django + stdlib only (no LLM/REA/MCP imports, no secrets).
All reads/writes are restricted to `storage/analyses/<task_id>/ai/`.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.http import require_POST, require_safe

SCHEMA_VERSION = 1
VALID_MODES = {"ai_only", "ai_rea"}
ACTIVE_STATES = {"queued", "running_pass1", "rea_approved", "running_rea", "running_pass2"}
TERMINAL_STATES = {"done", "error", "blocked"}
MAX_JSON_BYTES = 10 * 1024 * 1024


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _auth_required(view_func: Any) -> Any:
    web_auth = bool(getattr(settings, "WEB_AUTHENTICATION", False))
    if not web_auth:
        return view_func
    try:
        from analysis.views import conditional_login_required  # type: ignore

        return conditional_login_required(login_required, web_auth)(view_func)
    except Exception:
        return login_required(view_func)


def _storage_root() -> Path:
    env_override = os.environ.get("CAPE_STORAGE_ROOT")
    if env_override:
        return Path(env_override)
    setting_override = getattr(settings, "CAPE_AI_STORAGE_ROOT", None)
    if setting_override:
        return Path(setting_override)
    cuckoo_path = getattr(settings, "CUCKOO_PATH", None)
    if cuckoo_path:
        return Path(cuckoo_path) / "storage"
    return Path(os.environ.get("CAPE_ROOT", "/opt/CapEv2")) / "storage"


def _analysis_dir(task_id: int) -> Path:
    return _storage_root() / "analyses" / str(int(task_id))


def _ai_dir(analysis_dir: Path) -> Path:
    return analysis_dir / "ai"


def _request_path(analysis_dir: Path) -> Path:
    return _ai_dir(analysis_dir) / "request.json"


def _state_path(analysis_dir: Path) -> Path:
    return _ai_dir(analysis_dir) / "state.json"


def _analysis_result_path(analysis_dir: Path) -> Path:
    return _ai_dir(analysis_dir) / "analysis.json"


def _approval_path(analysis_dir: Path) -> Path:
    return _ai_dir(analysis_dir) / "approval.json"


def _reject_path(analysis_dir: Path) -> Path:
    return _ai_dir(analysis_dir) / "rea_reject.json"


def _report_path(analysis_dir: Path) -> Path | None:
    reports = analysis_dir / "reports"
    plain = reports / "report.json"
    if plain.is_file():
        return plain
    zipped = reports / "report.json.zip"
    if zipped.is_file():
        return zipped
    return None


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file() or path.stat().st_size > MAX_JSON_BYTES:
            return None
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json_atomic(path: Path, data: dict[str, Any], mode: int = 0o664) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(path.parent, 0o2775)
        except OSError:
            pass
    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name == "posix":
            try:
                os.chmod(tmp_name, mode)
            except OSError:
                pass
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _normalize_tlp(raw: Any) -> str:
    if raw is None:
        return "AMBER"
    text = str(raw).strip().upper()
    if text.startswith("TLP:"):
        text = text[4:].strip()
    if text in {"CLEAR", "GREEN", "AMBER", "RED"}:
        return text
    return "AMBER"


def _read_report_tlp(analysis_dir: Path) -> tuple[bool, str]:
    """Return (report_exists, normalized TLP)."""
    report = _report_path(analysis_dir)
    if report is None:
        return False, "AMBER"
    try:
        if report.suffix == ".zip":
            with zipfile.ZipFile(report) as zf:
                members = [m for m in zf.namelist() if m.replace("\\", "/").endswith("report.json")]
                if not members:
                    return True, "AMBER"
                raw = zf.read(members[0])
        else:
            raw = report.read_bytes()
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            return True, "AMBER"
        info = data.get("info") if isinstance(data.get("info"), dict) else {}
        value = info.get("tlp")
        if value in (None, ""):
            value = data.get("tlp")
        return True, _normalize_tlp(value)
    except (OSError, ValueError, zipfile.BadZipFile):
        return True, "AMBER"


def _proposal_hash(proposal: dict[str, Any]) -> str:
    plan = {k: v for k, v in proposal.items() if k != "proposal_hash"}
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _requested_by(request: Any) -> str:
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        try:
            return str(user.get_username())[:150] or "anonymous"
        except Exception:
            return "anonymous"
    return "anonymous"


def _build_context(
    request: Any,
    task_id: int,
    *,
    action_error: str | None = None,
    action_notice: str | None = None,
) -> dict[str, Any]:
    analysis_dir = _analysis_dir(task_id)
    task_exists = analysis_dir.is_dir()
    report_exists, tlp = _read_report_tlp(analysis_dir) if task_exists else (False, "AMBER")

    request_doc = _read_json(_request_path(analysis_dir)) if task_exists else None
    state_doc = _read_json(_state_path(analysis_dir)) if task_exists else None
    analysis_doc = _read_json(_analysis_result_path(analysis_dir)) if task_exists else None
    approval_doc = _read_json(_approval_path(analysis_dir)) if task_exists else None
    reject_doc = _read_json(_reject_path(analysis_dir)) if task_exists else None

    state_name = "idle"
    state_matches = bool(
        state_doc
        and request_doc
        and state_doc.get("request_nonce") == request_doc.get("nonce")
    )
    if state_doc and (state_matches or not request_doc):
        state_name = str(state_doc.get("state") or "idle")
    elif request_doc and (not state_doc or not state_matches):
        state_name = "queued"

    proposal: dict[str, Any] | None = None
    if isinstance(analysis_doc, dict):
        rea = analysis_doc.get("rea")
        if isinstance(rea, dict) and isinstance(rea.get("proposal"), dict):
            proposal = rea["proposal"]

    proposal_hash = ""
    if state_name == "awaiting_rea_approval" and proposal:
        proposal_hash = str(proposal.get("proposal_hash") or "")

    approval_recorded = bool(
        approval_doc
        and proposal_hash
        and approval_doc.get("proposal_hash") == proposal_hash
        and state_doc
        and approval_doc.get("request_nonce") == state_doc.get("request_nonce")
    )
    rejection_recorded = bool(
        reject_doc
        and proposal_hash
        and reject_doc.get("proposal_hash") == proposal_hash
        and state_doc
        and reject_doc.get("request_nonce") == state_doc.get("request_nonce")
    )

    tlp_red = tlp == "RED"
    is_active = state_name in ACTIVE_STATES
    can_run = bool(
        task_exists
        and report_exists
        and not tlp_red
        and state_name in {"idle", "done", "error", "blocked"}
    )
    can_approve = bool(
        state_name == "awaiting_rea_approval"
        and proposal_hash
        and not approval_recorded
        and not rejection_recorded
    )
    poll = bool(is_active or approval_recorded or rejection_recorded)

    return {
        "task_id": task_id,
        "task_exists": task_exists,
        "report_exists": report_exists,
        "tlp": tlp,
        "tlp_red": tlp_red,
        "state": state_doc,
        "state_name": state_name,
        "state_detail": state_doc.get("state_detail") if isinstance(state_doc, dict) else "",
        "state_error": state_doc.get("error") if isinstance(state_doc, dict) else None,
        "state_warnings": state_doc.get("warnings") if isinstance(state_doc, dict) else [],
        "request": request_doc,
        "analysis": analysis_doc,
        "rea": analysis_doc.get("rea") if isinstance(analysis_doc, dict) else None,
        "proposal": proposal,
        "proposal_hash": proposal_hash,
        "approval": approval_doc,
        "approval_recorded": approval_recorded,
        "reject": reject_doc,
        "rejection_recorded": rejection_recorded,
        "is_active": is_active,
        "can_run": can_run,
        "can_approve": can_approve,
        "poll": poll,
        "action_error": action_error,
        "action_notice": action_notice,
    }


def _render_panel(
    request: Any,
    task_id: int,
    *,
    action_error: str | None = None,
    action_notice: str | None = None,
    status: int = 200,
):
    context = _build_context(request, task_id, action_error=action_error, action_notice=action_notice)
    return render(request, "analysis/ai/panel.html", context, status=status)


@require_safe
@_auth_required
def ai_panel(request: Any, task_id: int):
    """GET /analysis/ai/<task_id>/ — render status/result fragment (read-only)."""
    context = _build_context(request, task_id)
    status = 200 if context["task_exists"] else 404
    return render(request, "analysis/ai/panel.html", context, status=status)


@require_POST
@_auth_required
def ai_run(request: Any, task_id: int):
    """POST /analysis/ai/<task_id>/run/ — create request.json for the worker."""
    mode = (request.POST.get("mode") or "").strip()
    if mode not in VALID_MODES:
        return _render_panel(request, task_id, action_error="Invalid analysis mode.", status=400)
    context = _build_context(request, task_id)
    if not context["task_exists"] or not context["report_exists"]:
        return _render_panel(request, task_id, action_error="Analysis report is not ready yet.", status=400)
    if context["tlp_red"]:
        return _render_panel(
            request,
            task_id,
            action_error="TLP:RED tasks are blocked from external LLM analysis (D-004).",
            status=403,
        )
    if context["state_name"] in ACTIVE_STATES:
        return _render_panel(request, task_id, action_error="An AI analysis is already running.", status=409)
    if context["state_name"] == "awaiting_rea_approval":
        return _render_panel(
            request,
            task_id,
            action_error="Approve or reject the pending REA proposal before starting a new analysis.",
            status=409,
        )

    analysis_dir = _analysis_dir(task_id)
    _ai_dir(analysis_dir).mkdir(parents=True, exist_ok=True)
    nonce = uuid.uuid4().hex
    request_doc = {
        "schema_version": SCHEMA_VERSION,
        "task_id": int(task_id),
        "mode": mode,
        "nonce": nonce,
        "requested_by": _requested_by(request),
        "requested_at": _utc_now(),
    }
    _write_json_atomic(_request_path(analysis_dir), request_doc)
    # New request: drop stale approval/reject records from a previous run.
    for stale in (_approval_path(analysis_dir), _reject_path(analysis_dir)):
        try:
            stale.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
    notice = "AI Analysis request queued." if mode == "ai_only" else "AI + REA Analysis request queued."
    return _render_panel(request, task_id, action_notice=notice)


def _validate_proposal_hash(request: Any, task_id: int) -> tuple[dict[str, Any] | None, str | None, Any]:
    submitted = (request.POST.get("proposal_hash") or "").strip()
    if not submitted:
        return None, "Missing proposal hash.", _render_panel(request, task_id, action_error="Missing proposal hash.", status=400)
    analysis_dir = _analysis_dir(task_id)
    state_doc = _read_json(_state_path(analysis_dir))
    request_doc = _read_json(_request_path(analysis_dir))
    analysis_doc = _read_json(_analysis_result_path(analysis_dir))
    if not state_doc or state_doc.get("state") != "awaiting_rea_approval":
        return None, "No REA proposal is awaiting approval.", _render_panel(
            request, task_id, action_error="No REA proposal is awaiting approval.", status=409
        )
    if not request_doc or request_doc.get("nonce") != state_doc.get("request_nonce"):
        return None, "Request nonce mismatch.", _render_panel(
            request, task_id, action_error="Request nonce mismatch.", status=409
        )
    proposal = None
    if isinstance(analysis_doc, dict):
        rea = analysis_doc.get("rea")
        if isinstance(rea, dict) and isinstance(rea.get("proposal"), dict):
            proposal = rea["proposal"]
    if not proposal:
        return None, "REA proposal not found.", _render_panel(request, task_id, action_error="REA proposal not found.", status=409)
    actual_hash = _proposal_hash(proposal)
    if proposal.get("proposal_hash") != actual_hash or submitted != actual_hash:
        return None, "Proposal hash mismatch (proposal changed or stale).", _render_panel(
            request,
            task_id,
            action_error="Proposal hash mismatch (proposal changed or stale). Reload and review again.",
            status=409,
        )
    return proposal, None, None


@require_POST
@_auth_required
def ai_rea_approve(request: Any, task_id: int):
    """POST /analysis/ai/<task_id>/rea-approve/ — record analyst approval."""
    proposal, error, error_response = _validate_proposal_hash(request, task_id)
    if error_response is not None:
        return error_response
    assert proposal is not None
    analysis_dir = _analysis_dir(task_id)
    state_doc = _read_json(_state_path(analysis_dir)) or {}
    approval_doc = {
        "schema_version": SCHEMA_VERSION,
        "task_id": int(task_id),
        "request_nonce": state_doc.get("request_nonce"),
        "proposal_hash": proposal["proposal_hash"],
        "approved_by": _requested_by(request),
        "approved_at": _utc_now(),
        "note": (request.POST.get("note") or "").strip()[:500] or None,
    }
    _write_json_atomic(_approval_path(analysis_dir), approval_doc)
    return _render_panel(request, task_id, action_notice="REA proposal approved. Worker will start static REA analysis.")


@require_POST
@_auth_required
def ai_rea_reject(request: Any, task_id: int):
    """POST /analysis/ai/<task_id>/rea-reject/ — reject the REA proposal."""
    proposal, error, error_response = _validate_proposal_hash(request, task_id)
    if error_response is not None:
        return error_response
    assert proposal is not None
    analysis_dir = _analysis_dir(task_id)
    state_doc = _read_json(_state_path(analysis_dir)) or {}
    reject_doc = {
        "schema_version": SCHEMA_VERSION,
        "task_id": int(task_id),
        "request_nonce": state_doc.get("request_nonce"),
        "proposal_hash": proposal["proposal_hash"],
        "rejected_by": _requested_by(request),
        "rejected_at": _utc_now(),
    }
    _write_json_atomic(_reject_path(analysis_dir), reject_doc)
    return _render_panel(request, task_id, action_notice="REA proposal rejected. Pass 1 result will be kept.")
