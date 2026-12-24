from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from cape_ai import storage
from cape_ai.report_reader import ReportNotFoundError, ReportReadError, load_report
from cape_ai.schemas import RequestFile
from cape_ai.util import now_utc_iso


def test_atomic_json_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "ai" / "request.json"
    data = {"schema_version": 1, "task_id": 1, "mode": "ai_only"}
    storage.write_json_atomic(path, data)
    assert storage.read_json(path) == data
    assert [p.name for p in path.parent.iterdir()] == ["request.json"]


def test_invalid_json_and_invalid_request(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(storage.StorageError):
        storage.read_json(path)

    analysis_dir = tmp_path / "analysis"
    storage.ensure_ai_dir(analysis_dir)
    storage.write_json_atomic(storage.request_path(analysis_dir), {"schema_version": 1, "mode": "bogus"})
    with pytest.raises(storage.StorageError):
        storage.read_request(analysis_dir)


def test_read_request_ok(tmp_path: Path) -> None:
    analysis_dir = tmp_path / "analysis"
    request = RequestFile(
        task_id=7,
        mode="ai_rea",
        nonce="abc",
        requested_by="analyst",
        requested_at=now_utc_iso(),
    )
    storage.ensure_ai_dir(analysis_dir)
    storage.write_model(storage.request_path(analysis_dir), request)
    loaded = storage.read_request(analysis_dir)
    assert loaded is not None
    assert loaded.mode == "ai_rea"
    assert loaded.nonce == "abc"


def test_report_plain_and_zip(tmp_path: Path) -> None:
    analysis_dir = tmp_path / "analysis"
    reports = analysis_dir / "reports"
    reports.mkdir(parents=True)
    report = {"info": {"id": 1}, "target": {"file": {"sha256": "a" * 64}}}
    (reports / "report.json").write_text(json.dumps(report), encoding="utf-8")
    loaded = load_report(analysis_dir)
    assert loaded.report == report
    assert len(loaded.report_sha256) == 64
    assert loaded.source_path.name == "report.json"

    (reports / "report.json").unlink()
    with zipfile.ZipFile(reports / "report.json.zip", "w") as zf:
        zf.writestr("reports/report.json", json.dumps(report))
    loaded = load_report(analysis_dir)
    assert loaded.report == report
    assert loaded.source_path.name == "report.json.zip"


def test_report_missing_and_invalid(tmp_path: Path) -> None:
    analysis_dir = tmp_path / "analysis"
    (analysis_dir / "reports").mkdir(parents=True)
    with pytest.raises(ReportNotFoundError):
        load_report(analysis_dir)
    (analysis_dir / "reports" / "report.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ReportReadError):
        load_report(analysis_dir)
