"""Verify LLM draft against the evidence pack (citations, IOC provenance, schema)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .schemas import LLMDraft


@dataclass
class VerifierResult:
    unsupported_claims: list[dict[str, Any]] = field(default_factory=list)
    unverified_iocs: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def collect_evidence_ids(pack: Any) -> set[str]:
    ids: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in ("evidence_id", "evidence_ref"):
                value = node.get(key)
                if isinstance(value, str) and value:
                    ids.add(value)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(pack)
    return ids


def collect_evidence_text(pack: dict[str, Any]) -> str:
    try:
        return json.dumps(pack, ensure_ascii=False, default=str).lower()
    except (TypeError, ValueError):
        return str(pack).lower()


def _check_refs(
    *,
    path: str,
    claim: str,
    refs: list[str],
    valid_ids: set[str],
    unsupported: list[dict[str, Any]],
) -> None:
    missing = [ref for ref in refs if ref not in valid_ids]
    if not refs or missing:
        unsupported.append(
            {
                "path": path,
                "claim": claim[:240],
                "missing_refs": missing,
                "reason": "no_evidence_refs" if not refs else "unknown_evidence_ref",
            }
        )


def verify_draft(draft: LLMDraft, pack: dict[str, Any]) -> VerifierResult:
    result = VerifierResult()
    valid_ids = collect_evidence_ids(pack)
    evidence_text = collect_evidence_text(pack)

    for idx, step in enumerate(draft.behavior_chain):
        _check_refs(
            path=f"behavior_chain[{idx}]",
            claim=step.description,
            refs=step.evidence_refs,
            valid_ids=valid_ids,
            unsupported=result.unsupported_claims,
        )
    for idx, finding in enumerate(draft.findings):
        _check_refs(
            path=f"findings[{idx}]",
            claim=finding.claim,
            refs=finding.evidence_refs,
            valid_ids=valid_ids,
            unsupported=result.unsupported_claims,
        )
    for idx, technique in enumerate(draft.mitre_attck):
        _check_refs(
            path=f"mitre_attck[{idx}]",
            claim=f"{technique.technique_id} {technique.name}",
            refs=technique.evidence_refs,
            valid_ids=valid_ids,
            unsupported=result.unsupported_claims,
        )
    if draft.malware_family.name:
        _check_refs(
            path="malware_family",
            claim=draft.malware_family.name,
            refs=draft.malware_family.evidence_refs,
            valid_ids=valid_ids,
            unsupported=result.unsupported_claims,
        )
    if draft.config_extraction.summary:
        _check_refs(
            path="config_extraction",
            claim=draft.config_extraction.summary,
            refs=draft.config_extraction.evidence_refs,
            valid_ids=valid_ids,
            unsupported=result.unsupported_claims,
        )
    for idx, note in enumerate(draft.detection_notes):
        _check_refs(
            path=f"detection_notes[{idx}]",
            claim=f"{note.type}: {note.content}",
            refs=note.evidence_refs,
            valid_ids=valid_ids,
            unsupported=result.unsupported_claims,
        )
    for idx, ioc in enumerate(draft.iocs):
        _check_refs(
            path=f"iocs[{idx}]",
            claim=f"{ioc.type}={ioc.value}",
            refs=ioc.evidence_refs,
            valid_ids=valid_ids,
            unsupported=result.unsupported_claims,
        )
        value = (ioc.value or "").strip().lower()
        if not value or value not in evidence_text:
            result.unverified_iocs.append(
                {
                    "path": f"iocs[{idx}]",
                    "type": ioc.type,
                    "value": ioc.value,
                    "reason": "value_not_in_evidence" if value else "empty_value",
                }
            )

    if result.unsupported_claims:
        result.warnings.append(f"{len(result.unsupported_claims)} claim(s) have missing or unknown evidence refs")
    if result.unverified_iocs:
        result.warnings.append(f"{len(result.unverified_iocs)} IOC(s) could not be matched to evidence values")
    return result
