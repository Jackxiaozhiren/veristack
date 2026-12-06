"""Transport tests: JSON-RPC semantics, HTTP endpoints and the demo endpoint."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from veristack_gateway import AuditLedger, GatewayProxy, PolicyDocument, build_telemetry
from veristack_gateway.models import OutcomeStatus
from veristack_gateway.rpc import handle_message
from veristack_gateway.server import create_app
from veristack_gateway.store import GatewayStore
from veristack_gateway.telemetry import TraceParent


class StubBackend:
    def __init__(self) -> None:
        self.calls = 0

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "scan_data_quality",
                "description": "scan",
                "inputSchema": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            }
        ]

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        payload = {
            "scan_id": f"scan-{self.calls}",
            "dataset_path": arguments["path"],
            "overall": 96.0,
            "severity_counts": {"critical": 0},
        }
        return {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": False}


def _policy(tmp_path: Path) -> PolicyDocument:
    path = tmp_path / "policy.yaml"
    path.write_text(
        """
version: 1
tools:
  scan_data_quality:
    decision: ALLOW_READ
    action: read
    gates: []
""",
        encoding="utf-8",
    )
    return PolicyDocument.load(path)


def _proxy(tmp_path: Path, backend: StubBackend) -> GatewayProxy:
    return GatewayProxy(
        policy=_policy(tmp_path),
        store=GatewayStore(tmp_path / "gw.sqlite3"),
        ledger=AuditLedger(tmp_path / "audit.jsonl"),
        telemetry=build_telemetry(state_dir=tmp_path / "state"),
        backend=backend,
        workspace=str(tmp_path),
    )


def test_initialize_negotiates_protocol_and_lists_tools(tmp_path: Path) -> None:
    proxy = _proxy(tmp_path, StubBackend())
    init = handle_message(
        proxy, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
    )
    assert init is not None
    assert init["result"]["protocolVersion"] == "2025-03-26"
    fallback = handle_message(
        proxy, {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}}
    )
    assert fallback is not None and fallback["result"]["protocolVersion"] == "2025-06-18"
    listed = handle_message(proxy, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert listed is not None
    assert [tool["name"] for tool in listed["result"]["tools"]] == ["scan_data_quality"]
    assert handle_message(proxy, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    missing = handle_message(proxy, {"jsonrpc": "2.0", "id": 4, "method": "bogus"})
    assert missing is not None and missing["error"]["code"] == -32601


def test_tools_call_meta_traceparent_reaches_the_span(tmp_path: Path) -> None:
    proxy = _proxy(tmp_path, StubBackend())
    trace_id = "0af7651916cd43dd8448eb211c80319c"
    response = handle_message(
        proxy,
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "scan_data_quality",
                "arguments": {"path": str(tmp_path / "d.csv")},
                "_meta": {"traceparent": f"00-{trace_id}-b7ad6b7169203331-01"},
            },
        },
    )
    assert response is not None
    meta = response["result"]["_meta"]
    assert meta["traceparent"].startswith(f"00-{trace_id}-")
    assert meta["veristack.decision"] == "ALLOW_READ"


def test_http_endpoints_expose_state_and_chain_integrity(tmp_path: Path) -> None:
    backend = StubBackend()
    app = create_app(
        backend=backend,
        policy=_policy(tmp_path),
        state_dir=tmp_path / "state",
        workspace=str(tmp_path),
    )
    with TestClient(app) as client:
        health = client.get("/healthz").json()
        assert health["status"] == "ok" and health["ledger"]["verified"] is True

        init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}).json()
        assert init["result"]["serverInfo"]["name"] == "veristack-gateway"

        call = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "scan_data_quality", "arguments": {"path": str(tmp_path / "d.csv")}},
            },
        ).json()
        assert call["result"]["isError"] is False

        sse = client.post(
            "/mcp",
            headers={"accept": "text/event-stream", "traceparent": "00-" + "1" * 32 + "-" + "2" * 16 + "-01"},
            json={"jsonrpc": "2.0", "id": 3, "method": "ping"},
        )
        assert sse.headers["content-type"].startswith("text/event-stream")
        assert "event: message" in sse.text

        state = client.get("/api/state").json()
        assert state["stats"]["events"] >= 2
        assert state["stats"]["verified"] is True
        assert any(event["tool"] == "scan_data_quality" for event in state["events"])

        request_id = state["events"][-1]["request_id"]
        detail = client.get(f"/requests/{request_id}").json()
        assert detail["events"][0]["request_id"] == request_id
        assert client.get("/requests/nope").status_code == 404

        policy = client.get("/policy").json()
        assert "scan_data_quality" in policy["tools"]


def test_demo_endpoint_runs_the_real_loop(tmp_path: Path) -> None:
    """Uses the real governed backend, so this is the end-to-end acceptance test."""
    project = tmp_path / "project"
    project.mkdir()
    from veristack.gateway_backend import GovernedBackend

    app = create_app(
        backend=GovernedBackend(project),
        policy=PolicyDocument.packaged(),
        state_dir=tmp_path / "state",
        workspace=str(project),
    )
    with TestClient(app) as client:
        result = client.post("/demo/run").json()
        statuses = {step["label"]: step["status"] for step in result["steps"]}
        assert statuses["Publish a decision on dirty data"] == OutcomeStatus.BLOCKED.value
        assert statuses["Publish a decision on clean data (review 1)"] == (
            OutcomeStatus.PENDING_APPROVAL.value
        )
        assert statuses["Publish a decision on confounded data"] == OutcomeStatus.BLOCKED.value
        assert result["blocked"] == 2
        assert result["pending"] == 2
        assert result["ledger"]["verified"] is True

        pending = client.get("/approvals?status=pending").json()["approvals"]
        assert len(pending) == 2
        approval_id = pending[0]["approval_id"]
        approved = client.post(
            f"/approvals/{approval_id}/approve", json={"reviewer": "pytest", "note": "ok"}
        ).json()
        assert approved["status"] == OutcomeStatus.EXECUTED.value
        rejected = client.post(
            f"/approvals/{pending[1]['approval_id']}/reject",
            json={"reviewer": "pytest", "note": "no"},
        ).json()
        assert rejected["status"] == OutcomeStatus.REJECTED.value
        assert client.get("/healthz").json()["ledger"]["verified"] is True


def test_traceparent_parser_rejects_garbage() -> None:
    assert TraceParent.parse(None) is None
    assert TraceParent.parse("00-abc-def-01") is None
    assert TraceParent.parse("01-" + "a" * 32 + "-" + "b" * 16 + "-01") is None
    parsed = TraceParent.parse("00-" + "a" * 32 + "-" + "b" * 16 + "-01")
    assert parsed is not None
    assert parsed.child("c" * 16).format() == f"00-{'a' * 32}-{'c' * 16}-01"


@pytest.mark.parametrize("limit", [0, 501])
def test_state_endpoint_validates_pagination(tmp_path: Path, limit: int) -> None:
    app = create_app(
        backend=StubBackend(),
        policy=_policy(tmp_path),
        state_dir=tmp_path / "state",
        workspace=str(tmp_path),
    )
    with TestClient(app) as client:
        assert client.get(f"/api/state?limit={limit}").status_code == 422
