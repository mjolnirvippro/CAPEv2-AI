from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from conftest import (
    DEFAULT_BINARY,
    FakeAnalyzer,
    FakeReaClient,
    make_analysis_dir,
    make_draft,
    make_settings,
    write_request,
)

from cape_ai import storage
from cape_ai.llm import LLMError
from cape_ai.rea import ReaMcpError
from cape_ai.schemas import ApprovalFile, ReaRejectFile
from cape_ai.worker import Worker


def _awaiting(tmp_path: Path, *, rea_client: FakeReaClient | None = None, analyzer: FakeAnalyzer | None = None, **env):
    settings = make_settings(tmp_path, **env)
    analyzer = analyzer or FakeAnalyzer(
        draft=make_draft(rea_needed=True),
        pass2_draft=make_draft(rea_needed=False, verdict="suspicious"),
    )
    rea_client = rea_client or FakeReaClient()
    analysis_dir = make_analysis_dir(tmp_path)
    write_request(analysis_dir, mode="ai_only", nonce="nonce-1")
    worker = Worker(settings, analyzer, rea_client=rea_client)
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None and state.state == "awaiting_rea_approval"
    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None and analysis.rea.proposal is not None
    # No REA call may happen before approval.
    assert rea_client.calls == []
    return settings, analyzer, rea_client, worker, analysis_dir, analysis.rea.proposal


def _write_approval(
    analysis_dir: Path,
    proposal,
    *,
    task_id: int = 123,
    nonce: str = "nonce-1",
    approved_by: str = "analyst",
    hash_override: str | None = None,
) -> None:
    doc = ApprovalFile(
        task_id=task_id,
        request_nonce=nonce,
        proposal_hash=hash_override if hash_override is not None else proposal.proposal_hash,
        approved_by=approved_by,
        approved_at="2026-12-24T10:16:10Z",
        note="approved in test",
    )
    storage.ensure_ai_dir(analysis_dir)
    storage.write_json_atomic(storage.approval_path(analysis_dir), doc.model_dump(mode="json"))


def test_valid_approval_runs_bounded_rea_and_pass2(tmp_path: Path) -> None:
    settings, analyzer, rea_client, worker, analysis_dir, proposal = _awaiting(tmp_path)

    # No approval -> still awaiting, zero REA calls, pass1 analyzer not re-run.
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None and state.state == "awaiting_rea_approval"
    assert rea_client.calls == []
    assert len(analyzer.calls) == 1

    _write_approval(analysis_dir, proposal)
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "done"
    assert state.state_detail == "rea_done"
    assert state.warnings == []

    # Bounded tool plan: PE target (default fake binary starts with MZ) -> PE path-based tools.
    assert [tool for tool, _ in rea_client.calls] == ["inspect_artifact", "inspect_pe_imports", "inspect_pe_overlay"]
    for _, args in rea_client.calls:
        staged = Path(args["path"])
        assert staged.is_file() or not staged.exists()  # checked while running below via snapshots
    assert all(snap["exists"] for snap in rea_client.staged_snapshots)
    assert all(snap["size"] == len(DEFAULT_BINARY) for snap in rea_client.staged_snapshots)
    staged_dirs = {Path(snap["path"]).parent for snap in rea_client.staged_snapshots}
    assert staged_dirs == {settings.rea_inbox_root / "123"}
    assert all(snap["tool"] in {"inspect_artifact", "inspect_pe_imports", "inspect_pe_overlay"} for snap in rea_client.staged_snapshots)

    # Staging cleaned up after job; approval consumed (single-use).
    staged_path = Path(rea_client.staged_snapshots[0]["path"])
    assert not staged_path.exists()
    assert not storage.approval_path(analysis_dir).exists()
    assert (storage.ai_dir(analysis_dir) / "approval.consumed.json").is_file()

    # Pass 2 ran once with REA results and finalized the result.
    assert [call[0] for call in analyzer.calls] == ["pass1", "pass2"]
    pass2_payload = analyzer.calls[1][2]
    assert len(pass2_payload["rea_results"]["tool_calls"]) == 3
    assert pass2_payload["rea_results"]["tool_calls"][0]["evidence_id"].startswith("rea:0:")

    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.verdict.label == "suspicious"  # from pass2 draft
    assert analysis.conclusion is not None
    assert analysis.conclusion.verdict == "suspicious"
    assert analysis.conclusion.is_malware is None
    assert analysis.conclusion.malware_label == "UNCONFIRMED"
    assert analysis.conclusion.confidence_percent == 85
    assert analysis.behavior_summary == make_draft(rea_needed=False, verdict="suspicious").behavior_summary
    assert analysis.rea.status == "done"
    assert analysis.rea.approval is not None
    assert analysis.rea.approval.approved_by == "analyst"
    assert analysis.rea.proposal is not None
    assert len(analysis.rea.tool_calls) == 3
    assert analysis.rea.tool_calls[0].tool == "inspect_artifact"
    assert analysis.rea.tool_calls[0].evidence_refs == ["rea:0:inspect_artifact"]
    assert analysis.rea.findings
    assert analysis.rea.provenance is not None
    assert analysis.rea.provenance["staging_sha256"] == proposal.target.sha256
    assert analysis.meta.tokens["prompt_tokens"] == 120
    raw_files = sorted((analysis_dir / "ai" / "rea_raw").glob("*.json"))
    assert len(raw_files) == 3


def test_wrong_approval_hash_never_calls_rea(tmp_path: Path) -> None:
    _settings, _analyzer, rea_client, worker, analysis_dir, proposal = _awaiting(tmp_path)
    _write_approval(analysis_dir, proposal, hash_override="0" * 64)
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None and state.state == "awaiting_rea_approval"
    assert rea_client.calls == []
    assert any("Approval rejected" in warning for warning in state.warnings)
    assert storage.approval_path(analysis_dir).is_file()  # invalid approval is not consumed


def test_replayed_consumed_approval_never_calls_rea(tmp_path: Path) -> None:
    _settings, _analyzer, rea_client, worker, analysis_dir, proposal = _awaiting(tmp_path)
    storage.ensure_ai_dir(analysis_dir)
    storage.write_json_atomic(
        storage.ai_dir(analysis_dir) / "approval.consumed.json",
        {"schema_version": 1, "request_nonce": "nonce-1", "proposal_hash": proposal.proposal_hash},
    )
    _write_approval(analysis_dir, proposal)
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None and state.state == "awaiting_rea_approval"
    assert rea_client.calls == []
    assert any("approval_already_consumed" in warning for warning in state.warnings)


def test_reject_flow_keeps_pass1_without_rea(tmp_path: Path) -> None:
    _settings, analyzer, rea_client, worker, analysis_dir, proposal = _awaiting(tmp_path)
    reject = ReaRejectFile(
        task_id=123,
        request_nonce="nonce-1",
        proposal_hash=proposal.proposal_hash,
        rejected_by="analyst",
        rejected_at="2026-12-24T10:16:30Z",
    )
    storage.write_json_atomic(storage.rea_reject_path(analysis_dir), reject.model_dump(mode="json"))
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "done"
    assert state.state_detail == "rea_rejected"
    assert rea_client.calls == []
    assert [call[0] for call in analyzer.calls] == ["pass1"]
    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.rea.status == "rejected"
    assert analysis.verdict.label == "malicious"


def test_rea_unavailable_degrades_and_keeps_pass1(tmp_path: Path) -> None:
    rea_client = FakeReaClient(list_error=ReaMcpError("REA_UNAVAILABLE", "connection refused"))
    settings, analyzer, rea_client, worker, analysis_dir, proposal = _awaiting(tmp_path, rea_client=rea_client)
    _write_approval(analysis_dir, proposal)
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "done"
    assert state.state_detail == "rea_failed_kept_pass1"
    assert any("REA analysis degraded" in warning for warning in state.warnings)
    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.rea.status == "unavailable"
    assert analysis.rea.error
    assert analysis.verdict.label == "malicious"  # pass1 result preserved
    assert [call[0] for call in analyzer.calls] == ["pass1"]
    assert not storage.approval_path(analysis_dir).exists()
    assert not (settings.rea_inbox_root / "123").exists()


def test_rea_tool_error_degrades_and_cleans_staging(tmp_path: Path) -> None:
    rea_client = FakeReaClient(call_error=ReaMcpError("REA_TOOL_ERROR", "tool crashed"))
    settings, _analyzer, rea_client, worker, analysis_dir, proposal = _awaiting(tmp_path, rea_client=rea_client)
    _write_approval(analysis_dir, proposal)
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None and state.state == "done" and state.state_detail == "rea_failed_kept_pass1"
    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.rea.status == "error"
    assert analysis.rea.error
    assert analysis.verdict.label == "malicious"
    assert rea_client.staged_snapshots and rea_client.staged_snapshots[0]["exists"]
    assert not Path(rea_client.staged_snapshots[0]["path"]).exists()
    assert not (settings.rea_inbox_root / "123").exists()


def test_tool_plan_filters_forbidden_tools_and_respects_budget(tmp_path: Path) -> None:
    rea_client = FakeReaClient(
        tools=[
            "instrument_with_frida",
            "run_sample",
            "inspect_artifact",
            "inspect_file_strings",
            "inspect_pe_imports",
            "inspect_binary_layout",
            "inspect_binary_hardening",
        ]
    )
    _settings, _analyzer, rea_client, worker, analysis_dir, proposal = _awaiting(
        tmp_path, rea_client=rea_client, REA_MAX_TOOL_CALLS="2"
    )
    _write_approval(analysis_dir, proposal)
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None and state.state == "done"
    called = [tool for tool, _ in rea_client.calls]
    assert len(called) == 2
    assert called == ["inspect_artifact", "inspect_pe_imports"]
    assert "instrument_with_frida" not in called and "run_sample" not in called


def test_expired_approval_window_finishes_without_rea(tmp_path: Path) -> None:
    _settings, _analyzer, rea_client, worker, analysis_dir, _proposal = _awaiting(tmp_path)
    state_doc = json.loads(storage.state_path(analysis_dir).read_text(encoding="utf-8"))
    old = (datetime.now(UTC) - timedelta(days=1)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    state_doc["updated_at"] = old
    storage.write_json_atomic(storage.state_path(analysis_dir), state_doc)
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "done"
    assert state.state_detail == "rea_approval_expired"
    assert rea_client.calls == []
    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.rea.status == "not_approved"


def test_pass2_llm_failure_sets_error_and_marks_rea_error(tmp_path: Path) -> None:
    analyzer = FakeAnalyzer(
        draft=make_draft(rea_needed=True),
        pass2_error=LLMError("LLM_HTTP_ERROR", "pass2 service down", retryable=True),
    )
    _settings, _analyzer, rea_client, worker, analysis_dir, proposal = _awaiting(tmp_path, analyzer=analyzer)
    _write_approval(analysis_dir, proposal)
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "error"
    assert state.error is not None and state.error.code == "LLM_HTTP_ERROR"
    assert rea_client.calls  # REA ran before pass2 failed
    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.rea.status == "error"
    assert "pass 2 LLM failed" in (analysis.rea.error or "")
    assert not storage.approval_path(analysis_dir).exists()
