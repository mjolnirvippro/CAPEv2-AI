"""Read the CAPEv2 report.json (or report.json.zip) for an analysis task."""

from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ReportError(RuntimeError):
    pass


class ReportNotFoundError(ReportError):
    pass


class ReportReadError(ReportError):
    pass


@dataclass(frozen=True)
class LoadedReport:
    report: dict[str, Any]
    report_sha256: str
    source_path: Path


def _loads_bytes(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise ReportReadError(f"report.json is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ReportReadError("report.json root must be a JSON object")
    return data


def find_report_path(analysis_dir: Path) -> Path | None:
    reports_dir = analysis_dir / "reports"
    plain = reports_dir / "report.json"
    if plain.is_file():
        return plain
    zipped = reports_dir / "report.json.zip"
    if zipped.is_file():
        return zipped
    return None


def load_report(analysis_dir: Path) -> LoadedReport:
    path = find_report_path(analysis_dir)
    if path is None:
        raise ReportNotFoundError(f"No report.json or report.json.zip under {analysis_dir / 'reports'}")
    if path.suffix == ".zip":
        try:
            with zipfile.ZipFile(path) as zf:
                members = [m for m in zf.namelist() if m.replace("\\", "/").endswith("report.json")]
                if not members:
                    raise ReportReadError(f"report.json not found inside {path.name}")
                raw = zf.read(members[0])
        except zipfile.BadZipFile as exc:
            raise ReportReadError(f"Invalid zip report: {exc}") from exc
    else:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ReportReadError(f"Failed to read report: {exc}") from exc
    report = _loads_bytes(raw)
    return LoadedReport(
        report=report,
        report_sha256=hashlib.sha256(raw).hexdigest(),
        source_path=path,
    )
