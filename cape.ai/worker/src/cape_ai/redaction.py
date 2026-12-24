"""TLP policy and redaction profile handling for outbound LLM evidence."""

from __future__ import annotations

import re
from typing import Any

TLP_VALUES = {"CLEAR", "GREEN", "AMBER", "RED"}
PRIVATE_IP_RE = re.compile(
    r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})\b"
)
MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
WIN_USER_RE = re.compile(r"(?i)(\b[a-z]:\\users\\)([^\\/:*?\"<>|\r\n]+)")
WIN_OLD_USER_RE = re.compile(r"(?i)(\b[a-z]:\\documents and settings\\)([^\\/:*?\"<>|\r\n]+)")
UNIX_HOME_RE = re.compile(r"(?i)(/home/)([^/\s\"']+)")
MAC_HOME_RE = re.compile(r"(?i)(/Users/)([^/\s\"']+)")
ENV_VALUE_RE = re.compile(r"(?i)\b(USERNAME|COMPUTERNAME|USERDOMAIN|LOGONSERVER)=([^\s&;\"']+)")


def normalize_tlp(raw: Any) -> str:
    """Normalize CAPE info.tlp. Missing/unknown is treated as AMBER (conservative)."""
    if raw is None:
        return "AMBER"
    text = str(raw).strip().upper()
    if text.startswith("TLP:"):
        text = text[4:].strip()
    if not text:
        return "AMBER"
    if text in TLP_VALUES:
        return text
    return "AMBER"


def external_llm_allowed(tlp: str) -> bool:
    """D-004: TLP:RED is never sent to an external LLM."""
    return normalize_tlp(tlp) != "RED"


def effective_redaction_profile(tlp: str, configured: str) -> str:
    if normalize_tlp(tlp) == "AMBER":
        return "strict"
    if configured == "strict":
        return "strict"
    return "default"


def redact_text(text: str, profile: str = "default") -> str:
    if not text:
        return text
    if profile == "strict":
        text = WIN_USER_RE.sub(r"<USER_PATH>\\", text)
        text = WIN_OLD_USER_RE.sub(r"<USER_PATH>\\", text)
        text = UNIX_HOME_RE.sub("<USER_PATH>/", text)
        text = MAC_HOME_RE.sub("<USER_PATH>/", text)
        text = PRIVATE_IP_RE.sub("<PRIVATE_IP>", text)
        text = MAC_RE.sub("<MAC>", text)
        text = ENV_VALUE_RE.sub(r"\1=<REDACTED>", text)
    else:
        text = WIN_USER_RE.sub(r"\1<USER>", text)
        text = WIN_OLD_USER_RE.sub(r"\1<USER>", text)
        text = UNIX_HOME_RE.sub(r"\1<USER>", text)
        text = MAC_HOME_RE.sub(r"\1<USER>", text)
        text = ENV_VALUE_RE.sub(r"\1=<REDACTED>", text)
    return text


def redact_value(value: Any, profile: str = "default") -> Any:
    if isinstance(value, str):
        return redact_text(value, profile)
    if isinstance(value, list):
        return [redact_value(item, profile) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item, profile) for item in value]
    if isinstance(value, dict):
        return {key: redact_value(item, profile) for key, item in value.items()}
    return value
