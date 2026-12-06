"""Gateway-only tool backend over the deterministic Veristack MCP surface.

Three properties matter here:

1. **The unguarded stdio surface does not grow.** ``veristack mcp`` still exposes
   exactly its four tools; the tools below exist only behind the gateway, where
   every call is policy-checked and approved.
2. **The legacy ``confirm=true`` escape hatch is closed.** ``propose_safe_repair``
   is always executed with ``confirm=False`` on this path, so an agent cannot
   bypass the approval queue by setting a flag.
3. **Agents never handle credentials.** Remote scans take a ``connection_ref``
   naming an environment variable that starts with ``VERISTACK_``; a literal DSN
   in the arguments is rejected. The resolved DSN never leaves this module, and
   the connector layer scrubs it from error text.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from veristack_data import apply_repair
from veristack_data import scan_source as scan_remote_source

from .mcp import _TOOLS, dispatch

_CONNECTION_REF_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,64}$")
_ALLOWED_REF_PREFIX = "VERISTACK_"
_DB_PREFIXES = ("postgresql://", "postgres://", "mysql://")

APPLY_REPAIR_TOOL: dict[str, Any] = {
    "name": "apply_repair",
    "description": (
        "Apply a proposed repair to a copy, keeping rollback artifacts. The gateway "
        "requires a passing quality gate and a human approval before this executes."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "issue_id": {"type": "string"},
            "source_path": {"type": "string"},
            "workspace": {"type": "string"},
        },
        "required": ["issue_id", "source_path"],
    },
}

PUBLISH_DECISION_TOOL: dict[str, Any] = {
    "name": "publish_decision",
    "description": (
        "Publish an immutable automated-decision record for a dataset. Gated on "
        "quality, confounding and conformal certification evidence. Address the target "
        "either by a local dataset_path, by connection_ref + table (+schema), or by an "
        "object-store uri."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "dataset_path": {"type": "string"},
            "connection_ref": {"type": "string"},
            "table": {"type": "string"},
            "schema": {"type": "string"},
            "uri": {"type": "string"},
            "run_id": {"type": "string"},
            "decision": {"type": "string"},
            "note": {"type": "string"},
        },
        "required": ["run_id", "decision"],
    },
}

SCAN_SOURCE_TOOL: dict[str, Any] = {
    "name": "scan_source",
    "description": (
        "Scan a remote warehouse table or object-store prefix so its evidence enters "
        "this gateway's ledger. Credentials are referenced, never supplied: "
        "connection_ref is the name of a VERISTACK_* environment variable holding the "
        "DSN. Use uri for credential-free s3://, gs://, az:// or Iceberg metadata."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "connection_ref": {
                "type": "string",
                "description": "Environment variable name starting with VERISTACK_",
            },
            "table": {"type": "string"},
            "schema": {"type": "string"},
            "uri": {"type": "string"},
            "dataset_id": {"type": "string"},
        },
        "required": [],
    },
}


def _text(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, sort_keys=True)}],
        "isError": is_error,
    }


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _qualified_table(arguments: dict[str, Any]) -> str:
    table = str(arguments.get("table"))
    schema = arguments.get("schema")
    return f"{schema}.{table}" if isinstance(schema, str) and schema else f"public.{table}"


class GovernedBackend:
    def __init__(self, project: str | Path) -> None:
        self.project = Path(project).expanduser().resolve()
        self.decisions_dir = self.project / "decisions"
        self.remote_workspace = self.project / "warehouse-scans"

    def list_tools(self) -> list[dict[str, Any]]:
        return [*_TOOLS, APPLY_REPAIR_TOOL, PUBLISH_DECISION_TOOL, SCAN_SOURCE_TOOL]

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "propose_safe_repair":
            guarded = {**arguments, "confirm": False}
            return dispatch(name, guarded, self.project)
        if name == "apply_repair":
            return self._apply_repair(arguments)
        if name == "publish_decision":
            return self._publish_decision(arguments)
        if name == "scan_source":
            return self._scan_source(arguments)
        return dispatch(name, arguments, self.project)

    # -- writes ---------------------------------------------------------

    def _apply_repair(self, arguments: dict[str, Any]) -> dict[str, Any]:
        source = Path(str(arguments["source_path"])).expanduser().resolve()
        if not _inside(source, self.project):
            return _text(
                {"error": "PathRefusal", "message": f"{source} is outside {self.project}"},
                is_error=True,
            )
        try:
            result = apply_repair(
                str(arguments["issue_id"]),
                source,
                workspace=Path(str(arguments.get("workspace") or source.parent)),
            )
        except Exception as exc:
            return _text({"error": type(exc).__name__, "message": str(exc)}, is_error=True)
        return _text(result)

    def _publish_decision(self, arguments: dict[str, Any]) -> dict[str, Any]:
        run_id = str(arguments["run_id"])
        safe_run_id = "".join(ch for ch in run_id if ch.isalnum() or ch in "-._")[:120]
        if not safe_run_id:
            return _text({"error": "ValueError", "message": "run_id is empty"}, is_error=True)

        has_path = bool(arguments.get("dataset_path"))
        has_ref = bool(arguments.get("connection_ref")) and bool(arguments.get("table"))
        has_uri = bool(arguments.get("uri"))
        if sum((has_path, has_ref, has_uri)) != 1:
            return _text(
                {
                    "error": "InvalidTarget",
                    "message": (
                        "address the dataset with exactly one of: dataset_path, "
                        "connection_ref + table, or uri"
                    ),
                },
                is_error=True,
            )

        dataset_sha256: str | None = None
        if has_path:
            dataset = Path(str(arguments["dataset_path"])).expanduser().resolve()
            if not _inside(dataset, self.project):
                return _text(
                    {"error": "PathRefusal", "message": f"{dataset} is outside {self.project}"},
                    is_error=True,
                )
            if not dataset.is_file():
                return _text(
                    {"error": "FileNotFoundError", "message": f"{dataset} not found"}, is_error=True
                )
            digest = hashlib.sha256()
            with dataset.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            dataset_sha256 = digest.hexdigest()
            target: dict[str, Any] = {"kind": "local", "dataset_path": str(dataset)}
        elif has_ref:
            ref = str(arguments["connection_ref"])
            problem = self._connection_problem(ref)
            if problem is not None:
                return _text({"error": "ConnectionRefRefused", "message": problem}, is_error=True)
            target = {"kind": "db", "connection_ref": ref, "table": _qualified_table(arguments)}
        else:
            uri = str(arguments["uri"])
            if "://" not in uri:
                return _text(
                    {"error": "InvalidTarget", "message": "uri must be an object-store URI"},
                    is_error=True,
                )
            target = {"kind": "object", "uri": uri}

        self.decisions_dir.mkdir(parents=True, exist_ok=True)
        record_path = self.decisions_dir / f"{safe_run_id}.json"
        if record_path.exists():
            return _text(
                {
                    "error": "ImmutableRecordExists",
                    "message": f"decision record already exists: {record_path}",
                },
                is_error=True,
            )
        record = {
            "run_id": run_id,
            "target": target,
            "dataset_sha256": dataset_sha256,
            "decision": str(arguments["decision"]),
            "note": str(arguments.get("note", "")),
            "published_at": datetime.now(UTC).isoformat(),
        }
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=self.decisions_dir, delete=False
        ) as handle:
            json.dump(record, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            temporary = Path(handle.name)
        os.replace(temporary, record_path)
        return _text(
            {
                "status": "published",
                "record_path": str(record_path),
                "dataset_sha256": dataset_sha256,
                "target": target,
                "run_id": run_id,
            }
        )

    # -- remote scans ---------------------------------------------------

    def _connection_problem(self, ref: str) -> str | None:
        if not _CONNECTION_REF_RE.match(ref):
            return "connection_ref must look like VERISTACK_PG_DSN (A-Z, 0-9, underscore)"
        if not ref.startswith(_ALLOWED_REF_PREFIX):
            return (
                f"connection_ref must start with {_ALLOWED_REF_PREFIX}; refusing to read "
                "unrelated environment variables"
            )
        value = os.environ.get(ref)
        if not value:
            return f"environment variable {ref} is not set on the gateway"
        if not value.startswith(_DB_PREFIXES):
            return f"environment variable {ref} does not hold a postgres/mysql DSN"
        return None

    def _scan_source(self, arguments: dict[str, Any]) -> dict[str, Any]:
        ref = arguments.get("connection_ref")
        uri = arguments.get("uri")
        if bool(ref) == bool(uri):
            return _text(
                {
                    "error": "InvalidTarget",
                    "message": "pass exactly one of connection_ref (with table) or uri",
                },
                is_error=True,
            )
        try:
            if ref:
                ref_text = str(ref)
                problem = self._connection_problem(ref_text)
                if problem is not None:
                    return _text(
                        {"error": "ConnectionRefRefused", "message": problem}, is_error=True
                    )
                table = arguments.get("table")
                if not isinstance(table, str) or not table:
                    return _text(
                        {"error": "InvalidTarget", "message": "connection_ref requires a table"},
                        is_error=True,
                    )
                schema = arguments.get("schema")
                summary = scan_remote_source(
                    os.environ[ref_text],
                    table_name=table,
                    schema=str(schema) if isinstance(schema, str) and schema else None,
                    workspace=self.remote_workspace,
                )
                qualified = _qualified_table(arguments)
                key = f"db:{ref_text}:{qualified}"
                target: dict[str, Any] = {
                    "kind": "db",
                    "connection_ref": ref_text,
                    "table": qualified,
                }
            else:
                uri_text = str(uri)
                allowed = uri_text.startswith(("s3://", "gs://", "az://", "iceberg://")) or uri_text.endswith(
                    "metadata.json"
                )
                if not allowed:
                    return _text(
                        {
                            "error": "InvalidTarget",
                            "message": "uri must be s3://, gs://, az:// or an Iceberg metadata path",
                        },
                        is_error=True,
                    )
                summary = scan_remote_source(
                    uri_text,
                    workspace=self.remote_workspace,
                    s3_endpoint=os.environ.get("VERISTACK_S3_ENDPOINT"),
                )
                key = f"object:{uri_text}"
                target = {"kind": "object", "uri": uri_text}
        except Exception as exc:  # the gateway returns a tool error, never a crash
            return _text({"error": type(exc).__name__, "message": str(exc)}, is_error=True)
        return _text(
            {
                "status": "scanned",
                "scan_id": summary.scan_id,
                "dataset_id": summary.dataset_id,
                "dataset_path": summary.dataset_path,
                "dataset_key": key,
                "target": target,
                "overall": summary.overall,
                "dimensions": summary.dimensions,
                "issue_count": summary.issue_count,
                "severity_counts": summary.severity_counts,
                "issue_types": summary.issue_types,
                "detector_count": summary.detector_count,
                "dataset_fingerprint": summary.dataset_fingerprint,
            }
        )
