"""End-to-end remote-source gating: scan_source -> evidence -> publish_decision.

The deterministic tests inject a scanner that returns a real ``ScanSummary`` so
the proxy, policy engine, evidence store, ledger and table matching are all the
production code paths. The two integration tests additionally hit a live
PostgreSQL when ``VERISTACK_TEST_PG_DSN`` points at one; they are skipped
otherwise so the suite stays runnable without Docker.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from veristack.gateway_backend import GovernedBackend
from veristack_data import ScanSummary
from veristack_gateway import AuditLedger, GatewayProxy, PolicyDocument, build_telemetry
from veristack_gateway.models import GateName, OutcomeStatus
from veristack_gateway.store import GatewayStore

PG_REF = "VERISTACK_TEST_PG_DSN"


def _summary(overall: float, *, table: str = "orders_dirty") -> ScanSummary:
    return ScanSummary(
        scan_id="scan-remote-1",
        dataset_id=table,
        dataset_path="postgresql://svc:***@warehouse:5432/dw",
        overall=overall,
        dimensions={"completeness": 63.9, "uniqueness": 69.5},
        issue_count=12,
        severity_counts={"high": 4, "medium": 8},
        issue_types={"missingness": 10, "uniqueness": 2},
        detector_count=39,
        workspace="/tmp/remote",
        dataset_fingerprint="fp-remote-1",
    )


def _policy(tmp_path: Path, *, min_score: float = 70.0, billing_rule: bool = False) -> PolicyDocument:
    payload: dict[str, Any] = {
        "version": 1,
        "gates": {"min_quality_score": min_score, "max_evidence_age_seconds": 86400},
        "tools": {
            "scan_source": {"decision": "ALLOW_READ", "action": "read", "gates": []},
            "publish_decision": {
                "decision": "REQUIRE_APPROVAL",
                "action": "write",
                "gates": [GateName.QUALITY.value],
            },
        },
    }
    if billing_rule:
        payload["tables"] = {
            "analytics.billing_*": {
                "decision": "HARD_BLOCK",
                "action": "write",
                "tools": ["publish_decision"],
                "gates": [],
                "note": "billing is change-managed outside the gateway",
            }
        }
    return PolicyDocument.model_validate(payload)


def _proxy(tmp_path: Path, policy: PolicyDocument) -> GatewayProxy:
    return GatewayProxy(
        policy=policy,
        store=GatewayStore(tmp_path / "gw.sqlite3"),
        ledger=AuditLedger(tmp_path / "audit.jsonl"),
        telemetry=build_telemetry(state_dir=tmp_path / "state"),
        backend=GovernedBackend(tmp_path / "project"),
        workspace=str(tmp_path / "project"),
    )


@pytest.fixture
def fake_scan(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"overall": 78.6, "calls": []}

    def scanner(source: str, **kwargs: Any) -> ScanSummary:
        state["calls"].append({"source": source, **kwargs})
        return _summary(float(state["overall"]))

    import veristack.gateway_backend as backend

    monkeypatch.setattr(backend, "scan_remote_source", scanner)
    return state


def test_connection_ref_must_be_a_veristack_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = GovernedBackend(tmp_path / "project")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-dsn")
    refused = backend.call("scan_source", {"connection_ref": "OPENAI_API_KEY", "table": "orders"})
    assert refused["isError"] is True
    assert "must start with VERISTACK_" in json.loads(refused["content"][0]["text"])["message"]

    literal_dsn = backend.call(
        "scan_source",
        {"connection_ref": "postgresql://svc:pw@wh:5432/dw", "table": "orders"},
    )
    assert literal_dsn["isError"] is True
    assert "connection_ref must look like" in json.loads(literal_dsn["content"][0]["text"])["message"]


def test_missing_alias_is_refused_with_actionable_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = GovernedBackend(tmp_path / "project")
    monkeypatch.delenv(PG_REF, raising=False)
    refused = backend.call("scan_source", {"connection_ref": PG_REF, "table": "orders"})
    assert refused["isError"] is True
    payload = json.loads(refused["content"][0]["text"])
    assert payload["error"] == "ConnectionRefRefused"
    assert PG_REF in payload["message"]


def test_remote_scan_then_publish_binds_evidence_and_audits(
    tmp_path: Path, fake_scan: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PG_REF, "postgresql://svc:topsecret@warehouse:5432/dw")
    proxy = _proxy(tmp_path, _policy(tmp_path))

    scanned = proxy.call(
        "scan_source", {"connection_ref": PG_REF, "table": "orders_dirty", "schema": "analytics"}
    )
    assert scanned.status is OutcomeStatus.EXECUTED
    assert fake_scan["calls"][0]["table_name"] == "orders_dirty"
    assert fake_scan["calls"][0]["schema"] == "analytics"
    facts = proxy.evidence.get(f"db:{PG_REF}:analytics.orders_dirty")
    assert facts is not None and facts.quality_score == 78.6

    pending = proxy.call(
        "publish_decision",
        {
            "connection_ref": PG_REF,
            "table": "orders_dirty",
            "schema": "analytics",
            "run_id": "remote-1",
            "decision": "auto_approve_orders",
        },
    )
    assert pending.status is OutcomeStatus.PENDING_APPROVAL
    assert pending.approval is not None

    ledger_text = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert "topsecret" not in ledger_text
    assert "postgresql://svc" not in ledger_text
    assert "analytics.orders_dirty" in ledger_text
    assert PG_REF in ledger_text

    approved = proxy.approve(pending.approval.approval_id, reviewer="alice")
    assert approved.status is OutcomeStatus.EXECUTED
    record = json.loads((tmp_path / "project" / "decisions" / "remote-1.json").read_text())
    assert record["target"] == {
        "kind": "db",
        "connection_ref": PG_REF,
        "table": "analytics.orders_dirty",
    }
    assert proxy.ledger.verify()[0] is True


def test_low_quality_remote_table_is_hard_blocked(
    tmp_path: Path, fake_scan: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PG_REF, "postgresql://svc:topsecret@warehouse:5432/dw")
    fake_scan["overall"] = 61.0
    proxy = _proxy(tmp_path, _policy(tmp_path))
    proxy.call("scan_source", {"connection_ref": PG_REF, "table": "orders_dirty", "schema": "analytics"})
    blocked = proxy.call(
        "publish_decision",
        {
            "connection_ref": PG_REF,
            "table": "orders_dirty",
            "schema": "analytics",
            "run_id": "remote-2",
            "decision": "auto_approve_orders",
        },
    )
    assert blocked.status is OutcomeStatus.BLOCKED
    assert blocked.evaluation.reason_code.value == "quality_below_threshold"
    assert not (tmp_path / "project" / "decisions" / "remote-2.json").exists()


def test_schema_qualified_table_rule_matches(
    tmp_path: Path, fake_scan: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PG_REF, "postgresql://svc:topsecret@warehouse:5432/dw")
    proxy = _proxy(tmp_path, _policy(tmp_path, billing_rule=True))
    proxy.call("scan_source", {"connection_ref": PG_REF, "table": "billing_2026", "schema": "analytics"})
    blocked = proxy.call(
        "publish_decision",
        {
            "connection_ref": PG_REF,
            "table": "billing_2026",
            "schema": "analytics",
            "run_id": "billing-1",
            "decision": "auto_approve_billing",
        },
    )
    assert blocked.status is OutcomeStatus.BLOCKED
    assert blocked.evaluation.matched_rule == "tables.analytics.billing_*"

    proxy.call("scan_source", {"connection_ref": PG_REF, "table": "orders", "schema": "analytics"})
    allowed_to_ask = proxy.call(
        "publish_decision",
        {
            "connection_ref": PG_REF,
            "table": "orders",
            "schema": "analytics",
            "run_id": "orders-1",
            "decision": "auto_approve_orders",
        },
    )
    assert allowed_to_ask.status is OutcomeStatus.PENDING_APPROVAL


def test_publish_decision_requires_exactly_one_target(tmp_path: Path) -> None:
    backend = GovernedBackend(tmp_path / "project")
    ambiguous = backend.call(
        "publish_decision",
        {"dataset_path": "/tmp/x.csv", "uri": "s3://bucket/x/", "run_id": "r", "decision": "d"},
    )
    assert ambiguous["isError"] is True
    assert "exactly one of" in json.loads(ambiguous["content"][0]["text"])["message"]
    two_targets = backend.call(
        "publish_decision",
        {
            "dataset_path": "/tmp/x.csv",
            "connection_ref": "VERISTACK_NOT_SET",
            "table": "orders",
            "run_id": "r",
            "decision": "d",
        },
    )
    assert two_targets["isError"] is True
    assert "exactly one of" in json.loads(two_targets["content"][0]["text"])["message"]

    unset_alias = backend.call(
        "publish_decision",
        {"connection_ref": "VERISTACK_NOT_SET", "table": "orders", "run_id": "r", "decision": "d"},
    )
    unset_payload = json.loads(unset_alias["content"][0]["text"])
    assert unset_payload["error"] == "ConnectionRefRefused"


def test_live_postgres_scan_source_through_the_gateway(tmp_path: Path) -> None:
    dsn = os.environ.get(PG_REF, "")
    if not dsn:
        pytest.skip("set VERISTACK_TEST_PG_DSN to run the live Postgres test")
    proxy = _proxy(tmp_path, _policy(tmp_path, min_score=80.0))
    scanned = proxy.call(
        "scan_source", {"connection_ref": PG_REF, "table": "orders_dirty", "schema": "analytics"}
    )
    assert scanned.status is OutcomeStatus.EXECUTED
    assert scanned.result is not None
    payload = json.loads(scanned.result["content"][0]["text"])
    assert payload["overall"] > 0.0
    assert "***" in payload["dataset_path"]
    assert payload["dataset_key"] == f"db:{PG_REF}:analytics.orders_dirty"
    assert proxy.evidence.get(f"db:{PG_REF}:analytics.orders_dirty") is not None

    blocked = proxy.call(
        "publish_decision",
        {
            "connection_ref": PG_REF,
            "table": "orders_dirty",
            "schema": "analytics",
            "run_id": "live-1",
            "decision": "auto_approve_orders",
        },
    )
    assert blocked.status is OutcomeStatus.BLOCKED
    assert blocked.evaluation.reason_code.value == "quality_below_threshold"
    assert proxy.ledger.verify()[0] is True
    ledger_text = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert dsn not in ledger_text
    assert "veristack_ro:veristack_ro" not in ledger_text
