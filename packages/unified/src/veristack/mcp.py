"""Unified stdio MCP server with a four-tool deterministic surface.

Wire protocol: newline-delimited JSON-RPC 2.0 (MCP 2024-11-05 core subset).
Safety rule: AI may propose; deterministic rules validate; conformal bounds
gate; humans approve state-changing actions via an explicit ``confirm`` flag.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from veristack_data import apply_repair

from .contracts import CertificationRequest, Decision
from .pipeline import analyze, certify_records, scan, verify

_PROTOCOL = "2024-11-05"

_TOOLS: list[dict[str, Any]] = [
    {
        "name": "scan_data_quality",
        "description": "Run deterministic DataSentry detection and return a quality score with a gate decision.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "workspace": {"type": "string"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "propose_safe_repair",
        "description": "Propose a repair; with confirm=true apply it to a copy with rollback artifacts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "issue_id": {"type": "string"},
                "source_path": {"type": "string"},
                "workspace": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["issue_id", "source_path"],
        },
    },
    {
        "name": "run_verifiable_analysis",
        "description": "Analyze a quality-gated dataset and emit an evidence graph plus a report.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "task": {"type": "string"},
                "run_id": {"type": "string"},
                "treatment": {"type": "string"},
                "outcome": {"type": "string"},
            },
            "required": ["path", "task"],
        },
    },
    {
        "name": "certify_automation_rate",
        "description": "Apply a split-conformal gate and return CERTIFIED or NOT_CERTIFIABLE.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "calibration_path": {"type": "string"},
                "evaluation_path": {"type": "string"},
                "beta": {"type": "number", "default": 0.05},
            },
            "required": ["calibration_path", "evaluation_path"],
        },
    },
]


class PathRefusal(ValueError):
    """Raised when a tool argument escapes the configured project workspace."""


def resolve_allowed(path: str, project: Path | None) -> Path:
    """Resolve a path and confine it to the project workspace when one is set."""
    resolved = Path(path).expanduser().resolve()
    if project is not None:
        root = Path(project).expanduser().resolve()
        if not resolved.is_relative_to(root):
            raise PathRefusal(f"path {resolved} is outside project workspace {root}")
    return resolved


def _read_decisions(path: Path) -> list[Decision]:
    records: list[Decision] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                records.append(Decision(**json.loads(line)))
    return records


def _text(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "isError": is_error,
    }


def dispatch(name: str, arguments: dict[str, Any], project: Path | None) -> dict[str, Any]:
    """Dispatch one tool call. Kept separate from I/O so it is directly testable."""
    try:
        if name == "scan_data_quality":
            path = resolve_allowed(str(arguments["path"]), project)
            workspace = Path(arguments["workspace"]).expanduser().resolve() if arguments.get("workspace") else path.parent
            artifact = scan(path, workspace=workspace)
            return _text(artifact.model_dump(mode="json"))

        if name == "propose_safe_repair":
            if arguments.get("confirm") is not True:
                return _text(
                    {
                        "status": "PROPOSAL_ONLY",
                        "message": "No write performed. Re-call with confirm=true to apply to a copy.",
                        "issue_id": arguments.get("issue_id"),
                    }
                )
            source = resolve_allowed(str(arguments["source_path"]), project)
            workspace = Path(arguments["workspace"]).expanduser().resolve() if arguments.get("workspace") else source.parent
            repair_result = apply_repair(str(arguments["issue_id"]), source, workspace=workspace)
            return _text(repair_result)

        if name == "run_verifiable_analysis":
            path = resolve_allowed(str(arguments["path"]), project)
            artifact = scan(path, workspace=path.parent)
            verified = verify(artifact)
            analysis_result = analyze(
                verified,
                str(arguments["task"]),
                run_id=str(arguments.get("run_id", "veristack-mcp")),
                treatment=arguments.get("treatment"),
                outcome=arguments.get("outcome"),
            )
            return _text(
                {
                    "evidence_graph": analysis_result.graph.model_dump(mode="json"),
                    "report_markdown": analysis_result.report_markdown,
                }
            )

        if name == "certify_automation_rate":
            calibration = _read_decisions(resolve_allowed(str(arguments["calibration_path"]), project))
            evaluation = _read_decisions(resolve_allowed(str(arguments["evaluation_path"]), project))
            request = CertificationRequest(beta=float(arguments.get("beta", 0.05)))
            certification_result = certify_records(calibration, evaluation, request)
            return _text(certification_result.model_dump(mode="json"))

        return _text({"error": f"unknown tool: {name}"}, is_error=True)
    except Exception as exc:  # MCP must return a tool error, never crash the stdio loop.
        return _text({"error": type(exc).__name__, "message": str(exc)}, is_error=True)


def handle_message(message: dict[str, Any], project: Path | None) -> dict[str, Any] | None:
    """Handle one JSON-RPC message and return the response, if any."""
    request_id = message.get("id")
    method = str(message.get("method", ""))
    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": _PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "veristack", "version": "1.0.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": _TOOLS}}
    if method == "tools/call":
        params = message.get("params") or {}
        result = dispatch(str(params.get("name", "")), dict(params.get("arguments") or {}), project)
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def run_mcp(*, project: str | Path | None = None) -> int:
    root = Path(project).expanduser().resolve() if project else Path.cwd().resolve()
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
            response = handle_message(message, root)
        except json.JSONDecodeError as exc:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"parse error: {exc}"},
            }
        if response is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)
    return 0
