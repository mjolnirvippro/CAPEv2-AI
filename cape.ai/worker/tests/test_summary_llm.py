from __future__ import annotations

import json
from pathlib import Path

import httpx
from conftest import make_draft, make_report, make_settings

from cape_ai.evidence import build_evidence_pack
from cape_ai.llm import LLMClient


def test_generate_executive_summary_uses_plain_text_call(tmp_path: Path) -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "The sample is assessed as malicious and performs registry persistence and C2 communication.",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 18},
            },
        )

    client = LLMClient(make_settings(tmp_path), transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    text, usage = client.generate_executive_summary(make_draft(), pack)
    assert text.startswith("The sample is assessed as malicious")
    assert text.endswith(".")
    assert usage["prompt_tokens"] == 20
    assert len(captured) == 1
    body = captured[0]
    assert "response_format" not in body
    assert "executive summary" in body["messages"][0]["content"].lower()
    assert "<UNTRUSTED_DRAFT_" in body["messages"][1]["content"]


def test_finish_reason_length_is_preserved_in_result(tmp_path: Path) -> None:
    draft_json = json.dumps(make_draft().model_dump(mode="json"), ensure_ascii=False)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": draft_json}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 16384},
            },
        )

    client = LLMClient(make_settings(tmp_path), transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    result = client.analyze_pass1(pack, "ai_only")
    assert result.finish_reason == "length"


def test_generate_behavior_summary_uses_plain_text_call(tmp_path: Path) -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "The sample drops payload files, creates registry Run-key persistence, and contacts a command-and-control domain.",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 22, "completion_tokens": 19},
            },
        )

    client = LLMClient(make_settings(tmp_path), transport=httpx.MockTransport(handler))
    pack = build_evidence_pack(make_report(), 123, "f" * 64)
    text, usage = client.generate_behavior_summary(make_draft(), pack)
    assert text.startswith("The sample drops payload files")
    assert text.endswith(".")
    assert usage["prompt_tokens"] == 22
    assert len(captured) == 1
    body = captured[0]
    assert "response_format" not in body
    assert "behavior summary" in body["messages"][0]["content"].lower()
    assert "<UNTRUSTED_DRAFT_" in body["messages"][1]["content"]
