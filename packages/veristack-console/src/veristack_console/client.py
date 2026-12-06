"""Typed HTTP client for the gateway control-plane API.

The console never writes the gateway database directly: one writer keeps the
audit chain linear and the approval state machine honest.
"""

from __future__ import annotations

from typing import Any

import httpx


class GatewayUnavailable(RuntimeError):
    """Raised when the gateway cannot be reached or returns a transport error."""


class GatewayClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self._timeout,
            transport=self._transport,
        )

    async def _request(
        self, method: str, path: str, *, json: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        try:
            async with self._client() as client:
                response = await client.request(method, path, json=json)
        except httpx.HTTPError as exc:
            raise GatewayUnavailable(f"gateway unreachable at {self.base_url}: {exc}") from exc
        if response.status_code >= 500:
            raise GatewayUnavailable(f"gateway returned {response.status_code}: {response.text[:200]}")
        if response.status_code >= 400:
            detail = response.text
            raise ValueError(f"gateway rejected the request ({response.status_code}): {detail}")
        payload = response.json()
        if not isinstance(payload, dict):
            raise GatewayUnavailable("gateway returned a non-object payload")
        return payload

    async def state(self, limit: int = 100) -> dict[str, Any]:
        return await self._request("GET", f"/api/state?limit={limit}")

    async def health(self) -> dict[str, Any]:
        return await self._request("GET", "/healthz")

    async def approve(self, approval_id: str, reviewer: str, note: str = "") -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/approvals/{approval_id}/approve",
            json={"reviewer": reviewer, "note": note},
        )

    async def reject(self, approval_id: str, reviewer: str, note: str = "") -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/approvals/{approval_id}/reject",
            json={"reviewer": reviewer, "note": note},
        )

    async def request_detail(self, request_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/requests/{request_id}")

    async def call_tool(
        self, tool: str, arguments: dict[str, Any], *, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if idempotency_key:
            meta["idempotency_key"] = idempotency_key
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments, "_meta": meta},
        }
        result = await self._request("POST", "/mcp", json=payload)
        content = result.get("result") or {}
        return content

    async def run_demo(self) -> dict[str, Any]:
        return await self._request("POST", "/demo/run")
