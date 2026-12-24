from __future__ import annotations

from pathlib import Path

import pytest

from cape_ai.config import Settings


def test_load_from_env_file_and_process_override(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "CAPE_ROOT=/srv/cape\n"
        "LLM_BASE_URL=https://api.example.invalid/v1/\n"
        "LLM_API_KEY=from-file\n"
        "LLM_MODEL=file-model\n"
        "LLM_TIMEOUT_SECONDS=33\n"
        "AI_MAX_EVIDENCE_TOKENS=1234\n",
        encoding="utf-8",
    )
    settings = Settings.load(env_file=env_file, environ={"LLM_MODEL": "override-model", "LLM_API_KEY": "from-env"})
    assert settings.cape_root == Path("/srv/cape")
    assert settings.storage_root == Path("/srv/cape/storage")
    assert settings.llm_base_url == "https://api.example.invalid/v1"
    assert settings.llm_api_key == "from-env"
    assert settings.llm_model == "override-model"
    assert settings.llm_timeout_seconds == 33.0
    assert settings.ai_max_evidence_tokens == 1234


def test_missing_env_file_uses_defaults_and_validation(tmp_path: Path) -> None:
    settings = Settings.load(env_file=tmp_path / "missing.env", environ={"CAPE_ROOT": str(tmp_path / "cape")})
    assert settings.env_file is None
    assert settings.llm_max_retries == 1
    assert settings.llm_timeout_seconds == 300.0
    assert settings.llm_max_output_tokens == 16384
    assert settings.ai_max_evidence_tokens == 16000
    assert settings.ai_redaction_profile == "default"
    with pytest.raises(ValueError, match="LLM_BASE_URL"):
        settings.validate_for_llm()


def test_env_file_can_be_selected_via_cape_ai_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / "custom.env"
    env_file.write_text("CAPE_AI_ENV_FILE=\nLLM_MODEL=dotenv-model\n", encoding="utf-8")
    settings = Settings.load(env_file=env_file, environ={"CAPE_ROOT": str(tmp_path)})
    assert settings.llm_model == "dotenv-model"
