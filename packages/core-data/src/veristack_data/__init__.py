"""Stage 1 adapter over the pinned DataSentry core.

The upstream implementation lives in ``datasentry_core`` and ``datasentry`` and
is copied verbatim from DataSentry origin/main (e4ea52b8b5e8). This module is the
only supported entry point for Veristack; it deliberately exposes a small,
side-effect-free surface so the unified CLI and MCP server never duplicate
domain logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from datasentry import DataSentry


@dataclass(frozen=True)
class ScanSummary:
    scan_id: str
    dataset_id: str
    dataset_path: str
    overall: float
    dimensions: dict[str, float] = field(default_factory=dict)
    issue_count: int = 0
    severity_counts: dict[str, int] = field(default_factory=dict)
    issue_types: dict[str, int] = field(default_factory=dict)
    detector_count: int = 0
    workspace: str = ""
    dataset_fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "scan_id": self.scan_id,
            "dataset_id": self.dataset_id,
            "dataset_path": self.dataset_path,
            "overall": self.overall,
            "dimensions": dict(self.dimensions),
            "issue_count": self.issue_count,
            "severity_counts": dict(self.severity_counts),
            "issue_types": dict(self.issue_types),
            "detector_count": self.detector_count,
            "workspace": self.workspace,
            "dataset_fingerprint": self.dataset_fingerprint,
        }


def _client(workspace: Path, *, enforce_containment: bool) -> DataSentry:
    return DataSentry(
        project=workspace,
        enforce_scan_containment=enforce_containment,
        surface="mcp",
    )


def scan_dataset(
    path: str | Path,
    *,
    workspace: str | Path | None = None,
    enforce_containment: bool = True,
) -> ScanSummary:
    """Run the full deterministic DataSentry pipeline and return a compact summary."""
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"data source not found: {source}")
    ws = Path(workspace).expanduser().resolve() if workspace else source.parent
    ws.mkdir(parents=True, exist_ok=True)
    client = _client(ws, enforce_containment=enforce_containment)
    try:
        scan, runs, issues = client.scan_file(str(source))
        score = client.quality_score(scan.id)
        dims = {
            str(key): float(value)
            for key, value in (score.dimensions if score is not None else {}).items()
            if value is not None
        }
        counts: dict[str, int] = {}
        types: dict[str, int] = {}
        for issue in issues:
            name = issue.severity.value if hasattr(issue.severity, "value") else str(issue.severity)
            counts[name] = counts.get(name, 0) + 1
            issue_type = str(issue.issue_type)
            types[issue_type] = types.get(issue_type, 0) + 1
        return ScanSummary(
            scan_id=scan.id,
            dataset_id=scan.dataset_id,
            dataset_path=str(source),
            overall=float(score.overall) if score is not None else 0.0,
            dimensions=dims,
            issue_count=len(issues),
            severity_counts=counts,
            issue_types=types,
            detector_count=len(runs),
            workspace=str(ws),
            dataset_fingerprint=_fingerprint_of(scan),
        )
    finally:
        client.close()


def _fingerprint_of(scan: Any) -> str:
    """Content fingerprint for a completed scan (file bytes or remote content hash)."""
    fingerprint = getattr(scan, "fingerprint", None)
    if fingerprint is None:
        return ""
    for value in (
        getattr(fingerprint, "content_sample_hash", None),
        getattr(fingerprint, "file_sha256", None),
        getattr(fingerprint, "schema_hash", None),
    ):
        if isinstance(value, str) and value:
            return value
    return ""


def redact_source(source: str) -> str:
    """Strip credentials from a DSN before it can reach a report or an artifact."""
    if "://" not in source:
        return source
    scheme, rest = source.split("://", 1)
    if "@" not in rest:
        return source
    credentials, tail = rest.rsplit("@", 1)
    user = credentials.split(":", 1)[0]
    return f"{scheme}://{user}:***@{tail}"


def build_source_spec(
    source: str,
    *,
    table_name: str | None = None,
    s3_endpoint: str | None = None,
    schema: str | None = None,
) -> Any:
    """Map a CLI ``--source`` value onto an explicit data-source spec.

    Kept in one place so the CLI, the Airflow operator and the dbt sidecar all
    resolve a URI the same way; a URI that nobody can open is rejected here
    rather than half-read as a local path.
    """
    from datasentry_core.connectors.spec import DataSourceSpec, DataSourceType

    lowered = source.lower()
    dataset_id = table_name or source.rsplit("/", 1)[-1] or "dataset"
    if lowered.startswith(("postgresql://", "postgres://")):
        options: dict[str, Any] = {"dsn": source, "dataset_id": dataset_id}
        if schema:
            options["schema"] = schema
        return DataSourceSpec(
            source_type=DataSourceType.POSTGRESQL,
            table_name=table_name,
            options=options,
        )
    if lowered.startswith("mysql://"):
        return DataSourceSpec(
            source_type=DataSourceType.MYSQL,
            table_name=table_name,
            options={"dsn": source, "dataset_id": dataset_id},
        )
    if lowered.startswith("iceberg://"):
        return DataSourceSpec(
            source_type=DataSourceType.ICEBERG,
            path=source[len("iceberg://"):],
            options={"dataset_id": dataset_id},
        )
    if lowered.startswith(("s3://", "gs://", "az://")):
        is_metadata = lowered.endswith("metadata.json") or "/metadata/" in lowered
        options = {"dataset_id": dataset_id}
        if s3_endpoint:
            options["s3_endpoint"] = s3_endpoint
            options["s3_url_style"] = "path"
            options["s3_use_ssl"] = "false"
        source_type = DataSourceType.ICEBERG if is_metadata else DataSourceType.OBJECT_STORE
        return DataSourceSpec(source_type=source_type, path=source, options=options)
    raise ValueError(
        f"unsupported --source value: {redact_source(source)} "
        "(expected postgresql://, mysql://, s3://, gs:// or az://)"
    )


def scan_source(
    source: str | Path,
    *,
    table_name: str | None = None,
    workspace: str | Path | None = None,
    s3_endpoint: str | None = None,
    schema: str | None = None,
    enforce_containment: bool = True,
) -> ScanSummary:
    """Scan a local path, a remote DSN or an object-store URI through one entry point.

    Local files keep the v1 ``scan_file`` route; directories and remote sources
    go through ``scan_spec`` with an explicitly built connector spec, so
    connector choice is never inferred from a string a client controls.
    """
    from datasentry_core.connectors.spec import DataSourceSpec, DataSourceType

    text = str(source)
    if "://" in text:
        return scan_spec(
            source=text,
            table_name=table_name,
            workspace=workspace,
            s3_endpoint=s3_endpoint,
            schema=schema,
        )
    path = Path(text).expanduser()
    if path.is_file() and path.name.endswith("metadata.json"):
        from datasentry_core.connectors.spec import DataSourceSpec, DataSourceType

        spec = DataSourceSpec(
            source_type=DataSourceType.ICEBERG,
            path=str(path.resolve()),
            options={"dataset_id": path.parent.parent.name or path.stem},
        )
        return _scan_explicit(spec, label=str(path), workspace=workspace)
    if path.is_dir():
        spec = DataSourceSpec(
            source_type=DataSourceType.OBJECT_STORE,
            path=str(path.resolve()),
            options={"dataset_id": path.name},
        )
        return _scan_explicit(
            spec,
            label=str(path),
            workspace=workspace or path.parent,
        )
    return scan_dataset(path, workspace=workspace, enforce_containment=enforce_containment)


def scan_spec(
    *,
    source: str,
    table_name: str | None = None,
    workspace: str | Path | None = None,
    s3_endpoint: str | None = None,
    schema: str | None = None,
) -> ScanSummary:
    """Scan with an explicitly constructed spec (postgres/mysql/object store/iceberg)."""
    spec = build_source_spec(source, table_name=table_name, s3_endpoint=s3_endpoint, schema=schema)
    return _scan_explicit(spec, label=redact_source(source), workspace=workspace)


def _scan_explicit(spec: Any, *, label: str, workspace: str | Path | None) -> ScanSummary:
    ws = Path(workspace).expanduser().resolve() if workspace else Path.cwd()
    ws.mkdir(parents=True, exist_ok=True)
    client = _client(ws, enforce_containment=False)
    dataset_id = str(spec.options.get("dataset_id") or spec.table_name or "dataset")
    try:
        scan, runs, issues = client.scan_spec(spec, dataset_id=dataset_id)
        score = client.quality_score(scan.id)
        dims = {
            str(key): float(value)
            for key, value in (score.dimensions if score is not None else {}).items()
            if value is not None
        }
        counts: dict[str, int] = {}
        types: dict[str, int] = {}
        for issue in issues:
            name = issue.severity.value if hasattr(issue.severity, "value") else str(issue.severity)
            counts[name] = counts.get(name, 0) + 1
            issue_type = str(issue.issue_type)
            types[issue_type] = types.get(issue_type, 0) + 1
        return ScanSummary(
            scan_id=scan.id,
            dataset_id=scan.dataset_id,
            dataset_path=label,
            overall=float(score.overall) if score is not None else 0.0,
            dimensions=dims,
            issue_count=len(issues),
            severity_counts=counts,
            issue_types=types,
            detector_count=len(runs),
            workspace=str(ws),
            dataset_fingerprint=_fingerprint_of(scan),
        )
    finally:
        client.close()


def detector_timings(scan_id: str, *, workspace: str | Path) -> list[dict[str, Any]]:
    """Return per-detector wall times recorded by the pinned DataSentry core."""
    ws = Path(workspace).expanduser().resolve()
    client = _client(ws, enforce_containment=False)
    try:
        runs = client.get_detector_runs(scan_id)
        records = [
            {
                "detector_id": run.detector_id,
                "duration_ms": int(run.duration_ms),
                "rows_scanned": int(run.rows_scanned),
                "issues_candidates": int(run.issues_candidates),
                "status": str(run.status),
            }
            for run in runs
        ]
        return sorted(records, key=lambda item: item["duration_ms"], reverse=True)
    finally:
        client.close()


def list_issue_ids(
    scan_id: str,
    *,
    workspace: str | Path,
    severity_at_least: str | None = None,
) -> list[str]:
    """Return issue ids from the pinned DataSentry store for one completed scan."""
    ws = Path(workspace).expanduser().resolve()
    client = _client(ws, enforce_containment=False)
    try:
        issues = client.list_issues(
            scan_run_id=scan_id,
            severity_at_least=severity_at_least,
        )
        return [issue.id for issue in issues]
    finally:
        client.close()


def propose_repair(
    issue_id: str,
    source_path: str | Path,
    *,
    workspace: str | Path,
) -> dict[str, Any] | None:
    """Propose a deterministic repair. Never writes to the source file."""
    ws = Path(workspace).expanduser().resolve()
    client = _client(ws, enforce_containment=False)
    try:
        proposal = client.repair_propose(issue_id, source_path)
        if proposal is None:
            return None
        return {
            "issue_id": issue_id,
            "operation": str(getattr(proposal, "operation", "unknown")),
            "estimated_rows_changed": int(getattr(proposal, "estimated_rows_changed", 0)),
            "rationale": str(getattr(proposal, "rationale", "")),
        }
    finally:
        client.close()


def apply_repair(
    issue_id: str,
    source_path: str | Path,
    *,
    workspace: str | Path,
) -> dict[str, Any]:
    """Apply a repair to a copy and keep rollback artifacts. Requires an explicit caller."""
    ws = Path(workspace).expanduser().resolve()
    client = _client(ws, enforce_containment=False)
    try:
        run = client.repair_apply(issue_id, source_path, workspace=ws)
        return {
            "run_id": run.id,
            "status": str(run.status),
            "rows_changed": int(getattr(run, "rows_changed", 0)),
            "source_scan_run_id": str(getattr(run, "source_scan_run_id", "")),
        }
    finally:
        client.close()
