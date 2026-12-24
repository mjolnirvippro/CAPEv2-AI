from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

WORKER_ROOT = Path(__file__).resolve().parents[1]
CAPE_AI_ROOT = WORKER_ROOT.parent
WEBUI_DIR = CAPE_AI_ROOT / "webui"

# Make canonical Django glue importable without installing CAPEv2.
if str(WEBUI_DIR / "analysis") not in sys.path:
    sys.path.insert(0, str(WEBUI_DIR / "analysis"))

import django
from django.conf import settings as django_settings

if not django_settings.configured:
    django_settings.configure(
        SECRET_KEY="test-secret-key",
        DEBUG=True,
        ALLOWED_HOSTS=["*"],
        INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions"],
        TEMPLATES=[
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "DIRS": [str(WEBUI_DIR / "templates")],
                "APP_DIRS": False,
                "OPTIONS": {},
            }
        ],
        WEB_AUTHENTICATION=False,
    )
    django.setup()

import ai_views
from django.test import RequestFactory


def _storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    storage_root = tmp_path / "cape_root" / "storage"
    monkeypatch.setenv("CAPE_STORAGE_ROOT", str(storage_root))
    return storage_root


def _make_task(storage_root: Path, task_id: int = 123, tlp: str = "GREEN") -> Path:
    analysis_dir = storage_root / "analyses" / str(task_id)
    (analysis_dir / "reports").mkdir(parents=True, exist_ok=True)
    (analysis_dir / "reports" / "report.json").write_text(
        json.dumps({"info": {"id": task_id, "tlp": tlp}, "target": {"file": {"sha256": "a" * 64}}}),
        encoding="utf-8",
    )
    return analysis_dir


def _proposal_hash(proposal: dict) -> str:
    plan = {k: v for k, v in proposal.items() if k != "proposal_hash"}
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def _write_awaiting_state(analysis_dir: Path, task_id: int = 123, nonce: str = "nonce-1") -> dict:
    ai_dir = analysis_dir / "ai"
    ai_dir.mkdir(parents=True, exist_ok=True)
    proposal = {
        "proposal_hash": "",
        "target": {"kind": "original", "path": "binary", "sha256": "a" * 64, "size": 48},
        "questions": ["Extract static config"],
        "allowed_tools": ["inspect_artifact", "inspect_file_strings"],
        "max_tool_calls": 3,
        "timeout_seconds": 600,
        "rationale": "Packed sample",
    }
    proposal["proposal_hash"] = _proposal_hash(proposal)
    (ai_dir / "request.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task_id": task_id,
                "mode": "ai_rea",
                "nonce": nonce,
                "requested_by": "analyst",
                "requested_at": "2026-12-24T10:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    (ai_dir / "state.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task_id": task_id,
                "request_nonce": nonce,
                "mode": "ai_rea",
                "state": "awaiting_rea_approval",
                "state_detail": "pass1_done_rea_proposed",
                "updated_at": "2026-12-24T10:01:00Z",
                "error": None,
                "warnings": [],
                "rea_tool_calls_used": 0,
                "rea_tool_calls_limit": 3,
            }
        ),
        encoding="utf-8",
    )
    (ai_dir / "analysis.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task_id": task_id,
                "request_nonce": nonce,
                "mode": "ai_rea",
                "status": "done",
                "generated_at": "2026-12-24T10:01:00Z",
                "model": {"model": "test-model", "prompt_version": "v1", "llm_host": "llm.invalid"},
                "input": {
                    "evidence_sha256": "e" * 64,
                    "token_estimate": 100,
                    "redaction_profile": "default",
                    "tlp": "GREEN",
                    "report_sha256": "f" * 64,
                },
                "verdict": {"label": "malicious", "confidence": 0.8, "severity": "high", "rationale": "Run key"},
                "executive_summary": "Draft summary",
                "behavior_chain": [],
                "findings": [],
                "iocs": [],
                "mitre_attck": [],
                "malware_family": {"name": None, "confidence": 0.0, "evidence_refs": []},
                "config_extraction": {"summary": "", "evidence_refs": []},
                "detection_notes": [],
                "gaps_and_limitations": [],
                "analyst_verification_checklist": [],
                "rea": {"status": "awaiting_approval", "proposal": proposal, "tool_calls": [], "findings": []},
                "meta": {
                    "ai_draft": True,
                    "human_verified": False,
                    "prompt_version": "v1",
                    "injection_flags": [],
                    "unsupported_claims": [],
                    "unverified_iocs": [],
                    "tokens": {},
                    "warnings": [],
                },
            }
        ),
        encoding="utf-8",
    )
    return proposal


def _panel(rf: RequestFactory, task_id: int = 123):
    return ai_views.ai_panel(rf.get(f"/analysis/ai/{task_id}/"), task_id)


def _content(response) -> str:
    if hasattr(response, "render") and getattr(response, "is_rendered", True) is False:
        response.render()
    return response.content.decode("utf-8")


def test_panel_idle_shows_two_english_buttons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage_root = _storage(tmp_path, monkeypatch)
    _make_task(storage_root)
    response = _panel(RequestFactory())
    assert response.status_code == 200
    html = _content(response)
    assert "AI Analysis" in html
    assert "AI + REA Analysis" in html
    assert "AI draft" in html
    assert 'value="ai_only"' in html and 'value="ai_rea"' in html
    assert "idle" in html
    assert 'hx-get="/analysis/ai/123/"' not in html  # no polling while idle


def test_panel_missing_task_returns_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _storage(tmp_path, monkeypatch)
    response = _panel(RequestFactory(), task_id=999)
    assert response.status_code == 404
    assert "not found" in _content(response)


def test_run_creates_request_and_validates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage_root = _storage(tmp_path, monkeypatch)
    analysis_dir = _make_task(storage_root)
    rf = RequestFactory()

    response = ai_views.ai_run(rf.post("/analysis/ai/123/run/", {"mode": "ai_only"}), 123)
    assert response.status_code == 200
    request_doc = json.loads((analysis_dir / "ai" / "request.json").read_text(encoding="utf-8"))
    assert request_doc["schema_version"] == 1
    assert request_doc["task_id"] == 123
    assert request_doc["mode"] == "ai_only"
    assert request_doc["requested_by"] == "anonymous"
    assert len(request_doc["nonce"]) == 32
    html = _content(response)
    assert "queued" in html
    assert 'hx-trigger="every 2s"' in html  # polling while queued

    invalid = ai_views.ai_run(rf.post("/analysis/ai/123/run/", {"mode": "bogus"}), 123)
    assert invalid.status_code == 400


def test_run_blocks_tlp_red_and_active_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage_root = _storage(tmp_path, monkeypatch)
    analysis_dir = _make_task(storage_root, task_id=5, tlp="TLP:RED")
    rf = RequestFactory()
    blocked = ai_views.ai_run(rf.post("/analysis/ai/5/run/", {"mode": "ai_only"}), 5)
    assert blocked.status_code == 403
    assert not (analysis_dir / "ai" / "request.json").exists()
    assert "TLP:RED" in _content(blocked)

    analysis_dir2 = _make_task(storage_root, task_id=6, tlp="GREEN")
    (analysis_dir2 / "ai").mkdir(parents=True)
    (analysis_dir2 / "ai" / "request.json").write_text(json.dumps({"nonce": "x"}), encoding="utf-8")
    (analysis_dir2 / "ai" / "state.json").write_text(
        json.dumps({"request_nonce": "x", "state": "running_pass1"}), encoding="utf-8"
    )
    conflict = ai_views.ai_run(rf.post("/analysis/ai/6/run/", {"mode": "ai_only"}), 6)
    assert conflict.status_code == 409


def test_approve_and_reject_require_matching_proposal_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage_root = _storage(tmp_path, monkeypatch)
    analysis_dir = _make_task(storage_root)
    proposal = _write_awaiting_state(analysis_dir)
    rf = RequestFactory()

    panel = _content(_panel(rf))
    assert "REA proposal" in panel
    assert proposal["proposal_hash"] in panel

    bad = ai_views.ai_rea_approve(
        rf.post("/analysis/ai/123/rea-approve/", {"proposal_hash": "0" * 64}), 123
    )
    assert bad.status_code == 409
    assert not (analysis_dir / "ai" / "approval.json").exists()

    ok = ai_views.ai_rea_approve(
        rf.post("/analysis/ai/123/rea-approve/", {"proposal_hash": proposal["proposal_hash"], "note": "go"}), 123
    )
    assert ok.status_code == 200
    approval = json.loads((analysis_dir / "ai" / "approval.json").read_text(encoding="utf-8"))
    assert approval["proposal_hash"] == proposal["proposal_hash"]
    assert approval["request_nonce"] == "nonce-1"
    assert approval["approved_by"] == "anonymous"
    assert approval["note"] == "go"
    assert "approval recorded" in _content(ok).lower()

    # Reject flow on a fresh task.
    analysis_dir2 = _make_task(storage_root, task_id=124)
    proposal2 = _write_awaiting_state(analysis_dir2, task_id=124)
    rejected = ai_views.ai_rea_reject(
        rf.post("/analysis/ai/124/rea-reject/", {"proposal_hash": proposal2["proposal_hash"]}), 124
    )
    assert rejected.status_code == 200
    reject = json.loads((analysis_dir2 / "ai" / "rea_reject.json").read_text(encoding="utf-8"))
    assert reject["proposal_hash"] == proposal2["proposal_hash"]
    assert reject["rejected_by"] == "anonymous"


def test_panel_escapes_untrusted_result_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage_root = _storage(tmp_path, monkeypatch)
    analysis_dir = _make_task(storage_root)
    payload = '<script>alert("xss")</script>'
    (analysis_dir / "ai").mkdir(parents=True)
    (analysis_dir / "ai" / "request.json").write_text(json.dumps({"nonce": "n1"}), encoding="utf-8")
    (analysis_dir / "ai" / "state.json").write_text(
        json.dumps({"request_nonce": "n1", "state": "done", "state_detail": "pass1_done", "warnings": []}),
        encoding="utf-8",
    )
    (analysis_dir / "ai" / "analysis.json").write_text(
        json.dumps(
            {
                "verdict": {"label": "malicious", "confidence": 0.9, "severity": "high", "rationale": payload},
                "executive_summary": payload,
                "behavior_summary": payload,
                "conclusion": {
                    "is_malware": True,
                    "malware_label": "YES",
                    "verdict": "malicious",
                    "confidence_percent": 90,
                    "severity": "high",
                    "malware_family": payload,
                    "headline": payload,
                    "confidence_note": payload,
                },
                "behavior_chain": [{"step": 1, "description": payload, "evidence_refs": ["sig:1"]}],
                "findings": [{"id": "f1", "category": "x", "claim": payload, "evidence_refs": [], "confidence": 0.5}],
                "iocs": [{"type": "domain", "value": payload, "role": "intrinsic", "source": "x", "confidence": 0.5, "evidence_refs": []}],
                "mitre_attck": [],
                "malware_family": {"name": payload, "confidence": 0.5, "evidence_refs": []},
                "config_extraction": {"summary": payload, "evidence_refs": []},
                "detection_notes": [],
                "gaps_and_limitations": [payload],
                "analyst_verification_checklist": [],
                "rea": {"status": "not_needed"},
                "meta": {
                    "ai_draft": True,
                    "prompt_version": "v1",
                    "injection_flags": [{"evidence_ref": "proc:1", "reason": "x", "snippet_preview": payload}],
                    "unsupported_claims": [],
                    "unverified_iocs": [],
                    "tokens": {},
                    "warnings": [],
                },
                "model": {"model": "m", "prompt_version": "v1", "llm_host": "h"},
                "input": {"tlp": "GREEN", "redaction_profile": "default", "token_estimate": 1, "evidence_sha256": "e"},
                "generated_at": "2026-12-24T10:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    html = _content(_panel(RequestFactory()))
    assert payload not in html
    assert "&lt;script&gt;" in html
    assert "Final conclusion" in html
    assert "Behavior summary" in html
    assert "Malware: YES" in html
    assert "AI confidence: 90%" in html


def test_apply_webui_script_is_idempotent(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("apply_webui", CAPE_AI_ROOT / "scripts" / "apply_webui.py")
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)

    cape_root = tmp_path / "CAPEv2"
    (cape_root / "web" / "analysis").mkdir(parents=True)
    (cape_root / "web" / "templates" / "analysis").mkdir(parents=True)
    urls = (
        "from django.urls import re_path\n"
        "from analysis import views\n"
        "urlpatterns = [\n"
        '    re_path(r"^$", views.index, name="analysis"),\n'
        "]\n"
    )
    (cape_root / "web" / "analysis" / "urls.py").write_text(urls, encoding="utf-8")
    report = (
        '<ul id="reportTabs">\n'
        "    <li>Overview</li>\n"
        '    {% if analysis.info.machine.platform == "linux" %}\n'
        "    <li>Linux</li>\n"
        "    {% endif %}\n"
        "</ul>\n"
        '<div class="tab-content">\n'
        '    <div class="tab-pane fade show active" id="overview"></div>\n'
        "</div>\n"
        "{% endblock %}\n"
        "\n"
        "{% block extra_scripts %}\n"
        "{% endblock %}\n"
    )
    (cape_root / "web" / "templates" / "analysis" / "report.html").write_text(report, encoding="utf-8")

    actions = module.apply_webui(CAPE_AI_ROOT, cape_root, dry_run=True)
    assert any("copy:" in a for a in actions)
    assert not (cape_root / "web" / "analysis" / "ai_views.py").exists()

    actions = module.apply_webui(CAPE_AI_ROOT, cape_root)
    assert actions
    assert (cape_root / "web" / "analysis" / "ai_views.py").is_file()
    assert (cape_root / "web" / "templates" / "analysis" / "ai" / "panel.html").is_file()
    patched_urls = (cape_root / "web" / "analysis" / "urls.py").read_text(encoding="utf-8")
    assert "from analysis import ai_views" in patched_urls
    assert "ai_views.ai_panel" in patched_urls
    patched_report = (cape_root / "web" / "templates" / "analysis" / "report.html").read_text(encoding="utf-8")
    assert 'id="ai-tab"' in patched_report
    assert 'id="ai"' in patched_report

    second = module.apply_webui(CAPE_AI_ROOT, cape_root)
    assert all(action.startswith("up-to-date") for action in second)
