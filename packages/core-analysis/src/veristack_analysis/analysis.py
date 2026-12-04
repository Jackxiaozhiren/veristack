"""Deterministic, LLM-free analysis that emits an evidence graph and a report.

The evidence model and the guardrails come from data-science-agent (MIT); this
module adds a local, reproducible analyzer so Veristack can demonstrate the
Detect -> Analyze -> Certify contract without an external API key.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from .evidence import EvidenceEdge, EvidenceGraph, EvidenceNode, InsightNode
from .guardrails import guardrail_checks, rewrite_unsupported_claim

_NUMERIC_TYPES = ("INTEGER", "BIGINT", "DOUBLE", "FLOAT", "DECIMAL", "HUGEINT", "REAL")


@dataclass(frozen=True)
class AnalysisResult:
    graph: EvidenceGraph
    report_markdown: str
    row_count: int
    column_count: int
    dataset_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "graph": self.graph.model_dump(mode="json"),
            "report_markdown": self.report_markdown,
            "row_count": self.row_count,
            "column_count": self.column_count,
            "dataset_sha256": self.dataset_sha256,
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _quote(column: str) -> str:
    return '"' + column.replace('"', '""') + '"'


def _one(connection: Any, sql: str) -> tuple[Any, ...]:
    row = connection.execute(sql).fetchone()
    if row is None:
        raise RuntimeError(f"query returned no rows: {sql}")
    return tuple(row)


def _reader(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".csv", ".tsv"}:
        delim = "\t" if suffix == ".tsv" else ","
        return f"read_csv_auto('{path}', delim='{delim}', header=true)"
    if suffix in {".parquet", ".pq"}:
        return f"read_parquet('{path}')"
    if suffix in {".jsonl", ".ndjson"}:
        return f"read_json_auto('{path}', format='newline_delimited')"
    raise ValueError(f"unsupported analysis source: {path.suffix or '(none)'}")


def analyze_dataset(
    path: str | Path,
    task: str,
    *,
    run_id: str,
    quality_scan_id: str | None = None,
    treatment: str | None = None,
    outcome: str | None = None,
) -> AnalysisResult:
    """Analyze a verified dataset and produce a traceable evidence graph."""
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"data source not found: {source}")
    reader = _reader(source)
    connection = duckdb.connect()
    try:
        description = connection.execute(f"DESCRIBE SELECT * FROM {reader}").fetchall()
        columns = [str(row[0]) for row in description]
        types = [str(row[1]).upper() for row in description]
        row_count = int(_one(connection, f"SELECT count(*) FROM {reader}")[0])

        nodes: list[EvidenceNode] = []
        for index, (column, column_type) in enumerate(zip(columns, types, strict=True), start=1):
            quoted = _quote(column)
            null_count = int(
                _one(connection, f"SELECT count(*) FROM {reader} WHERE {quoted} IS NULL")[0]
            )
            distinct_count = int(
                _one(connection, f"SELECT count(DISTINCT {quoted}) FROM {reader}")[0]
            )
            result: dict[str, Any] = {
                "null_count": null_count,
                "null_ratio": round(null_count / row_count, 6) if row_count else 0.0,
                "distinct_count": distinct_count,
                "column_type": column_type,
            }
            if any(token in column_type for token in _NUMERIC_TYPES):
                statistics = _one(
                    connection,
                    f"SELECT avg({quoted}), stddev_samp({quoted}) FROM {reader}",
                )
                result["mean"] = float(statistics[0]) if statistics[0] is not None else None
                result["stddev"] = float(statistics[1]) if statistics[1] is not None else None
            node_id = f"ev-{index:03d}"
            nodes.append(
                EvidenceNode(
                    id=node_id,
                    claim=f"Column {column} profile over {row_count} rows",
                    source_type="sql",
                    source_id=f"sql-{index:03d}",
                    result=result,
                )
            )
        records: list[dict[str, Any]] | None = None
        if treatment is not None and outcome is not None:
            # Deterministic bounded read: the first 5,000 rows, never a random
            # sample, so the same file always yields the same screening result.
            sampled = connection.execute(f"SELECT * FROM {reader} LIMIT 5000").fetchall()
            records = [dict(zip(columns, row, strict=True)) for row in sampled]
    finally:
        connection.close()

    checks = guardrail_checks(
        task,
        columns,
        records=records,
        treatment=treatment,
        outcome=outcome,
    )
    all_passed = all(bool(check["passed"]) for check in checks)
    insight = InsightNode(
        id="ins-001",
        finding=rewrite_unsupported_claim(
            f"Dataset has {row_count} rows and {len(columns)} columns.",
            has_causal_evidence=False,
        ),
        evidence_ids=[node.id for node in nodes],
        magnitude=f"{row_count} rows",
        limitation="Descriptive statistics only; no causal identification performed.",
    )
    graph = EvidenceGraph(
        run_id=run_id,
        dataset_id=source.stem,
        dataset_path=str(source),
        dataset_sha256=_sha256(source),
        quality_scan_id=quality_scan_id,
        nodes=nodes,
        insights=[insight],
        edges=[EvidenceEdge(from_id=node.id, to_id=insight.id) for node in nodes],
        guardrail_results=checks,
        critic_verdict="pass" if all_passed and bool(nodes) else "revise",
        task=task,
    )

    lines = [
        f"# Analysis report: {source.stem}",
        "",
        f"- Run: `{run_id}`",
        f"- Rows: {row_count}; columns: {len(columns)}",
        f"- Quality scan: `{quality_scan_id or 'not supplied'}`",
        f"- Critic verdict: **{graph.critic_verdict}**",
        "",
        "## Guardrails",
        "",
    ]
    for check in checks:
        lines.append(f"- {check['name']}: {'PASS' if check['passed'] else 'REVIEW'} - {check['detail']}")
    lines.extend(["", "## Evidence", ""])
    for node in nodes:
        lines.append(f"- `{node.id}` {node.claim}: {node.result}")
    lines.extend(["", "## Insight", "", insight.finding, "", insight.limitation or "", ""])

    return AnalysisResult(
        graph=graph,
        report_markdown="\n".join(lines),
        row_count=row_count,
        column_count=len(columns),
        dataset_sha256=graph.dataset_sha256 or "",
    )
