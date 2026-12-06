"""End-to-end orchestration. All domain logic stays in the three core packages."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path

from veristack_analysis import AnalysisResult, analyze_dataset
from veristack_certify import DecisionRecord, certify
from veristack_data import scan_dataset, scan_source

from .contracts import (
    CertificationDecision,
    CertificationRequest,
    Decision,
    ScanArtifact,
    VerifiedDataset,
)


class QualityGateRefusal(RuntimeError):
    """Raised when stage 2 is attempted on data that did not pass stage 1."""


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan(
    path: str | Path,
    *,
    workspace: str | Path | None = None,
    min_score: float = 50.0,
    max_critical: int = 0,
    enforce_containment: bool = True,
    table_name: str | None = None,
    s3_endpoint: str | None = None,
    schema: str | None = None,
) -> ScanArtifact:
    """Run stage 1 on a local file or a remote source, with an auditable gate policy.

    A DSN or object-store URI (``postgresql://``, ``mysql://``, ``s3://``,
    ``gs://``, ``az://``) is routed through the explicit connector registry;
    credentials never reach the artifact (the dataset path is redacted).
    """
    text = str(path)
    remote = "://" in text
    summary = (
        scan_source(
            text,
            table_name=table_name,
            workspace=workspace,
            s3_endpoint=s3_endpoint,
            schema=schema,
        )
        if remote
        else scan_dataset(text, workspace=workspace, enforce_containment=enforce_containment)
    )
    critical = summary.severity_counts.get("critical", 0)
    high = summary.severity_counts.get("high", 0)
    passed = summary.overall >= min_score and critical <= max_critical
    digest = (
        sha256_file(summary.dataset_path)
        if not remote and Path(summary.dataset_path).is_file()
        else summary.dataset_fingerprint
    )
    return ScanArtifact(
        scan_id=summary.scan_id,
        dataset_id=summary.dataset_id,
        dataset_path=summary.dataset_path,
        dataset_sha256=digest or hashlib.sha256(text.encode()).hexdigest(),
        overall=summary.overall,
        dimensions=summary.dimensions,
        issue_count=summary.issue_count,
        severity_counts=summary.severity_counts,
        issue_types=summary.issue_types,
        detector_count=summary.detector_count,
        quality_gate_passed=passed,
        gate_policy={
            "min_score": min_score,
            "max_critical": max_critical,
            "high": high,
            "source": "remote" if remote else "local",
        },
    )


def verify(artifact: ScanArtifact) -> VerifiedDataset:
    """Convert a passing scan artifact into a stage-2 input, or refuse."""
    if not artifact.quality_gate_passed:
        raise QualityGateRefusal(
            f"dataset {artifact.dataset_id} failed quality gate "
            f"(score={artifact.overall:.2f}, policy={artifact.gate_policy})"
        )
    return VerifiedDataset(
        scan_id=artifact.scan_id,
        path=artifact.dataset_path,
        dataset_sha256=artifact.dataset_sha256,
        gate_policy=artifact.gate_policy,
    )


def analyze(
    verified: VerifiedDataset,
    task: str,
    *,
    run_id: str,
    treatment: str | None = None,
    outcome: str | None = None,
) -> AnalysisResult:
    """Run stage 2 only on a verified dataset."""
    return analyze_dataset(
        verified.path,
        task,
        run_id=run_id,
        quality_scan_id=verified.scan_id,
        treatment=treatment,
        outcome=outcome,
    )


def _to_record(decision: Decision) -> DecisionRecord:
    return DecisionRecord(probs=tuple(decision.probs), label=decision.label, u=decision.u)


def certify_records(
    calibration: Sequence[Decision],
    evaluation: Sequence[Decision],
    request: CertificationRequest,
) -> CertificationDecision:
    """Run stage 3: conformal gate or an explicit NOT_CERTIFIABLE refusal."""
    result = certify(
        [_to_record(item) for item in calibration],
        [_to_record(item) for item in evaluation],
        beta=request.beta,
        method=request.method,
        min_eval=request.min_eval,
        drift_detected=request.drift_detected,
    )
    return CertificationDecision(
        status=result.status,
        beta=result.beta,
        automation_rate=result.automation_rate,
        observed_error=result.observed_error,
        error_upper_bound=result.error_upper_bound,
        reason=result.reason,
        evaluated=result.evaluated,
        automated=result.automated,
        escalated=result.escalated,
        errors=result.errors,
    )
