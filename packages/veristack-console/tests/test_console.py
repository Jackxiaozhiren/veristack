"""Console tests against an in-process gateway via ASGI transport."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from veristack.gateway_backend import GovernedBackend
from veristack_console import GatewayClient, create_app
from veristack_gateway import PolicyDocument
from veristack_gateway.models import OutcomeStatus
from veristack_gateway.server import create_app as create_gateway_app


@pytest.fixture
def gateway(tmp_path: Path) -> Any:
    project = tmp_path / "project"
    project.mkdir()
    return create_gateway_app(
        backend=GovernedBackend(project),
        policy=PolicyDocument.packaged(),
        state_dir=tmp_path / "state",
        workspace=str(project),
    )


def _console(gateway: Any) -> Any:
    transport = httpx.ASGITransport(app=gateway)
    client = GatewayClient("http://gateway.test", transport=transport)
    return create_app("http://gateway.test", client=client)


def test_console_serves_the_static_ui() -> None:
    app = create_app("http://127.0.0.1:8787")
    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "VERISTACK · GOVERNANCE" in page.text
        assert "cdn" not in page.text.lower()
        assert "Run demo scenario" in page.text


def test_console_proxies_state_and_approval_decisions(gateway: Any) -> None:
    with TestClient(_console(gateway)) as client:
        demo = client.post("/api/demo/run")
        assert demo.status_code == 200
        assert demo.json()["pending"] == 2

        state = client.get("/api/state").json()
        assert state["stats"]["verified"] is True
        assert len(state["pending"]) == 2
        assert state["policy"]["tools"]

        approval_id = state["pending"][0]["approval_id"]
        approved = client.post(
            f"/api/approvals/{approval_id}/approve",
            json={"reviewer": "console-test", "note": "evidence looks right"},
        ).json()
        assert approved["status"] == OutcomeStatus.EXECUTED.value

        replay = client.post(
            f"/api/approvals/{approval_id}/approve",
            json={"reviewer": "console-test", "note": "double click"},
        ).json()
        assert replay["status"] == OutcomeStatus.REPLAYED.value

        health = client.get("/healthz").json()
        assert health["console"] == "ok"
        assert health["gateway"]["status"] == "ok"


def test_console_degrades_when_gateway_is_down() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    transport = httpx.MockTransport(handler)
    app = create_app("http://down.test", client=GatewayClient("http://down.test", transport=transport))
    with TestClient(app) as client:
        assert client.get("/api/state").status_code == 503
        health = client.get("/healthz").json()
        assert health["console"] == "degraded"
        assert health["gateway"]["status"] == "unreachable"


def test_console_rejects_unknown_approval(gateway: Any) -> None:
    with TestClient(_console(gateway)) as client:
        response = client.post(
            "/api/approvals/apr-does-not-exist/approve", json={"reviewer": "ops"}
        )
        assert response.status_code == 400
        assert "approval not found" in response.text
