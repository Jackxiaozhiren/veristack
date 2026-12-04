"""Binding tests for weighted conformal and the blind/audit separation."""

from __future__ import annotations

import numpy as np
from veristack_certify import (
    BlindDecisionRecord,
    DecisionRecord,
    blind_audit,
    blind_certify,
    estimate_covariate_weights,
    weighted_split_quantile,
)
from veristack_certify._upstream.conformal import split_quantile


def test_weighted_quantile_reduces_to_unweighted_split_quantile() -> None:
    rng = np.random.default_rng(7)
    scores = list(rng.random(200))
    ones = [1.0] * len(scores)
    for alpha in (0.05, 0.1, 0.2):
        assert weighted_split_quantile(scores, ones, alpha) == split_quantile(scores, alpha)


def test_domain_weights_detect_shift_and_ignore_identical_domains() -> None:
    rng = np.random.default_rng(20261201)
    source = rng.normal(0.0, 1.0, size=(600, 2))
    shifted = rng.normal(1.8, 1.0, size=(600, 2))
    weights, diagnostics = estimate_covariate_weights(source, shifted, seed=20261201)
    assert diagnostics.auc > 0.85
    assert 0.0 < diagnostics.ess_ratio < 1.0
    assert len(weights) == len(source)
    assert diagnostics.weight_min >= 0.1
    assert diagnostics.weight_max <= 10.0

    same = rng.normal(0.0, 1.0, size=(600, 2))
    _, neutral = estimate_covariate_weights(source, same, seed=20261201)
    assert 0.4 < neutral.auc < 0.6
    assert neutral.ess_ratio > 0.8


def test_blind_decision_never_reads_target_labels() -> None:
    calibration = [
        DecisionRecord(probs=(0.97, 0.03), label=0, u=0.5) for _ in range(120)
    ]
    target = [BlindDecisionRecord(probs=(0.97, 0.03), u=0.5) for _ in range(80)]
    decision = blind_certify(calibration, target, beta=0.05)
    assert decision.status == "CERTIFIED"
    assert decision.qhat < 0.6

    clean = [DecisionRecord(probs=(0.97, 0.03), label=0, u=0.5) for _ in range(80)]
    corrupted = [DecisionRecord(probs=(0.97, 0.03), label=1, u=0.5) for _ in range(80)]
    clean_audit = blind_audit(clean, decision.qhat, beta=0.05)
    corrupt_audit = blind_audit(corrupted, decision.qhat, beta=0.05)
    assert clean_audit.errors == 0
    assert corrupt_audit.errors == 80
    assert not clean_audit.empirical_error_exceeds_beta
    assert corrupt_audit.empirical_error_exceeds_beta


def test_shifted_target_breaks_blind_coverage() -> None:
    rng = np.random.default_rng(11)
    # Source is concentrated on the easy region; the target is shifted towards
    # the boundary where the model is less certain.
    calibration = []
    for _ in range(400):
        probability = float(rng.uniform(0.85, 0.99))
        calibration.append(
            DecisionRecord(probs=(1.0 - probability, probability), label=1, u=0.5)
        )
    target = []
    for _ in range(160):
        probability = float(rng.uniform(0.45, 0.99))
        # Concept shift: the target label disagrees with the source-era rule.
        label = int(probability < 0.5)
        target.append(
            DecisionRecord(probs=(1.0 - probability, probability), label=label, u=0.5)
        )
    blind = blind_certify(
        calibration,
        [BlindDecisionRecord(record.probs, record.u) for record in target],
        beta=0.05,
    )
    audit = blind_audit(target, blind.qhat, beta=0.05)
    assert blind.status == "CERTIFIED"
    assert audit.coverage_below_target
