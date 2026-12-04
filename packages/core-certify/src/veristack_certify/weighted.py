"""Covariate-shift weighted conformal prediction and leak-free blind auditing.

The density-ratio estimator follows Tibshirani, Barber, Candes & Wager (2019):
a domain classifier discriminates source-calibration features from *unlabeled*
target features, and its cross-fitted odds estimate the importance weight
``w(x) = p_target(x) / p_source(x)``. No target label enters this module's
decision path; target labels are consumed only by :func:`blind_audit`, after
the deployment decision has been fixed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ._upstream.conformal import classify_set, conformal_set, split_quantile
from ._upstream.tails import clopper_pearson_upper
from .gate import DecisionRecord, Status, _score


@dataclass(frozen=True)
class WeightDiagnostics:
    """Honesty diagnostics for the estimated density ratio."""

    auc: float
    ess: float
    ess_ratio: float
    source_n: int
    target_n: int
    weight_mean: float
    weight_min: float
    weight_max: float
    clipped_fraction: float
    folds: int


def estimate_covariate_weights(
    source_features: np.ndarray,
    target_features: np.ndarray,
    *,
    seed: int = 20261201,
    max_weight: float = 10.0,
    folds: int = 5,
) -> tuple[np.ndarray, WeightDiagnostics]:
    """Estimate ``w(x)`` with cross-fitted domain-classifier odds.

    Out-of-fold predictions are used for every row, so the reported AUC and
    weights are not in-sample overfits. Raw odds are stabilized by clipping to
    ``[1/max_weight, max_weight]``; ESS is reported on the clipped weights.
    """
    source = np.asarray(source_features, dtype=float)
    target = np.asarray(target_features, dtype=float)
    if source.ndim != 2 or target.ndim != 2 or source.shape[1] != target.shape[1]:
        raise ValueError("source and target features must be 2-D with equal width")
    if min(len(source), len(target)) < 2:
        raise ValueError("domain classification requires at least two rows per domain")
    if max_weight <= 1.0:
        raise ValueError("max_weight must be greater than 1")
    if folds < 2:
        raise ValueError("folds must be at least 2")

    features = np.vstack([source, target])
    domain = np.concatenate(
        [np.zeros(len(source), dtype=int), np.ones(len(target), dtype=int)]
    )
    n_splits = min(folds, int(np.bincount(domain).min()))
    oof = np.zeros(len(features), dtype=float)
    splitter = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=seed)
    for train_index, test_index in splitter.split(features, domain):
        model = make_pipeline(
            StandardScaler(),
            LogisticRegression(max_iter=1000, random_state=seed),
        )
        model.fit(features[train_index], domain[train_index])
        oof[test_index] = model.predict_proba(features[test_index])[:, 1]

    auc = float(roc_auc_score(domain, oof))
    probability = np.clip(oof, 1e-6, 1.0 - 1e-6)
    raw = (probability / (1.0 - probability)) * (len(source) / len(target))
    weights = np.clip(raw, 1.0 / max_weight, max_weight)
    # Only calibration rows carry labels; target rows have no weight to apply.
    # Diagnostics must describe the same calibration weights the quantile uses.
    source_weights = weights[: len(source)]
    source_raw = raw[: len(source)]
    total = float(source_weights.sum())
    ess = total * total / float(np.square(source_weights).sum())
    diagnostics = WeightDiagnostics(
        auc=auc,
        ess=ess,
        ess_ratio=ess / len(source),
        source_n=len(source),
        target_n=len(target),
        weight_mean=float(source_weights.mean()),
        weight_min=float(source_weights.min()),
        weight_max=float(source_weights.max()),
        clipped_fraction=float(
            np.mean((source_raw < 1.0 / max_weight) | (source_raw > max_weight))
        ),
        folds=n_splits,
    )
    return source_weights, diagnostics


def weighted_split_quantile(
    scores: Sequence[float],
    weights: Sequence[float],
    alpha: float,
) -> tuple[float, bool]:
    """Weighted conformal threshold with the finite-sample ``+1`` correction.

    A new score is admitted when its weighted tail mass among calibration
    scores satisfies ``sum(w_i * 1{s_i >= s_new}) / (sum(w_i) + 1) <= alpha``.
    With unit weights this is exactly :func:`split_quantile`; the invariant is
    pinned by a unit test. Returns ``(threshold, vacuous)``.
    """
    if not 0.0 < alpha < 1.0:
        raise ValueError(f"alpha must be in (0,1), got {alpha!r}")
    values = np.asarray(scores, dtype=float)
    mass = np.asarray(weights, dtype=float)
    if values.shape != mass.shape or values.size == 0:
        raise ValueError("scores and weights must be non-empty arrays of equal shape")
    if not np.all(np.isfinite(values)) or not np.all(np.isfinite(mass)) or np.any(mass <= 0):
        raise ValueError("scores must be finite and weights finite and positive")
    order = np.argsort(values, kind="stable")
    ordered_scores = values[order]
    ordered_weights = mass[order]
    total = float(ordered_weights.sum())
    allowed = alpha * (total + 1.0)
    tail = total
    for score, weight in zip(ordered_scores, ordered_weights, strict=True):
        if tail <= allowed:
            return float(score), False
        tail -= float(weight)
    return float(ordered_scores[-1]), True


@dataclass(frozen=True)
class BlindDecisionRecord:
    """Target predictions with no label attached: structurally blind input."""

    probs: tuple[float, ...]
    u: float = 0.5


@dataclass(frozen=True)
class BlindCertificationResult:
    """Decision fixed before any target label is observed."""

    status: Status
    reason: str
    beta: float
    method: str
    qhat: float
    vacuous: bool
    evaluated: int
    automated: int
    escalated: int
    candidate_automation_rate: float
    weighted: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "reason": self.reason,
            "beta": self.beta,
            "method": self.method,
            "qhat": self.qhat,
            "vacuous": self.vacuous,
            "evaluated": self.evaluated,
            "automated": self.automated,
            "escalated": self.escalated,
            "candidate_automation_rate": self.candidate_automation_rate,
            "weighted": self.weighted,
        }


def blind_certify(
    calibration: Sequence[DecisionRecord],
    target: Sequence[BlindDecisionRecord],
    *,
    beta: float = 0.05,
    method: str = "aps",
    weights: Sequence[float] | None = None,
) -> BlindCertificationResult:
    """Issue a conformal decision using source labels and target features only.

    ``CERTIFIED`` here means the calibration quantile is non-vacuous and the
    rule automates at least one target prediction. It is *not* an empirical
    error guarantee: validity requires exchangeability (or the covariate-shift
    model used for the weights). Target labels are audited separately.
    """
    if not 0.0 < beta < 1.0:
        raise ValueError(f"beta must be in (0,1), got {beta!r}")
    if method not in ("aps", "lac"):
        raise ValueError(f"unknown method: {method}")
    if not calibration:
        raise ValueError("empty calibration set")
    scores = [_score(method, record.probs, record.label, record.u) for record in calibration]
    if weights is None:
        qhat, vacuous = split_quantile(scores, beta)
    else:
        if len(weights) != len(scores):
            raise ValueError("weights must align with calibration records")
        qhat, vacuous = weighted_split_quantile(scores, weights, beta)
    if vacuous:
        return BlindCertificationResult(
            status="NOT_CERTIFIABLE",
            reason="vacuous_quantile",
            beta=beta,
            method=method,
            qhat=qhat,
            vacuous=True,
            evaluated=len(target),
            automated=0,
            escalated=0,
            candidate_automation_rate=0.0,
            weighted=weights is not None,
        )
    automated = 0
    escalated = 0
    for record in target:
        certified_set = conformal_set(record.probs, qhat, record.u, method)
        if classify_set(certified_set) == "auto":
            automated += 1
        else:
            escalated += 1
    rate = automated / len(target) if target else 0.0
    return BlindCertificationResult(
        status="CERTIFIED" if automated > 0 else "NOT_CERTIFIABLE",
        reason="ok" if automated > 0 else "no_automation",
        beta=beta,
        method=method,
        qhat=qhat,
        vacuous=False,
        evaluated=len(target),
        automated=automated,
        escalated=escalated,
        candidate_automation_rate=rate,
        weighted=weights is not None,
    )


@dataclass(frozen=True)
class BlindAuditResult:
    """Post-hoc measurement against target labels; never feeds the decision."""

    coverage: float
    automated: int
    errors: int
    empirical_test_error: float | None
    error_upper_bound: float
    empirical_error_exceeds_beta: bool
    upper_bound_exceeds_beta: bool
    coverage_below_target: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "coverage": self.coverage,
            "automated": self.automated,
            "errors": self.errors,
            "empirical_test_error": self.empirical_test_error,
            "error_upper_bound": self.error_upper_bound,
            "empirical_error_exceeds_beta": self.empirical_error_exceeds_beta,
            "upper_bound_exceeds_beta": self.upper_bound_exceeds_beta,
            "coverage_below_target": self.coverage_below_target,
        }


def blind_audit(
    target: Sequence[DecisionRecord],
    qhat: float,
    *,
    beta: float = 0.05,
    method: str = "aps",
) -> BlindAuditResult:
    """Measure coverage and error of a fixed rule on labeled target records."""
    if not 0.0 < beta < 1.0:
        raise ValueError(f"beta must be in (0,1), got {beta!r}")
    if method not in ("aps", "lac"):
        raise ValueError(f"unknown method: {method}")
    automated = 0
    errors = 0
    covered = 0
    for record in target:
        certified_set = conformal_set(record.probs, qhat, record.u, method)
        covered += int(record.label in certified_set)
        if classify_set(certified_set) == "auto":
            automated += 1
            errors += int(certified_set[0] != record.label)
    coverage = covered / len(target) if target else 0.0
    empirical = errors / automated if automated else None
    upper = clopper_pearson_upper(errors, automated, beta) if automated else 1.0
    return BlindAuditResult(
        coverage=coverage,
        automated=automated,
        errors=errors,
        empirical_test_error=empirical,
        error_upper_bound=upper,
        empirical_error_exceeds_beta=empirical is not None and empirical > beta,
        upper_bound_exceeds_beta=upper > beta,
        coverage_below_target=coverage < 1.0 - beta,
    )
