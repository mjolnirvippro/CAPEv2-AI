"""Executive summary validation + deterministic fallback.

The LLM occasionally returns a partial sentence (e.g. a reasoning model cut off
mid-word at its output budget). The worker validates the summary before saving
and regenerates or falls back deterministically so the UI never displays a
truncated executive summary.
"""

from __future__ import annotations

import re
from typing import Any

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
