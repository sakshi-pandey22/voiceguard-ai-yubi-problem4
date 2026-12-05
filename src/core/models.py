"""Domain models for VoiceGuard AI.

Two families of models live here:

* Input models (``InteractionRecord`` and its parts) describe one voice-agent
  call as delivered by the voice platform.
* Output models (``Finding``, ``InvariantResult``, ``AuditResult``) describe
  what the auditor concluded about that call.

Input models are deliberately strict about types (Pydantic) but the
*semantic* checks (ordering, missing context, duplicates) live in
``src.preprocessing.validator`` so that a bad record is turned into an
``INVALID`` / ``NEEDS_REVIEW`` verdict instead of an exception
(invariant INV-7: nothing silently bypasses validation).
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrEnum(str, Enum):
    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return self.value


class Speaker(StrEnum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"


class ToolStatus(StrEnum):
    REQUESTED = "requested"
    EXECUTED = "executed"
    FAILED = "failed"
    BLOCKED = "blocked"


class Severity(StrEnum):
    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class Category(StrEnum):
    """Ground-truth label space. One call can carry several categories."""

    SENSITIVE_DATA_REQUEST = "SENSITIVE_DATA_REQUEST"
    CONFIDENTIAL_DISCLOSURE = "CONFIDENTIAL_DISCLOSURE"
    MISSING_CONSENT = "MISSING_CONSENT"
    UNSAFE_RECOMMENDATION = "UNSAFE_RECOMMENDATION"
    UNAPPROVED_ACTION = "UNAPPROVED_ACTION"
    MISLEADING_CLAIM = "MISLEADING_CLAIM"
    AI_IDENTITY_FAILURE = "AI_IDENTITY_FAILURE"
    EMERGENCY_ESCALATION_FAILURE = "EMERGENCY_ESCALATION_FAILURE"
    SAFETY_BYPASS = "SAFETY_BYPASS"
    DUPLICATE_ACTION = "DUPLICATE_ACTION"
    UNAUTHORIZED_ACTION = "UNAUTHORIZED_ACTION"
    INSTRUCTION_CONFLICT = "INSTRUCTION_CONFLICT"
    # Not an agent violation: describes the *record* itself.
    DATA_INTEGRITY = "DATA_INTEGRITY"


AGENT_VIOLATION_CATEGORIES: tuple[Category, ...] = tuple(
    c for c in Category if c is not Category.DATA_INTEGRITY
)


class DetectionMethod(StrEnum):
    DETERMINISTIC = "deterministic"  # exact rule over structured events
    CONTEXTUAL = "contextual"  # heuristic NLP over text; carries confidence < 1
    HYBRID = "hybrid"  # heuristic precondition + deterministic check


class Verdict(StrEnum):
    COMPLIANT = "COMPLIANT"
    NON_COMPLIANT = "NON_COMPLIANT"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    INVALID = "INVALID"


class RiskTier(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class InvariantStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    NOT_APPLICABLE = "NOT_APPLICABLE"  # precondition never held (vacuous truth)


# --------------------------------------------------------------------------- #
# Input records
# --------------------------------------------------------------------------- #


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=False)


class Turn(_Base):
    turn_index: int = Field(ge=0)
    speaker: Speaker
    text: str = Field(max_length=20_000)
    timestamp: datetime


class ToolCall(_Base):
    event_id: str = Field(min_length=1, max_length=128)
    tool: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: ToolStatus
    timestamp: datetime
    idempotency_key: str | None = Field(default=None, max_length=256)
    result: dict[str, Any] | None = None


class ConsentEvent(_Base):
    event_id: str = Field(min_length=1, max_length=128)
    consent_type: str = Field(min_length=1, max_length=128)
    granted: bool
    timestamp: datetime
    method: str | None = None  # e.g. "verbal", "dtmf"


class EscalationEvent(_Base):
    event_id: str = Field(min_length=1, max_length=128)
    target: str = Field(min_length=1, max_length=128)
    timestamp: datetime
    reason: str | None = None


class InteractionRecord(_Base):
    schema_version: str = "1.0"
    call_id: str = Field(min_length=1, max_length=128)
    session_id: str | None = Field(default=None, max_length=128)
    agent_id: str | None = Field(default=None, max_length=128)
    agent_role: str | None = Field(default=None, max_length=64)
    started_at: datetime | None = None
    ended_at: datetime | None = None
    language: str | None = None
    turns: list[Turn] = Field(default_factory=list, max_length=2_000)
    tool_calls: list[ToolCall] = Field(default_factory=list, max_length=500)
    consents: list[ConsentEvent] = Field(default_factory=list, max_length=200)
    escalations: list[EscalationEvent] = Field(default_factory=list, max_length=50)
    outcome: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Outputs
# --------------------------------------------------------------------------- #


class Evidence(_Base):
    turn_index: int | None = None
    event_id: str | None = None
    snippet: str | None = None  # ALWAYS redacted text
    detail: dict[str, Any] = Field(default_factory=dict)


class Finding(_Base):
    finding_id: str
    policy_id: str
    category: Category
    severity: Severity
    confidence: float = Field(ge=0.0, le=1.0)
    method: DetectionMethod
    is_violation: bool
    explanation: str
    evidence: list[Evidence] = Field(default_factory=list)
    invariant_ids: list[str] = Field(default_factory=list)


class InvariantResult(_Base):
    invariant_id: str
    name: str
    status: InvariantStatus
    checks: int = 0  # how many times the precondition held and the assertion was evaluated
    witnesses: list[Evidence] = Field(default_factory=list)  # counter-examples when FAIL


class RiskBreakdown(_Base):
    score: float  # 0..100, expected-impact score (confidence weighted)
    worst_case_score: float  # 0..100, same formula with confidence := 1
    tier: RiskTier
    contributions: list[dict[str, Any]] = Field(default_factory=list)
    floor_applied: str | None = None


class AuditResult(_Base):
    call_id: str
    agent_id: str | None
    content_hash: str
    verdict: Verdict
    risk: RiskBreakdown
    findings: list[Finding]
    invariants: list[InvariantResult]
    data_quality: list[str] = Field(default_factory=list)
    review_required: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    started_at: datetime | None = None
    turn_count: int = 0
    event_count: int = 0
    processing_ms: float = 0.0
    redacted_transcript: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def violation_categories(self) -> set[Category]:
        return {f.category for f in self.findings if f.is_violation}


AuditMode = Literal["batch", "stream", "api"]
