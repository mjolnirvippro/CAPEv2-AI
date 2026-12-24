from __future__ import annotations

import json
from pathlib import Path

from conftest import FakeAnalyzer, make_analysis_dir, make_draft, make_report, make_settings, write_request

from cape_ai import storage
from cape_ai.llm import LLMError
from cape_ai.rea import proposal_hash_of
from cape_ai.util import sha256_file
from cape_ai.worker import Worker


def _setup_worker(tmp_path: Path, analyzer: FakeAnalyzer | None = None):
    settings = make_settings(tmp_path)
    analyzer = analyzer or FakeAnalyzer()
    return settings, analyzer, Worker(settings, analyzer)


def test_ai_only_without_rea_reaches_done(tmp_path: Path) -> None:
    _, analyzer, worker = _setup_worker(tmp_path)
    analysis_dir = make_analysis_dir(tmp_path)
    write_request(analysis_dir, mode="ai_only")
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "done"
    assert state.state_detail == "pass1_done"
    assert len(analyzer.calls) == 1
    assert analyzer.calls[0][0] == "pass1"
    assert analyzer.calls[0][1] == "ai_only"

    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.schema_version == 1
    assert analysis.mode == "ai_only"
    assert analysis.status == "done"
    assert analysis.verdict.label == "malicious"
    assert analysis.rea.status == "not_needed"
    assert analysis.meta.ai_draft is True
    assert analysis.meta.human_verified is False
    assert analysis.meta.injection_flags
    assert analysis.model.model == "fake-model"
    assert analysis.model.prompt_version == "v4"
    assert analysis.input.tlp == "GREEN"
    assert analysis.input.redaction_profile == "default"
    assert analysis.meta.tokens["prompt_tokens"] == 100
    assert analysis.behavior_summary == make_draft().behavior_summary
    assert analysis.conclusion is not None
    assert analysis.conclusion.is_malware is True
    assert analysis.conclusion.malware_label == "YES"
    assert analysis.conclusion.verdict == "malicious"
    assert analysis.conclusion.confidence_percent == 85
    assert analysis.conclusion.severity == "high"
    assert analysis.conclusion.malware_family == "TestFamily"
    assert analysis.conclusion.headline == "Malicious — 85% AI confidence"
    assert analysis.conclusion.confidence_note

    evidence = analyzer.calls[0][2]
    assert evidence["trust"] == "UNTRUSTED_DATA"
    assert "RAW_SECRET_STRING_SHOULD_NOT_LEAK" not in json.dumps(evidence)


def test_ai_only_rea_request_waits_for_approval(tmp_path: Path) -> None:
    draft = make_draft(rea_needed=True)
    _, analyzer, worker = _setup_worker(tmp_path, FakeAnalyzer(draft=draft))
    analysis_dir = make_analysis_dir(tmp_path)
    write_request(analysis_dir, mode="ai_only")
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "awaiting_rea_approval"
    assert state.state_detail == "pass1_done_rea_proposed"
    assert len(analyzer.calls) == 1

    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.rea.status == "awaiting_approval"
    proposal = analysis.rea.proposal
    assert proposal is not None
    assert proposal.proposal_hash == proposal_hash_of(proposal)
    assert proposal.target.kind == "original"
    assert proposal.target.path == "binary"
    assert proposal.target.sha256 == sha256_file(analysis_dir / "binary")
    assert proposal.target.size == len((analysis_dir / "binary").read_bytes())
    assert proposal.questions
    assert proposal.max_tool_calls == 3
    assert "inspect_file_strings" in proposal.allowed_tools
    assert all(not tool.startswith("run") for tool in proposal.allowed_tools)

    # Re-scan must not call the analyzer again or call REA without approval.
    state2 = worker.process_analysis_dir(analysis_dir)
    assert state2 is not None and state2.state == "awaiting_rea_approval"
    assert len(analyzer.calls) == 1


def test_ai_rea_not_needed_reaches_done_without_rea(tmp_path: Path) -> None:
    _, analyzer, worker = _setup_worker(tmp_path, FakeAnalyzer(draft=make_draft(rea_needed=False)))
    analysis_dir = make_analysis_dir(tmp_path)
    write_request(analysis_dir, mode="ai_rea")
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "done"
    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.rea.status == "not_needed"
    assert analyzer.calls[0][1] == "ai_rea"


def test_tlp_red_blocks_before_llm(tmp_path: Path) -> None:
    _, analyzer, worker = _setup_worker(tmp_path)
    report = make_report(tlp="TLP:RED")
    analysis_dir = make_analysis_dir(tmp_path, report=report)
    write_request(analysis_dir, mode="ai_only")
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "blocked"
    assert state.error is not None
    assert state.error.code == "TLP_RED_EXTERNAL_BLOCKED"
    assert analyzer.calls == []
    assert not storage.analysis_result_path(analysis_dir).exists()


def test_llm_error_sets_error_state_without_touching_report(tmp_path: Path) -> None:
    analyzer = FakeAnalyzer(error=LLMError("LLM_HTTP_ERROR", "service down", retryable=True))
    _, analyzer, worker = _setup_worker(tmp_path, analyzer)
    analysis_dir = make_analysis_dir(tmp_path)
    report_before = sha256_file(analysis_dir / "reports" / "report.json")
    write_request(analysis_dir, mode="ai_only")
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "error"
    assert state.error is not None
    assert state.error.code == "LLM_HTTP_ERROR"
    assert state.error.retryable is True
    assert not storage.analysis_result_path(analysis_dir).exists()
    assert sha256_file(analysis_dir / "reports" / "report.json") == report_before


def test_no_auto_analysis_without_request(tmp_path: Path) -> None:
    settings, analyzer, worker = _setup_worker(tmp_path)
    analysis_dir = make_analysis_dir(tmp_path)
    states = worker.scan_once(settings.analyses_root)
    assert states == []
    assert analyzer.calls == []
    assert not storage.state_path(analysis_dir).exists()
    assert not (analysis_dir / "ai").exists()


def test_scan_once_is_idempotent_for_done_request(tmp_path: Path) -> None:
    settings, analyzer, worker = _setup_worker(tmp_path)
    analysis_dir = make_analysis_dir(tmp_path)
    write_request(analysis_dir, mode="ai_only")
    first = worker.scan_once(settings.analyses_root)
    assert len(first) == 1 and first[0].state == "done"
    second = worker.scan_once(settings.analyses_root)
    assert len(second) == 1 and second[0].state == "done"
    assert len(analyzer.calls) == 1


def test_missing_report_is_error(tmp_path: Path) -> None:
    _, analyzer, worker = _setup_worker(tmp_path)
    analysis_dir = tmp_path / "cape_root" / "storage" / "analyses" / "55"
    analysis_dir.mkdir(parents=True)
    write_request(analysis_dir, task_id=55, mode="ai_only")
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "error"
    assert state.error is not None and state.error.code == "REPORT_ERROR"
    assert analyzer.calls == []


def test_rea_target_missing_keeps_pass1_result_with_warning(tmp_path: Path) -> None:
    draft = make_draft(rea_needed=True)
    _, _, worker = _setup_worker(tmp_path, FakeAnalyzer(draft=draft))
    analysis_dir = make_analysis_dir(tmp_path)
    (analysis_dir / "binary").unlink()
    write_request(analysis_dir, mode="ai_only")
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None
    assert state.state == "done"
    assert any("REA proposal skipped" in warning for warning in state.warnings)
    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.rea.status == "error"
    assert analysis.rea.proposal is None


def test_verifier_flags_surface_in_analysis_meta(tmp_path: Path) -> None:
    draft = make_draft(bad_ref=True, fake_ioc=True)
    _, _, worker = _setup_worker(tmp_path, FakeAnalyzer(draft=draft))
    analysis_dir = make_analysis_dir(tmp_path)
    write_request(analysis_dir, mode="ai_only")
    state = worker.process_analysis_dir(analysis_dir)
    assert state is not None and state.state == "done"
    analysis = storage.read_analysis(analysis_dir)
    assert analysis is not None
    assert analysis.meta.unsupported_claims
    assert analysis.meta.unverified_iocs
    assert analysis.meta.warnings
