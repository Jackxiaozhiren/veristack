"""Framework-agnostic gate logic shared by the Airflow operator and the dbt sidecar.

These helpers are deliberately tiny: they call the same ``veristack.scan`` entry
point the CLI uses, return a typed result, and turn a failure into a non-zero
exit at the boundary. No orchestrator-specific behaviour leaks in here, which is
why both integrations can be tested without Airflow or dbt installed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from veristack.pipeline import scan


class GateFailure(RuntimeError):
    """Raised by :func:`enforce` when the data-quality gate refuses a pipeline."""

    def __init__(self, result: GateResult) -> None:
        super().__init__(result.reason)
        self.result = result


@dataclass(frozen=True)
class GateResult:
    passed: bool
    scan_id: str
    dataset_id: str
    overall: float
    critical: int
    min_score: float
    reason: str
    issue_count: int = 0
    severity_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "scan_id": self.scan_id,
            "dataset_id": self.dataset_id,
            "overall": round(self.overall, 4),
            "critical": self.critical,
            "min_score": self.min_score,
            "issue_count": self.issue_count,
            "severity_counts": dict(self.severity_counts),
            "reason": self.reason,
        }


def run_quality_gate(
    source: str | Path,
    *,
    table_name: str | None = None,
    schema: str | None = None,
    s3_endpoint: str | None = None,
    workspace: str | Path | None = None,
    min_score: float = 70.0,
    max_critical: int = 0,
) -> GateResult:
    """Scan one dataset and evaluate the quality gate without raising."""
    artifact = scan(
        source,
        workspace=workspace,
        min_score=min_score,
        max_critical=max_critical,
        table_name=table_name,
        schema=schema,
        s3_endpoint=s3_endpoint,
    )
    critical = int(artifact.severity_counts.get("critical", 0))
    if artifact.overall < min_score:
        reason = f"quality score {artifact.overall:.2f} < min_score {min_score:.2f}"
        passed = False
    elif critical > max_critical:
        reason = f"{critical} critical issues > max_critical {max_critical}"
        passed = False
    else:
        reason = (
            f"quality score {artifact.overall:.2f} >= {min_score:.2f} "
            f"and {critical} <= {max_critical} critical issues"
        )
        passed = True
    return GateResult(
        passed=passed,
        scan_id=artifact.scan_id,
        dataset_id=artifact.dataset_id,
        overall=artifact.overall,
        critical=critical,
        min_score=min_score,
        reason=reason,
        issue_count=artifact.issue_count,
        severity_counts=dict(artifact.severity_counts),
    )


def enforce(result: GateResult) -> GateResult:
    """Return the result when it passed; raise ``GateFailure`` otherwise."""
    if not result.passed:
        raise GateFailure(result)
    return result
