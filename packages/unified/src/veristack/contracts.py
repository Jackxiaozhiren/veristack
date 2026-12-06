"""Pydantic contracts for the three-stage Veristack pipeline."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ScanArtifact(BaseModel):
    """Stage 1 output: deterministic quality evidence and a safe-repair boundary."""

    scan_id: str
    dataset_id: str
    dataset_path: str
    dataset_sha256: str
    overall: float = Field(ge=0.0, le=100.0)
    dimensions: dict[str, float] = Field(default_factory=dict)
    issue_count: int = 0
    severity_counts: dict[str, int] = Field(default_factory=dict)
    issue_types: dict[str, int] = Field(default_factory=dict)
    detector_count: int = 0
    quality_gate_passed: bool = False
    gate_policy: dict[str, str | float | int] = Field(default_factory=dict)


class VerifiedDataset(BaseModel):
    """Stage 2 input: a dataset that passed the stage-1 quality gate."""

    scan_id: str
    path: str
    dataset_sha256: str
    gate_policy: dict[str, str | float | int] = Field(default_factory=dict)


class Decision(BaseModel):
    """One conformal decision record: probabilities, true label and shared draw."""

    probs: list[float]
    label: int = Field(ge=0)
    u: float = Field(default=0.5, ge=0.0, lt=1.0)


class CertificationRequest(BaseModel):
    """Stage 3 input. ``beta`` is the target error-rate upper bound."""

    beta: float = Field(default=0.05, gt=0.0, lt=1.0)
    method: Literal["aps", "lac"] = "aps"
    min_eval: int = Field(default=60, ge=1)
    drift_detected: bool = False


class CertificationDecision(BaseModel):
    status: Literal["CERTIFIED", "NOT_CERTIFIABLE"]
    beta: float
    automation_rate: float
    observed_error: float
    error_upper_bound: float
    reason: str
    evaluated: int
    automated: int
    escalated: int
    errors: int = 0


class PipelineReport(BaseModel):
    """Machine-readable summary of one end-to-end run."""

    scan: ScanArtifact
    analysis_run_id: str
    critic_verdict: str
    certification: CertificationDecision
    artifacts: dict[str, str] = Field(default_factory=dict)
