"""Proxy contract tests: allow, pause, block, replay and timeout."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from veristack_gateway import AuditLedger, GatewayProxy, PolicyDocument, build_telemetry
from veristack_gateway.models import OutcomeStatus
from veristack_gateway.store import GatewayStore

SCAN_TOOL: dict[str, Any] = {
    "name": "scan_data_quality",
    "description": "scan",
    "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
}
REPAIR_TOOL: dict[str, Any] = {
    "name": "apply_repair",
    "description": "repair",
    "inputSchema": {
        "type": "object",
        "properties": {"source_path": {"type": "string"}, "issue_id": {"type": "string"}},
        "required": ["source_path", "issue_id"],
    },
}


class StubBackend:
    def __init__(self, *, scan_overall: float = 95.0, critical: int = 0, latency: float = 0.0) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.scan_overall = scan_overall
        self.critical = critical
        self.latency = latency
        self._lock = threading.Lock()

    def list_tools(self) -> list[dict[str, Any]]:
        return [SCAN_TOOL, REPAIR_TOOL]

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.calls.append((name, arguments))
        if self.latency:
            time.sleep(self.latency)
        if name == "scan_data_quality":
            payload: dict[str, Any] = {
                "scan_id": "scan-1",
                "dataset_id": "data",
                "dataset_path": arguments["path"],
                "overall": self.scan_overall,
                "severity_counts": {"critical": self.critical},
                "issue_count": 2,
            }
        elif name == "apply_repair":
            payload = {"status": "applied", "run_id": "repair-1", "rows_changed": 3}
        else:
            payload = {"ok": True}
        return {
            "content": [{"type": "text", "text": json.dumps(payload)}],
            "isError": False,
        }


def _policy(tmp_path: Path, *, timeout_ms: int = 30000) -> PolicyDocument:
    path = tmp_path / "policy.yaml"
    path.write_text(
        f"""
version: 1
gates:
  min_quality_score: 70
  max_critical: 0
  max_evidence_age_seconds: 3600
tools:
  scan_data_quality:
    decision: ALLOW_READ
    action: read
    gates: []
    timeout_ms: {timeout_ms}
  apply_repair:
    decision: REQUIRE_APPROVAL
    action: write
    gates: [quality]
    timeout_ms: 30000
""",
        encoding="utf-8",
    )
    return PolicyDocument.load(path)


def _proxy(
    tmp_path: Path, backend: StubBackend, *, timeout_ms: int = 30000
) -> GatewayProxy:
    store = GatewayStore(tmp_path / "gw.sqlite3")
    return GatewayProxy(
        policy=_policy(tmp_path, timeout_ms=timeout_ms),
        store=store,
        ledger=AuditLedger(tmp_path / "audit.jsonl"),
        telemetry=build_telemetry(state_dir=tmp_path / "state"),
        backend=backend,
        workspace=str(tmp_path),
    )


def test_read_is_allowed_and_records_evidence(tmp_path: Path) -> None:
    backend = StubBackend()
    proxy = _proxy(tmp_path, backend)
    outcome = proxy.call("scan_data_quality", {"path": str(tmp_path / "data.csv")})
    assert outcome.status is OutcomeStatus.EXECUTED
    assert outcome.decision.value == "ALLOW_READ"
    facts = proxy.evidence.get_for_arguments({"path": str(tmp_path / "data.csv")})
    assert facts is not None and facts.quality_score == 95.0 and facts.scan_id == "scan-1"
    assert proxy.ledger.verify()[0] is True


def test_write_without_evidence_is_blocked_before_the_backend(tmp_path: Path) -> None:
    backend = StubBackend()
    proxy = _proxy(tmp_path, backend)
    outcome = proxy.call(
        "apply_repair", {"source_path": str(tmp_path / "data.csv"), "issue_id": "i-1"}
    )
    assert outcome.status is OutcomeStatus.BLOCKED
    assert outcome.evaluation.reason_code.value == "missing_evidence"
    assert backend.calls == []
    payload = outcome.legacy_tool_payload()
    assert payload["isError"] is True
    assert "gateway" in json.loads(payload["content"][0]["text"])


def test_low_quality_write_is_hard_blocked(tmp_path: Path) -> None:
    backend = StubBackend(scan_overall=41.0)
    proxy = _proxy(tmp_path, backend)
    data = str(tmp_path / "data.csv")
    proxy.call("scan_data_quality", {"path": data})
    outcome = proxy.call("apply_repair", {"source_path": data, "issue_id": "i-1"})
    assert outcome.status is OutcomeStatus.BLOCKED
    assert outcome.evaluation.reason_code.value == "quality_below_threshold"
    assert [call[0] for call in backend.calls] == ["scan_data_quality"]


def test_write_pauses_then_executes_exactly_once(tmp_path: Path) -> None:
    backend = StubBackend()
    proxy = _proxy(tmp_path, backend)
    data = str(tmp_path / "data.csv")
    proxy.call("scan_data_quality", {"path": data})
    pending = proxy.call("apply_repair", {"source_path": data, "issue_id": "i-1"})
    assert pending.status is OutcomeStatus.PENDING_APPROVAL
    assert pending.approval is not None
    assert [call[0] for call in backend.calls] == ["scan_data_quality"]

    approved = proxy.approve(pending.approval.approval_id, reviewer="alice")
    assert approved.status is OutcomeStatus.EXECUTED
    assert approved.result is not None and approved.result["isError"] is False
    assert [call[0] for call in backend.calls] == ["scan_data_quality", "apply_repair"]

    replay = proxy.approve(pending.approval.approval_id, reviewer="alice")
    assert replay.status is OutcomeStatus.REPLAYED
    assert replay.replayed is True
    assert [call[0] for call in backend.calls] == ["scan_data_quality", "apply_repair"]

    # Re-issuing the original call with the same auto idempotency key also replays.
    again = proxy.call("apply_repair", {"source_path": data, "issue_id": "i-1"})
    assert again.status is OutcomeStatus.REPLAYED
    assert len([call for call in backend.calls if call[0] == "apply_repair"]) == 1


def test_reject_never_executes(tmp_path: Path) -> None:
    backend = StubBackend()
    proxy = _proxy(tmp_path, backend)
    data = str(tmp_path / "data.csv")
    proxy.call("scan_data_quality", {"path": data})
    pending = proxy.call("apply_repair", {"source_path": data, "issue_id": "i-1"})
    assert pending.approval is not None
    rejected = proxy.reject(pending.approval.approval_id, reviewer="bob", note="not now")
    assert rejected.status is OutcomeStatus.REJECTED
    assert [call[0] for call in backend.calls] == ["scan_data_quality"]
    # The same key stays rejected; approving later must not execute.
    late = proxy.approve(pending.approval.approval_id, reviewer="bob")
    assert late.status is OutcomeStatus.REJECTED
    assert [call[0] for call in backend.calls] == ["scan_data_quality"]


def test_concurrent_duplicate_calls_execute_once(tmp_path: Path) -> None:
    backend = StubBackend(latency=0.05)
    proxy = _proxy(tmp_path, backend)
    results: list[Any] = []
    barrier = threading.Barrier(2)

    def worker() -> None:
        barrier.wait()
        results.append(
            proxy.call("scan_data_quality", {"path": str(tmp_path / "d.csv")}, idempotency_key="same")
        )

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(backend.calls) == 1
    statuses = sorted(outcome.status.value for outcome in results)
    assert statuses == ["EXECUTED", "REPLAYED"]
    assert proxy.ledger.verify()[0] is True


def test_timeout_returns_failure_and_records_it(tmp_path: Path) -> None:
    backend = StubBackend(latency=0.3)
    proxy = _proxy(tmp_path, backend, timeout_ms=20)
    outcome = proxy.call("scan_data_quality", {"path": str(tmp_path / "d.csv")})
    assert outcome.status is OutcomeStatus.FAILED
    assert "timed out" in outcome.evaluation.reason
    events = proxy.ledger.read()
    assert any(event.kind.value == "error" for event in events)


def test_unknown_tool_and_missing_arguments_are_refused(tmp_path: Path) -> None:
    backend = StubBackend()
    proxy = _proxy(tmp_path, backend)
    unknown = proxy.call("drop_all_tables", {})
    assert unknown.status is OutcomeStatus.BLOCKED
    assert unknown.evaluation.reason_code.value == "unlisted_tool"
    missing = proxy.call("apply_repair", {"source_path": str(tmp_path / "x.csv")})
    assert missing.status is OutcomeStatus.BLOCKED
    assert "missing required arguments" in missing.evaluation.reason
    assert backend.calls == []


def test_traceparent_is_propagated(tmp_path: Path) -> None:
    backend = StubBackend()
    proxy = _proxy(tmp_path, backend)
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    parent = f"00-{trace_id}-00f067aa0ba902b7-01"
    outcome = proxy.call("scan_data_quality", {"path": str(tmp_path / "d.csv")}, traceparent=parent)
    assert outcome.trace_id == trace_id
    assert outcome.span_id != "00f067aa0ba902b7"
    payload = outcome.legacy_tool_payload()
    assert payload["_meta"]["traceparent"].endswith("-01")
    assert trace_id in payload["_meta"]["traceparent"]

    spans = proxy.telemetry.read_spans()
    assert spans, "telemetry must emit at least one span"
    assert spans[-1]["attributes"]["gen_ai.tool.name"] == "scan_data_quality"
    assert spans[-1]["attributes"]["veristack.policy.decision"] == "ALLOW_READ"


def test_policy_decision_is_audited_before_execution(tmp_path: Path) -> None:
    backend = StubBackend()
    proxy = _proxy(tmp_path, backend)
    proxy.call("scan_data_quality", {"path": str(tmp_path / "d.csv")})
    kinds = [event.kind.value for event in proxy.ledger.read()]
    assert kinds[0] == "policy_decision"
    assert kinds[-1] == "execution"


def test_approval_queue_expiry_blocks_execution(tmp_path: Path) -> None:
    backend = StubBackend()
    proxy = _proxy(tmp_path, backend)
    data = str(tmp_path / "data.csv")
    proxy.call("scan_data_quality", {"path": data})
    pending = proxy.call("apply_repair", {"source_path": data, "issue_id": "i-1"})
    assert pending.approval is not None
    # Force expiry by rewriting expires_at in the database.
    with proxy.store.connect() as connection:
        connection.execute(
            "UPDATE approvals SET expires_at = ? WHERE approval_id = ?",
            ("2000-01-01T00:00:00+00:00", pending.approval.approval_id),
        )
    outcome = proxy.approve(pending.approval.approval_id, reviewer="late")
    assert outcome.status is OutcomeStatus.BLOCKED
    assert outcome.evaluation.reason_code.value == "approval_expired"
    assert [call[0] for call in backend.calls] == ["scan_data_quality"]


class FlakyBackend(StubBackend):
    """Fails the first downstream call, then succeeds: a transient outage."""

    def __init__(self) -> None:
        super().__init__()
        self.attempts = 0

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.attempts += 1
        if self.attempts == 1:
            raise RuntimeError("warehouse connection reset")
        return super().call(name, arguments)


def test_failed_execution_can_be_retried_with_the_same_key(tmp_path: Path) -> None:
    backend = FlakyBackend()
    proxy = _proxy(tmp_path, backend)
    arguments = {"path": str(tmp_path / "data.csv")}
    first = proxy.call("scan_data_quality", arguments, idempotency_key="retry-me")
    assert first.status is OutcomeStatus.FAILED
    assert "connection reset" in first.evaluation.reason

    second = proxy.call("scan_data_quality", arguments, idempotency_key="retry-me")
    assert second.status is OutcomeStatus.EXECUTED
    assert backend.attempts == 2  # the failed attempt was retried, not replayed
    assert len(backend.calls) == 1  # only the successful call reached the backend body
    assert proxy.ledger.verify()[0] is True
