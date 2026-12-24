"""Minimal OpenAI-compatible chat-completions client with structured JSON output."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import ValidationError

from .config import Settings
from .prompts import (
    build_behavior_summary_messages,
    build_pass1_messages,
    build_pass2_messages,
    build_summary_messages,
    make_canary,
)
from .schemas import LLMDraft

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


@dataclass
class LLMResult:
    draft: LLMDraft
    usage: dict[str, Any]
    raw_text: str
    canary: str
    finish_reason: str | None = None


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


def parse_draft_json(raw_text: str) -> LLMDraft:
    cleaned = _strip_code_fence(raw_text)
    try:
        data = json.loads(cleaned)
    except ValueError as exc:
        raise LLMError("LLM_INVALID_OUTPUT", f"Model output is not valid JSON: {exc}", retryable=True) from exc
    if not isinstance(data, dict):
        raise LLMError("LLM_INVALID_OUTPUT", "Model output JSON root must be an object", retryable=True)
    try:
        return LLMDraft.model_validate(data)
    except ValidationError as exc:
        raise LLMError("LLM_INVALID_OUTPUT", f"Model output failed schema validation: {exc}", retryable=True) from exc


class LLMClient:
    """Calls an OpenAI-compatible /chat/completions endpoint.

    `transport` / `client` are injectable for offline tests (`httpx.MockTransport`).
    """

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        client: httpx.Client | None = None,
    ):
        self.settings = settings
        self._transport = transport
        self._client = client
        self.model_name = settings.llm_model
        parsed = urlparse(settings.llm_base_url)
        self.llm_host = parsed.netloc or settings.llm_base_url

    @staticmethod
    def _post_with_fallback(client: httpx.Client, url: str, headers: dict[str, str], payload: dict[str, Any]) -> httpx.Response:
        response = client.post(url, headers=headers, json=payload)
        if response.status_code == 400 and "response_format" in payload and "response_format" in response.text:
            # Some OpenAI-compatible servers do not support response_format.
            fallback_payload = {k: v for k, v in payload.items() if k != "response_format"}
            response = client.post(url, headers=headers, json=fallback_payload)
        return response

    def _post_once(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.settings.validate_for_llm()
        url = f"{self.settings.llm_base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.llm_api_key}",
            "Content-Type": "application/json",
        }
        if self._client is not None:
            response = self._post_with_fallback(self._client, url, headers, payload)
        else:
            with httpx.Client(timeout=self.settings.llm_timeout_seconds, transport=self._transport) as client:
                response = self._post_with_fallback(client, url, headers, payload)

        if response.status_code == 429 or response.status_code >= 500:
            raise LLMError("LLM_HTTP_ERROR", f"LLM request failed with HTTP {response.status_code}", retryable=True)
        if response.status_code >= 400:
            detail = response.text[:300]
            raise LLMError("LLM_HTTP_ERROR", f"LLM request rejected with HTTP {response.status_code}: {detail}")
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError("LLM_INVALID_OUTPUT", "LLM response body is not JSON", retryable=True) from exc
        if not isinstance(data, dict):
            raise LLMError("LLM_INVALID_OUTPUT", "LLM response JSON root must be an object", retryable=True)
        return data

    def _chat_once(
        self,
        messages: list[dict[str, str]],
        *,
        json_mode: bool = True,
        max_tokens: int | None = None,
    ) -> tuple[str, dict[str, Any], str | None]:
        payload: dict[str, Any] = {
            "model": self.settings.llm_model,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": max_tokens or self.settings.llm_max_output_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if self.settings.llm_reasoning_effort:
            # Optional: reasoning models spend part of max_tokens on hidden reasoning. Lowering
            # effort reduces reasoning tokens/latency when the gateway supports this field.
            payload["reasoning_effort"] = self.settings.llm_reasoning_effort
        data = self._post_once(payload)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError("LLM_INVALID_OUTPUT", "LLM response has no choices", retryable=True)
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        finish_reason = choices[0].get("finish_reason") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        if not isinstance(content, str) or not content.strip():
            # Reasoning models spend completion tokens on reasoning_content first; when max_tokens
            # is too small, finish_reason=length and content stays empty. Surface the metadata.
            reasoning_chars = 0
            if isinstance(message, dict):
                reasoning_chars = len(str(message.get("reasoning_content") or message.get("reasoning") or ""))
            details = (
                f"finish_reason={finish_reason}, completion_tokens={usage.get('completion_tokens')}, "
                f"reasoning_chars={reasoning_chars}"
            )
            if finish_reason == "length":
                # Retrying with the same token budget would just burn another full call.
                raise LLMError(
                    "LLM_INVALID_OUTPUT",
                    f"LLM response truncated before content ({details}); increase LLM_MAX_OUTPUT_TOKENS "
                    "or reduce AI_MAX_EVIDENCE_TOKENS",
                    retryable=False,
                )
            raise LLMError("LLM_INVALID_OUTPUT", f"LLM response content is empty ({details})", retryable=True)
        return content, usage, str(finish_reason) if finish_reason is not None else None

    def _retry_loop(self, messages: list[dict[str, str]], *, json_mode: bool) -> tuple[str, dict[str, Any], str | None]:
        attempts = self.settings.llm_max_retries + 1
        last_error: LLMError | None = None
        for attempt in range(attempts):
            try:
                return self._chat_once(messages, json_mode=json_mode)
            except LLMError as exc:
                last_error = exc
                log.warning("LLM attempt %s/%s failed: code=%s retryable=%s", attempt + 1, attempts, exc.code, exc.retryable)
                if not exc.retryable or attempt >= attempts - 1:
                    raise
                if self.settings.llm_max_retries > 0:
                    time.sleep(min(2.0 * (attempt + 1), 8.0))
            except httpx.HTTPError as exc:
                last_error = LLMError("LLM_TRANSPORT_ERROR", f"LLM transport error: {exc.__class__.__name__}", retryable=True)
                log.warning("LLM transport error on attempt %s/%s: %s", attempt + 1, attempts, exc.__class__.__name__)
                if attempt >= attempts - 1:
                    raise last_error from exc
        if last_error is not None:
            raise last_error
        raise LLMError("LLM_ERROR", "LLM request failed")

    def _run(self, messages: list[dict[str, str]], canary: str) -> LLMResult:
        raw_text, usage, finish_reason = self._retry_loop(messages, json_mode=True)
        if finish_reason == "length":
            log.warning("LLM output hit max_tokens (finish_reason=length); validating/summary repair will run")
        draft = parse_draft_json(raw_text)
        return LLMResult(draft=draft, usage=usage, raw_text=raw_text, canary=canary, finish_reason=finish_reason)

    def analyze_pass1(self, evidence: dict[str, Any], mode: str) -> LLMResult:
        canary = make_canary()
        messages = build_pass1_messages(evidence, mode, canary=canary)
        return self._run(messages, canary)

    def analyze_pass2(self, evidence: dict[str, Any], rea_results: dict[str, Any], mode: str) -> LLMResult:
        canary = make_canary()
        messages = build_pass2_messages(evidence, rea_results, mode, canary=canary)
        return self._run(messages, canary)

    def generate_executive_summary(self, draft: LLMDraft, evidence: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Dedicated plain-text summary regeneration when the draft summary is malformed."""
        canary = make_canary()
        messages = build_summary_messages(draft.model_dump(mode="json"), evidence, canary=canary)
        raw_text, usage, finish_reason = self._retry_loop(messages, json_mode=False)
        if finish_reason == "length":
            log.warning("Summary regeneration hit max_tokens (finish_reason=length)")
        return _strip_code_fence(raw_text).strip(), usage

    def generate_behavior_summary(self, draft: LLMDraft, evidence: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Dedicated plain-text behavior summary when the draft behavior_summary is missing/malformed."""
        canary = make_canary()
        messages = build_behavior_summary_messages(draft.model_dump(mode="json"), evidence, canary=canary)
        raw_text, usage, finish_reason = self._retry_loop(messages, json_mode=False)
        if finish_reason == "length":
            log.warning("Behavior summary regeneration hit max_tokens (finish_reason=length)")
        return _strip_code_fence(raw_text).strip(), usage
