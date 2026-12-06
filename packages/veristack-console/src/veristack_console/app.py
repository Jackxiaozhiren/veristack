"""Governance console: FastAPI + one static page, no build step and no CDN assets."""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .client import GatewayClient, GatewayUnavailable
from .ui import CONSOLE_HTML


class ReviewAction(BaseModel):
    reviewer: str = Field(default="console-operator", min_length=1, max_length=120)
    note: str = ""


def create_app(
    gateway_url: str | None = None, *, client: GatewayClient | None = None
) -> FastAPI:
    url = gateway_url or os.environ.get("VERISTACK_GATEWAY_URL", "http://127.0.0.1:8787")
    resolved = client or GatewayClient(url)
    app = FastAPI(
        title="Veristack Governance Console",
        version="2.0.0",
        description="Live interception stream, evidence replay and the approval workbench.",
    )
    app.state.client = resolved

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return CONSOLE_HTML

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        payload: dict[str, Any] = {"console": "ok", "gateway_url": url}
        try:
            payload["gateway"] = await resolved.health()
        except GatewayUnavailable as exc:
            payload["gateway"] = {"status": "unreachable", "detail": str(exc)}
            payload["console"] = "degraded"
        return payload

    @app.get("/api/state")
    async def state(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        try:
            return await resolved.state(limit=limit)
        except GatewayUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/api/requests/{request_id}")
    async def request_detail(request_id: str) -> dict[str, Any]:
        try:
            return await resolved.request_detail(request_id)
        except GatewayUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/approvals/{approval_id}/approve")
    async def approve(approval_id: str, body: ReviewAction) -> dict[str, Any]:
        try:
            return await resolved.approve(approval_id, body.reviewer, body.note)
        except GatewayUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/approvals/{approval_id}/reject")
    async def reject(approval_id: str, body: ReviewAction) -> dict[str, Any]:
        try:
            return await resolved.reject(approval_id, body.reviewer, body.note)
        except GatewayUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/demo/run")
    async def demo_run() -> dict[str, Any]:
        try:
            return await resolved.run_demo()
        except GatewayUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app
