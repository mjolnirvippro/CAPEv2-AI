from __future__ import annotations

from pathlib import Path

from conftest import FakeAnalyzer, make_analysis_dir, make_draft, make_settings, write_request

from cape_ai import storage
from cape_ai.summary import build_conclusion, fallback_behavior_summary, fallback_summary, inspect_summary
from cape_ai.worker import Worker

BROKEN_BEHAVIOR = (
    "The sample drops files, creates registry persistence, and communicates with a C2 server but ends mid-word routin"
)

SCREENSHOT_BROKEN_SUMMARY = (
    "issued an HTTP request to the known WannaCry kill-switch domain, though no network traffic was captured. "
    "Static REA is recommended to confirm family, extract embedded payload/config, and identify encryption/persistence routin"
)


def test_inspect_summary_detects_truncated_fragments() -> None:
    assert inspect_summary("The sample is assessed as malicious with complete behavior summary.") == (True, "ok")
    ok, reason = inspect_summary(SCREENSHOT_BROKEN_SUMMARY)
    assert ok is False
    assert reason in {"starts_mid_sentence", "missing_terminal_punctuation"}

    ok, reason = inspect_summary("The sample is malicious and performs registry persistence but ends mid-word routin")
    assert (ok, reason) == (False, "missing_terminal_punctuation")

    ok, reason = inspect_summary("too short.")
    assert (ok, reason) == (False, "too_short")


def test_fallback_summary_is_always_complete() -> None:
    draft = make_draft(verdict="suspicious")
    summary = fallback_summary(draft)
    ok, reason = inspect_summary(summary)
    assert (ok, reason) == (True, "ok")
    assert "suspicious" in summary.lower()
    assert "85%" in summary
    assert summary.startswith("The sample ")
    assert summary.endswith(".")

    empty_draft = make_draft(verdict="inconclusive").model_copy(
        update={"behavior_chain": [], "findings": [], "malware_family": None, "verdict": make_draft().verdict.model_copy(update={"rationale": ""})}
    )
    ok, _ = inspect_summary(fallback_summary(empty_draft))
    assert ok is True


def _run_with_draft(tmp_path: Path, analyzer: FakeAnalyzer):
    settings = make_settings(tmp_path)
    analysis_dir = make_analysis_dir(tmp_path)
    write_request(analysis_dir, mode="ai_only")
    worker = Worker(settings, analyzer)
    state = worker.process_analysis_dir(analysis_dir)
    return state, storage.read_analysis(analysis_dir), analyzer


def test_broken_summary_is_regenerated_via_dedicated_call(tmp_path: Path) -> None:
    broken = make_draft(summary=SCREENSHOT_BROKEN_SUMMARY)
    analyzer = FakeAnalyzer(draft=broken)
    state, analysis, analyzer = _run_with_draft(tmp_path, analyzer)
    assert state is not None and state.state == "done"
    assert analysis is not None
    assert analysis.executive_summary.startswith("The sample is assessed as malicious")
    assert analysis.executive_summary.endswith(".")
    assert len(analyzer.calls) == 1  # pass1 only; summary regeneration is a separate helper call
    assert len(analyzer.summary_calls) == 1
    assert any("Executive summary incomplete" in w for w in analysis.meta.warnings)
    assert analysis.meta.tokens["summary_usage"]["prompt_tokens"] == 30


def test_broken_summary_falls_back_when_regeneration_fails(tmp_path: Path) -> None:
    broken = make_draft(summary=SCREENSHOT_BROKEN_SUMMARY)
    analyzer = FakeAnalyzer(draft=broken, summary_error=RuntimeError("summary call failed"))
    state, analysis, analyzer = _run_with_draft(tmp_path, analyzer)
    assert state is not None and state.state == "done"
    assert analysis is not None
    assert inspect_summary(analysis.executive_summary)[0] is True
    assert "malicious" in analysis.executive_summary.lower()
    assert any("deterministic fallback" in w for w in analysis.meta.warnings)


def test_broken_summary_falls_back_when_regenerated_text_still_broken(tmp_path: Path) -> None:
    broken = make_draft(summary=SCREENSHOT_BROKEN_SUMMARY)
    analyzer = FakeAnalyzer(draft=broken, summary_text="still cut off mid-word routin")
    state, analysis, _ = _run_with_draft(tmp_path, analyzer)
    assert state is not None and state.state == "done"
    assert analysis is not None
    assert inspect_summary(analysis.executive_summary)[0] is True
    assert any("still invalid" in w for w in analysis.meta.warnings)


def test_valid_summary_is_not_regenerated(tmp_path: Path) -> None:
    analyzer = FakeAnalyzer()
    state, analysis, analyzer = _run_with_draft(tmp_path, analyzer)
    assert state is not None and state.state == "done"
    assert analysis is not None
    assert analysis.executive_summary == make_draft().executive_summary
    assert analyzer.summary_calls == []
    assert not any("Executive summary" in w for w in analysis.meta.warnings)


def test_fallback_behavior_summary_is_complete() -> None:
    summary = fallback_behavior_summary(make_draft())
    assert inspect_summary(summary) == (True, "ok")
    assert summary.startswith("The sample ")
    assert "registry run key" in summary.lower()

    empty = make_draft().model_copy(update={"behavior_chain": [], "findings": []})
    assert inspect_summary(fallback_behavior_summary(empty))[0] is True


def test_build_conclusion_maps_verdict_labels() -> None:
    malicious = build_conclusion(make_draft(verdict="malicious"))
    assert (malicious.is_malware, malicious.malware_label, malicious.verdict) == (True, "YES", "malicious")
    assert malicious.confidence_percent == 85
    assert malicious.headline == "Malicious — 85% AI confidence"
    assert malicious.malware_family == "TestFamily"

    benign = build_conclusion(make_draft(verdict="benign"))
    assert (benign.is_malware, benign.malware_label) == (False, "NO")
    assert benign.headline.startswith("Benign")

    suspicious = build_conclusion(make_draft(verdict="suspicious"))
    assert (suspicious.is_malware, suspicious.malware_label) == (None, "UNCONFIRMED")

    inconclusive = build_conclusion(make_draft(verdict="inconclusive"))
    assert (inconclusive.is_malware, inconclusive.malware_label) == (None, "UNCONFIRMED")


def test_broken_behavior_summary_is_regenerated(tmp_path: Path) -> None:
    broken = make_draft(behavior_summary=BROKEN_BEHAVIOR)
    analyzer = FakeAnalyzer(draft=broken)
    state, analysis, analyzer = _run_with_draft(tmp_path, analyzer)
    assert state is not None and state.state == "done"
    assert analysis is not None
    assert inspect_summary(analysis.behavior_summary)[0] is True
    assert "malicious" in analysis.behavior_summary.lower()
    assert analyzer.behavior_summary_calls and len(analyzer.behavior_summary_calls) == 1
    assert analysis.meta.tokens["behavior_summary_usage"]["prompt_tokens"] == 25
    assert any("Behavior summary incomplete" in w for w in analysis.meta.warnings)


def test_broken_behavior_summary_falls_back_when_regeneration_fails(tmp_path: Path) -> None:
    broken = make_draft(behavior_summary=BROKEN_BEHAVIOR)
    analyzer = FakeAnalyzer(draft=broken, behavior_summary_error=RuntimeError("boom"))
    state, analysis, _ = _run_with_draft(tmp_path, analyzer)
    assert state is not None and state.state == "done"
    assert analysis is not None
    assert inspect_summary(analysis.behavior_summary)[0] is True
    assert analysis.behavior_summary.startswith("The sample ")
    assert any("deterministic fallback" in w for w in analysis.meta.warnings)


def test_valid_behavior_summary_is_not_regenerated(tmp_path: Path) -> None:
    analyzer = FakeAnalyzer()
    state, analysis, analyzer = _run_with_draft(tmp_path, analyzer)
    assert state is not None and state.state == "done"
    assert analysis is not None
    assert analysis.behavior_summary == make_draft().behavior_summary
    assert analyzer.behavior_summary_calls == []
