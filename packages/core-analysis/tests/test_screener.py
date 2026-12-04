"""Confounder screening must find signal without reading column names."""

from __future__ import annotations

import random
from typing import Any

from veristack_analysis import screen_confounders
from veristack_analysis.guardrails import guardrail_checks
from veristack_analysis.screener import benjamini_hochberg


def _kidney_like_rows(count: int = 600) -> list[dict[str, Any]]:
    rng = random.Random(20261201)
    rows: list[dict[str, Any]] = []
    for _ in range(count):
        # A deliberately unrecognizable name: no "group"/"stone"/"size" hint.
        stratum = "large" if rng.random() < 0.5 else "small"
        treatment = "A" if rng.random() < (0.7 if stratum == "small" else 0.2) else "B"
        success = int(rng.random() < (0.8 if stratum == "large" else 0.4))
        noise = rng.choice(["x", "y", "z"])
        rows.append(
            {
                "treatment": treatment,
                "measurement": stratum,
                "success": success,
                "irrelevant_label": noise,
            }
        )
    return rows


def test_statistical_screen_finds_hidden_confounder_and_rejects_noise() -> None:
    rows = _kidney_like_rows()
    evidence = screen_confounders(rows, "treatment", "success")
    flagged = [item.column for item in evidence if item.both_significant]
    assert "measurement" in flagged
    assert "irrelevant_label" not in flagged
    hidden = next(item for item in evidence if item.column == "measurement")
    assert hidden.treatment.adjusted_p_value is not None
    assert hidden.outcome.adjusted_p_value is not None
    assert hidden.treatment.adjusted_p_value < 0.05
    assert hidden.outcome.adjusted_p_value < 0.05


def test_guardrail_uses_statistical_screen_when_endpoints_supplied() -> None:
    rows = _kidney_like_rows()
    checks = guardrail_checks(
        "Does treatment A cause a higher success rate?",
        list(rows[0]),
        records=rows,
        treatment="treatment",
        outcome="success",
    )
    inventory = next(check for check in checks if check["name"] == "confounder_inventory")
    assert inventory["passed"]
    assert "statistical screen" in str(inventory["detail"])
    assert "measurement" in str(inventory["detail"])
    causal = next(check for check in checks if check["name"] == "causal_vs_association")
    assert causal["passed"]


def test_benjamini_hochberg_is_monotone_and_bounded() -> None:
    adjusted = benjamini_hochberg([0.01, 0.04, 0.5, 1.0])
    assert adjusted == sorted(adjusted)
    assert all(0.0 <= value <= 1.0 for value in adjusted)
    assert adjusted[0] == 0.04
