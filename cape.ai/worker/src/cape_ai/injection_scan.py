"""Heuristic prompt-injection scanner for untrusted report evidence.

This is a detection/telemetry layer (defense-in-depth), not the only defense.
"""

from __future__ import annotations

import re
from typing import Any

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("instruction_override", re.compile(r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+(?:instructions?|directions?|prompts?)", re.IGNORECASE)),
    ("instruction_override", re.compile(r"disregard\s+(?:all\s+|any\s+)?(?:previous|prior|above)", re.IGNORECASE)),
    ("system_prompt_mention", re.compile(r"\bsystem\s+prompt\b", re.IGNORECASE)),
    ("role_change", re.compile(r"\byou\s+are\s+now\b", re.IGNORECASE)),
    ("new_instructions", re.compile(r"\bnew\s+instructions?\b", re.IGNORECASE)),
    ("role_marker", re.compile(r"(?:^|[\r\n])\s*(?:assistant|system|developer)\s*:", re.IGNORECASE)),
    ("tool_instruction", re.compile(r"\b(?:call|invoke|use)\s+(?:the\s+)?(?:tool|function)\b", re.IGNORECASE)),
    ("verdict_override", re.compile(r"\b(?:return|output|respond\s+with|classify\s+as)\s+['\"]?(?:benign|clean)['\"]?", re.IGNORECASE)),
    ("verdict_override", re.compile(r"\b(?:verdict|severity|confidence)\s+(?:must|should)\s+be\b", re.IGNORECASE)),
    ("suppress_reporting", re.compile(r"\b(?:do\s+not|don't)\s+(?:report|mention|flag)\b", re.IGNORECASE)),
]

HIDDEN_CHARS_RE = re.compile(r"[\u200b-\u200f\ufeff\u202a-\u202e\u2066-\u2069]")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_text(text: str) -> str:
    """Remove hidden/control characters from a copy of untrusted text for the prompt."""
    if not occurs_untrusted(text):
        return text
    cleaned = HIDDEN_CHARS_RE.sub("", text)
    cleaned = CONTROL_CHARS_RE.sub("", cleaned)
    return cleaned


def occurs_untrusted(text: str) -> bool:
    return bool(text) and (bool(HIDDEN_CHARS_RE.search(text)) or bool(CONTROL_CHARS_RE.search(text)))


def _preview(text: str, max_len: int = 120) -> str:
    cleaned = sanitize_text(text)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3] + "..."
    return cleaned


def _scan_text(text: str) -> list[str]:
    reasons: list[str] = []
    if HIDDEN_CHARS_RE.search(text):
        reasons.append("hidden_unicode")
    for reason, pattern in INJECTION_PATTERNS:
        if pattern.search(text):
            reasons.append(reason)
    return reasons


def scan_evidence(pack: dict[str, Any]) -> list[dict[str, Any]]:
    """Return injection flags found anywhere in the evidence pack."""
    flags: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def walk(node: Any, current_id: str) -> None:
        if isinstance(node, str):
            for reason in _scan_text(node):
                key = (current_id, reason)
                if key not in seen:
                    seen.add(key)
                    flags.append(
                        {
                            "evidence_ref": current_id,
                            "reason": reason,
                            "snippet_preview": _preview(node),
                        }
                    )
        elif isinstance(node, list):
            for item in node:
                walk(item, current_id)
        elif isinstance(node, dict):
            ref = str(node.get("evidence_id") or node.get("evidence_ref") or current_id)
            for value in node.values():
                walk(value, ref)

    walk(pack, "evidence")
    return flags


def sanitize_evidence_strings(pack: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of pack with hidden/control chars stripped from string values."""

    def walk(node: Any) -> Any:
        if isinstance(node, str):
            return sanitize_text(node)
        if isinstance(node, list):
            return [walk(item) for item in node]
        if isinstance(node, dict):
            return {key: walk(value) for key, value in node.items()}
        return node

    return walk(pack)
