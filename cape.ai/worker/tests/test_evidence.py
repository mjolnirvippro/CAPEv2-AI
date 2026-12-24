from __future__ import annotations

import json

from conftest import make_report

from cape_ai.evidence import build_evidence_pack, estimate_tokens
from cape_ai.redaction import effective_redaction_profile, external_llm_allowed, normalize_tlp


def test_evidence_pack_allowlist_caps_and_ids() -> None:
    report = make_report(tlp="GREEN")
    pack = build_evidence_pack(report, 123, "f" * 64, redaction_profile="default", max_tokens=60000)

    assert pack["trust"] == "UNTRUSTED_DATA"
    assert pack["task"]["evidence_id"] == "task:info"
    assert pack["task"]["tlp"] == "GREEN"
    assert pack["task"]["target"]["sha256"] == report["target"]["file"]["sha256"]
    assert pack["redaction_profile"] == "default"
    assert pack["evidence_sha256"]
    assert pack["token_estimate"] == estimate_tokens(pack)

    ids = set()

    def walk(node):
        if isinstance(node, dict):
            if "evidence_id" in node:
                ids.add(node["evidence_id"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(pack)
    for expected in (
        "sig:1",
        "sig:2",
        "capa:1",
        "mitre:1",
        "proc:100",
        "proc:200",
        "net:dns:1",
        "net:http:1",
        "net:tls:1",
        "net:host:1",
        "net:suri:1",
        "file:dropped:1",
        "cape:payload:1",
        "cape:config:1",
        "anom:1",
        "list:mutexes:1",
        "list:registry:1",
    ):
        assert expected in ids, f"missing evidence id {expected}"

    # Forbidden raw fields / payloads must never enter the evidence pack.
    serialized = json.dumps(pack, ensure_ascii=False)
    assert "RAW_SECRET_STRING_SHOULD_NOT_LEAK" not in serialized
    assert "DUMP_SECRET_PAYLOAD" not in serialized
    assert "MEMORY_SECRET_PAYLOAD" not in serialized
    assert "PCAP_SECRET_PAYLOAD" not in serialized
    assert "procdump" not in serialized
    assert "pcap" not in serialized.lower().replace("pcap_secret", "")


def test_default_redaction_masks_user_but_keeps_private_ip() -> None:
    report = make_report(tlp="GREEN")
    pack = build_evidence_pack(report, 123, "f" * 64, redaction_profile="default")
    serialized = json.dumps(pack, ensure_ascii=False)
    assert "alice" not in serialized
    assert "<USER>" in serialized
    assert "192.168.1.50" in serialized
    assert pack["redaction_profile"] == "default"


def test_amber_forces_strict_redaction() -> None:
    report = make_report(tlp="TLP:AMBER")
    pack = build_evidence_pack(report, 123, "f" * 64, redaction_profile="default")
    serialized = json.dumps(pack, ensure_ascii=False)
    assert pack["task"]["tlp"] == "AMBER"
    assert pack["redaction_profile"] == "strict"
    assert "alice" not in serialized
    assert "192.168.1.50" not in serialized
    assert "<PRIVATE_IP>" in serialized
    assert "<USER_PATH>" in serialized


def test_tlp_policy_helpers() -> None:
    assert normalize_tlp("TLP:RED") == "RED"
    assert normalize_tlp("clear") == "CLEAR"
    assert normalize_tlp(None) == "AMBER"
    assert normalize_tlp("unknown") == "AMBER"
    assert external_llm_allowed("GREEN") is True
    assert external_llm_allowed("AMBER") is True
    assert external_llm_allowed("RED") is False
    assert effective_redaction_profile("AMBER", "default") == "strict"
    assert effective_redaction_profile("GREEN", "default") == "default"
    assert effective_redaction_profile("GREEN", "strict") == "strict"


def test_injection_flags_and_hidden_unicode_are_detected() -> None:
    report = make_report(tlp="GREEN")
    report["behavior"]["summary"]["mutexes"].append("Global\\\u200bHiddenMutex")
    pack = build_evidence_pack(report, 123, "f" * 64)
    flags = pack["injection_flags"]
    assert any(flag["evidence_ref"] == "proc:200" for flag in flags)
    assert any("instruction_override" == flag["reason"] for flag in flags)
    assert any("verdict_override" == flag["reason"] for flag in flags)
    assert any("hidden_unicode" == flag["reason"] for flag in flags)
    assert "\u200b" not in json.dumps(pack, ensure_ascii=False)


def test_token_budget_trims_lists() -> None:
    report = make_report(tlp="GREEN")
    report["signatures"] = [
        {"name": f"sig_{i}", "description": "D" * 400, "severity": 1} for i in range(120)
    ]
    pack = build_evidence_pack(report, 123, "f" * 64, max_tokens=2500)
    assert pack["truncated"] is True
    assert len(pack["signatures"]) < 120
    assert estimate_tokens(pack) <= 2500 or pack["truncated"]
