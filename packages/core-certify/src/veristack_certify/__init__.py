"""Stage 3 conformal certification gate.

The finite-sample quantile, nonconformity scores and exact binomial bound are
ported verbatim from autorate origin/main (5e76fcd012ae, Apache-2.0) into
``_upstream``. The gate below only composes those primitives; it never invents
a threshold or turns a refusal into permission.
"""

from .gate import CertificationResult, DecisionRecord, certify, risk_coverage_curve
from .weighted import (
    BlindAuditResult,
    BlindCertificationResult,
    BlindDecisionRecord,
    WeightDiagnostics,
    blind_audit,
    blind_certify,
    estimate_covariate_weights,
    weighted_split_quantile,
)

__all__ = [
    "BlindAuditResult",
    "BlindCertificationResult",
    "BlindDecisionRecord",
    "CertificationResult",
    "DecisionRecord",
    "WeightDiagnostics",
    "blind_audit",
    "blind_certify",
    "certify",
    "estimate_covariate_weights",
    "risk_coverage_curve",
    "weighted_split_quantile",
]
