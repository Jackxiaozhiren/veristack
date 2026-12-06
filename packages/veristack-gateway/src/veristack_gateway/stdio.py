"""Newline-delimited JSON-RPC over stdio, for MCP clients that spawn a process."""

from __future__ import annotations

import json
import sys

from .proxy import GatewayProxy
from .rpc import handle_message


def serve_stdio(proxy: GatewayProxy) -> int:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            print(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"parse error: {exc}"},
                    }
                ),
                flush=True,
            )
            continue
        response = handle_message(proxy, message)
        if response is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)
    return 0
