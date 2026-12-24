"""Executive summary validation + deterministic fallback.

The LLM occasionally returns a partial sentence (e.g. a reasoning model cut off
mid-word at its output budget). The worker validates the summary before saving
and regenerates or falls back deterministically so the UI never displays a
truncated executive summary.
"""

from __future__ import annotations

import re
from typing import Any

from .schemas import ConclusionInfo

TERMINAL_PUNCTUATION = (".", "!", "?", "。", "！", "？")
MIN_SUMMARY_LEN = 40

_WS_RE = re.compile(r"\s+")


def _clean(text: str) -> str:
    return _WS_RE.sub(" ", str(text or "")).strip()


def inspect_summary(text: str | None) -> tuple[bool, str]:
    """Return (is_complete, reason)."""
    cleaned = _clean(text or "")
    if len(cleaned) < MIN_SUMMARY_LEN:
        return False, "too_short"
    if not cleaned[0].isupper() and not cleaned[0].isdigit() and cleaned[0] not in "\"'(":
        return False, "starts_mid_sentence"
    if not cleaned.endswith(TERMINAL_PUNCTUATION):
        return False, "missing_terminal_punctuation"
    # A dangling ellipsis is an output-truncation signal, not a complete summary.
    if cleaned.endswith(("...", "…")):
        return False, "ends_with_ellipsis"
    return True, "ok"


def _sentence(text: str, max_len: int = 300) -> str:
    cleaned = _clean(text)
    if not cleaned:
        return ""
    if len(cleaned) > max_len:
        cut = cleaned[:max_len]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        cleaned = cut.rstrip(" ,;:-")
    cleaned = cleaned.rstrip(" .;:")
    if not cleaned:
        return ""
    return cleaned[0].upper() + cleaned[1:] + "."


def fallback_summary(draft: Any) -> str:
    """Build a guaranteed-complete summary from structured draft fields."""
    verdict = getattr(draft, "verdict", None)
    label = str(getattr(verdict, "label", "inconclusive") or "inconclusive")
    confidence = float(getattr(verdict, "confidence", 0.0) or 0.0)
    severity = str(getattr(verdict, "severity", "unknown") or "unknown")
    pct = max(0, min(100, round(confidence * 100)))

    parts: list[str] = [f"The sample is assessed as {label} (AI confidence {pct}%, severity {severity})."]

    rationale = getattr(verdict, "rationale", "") if verdict is not None else ""
    rationale_sentence = _sentence(rationale, max_len=360)
    if rationale_sentence:
        parts.append(rationale_sentence)

    steps = getattr(draft, "behavior_chain", None) or []
    descriptions: list[str] = []
    for step in steps[:3]:
        description = getattr(step, "description", "")
        cleaned = _clean(description).rstrip(" .;:")
        if cleaned:
            descriptions.append(cleaned[0].lower() + cleaned[1:] if cleaned[:1].isupper() and not cleaned[:2].isupper() else cleaned)
    if descriptions:
        parts.append("Observed behavior: " + "; ".join(descriptions) + ".")

    family = getattr(getattr(draft, "malware_family", None), "name", None)
    if family:
        parts.append(f"Possible malware family: {_clean(family).rstrip('.')}.")

    findings = getattr(draft, "findings", None) or []
    claims: list[str] = []
    for finding in findings[:2]:
        claim = _clean(getattr(finding, "claim", "")).rstrip(" .;:")
        if claim:
            claims.append(claim)
    if claims:
        parts.append("Key findings: " + "; ".join(claims) + ".")

    if len(parts) == 1:
        parts.append("Review the evidence chain and analyst verification checklist before finalizing the verdict.")

    summary = " ".join(parts)
    ok, _reason = inspect_summary(summary)
    if not ok:
        # Last-resort guarantee: always return a complete, grammatical sentence.
        summary = f"The sample is assessed as {label} with AI confidence {pct} percent and severity {severity}."
    return summary


def fallback_behavior_summary(draft: Any) -> str:
    """Build a guaranteed-complete behavior summary from the structured draft."""
    steps = getattr(draft, "behavior_chain", None) or []
    descriptions: list[str] = []
    for step in steps[:5]:
        description = _clean(getattr(step, "description", "")).rstrip(" .;:")
        if description:
            descriptions.append(description[0].lower() + description[1:] if description[:1].isupper() else description)

    if descriptions:
        summary = "The sample exhibits the following behavior: " + "; ".join(descriptions) + "."
    else:
        findings = getattr(draft, "findings", None) or []
        claims = [_clean(getattr(finding, "claim", "")).rstrip(" .;:") for finding in findings[:3]]
        claims = [claim for claim in claims if claim]
        if claims:
            summary = "Observed behavior includes the following: " + "; ".join(claims) + "."
        else:
            rationale = _clean(getattr(getattr(draft, "verdict", None), "rationale", "")).rstrip(" .;:")
            if rationale:
                summary = "Behavioral assessment: " + rationale + "."
            else:
                summary = "No detailed behavior chain was available; analyst should review the evidence pack and report."

    ok, _reason = inspect_summary(summary)
    if not ok:
        summary = "The sample shows behavior recorded in the evidence pack; analyst should review the behavior chain and findings."
    return summary


def build_conclusion(draft: Any) -> ConclusionInfo:
    """Derive the analyst-facing conclusion from the model's verdict (AI draft only)."""
    verdict = getattr(draft, "verdict", None)
    label = str(getattr(verdict, "label", "inconclusive") or "inconclusive")
    confidence = float(getattr(verdict, "confidence", 0.0) or 0.0)
    severity = str(getattr(verdict, "severity", "unknown") or "unknown")
    pct = max(0, min(100, round(confidence * 100)))

    if label == "malicious":
        is_malware: bool | None = True
        malware_label = "YES"
    elif label == "benign":
        is_malware = False
        malware_label = "NO"
    else:
        is_malware = None
        malware_label = "UNCONFIRMED"

    family = getattr(getattr(draft, "malware_family", None), "name", None)
    headline = f"{label.capitalize()} — {pct}% AI confidence"
    return ConclusionInfo(
        is_malware=is_malware,
        malware_label=malware_label,
        verdict=label,  # type: ignore[arg-type]
        confidence_percent=pct,
        severity=severity,  # type: ignore[arg-type]
        malware_family=str(family) if family else None,
        headline=headline,
    )
