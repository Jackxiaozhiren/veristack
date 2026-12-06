"""Ledger integrity, approval state machine and evidence merging."""

from __future__ import annotations

import json
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from veristack_gateway import (
    ApprovalQueue,
    AuditLedger,
    Decision,
    GateFacts,
    LedgerIntegrityError,
    PolicyDocument,
)
from veristack_gateway.approvals import EvidenceStore, ExecutionStore
from veristack_gateway.models import Action, ApprovalStatus, PolicyEvaluation, ReasonCode, utcnow
from veristack_gateway.store import GatewayStore


def _event(ledger: AuditLedger, index: int, decision: Decision = Decision.ALLOW_READ) -> None:
    ledger.append(
        kind="policy_decision",
        request_id=f"req-{index}",
        tool="scan_data_quality",
        decision=decision,
        payload={"read": index},
    )


def test_ledger_chain_verifies_and_detects_tampering(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    ledger = AuditLedger(path)
    for index in range(5):
        _event(ledger, index)
    verified, detail = ledger.verify()
    assert verified and detail == "5 events verified"
    rows = ledger.read()
    assert [row.seq for row in rows] == [1, 2, 3, 4, 5]
    assert rows[0].prev_hash == "0" * 64
    assert rows[1].prev_hash == rows[0].hash

    # Tamper with the payload of row 3; verification must fail at that row.
    lines = path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[2])
    tampered["payload"]["read"] = 999
    lines[2] = json.dumps(tampered, sort_keys=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(LedgerIntegrityError) as excinfo:
        AuditLedger(path).verify()
    assert excinfo.value.seq == 3
    assert "hash mismatch" in excinfo.value.detail


def test_ledger_detects_deleted_rows(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    ledger = AuditLedger(path)
    for index in range(4):
        _event(ledger, index)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([lines[0], lines[1], lines[3]]) + "\n", encoding="utf-8")
    with pytest.raises(LedgerIntegrityError, match="sequence gap"):
        AuditLedger(path).verify()


def test_concurrent_appends_keep_a_linear_chain(tmp_path: Path) -> None:
    ledger = AuditLedger(tmp_path / "audit.jsonl")

    def worker(index: int) -> None:
        for offset in range(5):
            _event(ledger, index * 5 + offset)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    rows = ledger.read()
    assert [row.seq for row in rows] == list(range(1, 21))
    verified, detail = AuditLedger(ledger.path).verify()
    assert verified and detail == "20 events verified"


def test_approval_queue_is_idempotent_and_single_claim(tmp_path: Path) -> None:
    policy = PolicyDocument.packaged()
    store = GatewayStore(tmp_path / "gw.sqlite3")
    queue = ApprovalQueue(store, policy)
    evaluation = PolicyEvaluation(
        decision=Decision.REQUIRE_APPROVAL,
        reason_code=ReasonCode.APPROVAL_REQUIRED,
        reason="gates passed",
        remediation="",
        action=Action.WRITE,
        tool="apply_repair",
        table="orders",
        matched_rule="tools.apply_repair",
    )
    first, created = queue.request(
        idempotency_key="auto:abc",
        tool="apply_repair",
        action=Action.WRITE,
        table="orders",
        arguments={"issue_id": "i-1"},
        arguments_digest="d",
        evaluation=evaluation,
    )
    second, created_again = queue.request(
        idempotency_key="auto:abc",
        tool="apply_repair",
        action=Action.WRITE,
        table="orders",
        arguments={"issue_id": "i-1"},
        arguments_digest="d",
        evaluation=evaluation,
    )
    assert created and not created_again
    assert first.approval_id == second.approval_id
    assert queue.arguments(first.approval_id) == {"issue_id": "i-1"}

    decided, outcome = queue.decide(first.approval_id, approve=True, reviewer="alice")
    assert outcome == "approved" and decided is not None
    assert decided.status is ApprovalStatus.APPROVED
    assert queue.claim(first.approval_id) is True
    assert queue.claim(first.approval_id) is False
    queue.mark_executed(first.approval_id, {"status": "published"})
    assert queue.get(first.approval_id).status is ApprovalStatus.EXECUTED

    again, replay_outcome = queue.decide(first.approval_id, approve=True, reviewer="bob")
    assert replay_outcome == "already_decided"
    assert again is not None and again.status is ApprovalStatus.EXECUTED


def test_reject_and_expire_paths(tmp_path: Path) -> None:
    policy = PolicyDocument.packaged()
    store = GatewayStore(tmp_path / "gw.sqlite3")
    queue = ApprovalQueue(store, policy)
    evaluation = PolicyEvaluation(
        decision=Decision.REQUIRE_APPROVAL,
        reason_code=ReasonCode.APPROVAL_REQUIRED,
        reason="ok",
        action=Action.WRITE,
        tool="publish_decision",
        matched_rule="tools.publish_decision",
    )
    rejected, _ = queue.request(
        idempotency_key="k1",
        tool="publish_decision",
        action=Action.WRITE,
        table=None,
        arguments={},
        arguments_digest="d",
        evaluation=evaluation,
    )
    decided, outcome = queue.decide(rejected.approval_id, approve=False, reviewer="ops", note="no")
    assert outcome == "rejected"
    assert decided is not None and decided.status is ApprovalStatus.REJECTED
    assert queue.claim(rejected.approval_id) is False

    expired, _ = queue.request(
        idempotency_key="k2",
        tool="publish_decision",
        action=Action.WRITE,
        table=None,
        arguments={},
        arguments_digest="d",
        evaluation=evaluation,
        now=utcnow() - timedelta(seconds=policy.approval.ttl_seconds + 5),
    )
    late, late_outcome = queue.decide(expired.approval_id, approve=True, reviewer="ops")
    assert late_outcome == "expired"
    assert late is not None and late.status is ApprovalStatus.EXPIRED


def test_evidence_store_merges_partial_facts(tmp_path: Path) -> None:
    store = GatewayStore(tmp_path / "gw.sqlite3")
    evidence = EvidenceStore(store)
    evidence.put("orders", GateFacts(quality_score=91.0, critical_issues=0, evidence_ids=["scan:1"]))
    merged = evidence.put("orders", GateFacts(confounding_detected=False, evidence_ids=["analysis:1"]))
    assert merged.quality_score == 91.0
    assert merged.confounding_detected is False
    assert set(merged.evidence_ids) == {"analysis:1"}

    loaded = evidence.get("orders")
    assert loaded is not None and loaded.quality_score == 91.0
    assert evidence.get_for_arguments({"path": "orders"}) is not None
    assert evidence.get_for_arguments({"path": "missing.csv"}) is None


def test_execution_claim_is_exactly_once(tmp_path: Path) -> None:
    store = GatewayStore(tmp_path / "gw.sqlite3")
    executions = ExecutionStore(store)
    assert executions.claim("key", approval_id=None, tool="t", request_id="r1") is True
    assert executions.claim("key", approval_id=None, tool="t", request_id="r2") is False
    executions.finish("key", {"ok": True})
    row = executions.get("key")
    assert row is not None and row["status"] == "completed" and row["result"] == {"ok": True}
