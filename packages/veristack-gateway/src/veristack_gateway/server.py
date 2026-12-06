"""HTTP transport: stateless MCP endpoint + governance control-plane API.

The console is a *client* of this service, not a second writer of the database.
That keeps a single owner for the ledger chain and the approval state machine.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from .approvals import ApprovalQueue, EvidenceStore
from .demo import run_demo
from .ledger import AuditLedger
from .models import ApprovalStatus, GatewayOutcome, OutcomeStatus
from .policy import PolicyDocument
from .proxy import GatewayProxy, ToolBackend
from .rpc import handle_message
from .store import GatewayStore
from .telemetry import build_telemetry


class ApprovalDecision(BaseModel):
    reviewer: str = Field(min_length=1, max_length=120)
    note: str = ""


def state_paths(state_dir: str | Path) -> dict[str, Path]:
    root = Path(state_dir).expanduser()
    return {
        "root": root,
        "db": root / "gateway.sqlite3",
        "ledger": root / "audit.jsonl",
        "traces": root / "traces" / "spans.jsonl",
    }


def create_app(
    *,
    backend: ToolBackend,
    policy: PolicyDocument | None = None,
    policy_path: str | Path | None = None,
    state_dir: str | Path = ".veristack/gateway",
    otel_exporter: str = "jsonl",
    workspace: str | None = None,
) -> FastAPI:
    resolved_policy = policy or (
        PolicyDocument.load(policy_path) if policy_path else PolicyDocument()
    )
    paths = state_paths(state_dir)
    store = GatewayStore(paths["db"])
    ledger = AuditLedger(paths["ledger"])
    telemetry = build_telemetry(state_dir=paths["root"], exporter=otel_exporter)
    proxy = GatewayProxy(
        policy=resolved_policy,
        store=store,
        ledger=ledger,
        telemetry=telemetry,
        backend=backend,
        workspace=workspace,
    )
    app = FastAPI(
        title="Veristack Gateway",
        version="2.0.0",
        description=(
            "Runtime policy interceptor for AI agents. Three outcomes: ALLOW_READ, "
            "REQUIRE_APPROVAL, HARD_BLOCK; every transition lands in a hash-chained ledger."
        ),
    )
    app.state.proxy = proxy
    app.state.store = store
    app.state.ledger = ledger
    app.state.telemetry = telemetry
    app.state.paths = paths

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        verified, detail = ledger.verify()
        return {
            "status": "ok",
            "ledger": {"verified": verified, "detail": detail, "events": len(ledger.read())},
            "approvals_pending": len(ApprovalQueue(store, resolved_policy).list("pending")),
            "evidence_records": EvidenceStore(store).count(),
            "tools": [schema.get("name") for schema in proxy.list_tools()],
            "otel": {
                "sdk": telemetry.sdk_enabled,
                "otlp": telemetry.otlp_enabled,
                "jsonl": str(paths["traces"]),
            },
        }

    @app.post("/mcp")
    async def mcp(request: Request, traceparent: str | None = Header(default=None)) -> Response:
        try:
            payload = await request.json()
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"parse error: {exc}") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="JSON-RPC payload must be an object")
        if traceparent and isinstance(payload.get("params"), dict):
            params = payload["params"]
            meta = params.get("_meta")
            if isinstance(meta, dict):
                meta.setdefault("traceparent", traceparent)
        response = handle_message(proxy, payload)
        if response is None:
            return Response(status_code=202)
        accept = request.headers.get("accept", "")
        if "text/event-stream" in accept:
            body = f"event: message\ndata: {json.dumps(response, ensure_ascii=False)}\n\n"
            return Response(content=body, media_type="text/event-stream")
        return Response(
            content=json.dumps(response, ensure_ascii=False),
            media_type="application/json",
        )

    @app.get("/policy")
    def policy_view() -> dict[str, Any]:
        return resolved_policy.redacted()

    @app.get("/events")
    def events(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
        rows = ledger.tail(limit=limit)
        return {"count": len(rows), "events": [row.model_dump(mode="json") for row in rows]}

    @app.get("/approvals")
    def approvals(status: str | None = Query(default=None), limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        if status is not None and status not in {item.value for item in ApprovalStatus}:
            raise HTTPException(status_code=400, detail=f"unknown status: {status}")
        queue = ApprovalQueue(store, resolved_policy)
        rows = queue.list(status, limit=limit)
        return {"count": len(rows), "approvals": [row.model_dump(mode="json") for row in rows]}

    @app.get("/approvals/{approval_id}")
    def approval(approval_id: str) -> dict[str, Any]:
        row = ApprovalQueue(store, resolved_policy).get(approval_id)
        if row is None:
            raise HTTPException(status_code=404, detail="approval not found")
        return row.model_dump(mode="json")

    @app.post("/approvals/{approval_id}/approve")
    def approve(approval_id: str, body: ApprovalDecision) -> dict[str, Any]:
        outcome = proxy.approve(approval_id, reviewer=body.reviewer, note=body.note)
        if outcome.evaluation.reason.startswith("approval not found"):
            raise HTTPException(status_code=404, detail="approval not found")
        return _outcome_payload(outcome)

    @app.post("/approvals/{approval_id}/reject")
    def reject(approval_id: str, body: ApprovalDecision) -> dict[str, Any]:
        outcome = proxy.reject(approval_id, reviewer=body.reviewer, note=body.note)
        if outcome.evaluation.reason.startswith("approval not found"):
            raise HTTPException(status_code=404, detail="approval not found")
        return _outcome_payload(outcome)

    @app.get("/requests/{request_id}")
    def request_detail(request_id: str) -> dict[str, Any]:
        rows = [row for row in ledger.read() if row.request_id == request_id]
        if not rows:
            raise HTTPException(status_code=404, detail="request not found")
        return {"request_id": request_id, "events": [row.model_dump(mode="json") for row in rows]}

    @app.get("/api/state")
    def api_state(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        queue = ApprovalQueue(store, resolved_policy)
        verified, detail = ledger.verify()
        return {
            "events": [row.model_dump(mode="json") for row in ledger.tail(limit=limit)],
            "approvals": [row.model_dump(mode="json") for row in queue.list(None, limit=limit)],
            "pending": [row.model_dump(mode="json") for row in queue.list("pending", limit=limit)],
            "stats": {
                "events": len(ledger.read()),
                "verified": verified,
                "verify_detail": detail,
                "evidence": EvidenceStore(store).count(),
                "blocked": sum(
                    1
                    for row in ledger.read()
                    if row.decision.value == "HARD_BLOCK" and row.kind.value == "policy_decision"
                ),
                "pending": len(queue.list("pending")),
                "executed": len(queue.list("executed")),
            },
            "policy": {
                "gates": resolved_policy.gates.model_dump(mode="json"),
                "tools": {name: rule.model_dump(mode="json") for name, rule in resolved_policy.tools.items()},
            },
        }

    @app.post("/demo/run")
    def demo_run() -> dict[str, Any]:
        """Materialise seeded fixtures and drive the full intercept/approve loop."""
        target = Path(workspace).expanduser().resolve() if workspace else paths["root"]
        return run_demo(proxy, workspace=target / "demo-runs")
    return app


def _outcome_payload(outcome: GatewayOutcome) -> dict[str, Any]:
    tool_payload = outcome.legacy_tool_payload()
    status = outcome.status
    return {
        "status": status.value if isinstance(status, OutcomeStatus) else str(status),
        "request_id": outcome.request_id,
        "decision": outcome.decision.value,
        "tool": outcome.tool,
        "approval": outcome.approval.model_dump(mode="json") if outcome.approval else None,
        "result": tool_payload,
        "latency_ms": outcome.latency_ms,
        "replayed": outcome.replayed,
    }
