from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from conftest import make_analysis_dir, make_report, make_settings

from cape_ai.evidence import build_evidence_pack
from cape_ai.rea import (
    DEFAULT_ALLOWED_TOOLS,
    TargetResolutionError,
    build_proposal,
    is_tool_allowed,
    proposal_hash_of,
    resolve_target,
    verify_approval,
)
from cape_ai.schemas import ApprovalFile, ProposalTarget, ReaRequestModel


def _proposal(settings):
    target = ProposalTarget(kind="original", path="binary", sha256="a" * 64, size=48)
    return build_proposal(
        target=target,
        questions=["Extract config", "Identify C2"],
        rationale="Packed sample",
        settings=settings,
    )


def test_tool_allowlist_blocks_runtime_tools() -> None:
    assert is_tool_allowed("inspect_file_strings")
    assert is_tool_allowed("decompile_function")
    assert not is_tool_allowed("instrument_with_frida")
    assert not is_tool_allowed("run_sample")
    assert not is_tool_allowed("execute_command")
    assert not is_tool_allowed("frida_session")
    assert not is_tool_allowed("")
    assert "instrument_with_frida" not in DEFAULT_ALLOWED_TOOLS
    assert all(not is_tool_allowed(tool) or "frida" not in tool for tool in DEFAULT_ALLOWED_TOOLS)


def test_proposal_hash_is_stable_and_approval_verified(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    proposal = _proposal(settings)
    assert proposal.proposal_hash == proposal_hash_of(proposal)
    approval = ApprovalFile(
        task_id=123,
        request_nonce="nonce-1",
        proposal_hash=proposal.proposal_hash,
        approved_by="analyst",
        approved_at="2026-12-24T10:16:10Z",
    )
    ok, reason = verify_approval(approval, proposal, task_id=123, request_nonce="nonce-1")
    assert (ok, reason) == (True, "ok")

    bad_task = approval.model_copy(update={"task_id": 999})
    assert verify_approval(bad_task, proposal, task_id=123, request_nonce="nonce-1") == (False, "task_id_mismatch")

    bad_nonce = approval.model_copy(update={"request_nonce": "other"})
    assert verify_approval(bad_nonce, proposal, task_id=123, request_nonce="nonce-1") == (False, "request_nonce_mismatch")

    bad_hash = approval.model_copy(update={"proposal_hash": "b" * 64})
    assert verify_approval(bad_hash, proposal, task_id=123, request_nonce="nonce-1") == (
        False,
        "approval_proposal_hash_mismatch",
    )

    assert verify_approval(
        approval,
        proposal,
        task_id=123,
        request_nonce="nonce-1",
        consumed_proposal_hash=proposal.proposal_hash,
    ) == (False, "approval_already_consumed")

    no_approver = approval.model_copy(update={"approved_by": "  "})
    assert verify_approval(no_approver, proposal, task_id=123, request_nonce="nonce-1") == (False, "missing_approver")

    # Changing the plan after approval invalidates both hashes.
    tampered = proposal.model_copy(update={"questions": ["different question"]})
    assert verify_approval(approval, tampered, task_id=123, request_nonce="nonce-1") == (False, "proposal_hash_invalid")


def test_resolve_original_target_ok_and_errors(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    analysis_dir = make_analysis_dir(tmp_path)
    report = make_report()
    evidence = build_evidence_pack(report, 123, "f" * 64)
    request = ReaRequestModel(needed=True, target_kind="original")
    target = resolve_target(
        analysis_dir=analysis_dir,
        request=request,
        evidence=evidence,
        loaded_report=report,
        settings=settings,
    )
    assert target.kind == "original"
    assert target.path == "binary"
    assert target.size == (analysis_dir / "binary").stat().st_size

    (analysis_dir / "binary").unlink()
    with pytest.raises(TargetResolutionError):
        resolve_target(analysis_dir=analysis_dir, request=request, evidence=evidence, loaded_report=report, settings=settings)


def test_resolve_dropped_target_by_evidence_and_hash(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    dropped_bytes = b"dropped-sample-content"
    dropped_sha = hashlib.sha256(dropped_bytes).hexdigest()
    report = make_report()
    report["dropped"] = [{"path": "C:\\Temp\\drop.exe", "sha256": dropped_sha, "size": len(dropped_bytes), "type": "PE32"}]
    analysis_dir = make_analysis_dir(tmp_path, report=report)
    files_dir = analysis_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    (files_dir / "drop.exe").write_bytes(dropped_bytes)
    evidence = build_evidence_pack(report, 123, "f" * 64)

    request = ReaRequestModel(
        needed=True,
        target_kind="dropped",
        target_evidence_id="file:dropped:1",
        target_sha256=dropped_sha,
    )
    target = resolve_target(
        analysis_dir=analysis_dir,
        request=request,
        evidence=evidence,
        loaded_report=report,
        settings=settings,
    )
    assert target.kind == "dropped"
    assert target.path == "files/drop.exe"
    assert target.sha256 == dropped_sha
    assert target.size == len(dropped_bytes)

    bad_id_request = request.model_copy(update={"target_evidence_id": "file:dropped:999"})
    with pytest.raises(TargetResolutionError):
        resolve_target(analysis_dir=analysis_dir, request=bad_id_request, evidence=evidence, loaded_report=report, settings=settings)

    bad_kind = request.model_copy(update={"target_kind": "cape_payload"})
    with pytest.raises(TargetResolutionError):
        resolve_target(analysis_dir=analysis_dir, request=bad_kind, evidence=evidence, loaded_report=report, settings=settings)

    missing_hash = request.model_copy(update={"target_sha256": "0" * 64})
    with pytest.raises(TargetResolutionError):
        resolve_target(analysis_dir=analysis_dir, request=missing_hash, evidence=evidence, loaded_report=report, settings=settings)
