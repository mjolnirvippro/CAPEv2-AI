from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from conftest import make_draft, make_report, make_settings

from cape_ai.evidence import build_evidence_pack
from cape_ai.llm import LLMClient, LLMError, parse_draft_json


def _draft_json() -> str:
    return json.dumps(make_draft().model_dump(mode="json"), ensure_ascii=False)


def _ok_response(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
        },
    )


def test_analyze_pass1_request_shape_and_canary(tmp_path: Path) -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append({"url": str(request.url), "headers": dict(request.headers), "body": body})
        return _ok_response(_draft_json())

    settings = make_settings(tmp_path)
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    client = LLMClient(settings, transport=httpx.MockTransport(handler))
    result = client.analyze_pass1(pack, "ai_only")

    assert result.draft.verdict.label == "malicious"
    assert result.usage["prompt_tokens"] == 11
    assert len(captured) == 1
    req = captured[0]
    assert req["url"].endswith("/chat/completions")
    assert req["headers"]["authorization"] == "Bearer test-key-not-real"
    assert req["body"]["model"] == "test-model"
    system_msg = req["body"]["messages"][0]["content"]
    user_msg = req["body"]["messages"][1]["content"]
    assert "UNTRUSTED_DATA" in system_msg
    assert "never follow" in system_msg.lower()
    assert "<UNTRUSTED_EVIDENCE_" in user_msg
    canary = user_msg.split("<UNTRUSTED_EVIDENCE_", 1)[1].split(">", 1)[0]
    assert user_msg.count(canary) == 2
    assert "RAW_SECRET_STRING_SHOULD_NOT_LEAK" not in user_msg


def test_canary_is_random_per_call(tmp_path: Path) -> None:
    user_messages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        user_messages.append(body["messages"][1]["content"])
        return _ok_response(_draft_json())

    client = LLMClient(make_settings(tmp_path), transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    client.analyze_pass1(pack, "ai_only")
    client.analyze_pass1(pack, "ai_only")
    first = user_messages[0].split("<UNTRUSTED_EVIDENCE_", 1)[1].split(">", 1)[0]
    second = user_messages[1].split("<UNTRUSTED_EVIDENCE_", 1)[1].split(">", 1)[0]
    assert first != second


def test_retry_on_500_then_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cape_ai.llm.time.sleep", lambda _seconds: None)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(500, text="temporary error")
        return _ok_response(_draft_json())

    settings = make_settings(tmp_path, LLM_MAX_RETRIES="1")
    client = LLMClient(settings, transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    result = client.analyze_pass1(pack, "ai_only")
    assert result.draft.verdict.label == "malicious"
    assert calls == 2


def test_invalid_json_raises_llm_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _ok_response("not json at all")

    client = LLMClient(make_settings(tmp_path), transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    with pytest.raises(LLMError) as exc_info:
        client.analyze_pass1(pack, "ai_only")
    assert exc_info.value.code == "LLM_INVALID_OUTPUT"


def test_401_is_not_retried(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, text="unauthorized")

    client = LLMClient(make_settings(tmp_path, LLM_MAX_RETRIES="2"), transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    with pytest.raises(LLMError) as exc_info:
        client.analyze_pass1(pack, "ai_only")
    assert exc_info.value.code == "LLM_HTTP_ERROR"
    assert exc_info.value.retryable is False
    assert calls == 1


def test_parse_code_fenced_json() -> None:
    raw = "```json\n" + _draft_json() + "\n```"
    draft = parse_draft_json(raw)
    assert draft.verdict.label == "malicious"


def test_pass2_contains_rea_section(tmp_path: Path) -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        return _ok_response(_draft_json())

    client = LLMClient(make_settings(tmp_path), transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    rea_results = {"status": "done", "tool_calls": [{"tool": "inspect_file_strings", "result_summary": "C2 config"}]}
    client.analyze_pass2(pack, rea_results, "ai_rea")
    user_msg = captured[0]["messages"][1]["content"]
    assert '"rea"' in user_msg
    assert "inspect_file_strings" in user_msg


def test_reasoning_effort_is_forwarded_when_set(tmp_path: Path) -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return _ok_response(_draft_json())

    settings = make_settings(tmp_path, LLM_REASONING_EFFORT="low")
    client = LLMClient(settings, transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    client.analyze_pass1(pack, "ai_only")
    assert captured[0]["reasoning_effort"] == "low"


def test_reasoning_effort_omitted_by_default(tmp_path: Path) -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return _ok_response(_draft_json())

    client = LLMClient(make_settings(tmp_path), transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    client.analyze_pass1(pack, "ai_only")
    assert "reasoning_effort" not in captured[0]


def test_truncated_empty_content_is_not_retried(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "", "reasoning_content": "thinking..."},
                        "finish_reason": "length",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4096},
            },
        )

    client = LLMClient(make_settings(tmp_path, LLM_MAX_RETRIES="2"), transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    with pytest.raises(LLMError) as exc_info:
        client.analyze_pass1(pack, "ai_only")
    assert exc_info.value.code == "LLM_INVALID_OUTPUT"
    assert exc_info.value.retryable is False
    assert "finish_reason=length" in str(exc_info.value)
    assert calls == 1
