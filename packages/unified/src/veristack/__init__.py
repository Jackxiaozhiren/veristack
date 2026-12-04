"""Veristack: a three-stage, deterministic-first data and decision guardrail stack."""

from .contracts import (
    CertificationRequest,
    Decision,
    PipelineReport,
    ScanArtifact,
    VerifiedDataset,
)
from .pipeline import analyze, certify_records, scan, verify

__version__ = "1.0.0"

__all__ = [
    "CertificationRequest",
    "Decision",
    "PipelineReport",
    "ScanArtifact",
    "VerifiedDataset",
    "analyze",
    "certify_records",
    "scan",
    "verify",
]
