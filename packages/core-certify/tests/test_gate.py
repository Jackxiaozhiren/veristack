"""Positive and negative binding tests for the conformal gate."""

from __future__ import annotations

import random

from veristack_certify import DecisionRecord, certify


def _records(count: int, *, peaked: bool, rng: random.Random) -> list[DecisionRecord]:
    records: list[DecisionRecord] = []
    for _ in range(count):
        base = [rng.random() + 0.2 for _ in range(3)]
        if peaked:
            label = max(range(3), key=lambda i: base[i])
            base = [8.0 if i == label else 0.1 for i in range(3)]
        total = sum(base)
        probs = [value / total for value in base]
        label = max(range(3), key=lambda i: probs[i])
        records.append(DecisionRecord(probs=tuple(probs), label=label, u=0.5))
    return records


def test_clean_population_is_certified() -> None:
    rng = random.Random(7)
    calibration = _records(300, peaked=True, rng=rng)
    evaluation = _records(200, peaked=True, rng=rng)
    result = certify(calibration, evaluation, beta=0.05)
    assert result.status == "CERTIFIED"
    assert result.automation_rate > 0.9
    assert result.error_upper_bound <= 0.05


def test_refusals_are_results_not_permissions() -> None:
    rng = random.Random(11)
    calibration = _records(300, peaked=True, rng=rng)
    evaluation = _records(200, peaked=True, rng=rng)
    assert certify(calibration, evaluation, beta=0.05, min_eval=500).reason == "insufficient_evaluation"
    assert certify(calibration, evaluation, beta=0.05, drift_detected=True).reason == "drift_detected"
    assert certify([], evaluation, beta=0.05).reason == "empty_calibration"


def test_mislabeled_population_breaks_the_error_bound() -> None:
    rng = random.Random(13)
    calibration = _records(300, peaked=True, rng=rng)
    evaluation: list[DecisionRecord] = []
    for record in _records(200, peaked=True, rng=rng):
        evaluation.append(
            DecisionRecord(
                probs=record.probs,
                label=min(range(3), key=lambda index: record.probs[index]),
                u=record.u,
            )
        )
    result = certify(calibration, evaluation, beta=0.05)
    assert result.status == "NOT_CERTIFIABLE"
    assert result.reason == "error_bound_exceeds_beta"
