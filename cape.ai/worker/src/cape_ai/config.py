"""Worker configuration loaded from cape.ai/.env and process environment.

Precedence: process environment > .env file > defaults.
Secrets (LLM_API_KEY) are never logged.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

# `.../cape.ai/worker/src/cape_ai/config.py` -> `cape.ai/.env`
DEFAULT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


def _parse_int(value: str | None, default: int) -> int:
    if value is None or str(value).strip() == "":
        return default
    return int(value)


def _parse_float(value: str | None, default: float) -> float:
    if value is None or str(value).strip() == "":
        return default
    return float(value)


@dataclass(frozen=True)
class Settings:
    cape_root: Path
    storage_root: Path
    env_file: Path | None
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_timeout_seconds: float
    llm_max_retries: int
    llm_max_output_tokens: int
    llm_reasoning_effort: str
    ai_max_evidence_tokens: int
    ai_redaction_profile: str
    ai_worker_poll_seconds: float
    ai_approval_ttl_seconds: int
    rea_mcp_url: str
    rea_inbox_root: Path
    rea_max_tool_calls: int
    rea_timeout_seconds: int
    rea_max_target_bytes: int

    @property
    def analyses_root(self) -> Path:
        return self.storage_root / "analyses"

    def validate_for_llm(self) -> None:
        missing = []
        if not self.llm_base_url:
            missing.append("LLM_BASE_URL")
        if not self.llm_api_key:
            missing.append("LLM_API_KEY")
        if not self.llm_model:
            missing.append("LLM_MODEL")
        if missing:
            raise ValueError(f"Missing required LLM configuration: {', '.join(missing)}")

    @classmethod
    def load(
        cls,
        env_file: str | Path | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> Settings:
        """Load settings.

        `environ` is mostly for tests; when omitted, os.environ is used.
        """
        env_map = dict(os.environ if environ is None else environ)
        resolved_env_file: Path | None
        if env_file is not None:
            resolved_env_file = Path(env_file).expanduser()
        else:
            candidate = env_map.get("CAPE_AI_ENV_FILE")
            resolved_env_file = Path(candidate).expanduser() if candidate else DEFAULT_ENV_FILE

        file_map: dict[str, str] = {}
        if resolved_env_file and resolved_env_file.is_file():
            raw = dotenv_values(resolved_env_file)
            file_map = {k: v for k, v in raw.items() if v is not None}
        else:
            resolved_env_file = None

        merged: dict[str, str] = {**file_map, **env_map}

        cape_root = Path(merged.get("CAPE_ROOT") or "/opt/CAPEv2").expanduser()
        storage_raw = merged.get("CAPE_STORAGE_ROOT")
        storage_root = Path(storage_raw).expanduser() if storage_raw else cape_root / "storage"

        return cls(
            cape_root=cape_root,
            storage_root=storage_root,
            env_file=resolved_env_file,
            llm_base_url=(merged.get("LLM_BASE_URL") or "").strip().rstrip("/"),
            llm_api_key=(merged.get("LLM_API_KEY") or "").strip(),
            llm_model=(merged.get("LLM_MODEL") or "").strip(),
            llm_timeout_seconds=_parse_float(merged.get("LLM_TIMEOUT_SECONDS"), 300.0),
            llm_max_retries=_parse_int(merged.get("LLM_MAX_RETRIES"), 1),
            llm_max_output_tokens=_parse_int(merged.get("LLM_MAX_OUTPUT_TOKENS"), 16384),
            llm_reasoning_effort=(merged.get("LLM_REASONING_EFFORT") or "").strip().lower(),
            ai_max_evidence_tokens=_parse_int(merged.get("AI_MAX_EVIDENCE_TOKENS"), 16000),
            ai_redaction_profile=(merged.get("AI_REDACTION_PROFILE") or "default").strip() or "default",
            ai_worker_poll_seconds=_parse_float(merged.get("AI_WORKER_POLL_SECONDS"), 2.0),
            ai_approval_ttl_seconds=_parse_int(merged.get("AI_APPROVAL_TTL_SECONDS"), 1800),
            rea_mcp_url=(merged.get("REA_MCP_URL") or "http://127.0.0.1:8765/mcp").strip(),
            rea_inbox_root=Path(merged.get("REA_INBOX_ROOT") or "/srv/rea/cases").expanduser(),
            rea_max_tool_calls=_parse_int(merged.get("REA_MAX_TOOL_CALLS"), 3),
            rea_timeout_seconds=_parse_int(merged.get("REA_TIMEOUT_SECONDS"), 600),
            rea_max_target_bytes=_parse_int(merged.get("REA_MAX_TARGET_BYTES"), 104857600),
        )
