"""File-driven worker loop: processes explicit analyst AI requests only.

No auto-analysis: a job starts only when `storage/analyses/<task>/ai/request.json`
exists (written by the WebUI after the analyst clicks a button).

Flow:
  pass 1 (report only) -> done, or awaiting_rea_approval with a proposal.
  awaiting_rea_approval -> analyst approval.json verified + consumed -> staging
  -> bounded static REA MCP tool calls -> pass 2 synthesis -> done.
  No REA call is ever made without a valid, single-use analyst approval.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import storage
from .config import Settings
from .evidence import build_evidence_pack
from .llm import LLMClient, LLMError
from .prompts import PROMPT_VERSION
from .rea import (
    ReaExecutionError,
    ReaMcpClient,
    ReaMcpError,
    TargetResolutionError,
    build_proposal,
    execute_rea_plan,
    proposal_hash_of,
    resolve_target,
    verify_approval,
)
from .redaction import external_llm_allowed, normalize_tlp
from .report_reader import ReportError, load_report
from .schemas import (
    IOC,
    AnalysisResult,
    ApprovalFile,
    BehaviorStep,
    ConfigExtraction,
    DetectionNote,
    ErrorInfo,
    Finding,
    InputInfo,
    MalwareFamily,
    MetaInfo,
    MitreTechnique,
    ModelInfo,
    ReaApprovalSummary,
    ReaInfo,
    ReaToolCall,
    RequestFile,
    StateFile,
    TerminalStates,
    VerdictInfo,
)
from .summary import build_conclusion, fallback_behavior_summary, fallback_summary, inspect_summary
from .util import now_utc_iso
from .verifier import verify_draft

log = logging.getLogger(__name__)

REA_RUNTIME_STATES = {"rea_approved", "running_rea", "running_pass2"}


def _clip(text: str, max_len: int = 500) -> str:
    return text if len(text) <= max_len else text[: max_len - 3] + "..."


def _extract_tlp(report: dict[str, Any]) -> str:
    info = report.get("info") if isinstance(report.get("info"), dict) else {}
    raw = info.get("tlp")
    if raw in (None, ""):
        raw = report.get("tlp")
    return normalize_tlp(raw)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(str(ts))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except ValueError:
        return None


class Worker:
    def __init__(self, settings: Settings, analyzer: Any | None = None, rea_client: Any | None = None):
        self.settings = settings
        self.analyzer = analyzer if analyzer is not None else LLMClient(settings)
        self.rea_client = rea_client if rea_client is not None else ReaMcpClient(settings.rea_mcp_url, timeout=settings.rea_timeout_seconds)

    def _state(
        self,
        request: RequestFile,
        state: str,
        *,
        detail: str | None = None,
        error: ErrorInfo | None = None,
        warnings: list[str] | None = None,
        started_at: str | None = None,
    ) -> StateFile:
        now = now_utc_iso()
        return StateFile(
            task_id=request.task_id,
            request_nonce=request.nonce,
            mode=request.mode,
            state=state,
            state_detail=detail,
            stage_started_at=started_at or now,
            updated_at=now,
            error=error,
            warnings=list(warnings or []),
            rea_tool_calls_limit=self.settings.rea_max_tool_calls,
        )

    def _write_state(self, analysis_dir: Path, state: StateFile) -> StateFile:
        storage.ensure_ai_dir(analysis_dir)
        storage.write_state(analysis_dir, state)
        return state

    def _fail(
        self,
        analysis_dir: Path,
        request: RequestFile,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        warnings: list[str] | None = None,
        started_at: str | None = None,
    ) -> StateFile:
        log.warning("task %s failed code=%s message=%s", request.task_id, code, message)
        state = self._state(
            request,
            "error",
            detail=code.lower(),
            error=ErrorInfo(code=code, message=_clip(message), retryable=retryable),
            warnings=warnings,
            started_at=started_at,
        )
        return self._write_state(analysis_dir, state)

    def _model_info(self) -> ModelInfo:
        model_name = getattr(self.analyzer, "model_name", None) or self.settings.llm_model or "mock"
        llm_host = getattr(self.analyzer, "llm_host", None)
        if not llm_host:
            llm_host = urlparse(self.settings.llm_base_url).netloc or self.settings.llm_base_url
        return ModelInfo(model=model_name, prompt_version=PROMPT_VERSION, llm_host=llm_host)

    def _ensure_complete_summary(
        self,
        draft: Any,
        evidence: dict[str, Any],
        warnings: list[str],
        usage: dict[str, Any],
    ) -> Any:
        """Validate executive_summary; regenerate or use a deterministic fallback if truncated."""
        ok, reason = inspect_summary(draft.executive_summary)
        if ok:
            return draft
        log.warning("Executive summary invalid (%s); attempting repair", reason)
        warnings.append(f"Executive summary incomplete ({reason}); regenerating")
        generator = getattr(self.analyzer, "generate_executive_summary", None)
        if callable(generator):
            try:
                text, summary_usage = generator(draft, evidence)
                cleaned = str(text or "").strip()
                ok_regenerated, reason_regenerated = inspect_summary(cleaned)
                if ok_regenerated:
                    if isinstance(summary_usage, dict) and summary_usage:
                        usage["summary_usage"] = summary_usage
                    return draft.model_copy(update={"executive_summary": cleaned})
                warnings.append(
                    f"Regenerated executive summary still invalid ({reason_regenerated}); using deterministic fallback"
                )
            except (LLMError, RuntimeError, TypeError, ValueError) as exc:
                log.warning("Executive summary regeneration failed: %s", exc.__class__.__name__)
                warnings.append(f"Executive summary regeneration failed ({exc.__class__.__name__}); using deterministic fallback")
        else:
            warnings.append("Executive summary regeneration unavailable; using deterministic fallback")
        return draft.model_copy(update={"executive_summary": fallback_summary(draft)})

    def _ensure_behavior_summary(
        self,
        draft: Any,
        evidence: dict[str, Any],
        warnings: list[str],
        usage: dict[str, Any],
    ) -> str:
        """Validate LLM-written behavior_summary; regenerate or deterministic fallback if broken."""
        ok, reason = inspect_summary(draft.behavior_summary)
        if ok:
            return str(draft.behavior_summary).strip()
        log.warning("Behavior summary invalid (%s); attempting repair", reason)
        warnings.append(f"Behavior summary incomplete ({reason}); regenerating")
        generator = getattr(self.analyzer, "generate_behavior_summary", None)
        if callable(generator):
            try:
                text, summary_usage = generator(draft, evidence)
                cleaned = str(text or "").strip()
                ok_regenerated, reason_regenerated = inspect_summary(cleaned)
                if ok_regenerated:
                    if isinstance(summary_usage, dict) and summary_usage:
                        usage["behavior_summary_usage"] = summary_usage
                    return cleaned
                warnings.append(
                    f"Regenerated behavior summary still invalid ({reason_regenerated}); using deterministic fallback"
                )
            except (LLMError, RuntimeError, TypeError, ValueError) as exc:
                log.warning("Behavior summary regeneration failed: %s", exc.__class__.__name__)
                warnings.append(f"Behavior summary regeneration failed ({exc.__class__.__name__}); using deterministic fallback")
        else:
            warnings.append("Behavior summary regeneration unavailable; using deterministic fallback")
        return fallback_behavior_summary(draft)

    def _build_result(
        self,
        *,
        request: RequestFile,
        evidence: dict[str, Any],
        tlp: str,
        report_sha256: str,
        draft: Any,
        behavior_summary: str,
        usage: dict[str, Any],
        verifier_result: Any,
        rea_info: ReaInfo,
        warnings: list[str],
    ) -> AnalysisResult:
        return AnalysisResult(
            task_id=request.task_id,
            request_nonce=request.nonce,
            mode=request.mode,
            generated_at=now_utc_iso(),
            model=self._model_info(),
            input=InputInfo(
                evidence_sha256=evidence["evidence_sha256"],
                token_estimate=evidence["token_estimate"],
                redaction_profile=evidence["redaction_profile"],
                tlp=tlp,
                report_sha256=report_sha256,
            ),
            verdict=VerdictInfo(**draft.verdict.model_dump()),
            executive_summary=draft.executive_summary,
            behavior_summary=behavior_summary,
            conclusion=build_conclusion(draft),
            behavior_chain=[BehaviorStep(**step.model_dump()) for step in draft.behavior_chain],
            findings=[Finding(**finding.model_dump()) for finding in draft.findings],
            iocs=[IOC(**ioc.model_dump()) for ioc in draft.iocs],
            mitre_attck=[MitreTechnique(**tech.model_dump()) for tech in draft.mitre_attck],
            malware_family=MalwareFamily(**draft.malware_family.model_dump()),
            config_extraction=ConfigExtraction(**draft.config_extraction.model_dump()),
            detection_notes=[DetectionNote(**note.model_dump()) for note in draft.detection_notes],
            gaps_and_limitations=list(draft.gaps_and_limitations),
            analyst_verification_checklist=list(draft.analyst_verification_checklist),
            rea=rea_info,
            meta=MetaInfo(
                ai_draft=True,
                human_verified=False,
                prompt_version=PROMPT_VERSION,
                injection_flags=list(evidence.get("injection_flags", [])),
                unsupported_claims=list(verifier_result.unsupported_claims),
                unverified_iocs=list(verifier_result.unverified_iocs),
                tokens=usage,
                warnings=warnings,
            ),
        )

    def process_analysis_dir(self, analysis_dir: Path) -> StateFile | None:
        try:
            request = storage.read_request(analysis_dir)
        except storage.StorageError as exc:
            log.warning("invalid request in %s: %s", analysis_dir, exc)
            return None
        if request is None:
            return None

        try:
            existing = storage.read_state(analysis_dir)
        except storage.StorageError:
            existing = None

        if existing is not None and existing.request_nonce == request.nonce:
            if existing.state in TerminalStates:
                return existing
            if existing.state == "awaiting_rea_approval":
                return self._handle_awaiting_rea(analysis_dir, request, existing)
            if existing.state in REA_RUNTIME_STATES:
                # Approval is consumed before REA runs; never silently re-run REA after a crash.
                return self._fail(
                    analysis_dir,
                    request,
                    "WORKER_RESTARTED_REA_PHASE",
                    "Worker restarted during the REA phase; approval was consumed. Start a new analysis request.",
                    retryable=True,
                    warnings=list(existing.warnings),
                    started_at=existing.stage_started_at,
                )
        return self._run_job(analysis_dir, request)

    def _run_job(self, analysis_dir: Path, request: RequestFile) -> StateFile:
        started_at = now_utc_iso()
        self._write_state(analysis_dir, self._state(request, "queued", detail="request_received", started_at=started_at))

        try:
            loaded = load_report(analysis_dir)
        except ReportError as exc:
            return self._fail(analysis_dir, request, "REPORT_ERROR", str(exc), started_at=started_at)

        tlp = _extract_tlp(loaded.report)
        if not external_llm_allowed(tlp):
            state = self._state(
                request,
                "blocked",
                detail="tlp_red_external_blocked",
                error=ErrorInfo(
                    code="TLP_RED_EXTERNAL_BLOCKED",
                    message="TLP:RED tasks are not sent to an external LLM (D-004).",
                    retryable=False,
                ),
                started_at=started_at,
            )
            return self._write_state(analysis_dir, state)

        self._write_state(analysis_dir, self._state(request, "running_pass1", detail="building_evidence", started_at=started_at))

        try:
            evidence = build_evidence_pack(
                loaded.report,
                request.task_id,
                loaded.report_sha256,
                redaction_profile=self.settings.ai_redaction_profile,
                max_tokens=self.settings.ai_max_evidence_tokens,
            )
        except Exception as exc:
            log.exception("evidence build failed for task %s", request.task_id)
            return self._fail(analysis_dir, request, "EVIDENCE_ERROR", f"{exc.__class__.__name__}: {exc}", started_at=started_at)

        try:
            llm_result = self.analyzer.analyze_pass1(evidence, request.mode)
        except LLMError as exc:
            return self._fail(analysis_dir, request, exc.code, str(exc), retryable=exc.retryable, started_at=started_at)
        except Exception as exc:
            log.exception("LLM call failed for task %s", request.task_id)
            return self._fail(analysis_dir, request, "LLM_ERROR", f"{exc.__class__.__name__}: {exc}", started_at=started_at)

        draft = llm_result.draft
        usage = dict(getattr(llm_result, "usage", {}) or {})
        warnings: list[str] = []
        if getattr(llm_result, "finish_reason", None) == "length":
            warnings.append("LLM output reached max_tokens (finish_reason=length); executive summary validated/repaired")
        draft = self._ensure_complete_summary(draft, evidence, warnings, usage)
        behavior_summary = self._ensure_behavior_summary(draft, evidence, warnings, usage)
        verifier_result = verify_draft(draft, evidence)
        warnings.extend(verifier_result.warnings)

        rea_info = ReaInfo(status="not_needed")
        next_state = "done"
        state_detail = "pass1_done"
        if draft.rea_request.needed:
            try:
                target = resolve_target(
                    analysis_dir=analysis_dir,
                    request=draft.rea_request,
                    evidence=evidence,
                    loaded_report=loaded.report,
                    settings=self.settings,
                )
                proposal = build_proposal(
                    target=target,
                    questions=draft.rea_request.questions,
                    rationale=draft.rea_request.rationale,
                    settings=self.settings,
                )
                rea_info = ReaInfo(status="awaiting_approval", proposal=proposal)
                next_state = "awaiting_rea_approval"
                state_detail = "pass1_done_rea_proposed"
            except TargetResolutionError as exc:
                rea_info = ReaInfo(status="error", error=str(exc))
                warnings.append(f"REA proposal skipped: {exc}")
                state_detail = "pass1_done_rea_target_error"
        elif draft.rea_request.questions:
            warnings.append("REA request contained questions but needed=false; ignored")

        result = self._build_result(
            request=request,
            evidence=evidence,
            tlp=tlp,
            report_sha256=loaded.report_sha256,
            draft=draft,
            behavior_summary=behavior_summary,
            usage=usage,
            verifier_result=verifier_result,
            rea_info=rea_info,
            warnings=warnings,
        )
        storage.write_analysis(analysis_dir, result)
        state = self._state(
            request,
            next_state,
            detail=state_detail,
            warnings=warnings,
            started_at=started_at,
        )
        return self._write_state(analysis_dir, state)

    # --- M3: REA approval handling & execution ---

    def _consumed_approval_hash(self, analysis_dir: Path) -> str | None:
        path = storage.ai_dir(analysis_dir) / "approval.consumed.json"
        try:
            data = storage.read_json(path)
            if isinstance(data, dict) and isinstance(data.get("proposal_hash"), str):
                return data["proposal_hash"]
        except (storage.StorageError, OSError):
            return None
        return None

    def _consume_approval(self, analysis_dir: Path) -> None:
        src = storage.approval_path(analysis_dir)
        dst = storage.ai_dir(analysis_dir) / "approval.consumed.json"
        os.replace(src, dst)

    def _approval_expired(self, state: StateFile) -> bool:
        ttl = self.settings.ai_approval_ttl_seconds
        if ttl <= 0:
            return False
        updated = _parse_iso(state.updated_at)
        if updated is None:
            return False
        return (datetime.now(UTC) - updated).total_seconds() > ttl

    def _handle_awaiting_rea(self, analysis_dir: Path, request: RequestFile, state: StateFile) -> StateFile:
        warnings = list(state.warnings)
        try:
            analysis = storage.read_analysis(analysis_dir)
        except storage.StorageError as exc:
            return self._fail(analysis_dir, request, "ANALYSIS_RESULT_INVALID", str(exc), started_at=state.stage_started_at)
        if analysis is None:
            return self._fail(analysis_dir, request, "ANALYSIS_RESULT_MISSING", "analysis.json not found for pending REA proposal", started_at=state.stage_started_at)
        proposal = analysis.rea.proposal
        if proposal is None:
            return self._fail(analysis_dir, request, "REA_PROPOSAL_MISSING", "proposal missing in analysis.json", started_at=state.stage_started_at)
        current_hash = proposal_hash_of(proposal)

        try:
            reject = storage.read_rea_reject(analysis_dir)
        except storage.StorageError as exc:
            reject = None
            warnings.append(f"Ignored invalid rea_reject.json: {exc}")
        if reject is not None:
            if reject.task_id == request.task_id and reject.request_nonce == request.nonce and reject.proposal_hash == current_hash:
                warnings.append(f"REA proposal rejected by {reject.rejected_by}")
                updated_rea = analysis.rea.model_copy(update={"status": "rejected", "error": None})
                updated = analysis.model_copy(
                    update={"rea": updated_rea, "meta": analysis.meta.model_copy(update={"warnings": warnings})}
                )
                storage.write_analysis(analysis_dir, updated)
                new_state = self._state(request, "done", detail="rea_rejected", warnings=warnings, started_at=state.stage_started_at)
                return self._write_state(analysis_dir, new_state)
            warnings.append("Ignored stale/invalid rea_reject.json (task, nonce or proposal hash mismatch)")

        try:
            approval = storage.read_approval(analysis_dir)
        except storage.StorageError as exc:
            approval = None
            warnings.append(f"Ignored invalid approval.json: {exc}")
        if approval is not None:
            ok, reason = verify_approval(
                approval,
                proposal,
                task_id=request.task_id,
                request_nonce=request.nonce,
                consumed_proposal_hash=self._consumed_approval_hash(analysis_dir),
            )
            if not ok:
                warnings.append(f"Approval rejected: {reason}")
                updated_state = state.model_copy(update={"warnings": warnings, "updated_at": now_utc_iso()})
                return self._write_state(analysis_dir, updated_state)
            try:
                self._consume_approval(analysis_dir)
            except OSError as exc:
                return self._fail(analysis_dir, request, "APPROVAL_CONSUME_FAILED", f"failed to consume approval: {exc}", started_at=state.stage_started_at)
            return self._run_rea_flow(analysis_dir, request, state, analysis, approval)

        if self._approval_expired(state):
            warnings.append("REA approval window expired; pass 1 result kept without REA")
            updated_rea = analysis.rea.model_copy(update={"status": "not_approved", "error": None})
            updated = analysis.model_copy(
                update={"rea": updated_rea, "meta": analysis.meta.model_copy(update={"warnings": warnings})}
            )
            storage.write_analysis(analysis_dir, updated)
            new_state = self._state(request, "done", detail="rea_approval_expired", warnings=warnings, started_at=state.stage_started_at)
            return self._write_state(analysis_dir, new_state)

        if warnings != state.warnings:
            updated_state = state.model_copy(update={"warnings": warnings, "updated_at": now_utc_iso()})
            return self._write_state(analysis_dir, updated_state)
        return state

    def _rea_degraded(
        self,
        analysis_dir: Path,
        request: RequestFile,
        state: StateFile,
        analysis: AnalysisResult,
        approval: ApprovalFile,
        *,
        status: str,
        message: str,
        warnings: list[str],
    ) -> StateFile:
        warnings = list(warnings)
        warnings.append(f"REA analysis degraded ({status}): {message}")
        updated_rea = analysis.rea.model_copy(
            update={
                "status": status,
                "error": _clip(message),
                "approval": ReaApprovalSummary(approved_by=approval.approved_by, approved_at=approval.approved_at),
            }
        )
        updated = analysis.model_copy(
            update={"rea": updated_rea, "meta": analysis.meta.model_copy(update={"warnings": warnings})}
        )
        storage.write_analysis(analysis_dir, updated)
        new_state = self._state(
            request,
            "done",
            detail="rea_failed_kept_pass1",
            warnings=warnings,
            started_at=state.stage_started_at,
        )
        return self._write_state(analysis_dir, new_state)

    def _mark_rea_error(
        self,
        analysis_dir: Path,
        analysis: AnalysisResult,
        approval: ApprovalFile,
        message: str,
        warnings: list[str],
    ) -> None:
        updated_rea = analysis.rea.model_copy(
            update={
                "status": "error",
                "error": _clip(message),
                "approval": ReaApprovalSummary(approved_by=approval.approved_by, approved_at=approval.approved_at),
            }
        )
        updated = analysis.model_copy(
            update={"rea": updated_rea, "meta": analysis.meta.model_copy(update={"warnings": list(warnings)})}
        )
        storage.write_analysis(analysis_dir, updated)

    def _run_rea_flow(
        self,
        analysis_dir: Path,
        request: RequestFile,
        state: StateFile,
        analysis: AnalysisResult,
        approval: ApprovalFile,
    ) -> StateFile:
        warnings = list(state.warnings)
        proposal = analysis.rea.proposal
        if proposal is None:
            return self._fail(analysis_dir, request, "REA_PROPOSAL_MISSING", "proposal missing before REA execution", started_at=state.stage_started_at)

        self._write_state(analysis_dir, self._state(request, "rea_approved", detail="approval_verified", warnings=warnings, started_at=state.stage_started_at))
        self._write_state(analysis_dir, self._state(request, "running_rea", detail="rea_executing", warnings=warnings, started_at=state.stage_started_at))

        try:
            rea_result = execute_rea_plan(
                analysis_dir=analysis_dir,
                task_id=request.task_id,
                target=proposal.target,
                proposal=proposal,
                settings=self.settings,
                client=self.rea_client,
            )
        except ReaExecutionError as exc:
            status = "unavailable" if exc.code == "REA_TIMEOUT" else "error"
            return self._rea_degraded(analysis_dir, request, state, analysis, approval, status=status, message=str(exc), warnings=warnings)
        except ReaMcpError as exc:
            status = "unavailable" if exc.code in {"REA_UNAVAILABLE", "REA_MCP_DEPENDENCY_MISSING"} else "error"
            return self._rea_degraded(analysis_dir, request, state, analysis, approval, status=status, message=str(exc), warnings=warnings)
        except Exception as exc:
            log.exception("REA execution failed for task %s", request.task_id)
            return self._rea_degraded(
                analysis_dir,
                request,
                state,
                analysis,
                approval,
                status="error",
                message=f"{exc.__class__.__name__}: {exc}",
                warnings=warnings,
            )

        warnings.extend(str(item) for item in (rea_result.get("warnings") or []) if item)
        self._write_state(analysis_dir, self._state(request, "running_pass2", detail="synthesizing_rea", warnings=warnings, started_at=state.stage_started_at))

        try:
            loaded = load_report(analysis_dir)
            evidence = build_evidence_pack(
                loaded.report,
                request.task_id,
                loaded.report_sha256,
                redaction_profile=self.settings.ai_redaction_profile,
                max_tokens=self.settings.ai_max_evidence_tokens,
            )
        except Exception as exc:
            log.exception("failed to rebuild evidence for pass 2 (task %s)", request.task_id)
            return self._fail(
                analysis_dir,
                request,
                "EVIDENCE_ERROR",
                f"{exc.__class__.__name__}: {exc}",
                warnings=warnings,
                started_at=state.stage_started_at,
            )

        combined_evidence = dict(evidence)
        combined_evidence["rea"] = rea_result

        try:
            llm_result = self.analyzer.analyze_pass2(evidence, rea_result, request.mode)
        except LLMError as exc:
            self._mark_rea_error(analysis_dir, analysis, approval, f"pass 2 LLM failed: {exc}", warnings)
            return self._fail(analysis_dir, request, exc.code, str(exc), retryable=exc.retryable, warnings=warnings, started_at=state.stage_started_at)
        except Exception as exc:
            log.exception("LLM pass 2 failed for task %s", request.task_id)
            self._mark_rea_error(analysis_dir, analysis, approval, f"pass 2 LLM failed: {exc}", warnings)
            return self._fail(
                analysis_dir,
                request,
                "LLM_ERROR",
                f"{exc.__class__.__name__}: {exc}",
                warnings=warnings,
                started_at=state.stage_started_at,
            )

        draft = llm_result.draft
        usage = dict(getattr(llm_result, "usage", {}) or {})
        if getattr(llm_result, "finish_reason", None) == "length":
            warnings.append("Pass 2 LLM output reached max_tokens (finish_reason=length); executive summary validated/repaired")
        draft = self._ensure_complete_summary(draft, evidence, warnings, usage)
        behavior_summary = self._ensure_behavior_summary(draft, evidence, warnings, usage)
        verifier_result = verify_draft(draft, combined_evidence)
        warnings = list(warnings) + list(verifier_result.warnings)
        if draft.rea_request.needed:
            warnings.append("Pass 2 requested REA again; ignored because REA already ran")

        tool_calls = [
            ReaToolCall(
                tool=str(call.get("tool") or ""),
                args_summary=str(call.get("args_summary") or ""),
                duration_ms=int(call.get("duration_ms") or 0),
                result_summary=str(call.get("result_summary") or ""),
                evidence_refs=list(call.get("evidence_refs") or []),
            )
            for call in rea_result.get("tool_calls", [])
        ]
        rea_info = ReaInfo(
            status="done",
            proposal=proposal,
            approval=ReaApprovalSummary(approved_by=approval.approved_by, approved_at=approval.approved_at),
            tool_calls=tool_calls,
            findings=list(rea_result.get("findings") or []),
            provenance=rea_result.get("provenance") if isinstance(rea_result.get("provenance"), dict) else None,
        )
        result = self._build_result(
            request=request,
            evidence=evidence,
            tlp=_extract_tlp(loaded.report),
            report_sha256=loaded.report_sha256,
            draft=draft,
            behavior_summary=behavior_summary,
            usage=usage,
            verifier_result=verifier_result,
            rea_info=rea_info,
            warnings=warnings,
        )
        storage.write_analysis(analysis_dir, result)
        new_state = self._state(
            request,
            "done",
            detail="rea_done",
            warnings=warnings,
            started_at=state.stage_started_at,
        )
        return self._write_state(analysis_dir, new_state)

    def scan_once(self, analyses_root: Path | None = None) -> list[StateFile]:
        root = analyses_root or self.settings.analyses_root
        if not root.is_dir():
            return []
        results: list[StateFile] = []
        for request_file in sorted(root.glob("*/ai/request.json")):
            analysis_dir = request_file.parent.parent
            try:
                state = self.process_analysis_dir(analysis_dir)
                if state is not None:
                    results.append(state)
            except Exception:
                log.exception("Unhandled error processing %s", analysis_dir)
        return results

    def run_forever(self, poll_seconds: float | None = None) -> None:
        interval = poll_seconds if poll_seconds is not None else self.settings.ai_worker_poll_seconds
        log.info("cape-ai worker started (poll=%ss, auto-analysis=disabled)", interval)
        while True:
            self.scan_once()
            time.sleep(interval)
