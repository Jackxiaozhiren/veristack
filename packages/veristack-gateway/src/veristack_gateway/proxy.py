"""The interception proxy: policy -> approval -> exactly-once execution.

Everything an agent can do passes through :meth:`GatewayProxy.call`. The proxy
never executes a write before the policy allows it, never executes the same
idempotency key twice, and appends one ledger row per state transition.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from typing import Any, Protocol, runtime_checkable

from .approvals import ApprovalQueue, EvidenceStore, ExecutionStore
from .engine import PolicyEngine
from .facts import facts_from_tool_result, table_identity
from .ledger import AuditLedger
from .models import (
    Action,
    ApprovalRequest,
    ApprovalStatus,
    Decision,
    GateFacts,
    GatewayOutcome,
    LedgerKind,
    OutcomeStatus,
    PolicyEvaluation,
    ReasonCode,
)
from .policy import PolicyDocument
from .store import GatewayStore
from .telemetry import SpanHandle, Telemetry

_MAX_ARGUMENT_BYTES = 65_536
_EXECUTOR = ThreadPoolExecutor(max_workers=16, thread_name_prefix="veristack-gw")
_LOCK_GUARD = threading.Lock()
_KEY_LOCKS: dict[str, threading.Lock] = {}


class ToolSchemaError(ValueError):
    """Raised when a call cannot be reconciled with the advertised tool schema."""


@runtime_checkable
class ToolBackend(Protocol):
    """Minimal surface the gateway needs from the downstream tool server."""

    def list_tools(self) -> list[dict[str, Any]]: ...

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


@contextmanager
def _key_lock(key: str) -> Iterator[None]:
    with _LOCK_GUARD:
        lock = _KEY_LOCKS.setdefault(key, threading.Lock())
    with lock:
        yield


def canonical_digest(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class GatewayProxy:
    def __init__(
        self,
        *,
        policy: PolicyDocument,
        store: GatewayStore,
        ledger: AuditLedger,
        telemetry: Telemetry,
        backend: ToolBackend,
        workspace: str | None = None,
    ) -> None:
        self.policy = policy
        self.store = store
        self.ledger = ledger
        self.telemetry = telemetry
        self.backend = backend
        self.workspace = workspace
        self.engine = PolicyEngine(policy)
        self.queue = ApprovalQueue(store, policy)
        self.evidence = EvidenceStore(store)
        self.executions = ExecutionStore(store)

    # -- tool surface ----------------------------------------------------

    def list_tools(self) -> list[dict[str, Any]]:
        return self.backend.list_tools()

    def _schema(self, tool: str) -> dict[str, Any] | None:
        for schema in self.backend.list_tools():
            if schema.get("name") == tool:
                return schema
        return None

    def _validate(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        schema = self._schema(tool)
        if schema is None:
            raise ToolSchemaError(f"unknown tool: {tool}")
        cleaned = {key: value for key, value in arguments.items() if key != "_meta"}
        size = len(json.dumps(cleaned, ensure_ascii=False, default=str))
        if size > _MAX_ARGUMENT_BYTES:
            raise ToolSchemaError(f"arguments exceed {_MAX_ARGUMENT_BYTES} bytes ({size})")
        input_schema = schema.get("inputSchema") or {}
        required = input_schema.get("required") or []
        missing = [key for key in required if key not in cleaned]
        if missing:
            raise ToolSchemaError(f"{tool} is missing required arguments: {sorted(missing)}")
        return cleaned

    def _table_of(self, arguments: dict[str, Any]) -> str | None:
        return table_identity(arguments)

    # -- ingress ---------------------------------------------------------

    def call(
        self,
        tool: str,
        arguments: dict[str, Any],
        *,
        traceparent: str | None = None,
        idempotency_key: str | None = None,
    ) -> GatewayOutcome:
        request_id = f"req-{uuid.uuid4().hex[:20]}"
        started = time.perf_counter()
        meta = arguments.get("_meta") if isinstance(arguments.get("_meta"), dict) else {}
        explicit_key = idempotency_key or (meta.get("idempotency_key") if meta else None)
        with self.telemetry.span(
            "gateway.tools/call",
            traceparent=traceparent,
            attributes={
                "veristack.stage": "ingress",
                "gen_ai.tool.name": tool,
                "veristack.request_id": request_id,
            },
        ) as span:
            try:
                cleaned = self._validate(tool, arguments)
            except ToolSchemaError as exc:
                return self._schema_error(tool, str(exc), request_id, span, started)
            table = self._table_of(cleaned)
            rule, _label = self.policy.resolve(tool, table)
            digest = canonical_digest({"tool": tool, "table": table, "arguments": cleaned})
            key = f"client:{explicit_key}" if explicit_key else f"auto:{digest}"
            facts = self.evidence.get_for_arguments(cleaned)
            with self.telemetry.span(
                "gateway.policy.evaluate",
                traceparent=span.traceparent,
                attributes={"veristack.stage": "policy", "gen_ai.tool.name": tool},
            ) as policy_span:
                evaluation = self.engine.evaluate(
                    tool=tool, action=rule.action, table=table, facts=facts
                )
                policy_span.set(
                    **{
                        "veristack.policy.decision": evaluation.decision.value,
                        "veristack.policy.reason_code": evaluation.reason_code.value,
                        "veristack.ess": facts.expected_ess_pct if facts else None,
                        "veristack.upper_bound": facts.error_upper_bound if facts else None,
                        "veristack.evidence_ids": (
                            ",".join(facts.evidence_ids) if facts else ""
                        ),
                    }
                )
            self.ledger.append(
                kind=LedgerKind.POLICY_DECISION,
                request_id=request_id,
                tool=tool,
                decision=evaluation.decision,
                payload={
                    "table": table,
                    "idempotency_key": key,
                    "reason_code": evaluation.reason_code.value,
                    "matched_rule": evaluation.matched_rule,
                    "gates": [gate.model_dump(mode="json") for gate in evaluation.gates],
                    "evidence": facts.model_dump(mode="json") if facts else None,
                    "arguments_digest": digest,
                    "arguments_preview": _preview(cleaned),
                },
            )
            span.set(
                **{
                    "veristack.policy.decision": evaluation.decision.value,
                    "veristack.policy.reason_code": evaluation.reason_code.value,
                    "veristack.ess": facts.expected_ess_pct if facts else None,
                    "veristack.upper_bound": facts.error_upper_bound if facts else None,
                }
            )

            if evaluation.decision is Decision.HARD_BLOCK:
                return self._outcome(
                    OutcomeStatus.BLOCKED, request_id, evaluation, span, started, tool=tool
                )
            if evaluation.decision is Decision.REQUIRE_APPROVAL:
                return self._request_approval(
                    request_id=request_id,
                    tool=tool,
                    table=table,
                    arguments=cleaned,
                    digest=digest,
                    key=key,
                    evaluation=evaluation,
                    span=span,
                    started=started,
                )
            return self._execute(
                request_id=request_id,
                tool=tool,
                arguments=cleaned,
                key=key,
                evaluation=evaluation,
                span=span,
                started=started,
                approval_id=None,
            )

    def _schema_error(
        self, tool: str, message: str, request_id: str, span: SpanHandle, started: float
    ) -> GatewayOutcome:
        evaluation = PolicyEvaluation(
            decision=Decision.HARD_BLOCK,
            reason_code=ReasonCode.UNLISTED_TOOL if "unknown tool" in message else ReasonCode.TOOL_FAILED,
            reason=message,
            remediation="Call tools/list and pass exactly the required arguments.",
            action=Action.READ,
            tool=tool,
            table=None,
            matched_rule="backend",
        )
        self.ledger.append(
            kind=LedgerKind.ERROR,
            request_id=request_id,
            tool=tool,
            decision=Decision.HARD_BLOCK,
            payload={"error": message},
        )
        span.record_error(message)
        return self._outcome(OutcomeStatus.BLOCKED, request_id, evaluation, span, started, tool=tool)

    # -- approvals -------------------------------------------------------

    def _request_approval(
        self,
        *,
        request_id: str,
        tool: str,
        table: str | None,
        arguments: dict[str, Any],
        digest: str,
        key: str,
        evaluation: PolicyEvaluation,
        span: SpanHandle,
        started: float,
    ) -> GatewayOutcome:
        cached = self.executions.get(key)
        if cached is not None and cached["status"] == "completed" and cached["result"]:
            return self._outcome(
                OutcomeStatus.REPLAYED,
                request_id,
                evaluation,
                span,
                started,
                tool=tool,
                result=cached["result"],
                replayed=True,
            )
        existing = self.queue.get_by_key(key)
        approval, created = self.queue.request(
            idempotency_key=key,
            tool=tool,
            action=evaluation.action,
            table=table,
            arguments=arguments,
            arguments_digest=digest,
            evaluation=evaluation,
        )
        if created:
            self.ledger.append(
                kind=LedgerKind.APPROVAL_REQUESTED,
                request_id=request_id,
                tool=tool,
                decision=Decision.REQUIRE_APPROVAL,
                payload={
                    "approval_id": approval.approval_id,
                    "table": table,
                    "expires_at": approval.expires_at.isoformat(),
                    "reason_code": approval.reason_code.value,
                },
            )
        status = approval.status
        if status is ApprovalStatus.REJECTED:
            return self._outcome(
                OutcomeStatus.REJECTED, request_id, evaluation, span, started, tool=tool
            )
        if status is ApprovalStatus.EXECUTED:
            cached_result = self.executions.get(key)
            return self._outcome(
                OutcomeStatus.REPLAYED,
                request_id,
                evaluation,
                span,
                started,
                tool=tool,
                result=(cached_result or {}).get("result"),
                replayed=True,
                approval=approval,
            )
        if status is ApprovalStatus.EXPIRED or approval.is_expired():
            return self._outcome(
                OutcomeStatus.BLOCKED,
                request_id,
                _recode(evaluation, ReasonCode.APPROVAL_EXPIRED),
                span,
                started,
                tool=tool,
                approval=approval,
            )
        if existing is not None and existing.status is ApprovalStatus.APPROVED:
            # A previous approval already exists for this exact key: execute it now.
            return self._execute_approved(approval, span=span, request_id=request_id)
        return self._outcome(
            OutcomeStatus.PENDING_APPROVAL,
            request_id,
            evaluation,
            span,
            started,
            tool=tool,
            approval=approval,
        )

    def approve(
        self,
        approval_id: str,
        *,
        reviewer: str,
        note: str = "",
        traceparent: str | None = None,
    ) -> GatewayOutcome:
        started = time.perf_counter()
        request_id = f"req-{uuid.uuid4().hex[:20]}"
        with self.telemetry.span(
            "gateway.approvals/approve",
            traceparent=traceparent,
            attributes={"veristack.stage": "approval", "veristack.approval_id": approval_id},
        ) as span:
            approval, outcome = self.queue.decide(
                approval_id, approve=True, reviewer=reviewer, note=note
            )
            if approval is None:
                return self._missing_approval(approval_id, request_id, span, started)
            evaluation = approval.policy or self._synthetic(approval)
            self.ledger.append(
                kind=LedgerKind.APPROVAL_DECIDED,
                request_id=request_id,
                tool=approval.tool,
                decision=Decision.REQUIRE_APPROVAL,
                payload={
                    "approval_id": approval_id,
                    "outcome": outcome,
                    "reviewer": reviewer,
                    "note": note[:500],
                },
            )
            if outcome == "approved":
                return self._execute_approved(approval, span=span, request_id=request_id)
            if outcome == "already_decided" and approval.status is ApprovalStatus.EXECUTED:
                cached = self.executions.get(approval.idempotency_key) or {}
                return self._outcome(
                    OutcomeStatus.REPLAYED,
                    request_id,
                    evaluation,
                    span,
                    started,
                    tool=approval.tool,
                    result=cached.get("result"),
                    replayed=True,
                    approval=approval,
                )
            if outcome == "expired" or approval.status is ApprovalStatus.EXPIRED:
                return self._outcome(
                    OutcomeStatus.BLOCKED,
                    request_id,
                    _recode(evaluation, ReasonCode.APPROVAL_EXPIRED),
                    span,
                    started,
                    tool=approval.tool,
                    approval=approval,
                )
            return self._outcome(
                OutcomeStatus.REJECTED,
                request_id,
                _recode(evaluation, ReasonCode.APPROVAL_REJECTED),
                span,
                started,
                tool=approval.tool,
                approval=approval,
            )

    def reject(
        self,
        approval_id: str,
        *,
        reviewer: str,
        note: str = "",
        traceparent: str | None = None,
    ) -> GatewayOutcome:
        started = time.perf_counter()
        request_id = f"req-{uuid.uuid4().hex[:20]}"
        with self.telemetry.span(
            "gateway.approvals/reject",
            traceparent=traceparent,
            attributes={"veristack.stage": "approval", "veristack.approval_id": approval_id},
        ) as span:
            approval, outcome = self.queue.decide(
                approval_id, approve=False, reviewer=reviewer, note=note
            )
            if approval is None:
                return self._missing_approval(approval_id, request_id, span, started)
            evaluation = approval.policy or self._synthetic(approval)
            self.ledger.append(
                kind=LedgerKind.APPROVAL_DECIDED,
                request_id=request_id,
                tool=approval.tool,
                decision=Decision.REQUIRE_APPROVAL,
                payload={
                    "approval_id": approval_id,
                    "outcome": outcome,
                    "reviewer": reviewer,
                    "note": note[:500],
                },
            )
            status = (
                OutcomeStatus.REJECTED
                if approval.status is ApprovalStatus.REJECTED
                else OutcomeStatus.REPLAYED
            )
            if status is OutcomeStatus.REJECTED:
                evaluation = _recode(evaluation, ReasonCode.APPROVAL_REJECTED)
            return self._outcome(
                status, request_id, evaluation, span, started, tool=approval.tool, approval=approval
            )

    def _execute_approved(
        self, approval: ApprovalRequest, *, span: SpanHandle | None, request_id: str
    ) -> GatewayOutcome:
        started = time.perf_counter()
        if not self.queue.claim(approval.approval_id):
            current = self.queue.get(approval.approval_id)
            cached = self.executions.get(approval.idempotency_key) or {}
            evaluation = (current.policy if current else None) or approval.policy or self._synthetic(approval)
            status = (
                OutcomeStatus.REPLAYED
                if (current and current.status is ApprovalStatus.EXECUTED) or cached.get("status") == "completed"
                else OutcomeStatus.BLOCKED
            )
            outcome = self._outcome(
                status,
                request_id,
                evaluation,
                span,
                started,
                tool=approval.tool,
                result=cached.get("result"),
                replayed=status is OutcomeStatus.REPLAYED,
                approval=current or approval,
            )
            return outcome
        arguments = self.queue.arguments(approval.approval_id)
        outcome = self._execute(
            request_id=request_id,
            tool=approval.tool,
            arguments=arguments,
            key=approval.idempotency_key,
            evaluation=approval.policy or self._synthetic(approval),
            span=span,
            started=started,
            approval_id=approval.approval_id,
            approval=approval,
        )
        if outcome.result is not None:
            self.queue.mark_executed(approval.approval_id, outcome.result)
        else:
            self.queue.mark_failed(
                approval.approval_id,
                outcome.evaluation.reason or outcome.evaluation.reason_code.value,
            )
        return outcome

    # -- execution -------------------------------------------------------

    def _execute(
        self,
        *,
        request_id: str,
        tool: str,
        arguments: dict[str, Any],
        key: str,
        evaluation: PolicyEvaluation,
        span: SpanHandle | None,
        started: float,
        approval_id: str | None,
        approval: ApprovalRequest | None = None,
    ) -> GatewayOutcome:
        with _key_lock(key):
            cached = self.executions.get(key)
            if cached is not None and cached["status"] == "failed":
                self.executions.release_failed(key)
                cached = None
            if cached is not None and cached["status"] == "completed" and cached["result"]:
                return self._outcome(
                    OutcomeStatus.REPLAYED,
                    request_id,
                    evaluation,
                    span,
                    started,
                    tool=tool,
                    result=cached["result"],
                    replayed=True,
                    approval=approval,
                )
            if not self.executions.claim(
                key, approval_id=approval_id, tool=tool, request_id=request_id
            ):
                finished = self._wait_for_execution(key)
                if finished is not None and finished.get("status") == "failed":
                    return self._failed(
                        request_id,
                        tool,
                        evaluation,
                        span,
                        started,
                        approval,
                        str(finished.get("error") or "previous attempt failed"),
                    )
                if finished is not None and finished.get("result"):
                    return self._outcome(
                        OutcomeStatus.REPLAYED,
                        request_id,
                        evaluation,
                        span,
                        started,
                        tool=tool,
                        result=finished.get("result"),
                        replayed=True,
                        approval=approval,
                    )
                return self._outcome(
                    OutcomeStatus.FAILED,
                    request_id,
                    evaluation,
                    span,
                    started,
                    tool=tool,
                    result={
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {"error": "in_flight", "idempotency_key": key}, sort_keys=True
                                ),
                            }
                        ],
                        "isError": True,
                    },
                    approval=approval,
                )
            _rule, _label = self.policy.resolve(tool, self._table_of(arguments))
            timeout_seconds = max(_rule.timeout_ms, 1) / 1000.0
            exec_started = time.perf_counter()
            try:
                future = _EXECUTOR.submit(self.backend.call, tool, arguments)
                result = future.result(timeout=timeout_seconds)
            except FutureTimeout:
                self.executions.fail(key, "timeout")
                self.ledger.append(
                    kind=LedgerKind.ERROR,
                    request_id=request_id,
                    tool=tool,
                    decision=Decision.ALLOW_READ,
                    payload={"error": "timeout", "timeout_ms": _rule.timeout_ms},
                )
                return self._failed(
                    request_id,
                    tool,
                    evaluation,
                    span,
                    started,
                    approval,
                    "tool timed out",
                    ReasonCode.TOOL_TIMEOUT,
                )
            except Exception as exc:  # the proxy must never crash the caller
                self.executions.fail(key, f"{type(exc).__name__}: {exc}")
                self.ledger.append(
                    kind=LedgerKind.ERROR,
                    request_id=request_id,
                    tool=tool,
                    decision=Decision.ALLOW_READ,
                    payload={"error": f"{type(exc).__name__}: {exc}"},
                )
                return self._failed(
                    request_id, tool, evaluation, span, started, approval, str(exc)
                )
            latency_ms = round(1000.0 * (time.perf_counter() - exec_started), 3)
            is_error = bool(result.get("isError"))
            if is_error:
                self.executions.fail(key, "downstream_tool_error")
            else:
                self.executions.finish(key, result)
                self._record_evidence(tool, arguments, result)
            self.ledger.append(
                kind=LedgerKind.EXECUTION,
                request_id=request_id,
                tool=tool,
                decision=evaluation.decision,
                payload={
                    "idempotency_key": key,
                    "approval_id": approval_id,
                    "latency_ms": latency_ms,
                    "is_error": is_error,
                    "evidence_recorded": not is_error,
                },
            )
            if span is not None:
                span.set(**{"veristack.latency_ms": latency_ms})
            return self._outcome(
                OutcomeStatus.EXECUTED,
                request_id,
                evaluation,
                span,
                started,
                tool=tool,
                result=result,
                approval=approval,
            )

    def _wait_for_execution(self, key: str, timeout_seconds: float = 5.0) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            cached = self.executions.get(key)
            if cached is not None and cached["status"] in {"completed", "failed"}:
                return cached
            time.sleep(0.02)
        return None

    def _record_evidence(self, tool: str, arguments: dict[str, Any], result: dict[str, Any]) -> None:
        extracted = facts_from_tool_result(tool, arguments, result)
        if extracted is None:
            return
        key, facts = extracted
        targets = [key, facts.scan_id, facts.run_id]
        for target in targets:
            if target:
                self.evidence.put(target, facts)

    # -- outcomes --------------------------------------------------------

    def _outcome(
        self,
        status: OutcomeStatus,
        request_id: str,
        evaluation: PolicyEvaluation,
        span: SpanHandle | None,
        started: float,
        *,
        tool: str,
        result: dict[str, Any] | None = None,
        approval: ApprovalRequest | None = None,
        replayed: bool = False,
    ) -> GatewayOutcome:
        latency_ms = round(1000.0 * (time.perf_counter() - started), 3)
        trace_id = span.trace_id if span else ""
        span_id = span.span_id if span else ""
        stage = (
            "execute"
            if status in {OutcomeStatus.EXECUTED, OutcomeStatus.REPLAYED, OutcomeStatus.FAILED}
            else "policy"
        )
        if span is not None:
            span.set(
                **{
                    "veristack.stage": stage,
                    "veristack.latency_ms": latency_ms,
                    "veristack.outcome": status.value,
                }
            )
        return GatewayOutcome(
            status=status,
            request_id=request_id,
            decision=evaluation.decision,
            evaluation=evaluation,
            tool=tool,
            approval=approval,
            result=result,
            latency_ms=latency_ms,
            trace_id=trace_id,
            span_id=span_id,
            replayed=replayed,
        )

    def _failed(
        self,
        request_id: str,
        tool: str,
        evaluation: PolicyEvaluation,
        span: SpanHandle | None,
        started: float,
        approval: ApprovalRequest | None,
        message: str,
        reason_code: ReasonCode = ReasonCode.TOOL_FAILED,
    ) -> GatewayOutcome:
        evaluation = evaluation.model_copy(
            update={"reason_code": reason_code, "reason": message}
        )
        if span is not None:
            span.record_error(message)
        payload = {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {"error": "tool_failed", "message": message},
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                }
            ],
            "isError": True,
        }
        return self._outcome(
            OutcomeStatus.FAILED,
            request_id,
            evaluation,
            span,
            started,
            tool=tool,
            result=payload,
            approval=approval,
        )

    def _missing_approval(
        self, approval_id: str, request_id: str, span: SpanHandle, started: float
    ) -> GatewayOutcome:
        evaluation = PolicyEvaluation(
            decision=Decision.HARD_BLOCK,
            reason_code=ReasonCode.UNLISTED_TOOL,
            reason=f"approval not found: {approval_id}",
            remediation="List pending approvals and replay an existing approval id.",
            action=Action.WRITE,
            tool="approvals",
            matched_rule="approvals",
        )
        span.record_error(evaluation.reason)
        return self._outcome(
            OutcomeStatus.BLOCKED, request_id, evaluation, span, started, tool="approvals"
        )

    @staticmethod
    def _synthetic(approval: ApprovalRequest) -> PolicyEvaluation:
        return PolicyEvaluation(
            decision=Decision.REQUIRE_APPROVAL,
            reason_code=approval.reason_code,
            reason=approval.reason,
            action=approval.action,
            tool=approval.tool,
            table=approval.table,
            matched_rule="approval-replay",
            facts=GateFacts(evidence_ids=approval.evidence_ids),
        )


def _preview(arguments: dict[str, Any]) -> dict[str, Any]:
    """Redacted, size-bounded argument preview for the ledger."""
    preview: dict[str, Any] = {}
    for key, value in arguments.items():
        if key.lower() in {"password", "secret", "dsn", "token", "api_key"}:
            preview[key] = "***"
            continue
        if isinstance(value, str):
            preview[key] = value[:180]
        else:
            preview[key] = value
    return preview


def _recode(evaluation: PolicyEvaluation, code: ReasonCode) -> PolicyEvaluation:
    """Attach the approval-lifecycle reason to a policy evaluation it inherited."""
    reasons = {
        ReasonCode.APPROVAL_EXPIRED: "the approval expired before it was executed",
        ReasonCode.APPROVAL_REJECTED: "a reviewer rejected this request; nothing was executed",
    }
    return evaluation.model_copy(
        update={"reason_code": code, "reason": reasons.get(code, evaluation.reason)}
    )
