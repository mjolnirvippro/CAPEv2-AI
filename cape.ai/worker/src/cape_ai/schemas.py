"""Pydantic schemas for the WebUI <-> worker file contract and LLM drafts.

See ../docs/WORKER_CONTRACT.md. Every persisted file has schema_version=1.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

SCHEMA_VERSION = 1

RequestMode = Literal["ai_only", "ai_rea"]
StateName = Literal[
    "queued",
    "running_pass1",
    "awaiting_rea_approval",
    "rea_approved",
    "running_rea",
    "running_pass2",
    "done",
    "blocked",
    "error",
]
TerminalStates = {"done", "error", "blocked"}
ActiveStates = {"queued", "running_pass1", "rea_approved", "running_rea", "running_pass2"}

VerdictLabel = Literal["malicious", "suspicious", "benign", "inconclusive"]
Severity = Literal["critical", "high", "medium", "low", "info", "unknown"]
ReaStatus = Literal[
    "not_requested",
    "not_needed",
    "proposed",
    "awaiting_approval",
    "rejected",
    "not_approved",
    "approved",
    "running",
    "done",
    "error",
    "unavailable",
]


class ErrorInfo(BaseModel):
    code: str
    message: str
    retryable: bool = False


class RequestFile(BaseModel):
    schema_version: int = SCHEMA_VERSION
    task_id: int
    mode: RequestMode
    nonce: str
    requested_by: str
    requested_at: str


class ApprovalFile(BaseModel):
    schema_version: int = SCHEMA_VERSION
    task_id: int
    request_nonce: str
    proposal_hash: str
    approved_by: str
    approved_at: str
    note: str | None = None


class ReaRejectFile(BaseModel):
    schema_version: int = SCHEMA_VERSION
    task_id: int
    request_nonce: str
    proposal_hash: str
    rejected_by: str
    rejected_at: str


class StateFile(BaseModel):
    schema_version: int = SCHEMA_VERSION
    task_id: int
    request_nonce: str
    mode: RequestMode
    state: StateName
    state_detail: str | None = None
    stage_started_at: str | None = None
    updated_at: str
    error: ErrorInfo | None = None
    warnings: list[str] = Field(default_factory=list)
    rea_tool_calls_used: int = 0
    rea_tool_calls_limit: int = 3


class ModelInfo(BaseModel):
    model: str
    prompt_version: str
    llm_host: str


class InputInfo(BaseModel):
    evidence_sha256: str
    token_estimate: int
    redaction_profile: str
    tlp: str
    report_sha256: str


class VerdictInfo(BaseModel):
    label: VerdictLabel
    confidence: float = Field(ge=0.0, le=1.0)
    severity: Severity
    rationale: str


class ConclusionInfo(BaseModel):
    """Final analyst-facing conclusion derived from the AI verdict (not a verification)."""

    is_malware: bool | None = None
    malware_label: Literal["YES", "NO", "UNCONFIRMED"] = "UNCONFIRMED"
    verdict: VerdictLabel
    confidence_percent: int = Field(ge=0, le=100)
    severity: Severity
    malware_family: str | None = None
    headline: str
    confidence_note: str = "AI self-assessed confidence (not a statistical guarantee); analyst must verify."


class BehaviorStep(BaseModel):
    step: int
    description: str
    evidence_refs: list[str] = Field(default_factory=list)


class Finding(BaseModel):
    id: str
    category: str = "general"
    claim: str
    evidence_refs: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class IOC(BaseModel):
    type: str
    value: str
    role: Literal["intrinsic", "environmental", "infrastructure", "unknown"] = "unknown"
    source: str = ""
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    evidence_refs: list[str] = Field(default_factory=list)


class MitreTechnique(BaseModel):
    technique_id: str
    name: str
    evidence_refs: list[str] = Field(default_factory=list)


class MalwareFamily(BaseModel):
    name: str | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence_refs: list[str] = Field(default_factory=list)


class ConfigExtraction(BaseModel):
    summary: str = ""
    evidence_refs: list[str] = Field(default_factory=list)


class DetectionNote(BaseModel):
    type: Literal["yara", "sigma", "hunting", "other"]
    content: str
    evidence_refs: list[str] = Field(default_factory=list)


class ReaRequestModel(BaseModel):
    """LLM's request for optional REA deep-dive (validated by orchestrator)."""

    needed: bool = False
    target_kind: Literal["original", "dropped", "cape_payload"] = "original"
    target_evidence_id: str | None = None
    target_sha256: str | None = None
    questions: list[str] = Field(default_factory=list)
    rationale: str = ""


class LLMDraft(BaseModel):
    """Structured output expected from the LLM (pass 1 and pass 2)."""

    verdict: VerdictInfo
    executive_summary: str
    behavior_summary: str = ""
    behavior_chain: list[BehaviorStep] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    iocs: list[IOC] = Field(default_factory=list)
    mitre_attck: list[MitreTechnique] = Field(default_factory=list)
    malware_family: MalwareFamily = Field(default_factory=MalwareFamily)
    config_extraction: ConfigExtraction = Field(default_factory=ConfigExtraction)
    detection_notes: list[DetectionNote] = Field(default_factory=list)
    gaps_and_limitations: list[str] = Field(default_factory=list)
    analyst_verification_checklist: list[str] = Field(default_factory=list)
    rea_request: ReaRequestModel = Field(default_factory=ReaRequestModel)


class ProposalTarget(BaseModel):
    kind: Literal["original", "dropped", "cape_payload"]
    path: str
    sha256: str
    size: int


class ReaProposal(BaseModel):
    proposal_hash: str
    target: ProposalTarget
    questions: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    max_tool_calls: int = 3
    timeout_seconds: int = 600
    rationale: str = ""


class ReaApprovalSummary(BaseModel):
    approved_by: str
    approved_at: str


class ReaToolCall(BaseModel):
    tool: str
    args_summary: str = ""
    duration_ms: int = 0
    result_summary: str = ""
    evidence_refs: list[str] = Field(default_factory=list)


class ReaInfo(BaseModel):
    status: ReaStatus = "not_requested"
    proposal: ReaProposal | None = None
    approval: ReaApprovalSummary | None = None
    tool_calls: list[ReaToolCall] = Field(default_factory=list)
    findings: list[str] = Field(default_factory=list)
    provenance: dict[str, Any] | None = None
    error: str | None = None


class MetaInfo(BaseModel):
    ai_draft: bool = True
    human_verified: bool = False
    prompt_version: str
    injection_flags: list[dict[str, Any]] = Field(default_factory=list)
    unsupported_claims: list[dict[str, Any]] = Field(default_factory=list)
    unverified_iocs: list[dict[str, Any]] = Field(default_factory=list)
    tokens: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class AnalysisResult(BaseModel):
    schema_version: int = SCHEMA_VERSION
    task_id: int
    request_nonce: str
    mode: RequestMode
    status: Literal["done"] = "done"
    generated_at: str
    model: ModelInfo
    input: InputInfo
    verdict: VerdictInfo
    executive_summary: str
    behavior_summary: str = ""
    conclusion: ConclusionInfo | None = None
    behavior_chain: list[BehaviorStep] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    iocs: list[IOC] = Field(default_factory=list)
    mitre_attck: list[MitreTechnique] = Field(default_factory=list)
    malware_family: MalwareFamily = Field(default_factory=MalwareFamily)
    config_extraction: ConfigExtraction = Field(default_factory=ConfigExtraction)
    detection_notes: list[DetectionNote] = Field(default_factory=list)
    gaps_and_limitations: list[str] = Field(default_factory=list)
    analyst_verification_checklist: list[str] = Field(default_factory=list)
    rea: ReaInfo = Field(default_factory=ReaInfo)
    meta: MetaInfo
