"""REA (static reverse engineering MCP) policy helpers.

M1 implements: static tool allowlist, target resolution/validation, proposal
creation + hash, and approval verification. Actual MCP execution is added in M3.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from . import storage
from .config import Settings
from .schemas import ApprovalFile, ProposalTarget, ReaProposal, ReaRequestModel
from .util import canonical_sha256, sha256_file

# Read-only/static REA tools allowed for deep-dive (no Frida/runtime/execution).
DEFAULT_ALLOWED_TOOLS: tuple[str, ...] = (
    "inspect_artifact",
    "inspect_binary_layout",
    "inspect_byte_entropy",
    "inspect_pe_imports",
    "inspect_pe_certificates",
    "inspect_pe_load_config",
    "inspect_pe_overlay",
    "inspect_binary_hardening",
    "inspect_file_strings",
    "inspect_yara_matches",
    "inspect_managed_artifact",
    "inspect_managed_members",
    "inspect_elf_notes",
    "inspect_elf_dependencies",
    "analyze_function",
    "decompile_function",
    "list_functions",
    "list_procedures",
    "search_procedures",
    "get_call_graph",
    "trace_call_path",
    "read_function_instructions",
    "list_strings",
    "search_strings",
    "search_bytes",
    "read_bytes",
    "compare_functions",
)

DENIED_TOOL_KEYWORDS: tuple[str, ...] = (
    "frida",
    "runtime",
    "execute",
    "run_sample",
    "process_capture",
    "adb",
    "desktop",
    "browser",
    "shell",
)

MAX_QUESTIONS = 5
MAX_QUESTION_LEN = 500
MAX_SCAN_FILES = 500


class TargetResolutionError(RuntimeError):
    pass


def is_tool_allowed(tool_name: str, allowed_tools: tuple[str, ...] | list[str] | None = None) -> bool:
    allowed = set(allowed_tools if allowed_tools is not None else DEFAULT_ALLOWED_TOOLS)
    name = (tool_name or "").strip()
    if not name or name not in allowed:
        return False
    lowered = name.lower()
    return not any(keyword in lowered for keyword in DENIED_TOOL_KEYWORDS)


def _clean_questions(questions: list[str]) -> list[str]:
    cleaned: list[str] = []
    for question in questions or []:
        text = " ".join(str(question).split()).strip()
        if not text:
            continue
        if len(text) > MAX_QUESTION_LEN:
            text = text[: MAX_QUESTION_LEN - 3] + "..."
        if text not in cleaned:
            cleaned.append(text)
        if len(cleaned) >= MAX_QUESTIONS:
            break
    if not cleaned:
        cleaned = ["Summarize the sample's static behavior, capabilities and any extractable configuration."]
    return cleaned


def _original_target(analysis_dir: Path, original_sha256: str, max_bytes: int) -> ProposalTarget:
    candidate = analysis_dir / "binary"
    if not candidate.is_file():
        raise TargetResolutionError("original sample binary not found (expected analysis_dir/binary)")
    resolved = candidate.resolve()
    size = resolved.stat().st_size
    if size > max_bytes:
        raise TargetResolutionError(f"original sample exceeds REA_MAX_TARGET_BYTES ({size} > {max_bytes})")
    digest = sha256_file(resolved)
    if original_sha256 and digest.lower() != original_sha256.lower():
        raise TargetResolutionError("original sample sha256 does not match report target sha256")
    return ProposalTarget(kind="original", path="binary", sha256=digest, size=size)


def _find_by_sha256(analysis_dir: Path, sha256: str, max_bytes: int) -> tuple[Path, int] | None:
    target = sha256.strip().lower()
    if not target or len(target) != 64:
        return None
    analysis_root = analysis_dir.resolve()
    checked = 0
    for subdir in ("files", "CAPE"):
        root = analysis_dir / subdir
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if checked >= MAX_SCAN_FILES:
                return None
            if not path.is_file():
                continue
            checked += 1
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(analysis_root):
                    continue
                size = resolved.stat().st_size
                if size > max_bytes:
                    continue
                if sha256_file(resolved).lower() == target:
                    return resolved, size
            except OSError:
                continue
    return None


def _evidence_item_by_id(evidence: dict[str, Any], evidence_id: str | None) -> dict[str, Any] | None:
    if not evidence_id:
        return None

    def walk(node: Any) -> dict[str, Any] | None:
        if isinstance(node, dict):
            if node.get("evidence_id") == evidence_id:
                return node
            for value in node.values():
                found = walk(value)
                if found is not None:
                    return found
        elif isinstance(node, list):
            for item in node:
                found = walk(item)
                if found is not None:
                    return found
        return None

    return walk(evidence)


def resolve_target(
    *,
    analysis_dir: Path,
    request: ReaRequestModel,
    evidence: dict[str, Any],
    loaded_report: dict[str, Any],
    settings: Settings,
) -> ProposalTarget:
    """Resolve an LLM target request against the safe analysis-dir allowlist."""
    max_bytes = settings.rea_max_target_bytes
    if request.target_kind == "original":
        target = loaded_report.get("target") if isinstance(loaded_report.get("target"), dict) else {}
        file_info = target.get("file") if isinstance(target.get("file"), dict) else target
        original_sha = str(file_info.get("sha256") or "")
        return _original_target(analysis_dir, original_sha, max_bytes)

    evidence_id = request.target_evidence_id or ""
    item = _evidence_item_by_id(evidence, evidence_id)
    if item is None:
        raise TargetResolutionError(f"target_evidence_id not found in evidence: {evidence_id!r}")
    expected_prefix = "file:dropped:" if request.target_kind == "dropped" else "cape:payload:"
    if not evidence_id.startswith(expected_prefix):
        raise TargetResolutionError(f"target_evidence_id does not match target_kind={request.target_kind}")
    sha256 = str(request.target_sha256 or item.get("sha256") or "").strip().lower()
    if not sha256:
        raise TargetResolutionError("dropped/cape_payload target requires a sha256")
    found = _find_by_sha256(analysis_dir, sha256, max_bytes)
    if found is None:
        raise TargetResolutionError(f"target file with sha256 {sha256} not found under analysis files/ or CAPE/")
    resolved_path, size = found
    rel_path = resolved_path.relative_to(analysis_dir.resolve()).as_posix()
    return ProposalTarget(kind=request.target_kind, path=rel_path, sha256=sha256, size=size)


def build_proposal(
    *,
    target: ProposalTarget,
    questions: list[str],
    rationale: str,
    settings: Settings,
    allowed_tools: tuple[str, ...] | list[str] | None = None,
) -> ReaProposal:
    tools = [tool for tool in (allowed_tools if allowed_tools is not None else DEFAULT_ALLOWED_TOOLS) if is_tool_allowed(tool)]
    plan = {
        "target": target.model_dump(mode="json"),
        "questions": _clean_questions(questions),
        "allowed_tools": tools,
        "max_tool_calls": settings.rea_max_tool_calls,
        "timeout_seconds": settings.rea_timeout_seconds,
        "rationale": str(rationale or "")[:500],
    }
    proposal_hash = canonical_sha256(plan)
    return ReaProposal(proposal_hash=proposal_hash, **plan)


def proposal_hash_of(proposal: ReaProposal | dict[str, Any]) -> str:
    data = proposal.model_dump(mode="json") if isinstance(proposal, ReaProposal) else dict(proposal)
    data.pop("proposal_hash", None)
    return canonical_sha256(data)


def verify_approval(
    approval: ApprovalFile,
    proposal: ReaProposal,
    *,
    task_id: int,
    request_nonce: str,
    consumed_proposal_hash: str | None = None,
) -> tuple[bool, str]:
    """Return (ok, reason). Never trust approval without exact plan match."""
    if approval.task_id != task_id:
        return False, "task_id_mismatch"
    if approval.request_nonce != request_nonce:
        return False, "request_nonce_mismatch"
    actual_hash = proposal_hash_of(proposal)
    if proposal.proposal_hash != actual_hash:
        return False, "proposal_hash_invalid"
    if approval.proposal_hash != actual_hash:
        return False, "approval_proposal_hash_mismatch"
    if consumed_proposal_hash and consumed_proposal_hash == actual_hash:
        return False, "approval_already_consumed"
    if not (approval.approved_by or "").strip():
        return False, "missing_approver"
    return True, "ok"


# --- M3: REA execution (staging + MCP client + bounded static tool plan) ---

# Path-only static inspection tools are safe to call automatically in a bounded plan.
# REA 7.1.0 has format-specific tools (inspect_pe_* / inspect_elf_*; `inspect_binary_layout`
# is ELF-only and fails with unsupported_target on PE), so tool order depends on the target
# magic bytes detected after staging.
PE_PATH_TOOLS: tuple[str, ...] = (
    "inspect_artifact",
    "inspect_pe_imports",
    "inspect_pe_overlay",
    "inspect_pe_load_config",
    "inspect_pe_certificates",
    "inspect_binary_hardening",
    "inspect_byte_entropy",
    "inspect_yara_matches",
)
ELF_PATH_TOOLS: tuple[str, ...] = (
    "inspect_artifact",
    "inspect_binary_layout",
    "inspect_byte_entropy",
    "inspect_elf_notes",
    "inspect_elf_dependencies",
    "inspect_binary_hardening",
    "inspect_yara_matches",
)
GENERIC_PATH_TOOLS: tuple[str, ...] = (
    "inspect_artifact",
    "inspect_byte_entropy",
    "inspect_binary_hardening",
    "inspect_yara_matches",
)
# Union (kept as the public path-based allowlist for proposals/tests; REA 7.1.0 does not
# expose `inspect_file_strings` anymore).
PATH_BASED_TOOLS: tuple[str, ...] = tuple(
    dict.fromkeys((*PE_PATH_TOOLS, *ELF_PATH_TOOLS, *GENERIC_PATH_TOOLS))
)

MAX_RESULT_SUMMARY_LEN = 3000
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


class ReaMcpError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class ReaExecutionError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def detect_target_format(path: Path) -> str:
    """Detect target format from magic bytes (pe / elf / macho / unknown)."""
    try:
        with path.open("rb") as fh:
            head = fh.read(4)
    except OSError:
        return "unknown"
    if head.startswith(b"MZ"):
        return "pe"
    if head.startswith(b"\x7fELF"):
        return "elf"
    if head in {
        b"\xfe\xed\xfa\xce",
        b"\xce\xfa\xed\xfe",
        b"\xfe\xed\xfa\xcf",
        b"\xcf\xfa\xed\xfe",
        b"\xca\xfe\xba\xbe",
    }:
        return "macho"
    return "unknown"


def _tools_for_format(target_format: str) -> tuple[str, ...]:
    if target_format == "pe":
        return PE_PATH_TOOLS
    if target_format == "elf":
        return ELF_PATH_TOOLS
    return GENERIC_PATH_TOOLS


def select_tools(
    proposal: ReaProposal,
    available_tools: list[str],
    max_calls: int | None = None,
    target_format: str = "unknown",
) -> list[str]:
    """Pick bounded, path-based static tools from proposal ∩ allowlist ∩ available."""
    allowed = {tool for tool in proposal.allowed_tools if is_tool_allowed(tool)}
    available = {str(tool) for tool in available_tools}
    ordered = _tools_for_format(target_format)
    limit = proposal.max_tool_calls if max_calls is None else min(proposal.max_tool_calls, max_calls)
    limit = max(0, min(limit, len(ordered)))
    selected: list[str] = []
    for tool in ordered:
        if tool in allowed and tool in available:
            selected.append(tool)
            if len(selected) >= limit:
                break
    return selected


def _resolve_staged_source(analysis_dir: Path, target: ProposalTarget, max_bytes: int) -> Path:
    rel = target.path.replace("\\", "/")
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        raise ReaExecutionError("TARGET_INVALID", f"invalid target path: {target.path!r}")
    candidate = analysis_dir / rel
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise ReaExecutionError("TARGET_INVALID", f"cannot resolve target: {exc}") from exc
    if not resolved.is_file():
        raise ReaExecutionError("TARGET_INVALID", "target file not found")
    if candidate.is_symlink() and target.kind != "original":
        raise ReaExecutionError("TARGET_INVALID", "symlink target is not allowed for dropped/payload files")
    if target.kind != "original" and not resolved.is_relative_to(analysis_dir.resolve()):
        raise ReaExecutionError("TARGET_INVALID", "target escapes the analysis directory")
    size = resolved.stat().st_size
    if size > max_bytes:
        raise ReaExecutionError("TARGET_TOO_LARGE", f"target exceeds REA_MAX_TARGET_BYTES ({size} > {max_bytes})")
    digest = sha256_file(resolved)
    if digest.lower() != target.sha256.lower():
        raise ReaExecutionError("TARGET_HASH_MISMATCH", "target sha256 no longer matches the approved proposal")
    if target.size and size != target.size:
        raise ReaExecutionError("TARGET_SIZE_MISMATCH", "target size no longer matches the approved proposal")
    return resolved


def stage_target_for_rea(
    *,
    analysis_dir: Path,
    task_id: int,
    target: ProposalTarget,
    settings: Settings,
) -> Path:
    source = _resolve_staged_source(analysis_dir, target, settings.rea_max_target_bytes)
    dest_dir = settings.rea_inbox_root / str(int(task_id))
    dest_dir.mkdir(parents=True, exist_ok=True)
    base_name = SAFE_NAME_RE.sub("_", Path(target.path.replace("\\", "/")).name).strip("._") or "sample"
    dest = dest_dir / f"{target.sha256[:12]}-{base_name}"
    try:
        shutil.copyfile(source, dest)
        copied_digest = sha256_file(dest)
        if copied_digest.lower() != target.sha256.lower():
            raise ReaExecutionError("STAGING_HASH_MISMATCH", "staged copy sha256 mismatch")
        if os.name == "posix":
            try:
                os.chmod(dest, 0o444)
            except OSError:
                pass
    except OSError as exc:
        raise ReaExecutionError("STAGING_FAILED", f"failed to stage sample for REA: {exc}") from exc
    return dest


def cleanup_staged(staged_path: Path, settings: Settings) -> None:
    """Best-effort cleanup; never touch anything outside REA_INBOX_ROOT."""
    try:
        inbox = settings.rea_inbox_root.resolve()
        resolved = staged_path.resolve()
        if not resolved.is_relative_to(inbox):
            return
        if resolved.is_file():
            resolved.unlink()
        parent = resolved.parent
        if parent != inbox and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass


class ReaMcpClient:
    """Thin MCP client to the deployed REA server (fastmcp Client, lazy import)."""

    def __init__(self, url: str, timeout: float = 600.0, client_factory: Any | None = None):
        self.url = url
        self.timeout = timeout
        self._client_factory = client_factory

    def _make_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory()
        try:
            from fastmcp import Client  # type: ignore
        except ImportError as exc:
            raise ReaMcpError("REA_MCP_DEPENDENCY_MISSING", "fastmcp is not installed in the worker venv (install extra 'rea')") from exc
        return Client(self.url, timeout=self.timeout)

    async def _list_tools_async(self) -> list[str]:
        client = self._make_client()
        async with client as connection:
            tools = await connection.list_tools()
            return [str(tool.name) for tool in tools]

    def list_tools(self) -> list[str]:
        return _run_async(self._list_tools_async())

    async def _call_tool_async(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        client = self._make_client()
        async with client as connection:
            available = {str(tool.name) for tool in await connection.list_tools()}
            if tool_name not in available:
                raise ReaMcpError("REA_TOOL_NOT_FOUND", f"REA tool not found: {tool_name}")
            result = await connection.call_tool(tool_name, arguments)
        is_error = bool(getattr(result, "is_error", False))
        structured = getattr(result, "structured_content", None)
        if structured is None:
            structured = getattr(result, "data", None)
        text = ""
        if structured is None:
            for block in getattr(result, "content", None) or []:
                maybe = getattr(block, "text", None)
                if maybe:
                    text += str(maybe)
            structured = text
        else:
            try:
                structured = json.loads(json.dumps(structured, ensure_ascii=False, default=str))
            except (TypeError, ValueError):
                structured = str(structured)
        if is_error:
            raise ReaMcpError("REA_TOOL_ERROR", f"REA tool {tool_name} failed: {str(structured)[:1000]}")
        return structured

    def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> Any:
        if not is_tool_allowed(tool_name):
            raise ReaMcpError("REA_TOOL_NOT_ALLOWED", f"REA tool is not in the static allowlist: {tool_name}")
        return _run_async(self._call_tool_async(tool_name, dict(arguments or {})))


def _run_async(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    raise ReaMcpError("REA_EVENT_LOOP", "cannot call synchronous REA client inside a running event loop")


def _summarize_result(result: Any, max_len: int = MAX_RESULT_SUMMARY_LEN) -> str:
    try:
        text = json.dumps(result, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = str(result)
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def execute_rea_plan(
    *,
    analysis_dir: Path,
    task_id: int,
    target: ProposalTarget,
    proposal: ReaProposal,
    settings: Settings,
    client: Any,
) -> dict[str, Any]:
    """Stage target, run bounded static REA tools, capture provenance, clean staging."""
    staged = stage_target_for_rea(analysis_dir=analysis_dir, task_id=task_id, target=target, settings=settings)
    try:
        try:
            available = list(client.list_tools())
        except ReaMcpError:
            raise
        except Exception as exc:
            raise ReaMcpError("REA_UNAVAILABLE", f"REA MCP unavailable: {exc}") from exc
        target_format = detect_target_format(staged)
        tools = select_tools(
            proposal,
            available,
            max_calls=settings.rea_max_tool_calls,
            target_format=target_format,
        )
        if not tools:
            raise ReaExecutionError("NO_ALLOWED_TOOLS", "no allowlisted static REA tools are available for this proposal")

        raw_dir = analysis_dir / "ai" / "rea_raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + min(proposal.timeout_seconds, settings.rea_timeout_seconds)
        tool_calls: list[dict[str, Any]] = []
        tool_warnings: list[str] = []
        for idx, tool in enumerate(tools):
            if time.monotonic() > deadline:
                raise ReaExecutionError("REA_TIMEOUT", f"REA timeout after {idx} tool call(s)", retryable=True)
            started = time.monotonic()
            try:
                result = client.call_tool(tool, {"path": str(staged)})
            except ReaMcpError as exc:
                if exc.code in {"REA_UNAVAILABLE", "REA_MCP_DEPENDENCY_MISSING", "REA_EVENT_LOOP"}:
                    raise
                # Tool-specific failure (unsupported target, missing provider, tool error):
                # keep the plan going with the next static tool instead of aborting everything.
                tool_warnings.append(f"REA tool {tool} skipped: {exc}")
                continue
            except Exception as exc:
                tool_warnings.append(f"REA tool {tool} skipped: {exc.__class__.__name__}: {exc}")
                continue
            duration_ms = int((time.monotonic() - started) * 1000)
            evidence_ref = f"rea:{idx}:{tool}"
            summary = _summarize_result(result)
            storage.write_json_atomic(
                raw_dir / f"{idx:02d}-{tool}.json",
                {"evidence_id": evidence_ref, "tool": tool, "result": result},
                mode=0o640,
            )
            tool_calls.append(
                {
                    "evidence_id": evidence_ref,
                    "tool": tool,
                    "args_summary": "path=<staged_sample>",
                    "duration_ms": duration_ms,
                    "result_summary": summary,
                    "evidence_refs": [evidence_ref],
                }
            )
        if not tool_calls:
            detail = "; ".join(tool_warnings)[:1000] if tool_warnings else "no tool produced a result"
            raise ReaExecutionError("REA_TOOL_ERROR", f"all planned REA tools failed: {detail}")
        findings = [f"{call['tool']}: {call['result_summary'][:200]}" for call in tool_calls]
        return {
            "status": "done",
            "tool_calls": tool_calls,
            "findings": findings,
            "warnings": tool_warnings,
            "provenance": {
                "rea_mcp_url": settings.rea_mcp_url,
                "staged_path": str(staged),
                "staging_sha256": target.sha256,
                "target": target.model_dump(mode="json"),
                "target_format": target_format,
            },
        }
    finally:
        cleanup_staged(staged, settings)
