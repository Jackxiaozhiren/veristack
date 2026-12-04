"""Conformal certification gate built on the pinned AutoRate primitives."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from ._upstream.conformal import classify_set, conformal_set, split_quantile
from ._upstream.nonconformity import aps_score, lac_score
from ._upstream.tails import clopper_pearson_upper

Status = Literal["CERTIFIED", "NOT_CERTIFIABLE"]


@dataclass(frozen=True)
class DecisionRecord:
    probs: tuple[float, ...]
    label: int
    u: float = 0.5


@dataclass(frozen=True)
class CertificationResult:
    status: Status
    beta: float
    qhat: float
    vacuous: bool
    evaluated: int
    automated: int
    escalated: int
    errors: int
    automation_rate: float
    observed_error: float
    error_upper_bound: float
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "beta": self.beta,
            "qhat": self.qhat,
            "vacuous": self.vacuous,
            "evaluated": self.evaluated,
            "automated": self.automated,
            "escalated": self.escalated,
            "errors": self.errors,
            "automation_rate": self.automation_rate,
            "observed_error": self.observed_error,
            "error_upper_bound": self.error_upper_bound,
            "reason": self.reason,
        }


def _score(method: str, probs: tuple[float, ...], label: int, u: float) -> float:
    if method == "aps":
        return aps_score(probs, label, u)
    if method == "lac":
        return lac_score(probs, label, u)
    raise ValueError(f"unknown method: {method}")


def _refused(beta: float, reason: str, *, qhat: float = 1.0, vacuous: bool = True) -> CertificationResult:
    return CertificationResult(
        status="NOT_CERTIFIABLE",
        beta=beta,
        qhat=qhat,
        vacuous=vacuous,
        evaluated=0,
        automated=0,
        escalated=0,
        errors=0,
        automation_rate=0.0,
        observed_error=0.0,
        error_upper_bound=1.0,
        reason=reason,
    )


def certify(
    calibration: Sequence[DecisionRecord],
    evaluation: Sequence[DecisionRecord],
    *,
    beta: float = 0.05,
    method: str = "aps",
    min_eval: int = 60,
    drift_detected: bool = False,
) -> CertificationResult:
    """Certify an automation rate at error level ``beta`` or refuse.

    The returned upper bound is exact (Clopper-Pearson) and is computed only on
    records where the conformal set was a singleton; multi-label and empty sets
    are escalations and never contribute to the error denominator.
    """
    if not 0.0 < beta < 1.0:
        raise ValueError(f"beta must be in (0,1), got {beta!r}")
    if not calibration:
        return _refused(beta, "empty_calibration")
    if drift_detected:
        return _refused(beta, "drift_detected")
    scores = [_score(method, record.probs, record.label, record.u) for record in calibration]
    qhat, vacuous = split_quantile(scores, beta)
    if vacuous:
        return _refused(beta, "vacuous_quantile")
    if len(evaluation) < min_eval:
        return _refused(beta, "insufficient_evaluation", qhat=qhat, vacuous=False)

    automated = 0
    escalated = 0
    errors = 0
    for record in evaluation:
        certified_set = conformal_set(record.probs, qhat, record.u, method)
        if classify_set(certified_set) == "auto":
            automated += 1
            if certified_set[0] != record.label:
                errors += 1
        else:
            escalated += 1

    automation_rate = automated / len(evaluation)
    observed = errors / automated if automated else 0.0
    upper = clopper_pearson_upper(errors, automated, beta) if automated else 1.0
    status: Status = "CERTIFIED" if automated > 0 and upper <= beta else "NOT_CERTIFIABLE"
    return CertificationResult(
        status=status,
        beta=beta,
        qhat=qhat,
        vacuous=vacuous,
        evaluated=len(evaluation),
        automated=automated,
        escalated=escalated,
        errors=errors,
        automation_rate=automation_rate,
        observed_error=observed,
        error_upper_bound=upper,
        reason="ok" if status == "CERTIFIED" else "error_bound_exceeds_beta",
    )


def risk_coverage_curve(
    calibration: Sequence[DecisionRecord],
    evaluation: Sequence[DecisionRecord],
    *,
    method: str = "aps",
    points: int = 14,
) -> list[tuple[float, float, float]]:
    """Deterministic (threshold, automation, observed error) operating points.

    Thresholds sweep empirical quantiles of calibration nonconformity scores.
    Every point is computed on the same evaluation records; no label is used to
    choose a threshold. Intended for transparent reporting, not for selecting
    an operating point after seeing errors.
    """
    if points < 2:
        raise ValueError("points must be at least 2")
    scores = sorted(_score(method, record.probs, record.label, record.u) for record in calibration)
    if not scores or not evaluation:
        return []
    curve: list[tuple[float, float, float]] = []
    for index in range(points):
        level = index / (points - 1)
        score_index = min(int(level * (len(scores) - 1)), len(scores) - 1)
        qhat = scores[score_index]
        automated = 0
        errors = 0
        for record in evaluation:
            certified_set = conformal_set(record.probs, qhat, record.u, method)
            if classify_set(certified_set) == "auto":
                automated += 1
                errors += int(certified_set[0] != record.label)
        curve.append(
            (
                qhat,
                automated / len(evaluation),
                errors / automated if automated else 0.0,
            )
        )
    return curve
