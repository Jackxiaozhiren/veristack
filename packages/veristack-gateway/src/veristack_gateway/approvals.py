"""Human approval queue and gate-evidence cache.

Approval state machine::

    pending --approve--> approved --claim--> executing --ok--> executed
        |                    |                              \\--> failed
        |                    \\--reject (from pending only)--> rejected
        \\--ttl passed--> expired

Only ``approved`` can be claimed, and the claim is a conditional UPDATE, so a
double click in the console (or two gateway replicas) cannot execute twice.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from .facts import dataset_key
from .models import (
    Action,
    ApprovalRequest,
    ApprovalStatus,
    GateFacts,
    PolicyEvaluation,
    ReasonCode,
    utcnow,
)
from .policy import PolicyDocument
from .store import GatewayStore

DecideOutcome = Literal["approved", "rejected", "already_decided", "expired", "missing"]


def _row_to_approval(row: Any) -> ApprovalRequest:
    return ApprovalRequest(
        approval_id=str(row["approval_id"]),
        idempotency_key=str(row["idempotency_key"]),
        tool=str(row["tool"]),
        action=Action(str(row["action"])),
        table=row["table_name"],
        arguments_digest=str(row["arguments_digest"]),
        requested_at=datetime.fromisoformat(str(row["requested_at"])),
        expires_at=datetime.fromisoformat(str(row["expires_at"])),
        status=ApprovalStatus(str(row["status"])),
        reason_code=ReasonCode(str(row["reason_code"])),
        reason=str(row["reason"]),
        evidence_ids=list(json.loads(str(row["evidence_ids"]))),
        policy=PolicyEvaluation.model_validate_json(str(row["policy_json"])),
    )


class ApprovalQueue:
    def __init__(self, store: GatewayStore, policy: PolicyDocument) -> None:
        self.store = store
        self.policy = policy

    def request(
        self,
        *,
        idempotency_key: str,
        tool: str,
        action: Action,
        table: str | None,
        arguments: dict[str, Any],
        arguments_digest: str,
        evaluation: PolicyEvaluation,
        now: datetime | None = None,
    ) -> tuple[ApprovalRequest, bool]:
        """Create the request, or return the existing one for this idempotency key."""
        existing = self.get_by_key(idempotency_key)
        if existing is not None:
            return existing, False
        moment = now or utcnow()
        approval = ApprovalRequest(
            approval_id=f"apr-{uuid.uuid4().hex[:16]}",
            idempotency_key=idempotency_key,
            tool=tool,
            action=action,
            table=table,
            arguments_digest=arguments_digest,
            requested_at=moment,
            expires_at=moment + timedelta(seconds=self.policy.approval.ttl_seconds),
            status=ApprovalStatus.PENDING,
            reason_code=evaluation.reason_code,
            reason=evaluation.reason,
            evidence_ids=evaluation.facts.evidence_ids if evaluation.facts else [],
            policy=evaluation,
        )
        with self.store.connect() as connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO approvals (approval_id, idempotency_key, tool, action, "
                "table_name, arguments_json, arguments_digest, requested_at, expires_at, status, "
                "reason_code, reason, evidence_ids, policy_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    approval.approval_id,
                    approval.idempotency_key,
                    approval.tool,
                    approval.action.value,
                    approval.table,
                    json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str),
                    approval.arguments_digest,
                    approval.requested_at.isoformat(),
                    approval.expires_at.isoformat(),
                    approval.status.value,
                    approval.reason_code.value,
                    approval.reason,
                    json.dumps(approval.evidence_ids),
                    approval.policy.model_dump_json() if approval.policy else "{}",
                ),
            )
            created = cursor.rowcount == 1
        if not created:
            raced = self.get_by_key(idempotency_key)
            if raced is None:  # pragma: no cover - INSERT OR IGNORE race without a row
                raise RuntimeError(f"approval vanished for idempotency key {idempotency_key}")
            return raced, False
        return approval, True

    def get(self, approval_id: str) -> ApprovalRequest | None:
        with self.store.connect() as connection:
            row = connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        return _row_to_approval(row) if row else None

    def get_by_key(self, idempotency_key: str) -> ApprovalRequest | None:
        with self.store.connect() as connection:
            row = connection.execute(
                "SELECT * FROM approvals WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
        return _row_to_approval(row) if row else None

    def arguments(self, approval_id: str) -> dict[str, Any]:
        with self.store.connect() as connection:
            row = connection.execute(
                "SELECT arguments_json FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        if row is None:
            return {}
        decoded = json.loads(str(row["arguments_json"]))
        return decoded if isinstance(decoded, dict) else {}

    def list(self, status: str | None = None, *, limit: int = 100) -> list[ApprovalRequest]:
        query = "SELECT * FROM approvals"
        params: tuple[Any, ...] = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status,)
        query += " ORDER BY requested_at DESC LIMIT ?"
        params = (*params, limit)
        with self.store.connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [_row_to_approval(row) for row in rows]

    def expire(self, now: datetime | None = None) -> int:
        moment = (now or utcnow()).isoformat()
        with self.store.connect() as connection:
            cursor = connection.execute(
                "UPDATE approvals SET status = ? WHERE status = ? AND expires_at <= ?",
                (ApprovalStatus.EXPIRED.value, ApprovalStatus.PENDING.value, moment),
            )
            return int(cursor.rowcount)

    def decide(
        self,
        approval_id: str,
        *,
        approve: bool,
        reviewer: str,
        note: str = "",
        now: datetime | None = None,
    ) -> tuple[ApprovalRequest | None, DecideOutcome]:
        moment = now or utcnow()
        target = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
        with self.store.connect() as connection:
            row = connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            if row is None:
                return None, "missing"
            current = ApprovalStatus(str(row["status"]))
            if current in {ApprovalStatus.APPROVED, ApprovalStatus.EXECUTING, ApprovalStatus.EXECUTED}:
                return _row_to_approval(row), "already_decided"
            if current is not ApprovalStatus.PENDING:
                return _row_to_approval(row), "already_decided"
            if datetime.fromisoformat(str(row["expires_at"])) <= moment:
                connection.execute(
                    "UPDATE approvals SET status = ? WHERE approval_id = ?",
                    (ApprovalStatus.EXPIRED.value, approval_id),
                )
                refreshed = connection.execute(
                    "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
                ).fetchone()
                return _row_to_approval(refreshed), "expired"
            cursor = connection.execute(
                "UPDATE approvals SET status = ?, decided_at = ?, reviewer = ?, decision_note = ? "
                "WHERE approval_id = ? AND status = ?",
                (
                    target.value,
                    moment.isoformat(),
                    reviewer,
                    note,
                    approval_id,
                    ApprovalStatus.PENDING.value,
                ),
            )
            if cursor.rowcount != 1:
                refreshed = connection.execute(
                    "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
                ).fetchone()
                return (_row_to_approval(refreshed) if refreshed else None), "already_decided"
        updated = self.get(approval_id)
        return updated, "approved" if approve else "rejected"

    def claim(self, approval_id: str) -> bool:
        """Atomically move approved -> executing. Exactly one caller wins."""
        with self.store.connect() as connection:
            cursor = connection.execute(
                "UPDATE approvals SET status = ? WHERE approval_id = ? AND status = ?",
                (ApprovalStatus.EXECUTING.value, approval_id, ApprovalStatus.APPROVED.value),
            )
            return cursor.rowcount == 1

    def mark_executed(self, approval_id: str, result: dict[str, Any]) -> None:
        with self.store.connect() as connection:
            connection.execute(
                "UPDATE approvals SET status = ?, executed_at = ?, result_json = ? "
                "WHERE approval_id = ?",
                (
                    ApprovalStatus.EXECUTED.value,
                    utcnow().isoformat(),
                    json.dumps(result, ensure_ascii=False, sort_keys=True, default=str),
                    approval_id,
                ),
            )

    def mark_failed(self, approval_id: str, error: str) -> None:
        with self.store.connect() as connection:
            connection.execute(
                "UPDATE approvals SET status = ?, decision_note = COALESCE(decision_note, '') || ? "
                "WHERE approval_id = ?",
                (ApprovalStatus.FAILED.value, f" execution_error={error[:400]}", approval_id),
            )


class EvidenceStore:
    """Latest gate facts per dataset key, merged so scan+analysis+certify accumulate."""

    def __init__(self, store: GatewayStore) -> None:
        self.store = store

    def put(self, key: str, facts: GateFacts) -> GateFacts:
        current = self.get(key)
        merged = facts if current is None else current.merge(facts)
        with self.store.connect() as connection:
            connection.execute(
                "INSERT INTO evidence (dataset_key, facts_json, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(dataset_key) DO UPDATE SET facts_json = excluded.facts_json, "
                "updated_at = excluded.updated_at",
                (key, merged.model_dump_json(), utcnow().isoformat()),
            )
        return merged

    def get(self, key: str) -> GateFacts | None:
        with self.store.connect() as connection:
            row = connection.execute(
                "SELECT facts_json FROM evidence WHERE dataset_key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        return GateFacts.model_validate_json(str(row["facts_json"]))

    def get_for_arguments(self, arguments: dict[str, Any]) -> GateFacts | None:
        keys = [dataset_key(arguments)]
        for candidate in ("dataset_path", "source_path", "path", "table", "scan_id", "run_id"):
            value = arguments.get(candidate)
            if isinstance(value, str) and value:
                keys.append(value)
        for key in keys:
            if key is None:
                continue
            facts = self.get(key)
            if facts is not None:
                return facts
        return None

    def count(self) -> int:
        with self.store.connect() as connection:
            row = connection.execute("SELECT count(*) AS n FROM evidence").fetchone()
        return int(row["n"]) if row else 0


class ExecutionStore:
    """Exactly-once ledger for downstream side effects.

    The unique key is the idempotency key; ``INSERT OR IGNORE`` decides the
    leader, and every follower polls the finished row instead of re-executing.
    """

    def __init__(self, store: GatewayStore) -> None:
        self.store = store

    def claim(self, key: str, *, approval_id: str | None, tool: str, request_id: str) -> bool:
        with self.store.connect() as connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO executions "
                "(idempotency_key, approval_id, tool, request_id, status, started_at) "
                "VALUES (?,?,?,?,?,?)",
                (key, approval_id, tool, request_id, "running", utcnow().isoformat()),
            )
            return cursor.rowcount == 1

    def get(self, key: str) -> dict[str, Any] | None:
        with self.store.connect() as connection:
            row = connection.execute(
                "SELECT * FROM executions WHERE idempotency_key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        result_json = row["result_json"]
        return {
            "status": str(row["status"]),
            "result": json.loads(str(result_json)) if result_json else None,
            "error": row["error"],
            "approval_id": row["approval_id"],
            "tool": str(row["tool"]),
        }

    def release_failed(self, key: str) -> bool:
        """Drop a failed attempt so the same idempotency key can be retried.

        A failure is not an executed side effect. Keeping the row would brick the
        key forever, which turns a transient downstream error into a permanent
        outage for that request.
        """
        with self.store.connect() as connection:
            cursor = connection.execute(
                "DELETE FROM executions WHERE idempotency_key = ? AND status = ?",
                (key, "failed"),
            )
            return cursor.rowcount == 1

    def finish(self, key: str, result: dict[str, Any]) -> None:
        with self.store.connect() as connection:
            connection.execute(
                "UPDATE executions SET status = ?, result_json = ?, finished_at = ? "
                "WHERE idempotency_key = ?",
                (
                    "completed",
                    json.dumps(result, ensure_ascii=False, sort_keys=True, default=str),
                    utcnow().isoformat(),
                    key,
                ),
            )

    def fail(self, key: str, error: str) -> None:
        with self.store.connect() as connection:
            connection.execute(
                "UPDATE executions SET status = ?, error = ?, finished_at = ? "
                "WHERE idempotency_key = ?",
                ("failed", error[:400], utcnow().isoformat(), key),
            )


def default_store(root: str | Path) -> GatewayStore:
    return GatewayStore(Path(root) / "gateway.sqlite3")
