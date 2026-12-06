"""JSON-RPC 2.0 over MCP, shared by the stdio and HTTP transports.

The gateway is stateless per request (no session state, no sticky affinity): the
only durable state is the approval queue, the evidence cache and the ledger. That
is what lets the HTTP transport be horizontally scalable behind a load balancer.
"""

from __future__ import annotations

from typing import Any

from .proxy import GatewayProxy

SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = SUPPORTED_PROTOCOLS[0]
SERVER_NAME = "veristack-gateway"


def _result(request_id: Any, payload: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": payload}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle_message(proxy: GatewayProxy, message: dict[str, Any]) -> dict[str, Any] | None:
    """Handle one JSON-RPC message; ``None`` means "notification, no response"."""
    request_id = message.get("id")
    method = str(message.get("method", ""))
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(request_id, -32602, "params must be an object")
    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        requested = str(params.get("protocolVersion", DEFAULT_PROTOCOL))
        protocol = requested if requested in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
        return _result(
            request_id,
            {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": "2.0.0"},
                "instructions": (
                    "Every tool call is resolved against veristack.policy.yaml. Reads may pass; "
                    "writes may pause for approval; unsafe writes are refused in code. A refusal "
                    "carries a reason_code and remediation."
                ),
            },
        )
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(request_id, {"tools": proxy.list_tools()})
    if method == "tools/call":
        name = str(params.get("name", ""))
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _error(request_id, -32602, "arguments must be an object")
        meta = params.get("_meta") or {}
        traceparent = None
        idempotency_key = None
        if isinstance(meta, dict):
            traceparent = meta.get("traceparent")
            idempotency_key = meta.get("idempotency_key")
        outcome = proxy.call(
            name,
            dict(arguments),
            traceparent=str(traceparent) if traceparent else None,
            idempotency_key=str(idempotency_key) if idempotency_key else None,
        )
        return _result(request_id, outcome.legacy_tool_payload())
    return _error(request_id, -32601, f"method not found: {method}")
