"""Wire contracts for the gateway: decisions, approvals, events and results.

Every field is JSON-serialisable so the same object can be echoed over stdio
MCP, streamed to the console, and appended to the audit ledger without a second
representation drifting out of sync.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utcnow() -> datetime:
    return datetime.now(UTC)


class Decision(StrEnum):
    """The three autonomy levels of the gateway policy language."""

    ALLOW_READ = "ALLOW_READ"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"
    HARD_BLOCK = "HARD_BLOCK"


class Action(StrEnum):
    READ = "read"
    WRITE = "write"
    ADMIN = "admin"


class GateName(StrEnum):
    QUALITY = "quality"
    CONFOUNDING = "confounding"
    CERTIFICATION = "certification"
    EXPECTED_ESS = "expected_ess"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    EXECUTING = "executing"
    EXECUTED = "executed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    FAILED = "failed"


class OutcomeStatus(StrEnum):
    EXECUTED = "EXECUTED"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    BLOCKED = "BLOCKED"
    REPLAYED = "REPLAYED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


class ReasonCode(StrEnum):
    ALLOWED = "allowed"
    UNLISTED_TOOL = "unlisted_tool"
    UNLISTED_TABLE = "unlisted_table"
    MISSING_EVIDENCE = "missing_evidence"
    STALE_EVIDENCE = "stale_evidence"
    QUALITY_BELOW_THRESHOLD = "quality_below_threshold"
    CRITICAL_ISSUES = "critical_issues"
    CONFOUNDING_DETECTED = "confounding_detected"
    NOT_CERTIFIABLE = "not_certifiable"
    ESS_BELOW_THRESHOLD = "ess_below_threshold"
    APPROVAL_REQUIRED = "approval_required"
    APPROVAL_EXPIRED = "approval_expired"
    APPROVAL_REJECTED = "approval_rejected"
    ALREADY_EXECUTED = "already_executed"
    TOOL_TIMEOUT = "tool_timeout"
    TOOL_FAILED = "tool_failed"


class GateFacts(BaseModel):
    """Pre-computed gate evidence for one dataset or decision surface.

    ``None`` means "not established", which is not the same as "passed": a gate
    that requires a fact refuses when the fact is missing (fail closed).
    """

    quality_score: float | None = Field(default=None, ge=0.0, le=100.0)
    critical_issues: int | None = Field(default=None, ge=0)
    confounding_detected: bool | None = None
    certification_status: Literal["CERTIFIED", "NOT_CERTIFIABLE", "UNKNOWN"] = "UNKNOWN"
    expected_ess_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    automation_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    error_upper_bound: float | None = Field(default=None, ge=0.0, le=1.0)
    evidence_ids: list[str] = Field(default_factory=list)
    scan_id: str | None = None
    run_id: str | None = None
    source: str = "unknown"
    captured_at: datetime = Field(default_factory=utcnow)

    def merge(self, override: GateFacts) -> GateFacts:
        """Layer a newer fact set over this one; ``None`` never erases a value."""
        base = self.model_dump()
        for key, value in override.model_dump().items():
            if value is None or (key == "evidence_ids" and not value):
                continue
            if key == "certification_status" and value == "UNKNOWN":
                continue
            base[key] = value
        return GateFacts.model_validate(base)


class GateCheck(BaseModel):
    gate: GateName
    passed: bool
    detail: str


class PolicyEvaluation(BaseModel):
    decision: Decision
    reason_code: ReasonCode
    reason: str
    remediation: str = ""
    action: Action
    tool: str
    table: str | None = None
    matched_rule: str
    gates: list[GateCheck] = Field(default_factory=list)
    facts: GateFacts | None = None


class ApprovalRequest(BaseModel):
    approval_id: str
    idempotency_key: str
    tool: str
    action: Action
    table: str | None = None
    arguments_digest: str
    requested_at: datetime
    expires_at: datetime
    status: ApprovalStatus = ApprovalStatus.PENDING
    reason_code: ReasonCode
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)
    policy: PolicyEvaluation | None = None

    def is_expired(self, now: datetime | None = None) -> bool:
        return (now or utcnow()) >= self.expires_at


class GatewayCall(BaseModel):
    """One inbound tool call, normalised before any policy evaluation."""

    request_id: str
    tool: str
    action: Action
    table: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str
    traceparent: str | None = None
    received_at: datetime = Field(default_factory=utcnow)


class GatewayOutcome(BaseModel):
    status: OutcomeStatus
    request_id: str
    decision: Decision
    evaluation: PolicyEvaluation
    tool: str
    approval: ApprovalRequest | None = None
    result: dict[str, Any] | None = None
    latency_ms: float = 0.0
    trace_id: str = ""
    span_id: str = ""
    replayed: bool = False

    model_config = ConfigDict(populate_by_name=True)

    def legacy_tool_payload(self) -> dict[str, Any]:
        """MCP-shaped result: a block is an error, a pause is a successful pause."""
        if self.status is OutcomeStatus.BLOCKED:
            payload = {
                "gateway": self.evaluation.model_dump(mode="json"),
                "request_id": self.request_id,
                "executed": False,
            }
            return {
                "content": [{"type": "text", "text": _json(payload)}],
                "isError": True,
                "_meta": self.meta(),
            }
        if self.status is OutcomeStatus.PENDING_APPROVAL and self.approval is not None:
            payload = {
                "gateway": self.evaluation.model_dump(mode="json"),
                "approval": self.approval.model_dump(mode="json"),
                "request_id": self.request_id,
                "executed": False,
                "message": "Paused for human approval. Poll the approval id; nothing was written.",
            }
            return {
                "content": [{"type": "text", "text": _json(payload)}],
                "isError": False,
                "_meta": self.meta(),
            }
        if self.result is not None:
            enriched = dict(self.result)
            enriched["_meta"] = {**dict(enriched.get("_meta") or {}), **self.meta()}
            return enriched
        payload = {"gateway": self.evaluation.model_dump(mode="json"), "executed": False}
        return {
            "content": [{"type": "text", "text": _json(payload)}],
            "isError": True,
            "_meta": self.meta(),
        }

    def meta(self) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "veristack.request_id": self.request_id,
            "veristack.decision": self.decision.value,
            "veristack.reason_code": self.evaluation.reason_code.value,
        }
        if self.trace_id and self.span_id:
            meta["traceparent"] = f"00-{self.trace_id}-{self.span_id}-01"
        if self.approval is not None:
            meta["veristack.approval_id"] = self.approval.approval_id
        return meta


class LedgerKind(StrEnum):
    POLICY_DECISION = "policy_decision"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_DECIDED = "approval_decided"
    EXECUTION = "execution"
    ERROR = "error"


class PolicyEvent(BaseModel):
    """One ledger row. ``hash`` chains over ``prev_hash`` and the payload."""

    seq: int
    event_id: str
    recorded_at: datetime
    kind: LedgerKind
    request_id: str
    tool: str
    decision: Decision
    payload: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str
    hash: str


def _json(payload: Any) -> str:
    import json

    return json.dumps(payload, ensure_ascii=False, sort_keys=True)
