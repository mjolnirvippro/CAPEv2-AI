"""File-based contract between CAPEv2 WebUI and cape-ai-worker.

All files live in `<analysis_dir>/ai/` and are written atomically.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .schemas import (
    AnalysisResult,
    ApprovalFile,
    ReaRejectFile,
    RequestFile,
    StateFile,
)


class StorageError(RuntimeError):
    pass


def ai_dir(analysis_dir: Path) -> Path:
    return analysis_dir / "ai"


def request_path(analysis_dir: Path) -> Path:
    return ai_dir(analysis_dir) / "request.json"


def approval_path(analysis_dir: Path) -> Path:
    return ai_dir(analysis_dir) / "approval.json"


def rea_reject_path(analysis_dir: Path) -> Path:
    return ai_dir(analysis_dir) / "rea_reject.json"


def state_path(analysis_dir: Path) -> Path:
    return ai_dir(analysis_dir) / "state.json"


def analysis_result_path(analysis_dir: Path) -> Path:
    return ai_dir(analysis_dir) / "analysis.json"


def logs_dir(analysis_dir: Path) -> Path:
    return ai_dir(analysis_dir) / "logs"


def ensure_ai_dir(analysis_dir: Path) -> Path:
    target = ai_dir(analysis_dir)
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(target, 0o2775)  # setgid shared group dir
        except OSError:
            pass
    return target


def write_json_atomic(path: Path, data: Any, mode: int = 0o664) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False).encode("utf-8")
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


def read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as exc:
        raise StorageError(f"Failed to read JSON {path.name}: {exc}") from exc


def write_model(path: Path, model: Any, mode: int = 0o664) -> None:
    if hasattr(model, "model_dump"):
        data = model.model_dump(mode="json")
    else:
        data = model
    write_json_atomic(path, data, mode=mode)


def read_request(analysis_dir: Path) -> RequestFile | None:
    path = request_path(analysis_dir)
    if not path.is_file():
        return None
    try:
        return RequestFile.model_validate(read_json(path))
    except Exception as exc:
        raise StorageError(f"Invalid request.json: {exc}") from exc


def read_state(analysis_dir: Path) -> StateFile | None:
    path = state_path(analysis_dir)
    if not path.is_file():
        return None
    try:
        return StateFile.model_validate(read_json(path))
    except Exception as exc:
        raise StorageError(f"Invalid state.json: {exc}") from exc


def read_analysis(analysis_dir: Path) -> AnalysisResult | None:
    path = analysis_result_path(analysis_dir)
    if not path.is_file():
        return None
    try:
        return AnalysisResult.model_validate(read_json(path))
    except Exception as exc:
        raise StorageError(f"Invalid analysis.json: {exc}") from exc


def read_approval(analysis_dir: Path) -> ApprovalFile | None:
    path = approval_path(analysis_dir)
    if not path.is_file():
        return None
    try:
        return ApprovalFile.model_validate(read_json(path))
    except Exception as exc:
        raise StorageError(f"Invalid approval.json: {exc}") from exc


def read_rea_reject(analysis_dir: Path) -> ReaRejectFile | None:
    path = rea_reject_path(analysis_dir)
    if not path.is_file():
        return None
    try:
        return ReaRejectFile.model_validate(read_json(path))
    except Exception as exc:
        raise StorageError(f"Invalid rea_reject.json: {exc}") from exc


def write_state(analysis_dir: Path, state: StateFile) -> None:
    ensure_ai_dir(analysis_dir)
    write_model(state_path(analysis_dir), state, mode=0o664)


def write_analysis(analysis_dir: Path, result: AnalysisResult) -> None:
    ensure_ai_dir(analysis_dir)
    write_model(analysis_result_path(analysis_dir), result, mode=0o640)
