"""Data-driven confounder screening with false-discovery-rate control.

A potential confounder must be associated with both the treatment and the
outcome. Column-name heuristics cannot discover that (the kidney-stone data's
``stone_size`` is the canonical counterexample), so this module tests each
candidate against both endpoints from the data itself and applies
Benjamini-Hochberg correction across all tests before declaring a candidate.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from numbers import Real
from typing import Any

import numpy as np
from scipy.stats import chi2_contingency, kruskal, spearmanr


@dataclass(frozen=True)
class AssociationEvidence:
    test: str
    statistic: float
    p_value: float
    adjusted_p_value: float | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "test": self.test,
            "statistic": round(self.statistic, 6),
            "p_value": self.p_value,
            "adjusted_p_value": self.adjusted_p_value,
        }


@dataclass(frozen=True)
class ConfounderEvidence:
    column: str
    treatment: AssociationEvidence
    outcome: AssociationEvidence
    both_significant: bool
    priority: float

    def to_dict(self) -> dict[str, object]:
        return {
            "column": self.column,
            "treatment": self.treatment.to_dict(),
            "outcome": self.outcome.to_dict(),
            "both_significant": self.both_significant,
            "priority": self.priority,
        }


def benjamini_hochberg(p_values: Sequence[float]) -> list[float]:
    """Step-up FDR adjustment; returns q-values in the input order."""
    values = [float(value) for value in p_values]
    count = len(values)
    if count == 0:
        return []
    order = sorted(range(count), key=lambda index: values[index])
    adjusted = [0.0] * count
    previous = 1.0
    for rank in range(count, 0, -1):
        index = order[rank - 1]
        candidate = values[index] * count / rank
        previous = min(previous, candidate)
        adjusted[index] = min(1.0, previous)
    return adjusted


def _is_numeric(values: Sequence[Any]) -> bool:
    present = [value for value in values if value is not None]
    return bool(present) and all(isinstance(value, Real) and not isinstance(value, bool) for value in present)


def _association(x: Sequence[Any], y: Sequence[Any]) -> AssociationEvidence:
    """Associate two columns with a test appropriate to their measured types."""
    pairs = [(left, right) for left, right in zip(x, y, strict=True) if left is not None and right is not None]
    if len(pairs) < 5:
        return AssociationEvidence(test="insufficient_data", statistic=0.0, p_value=1.0)
    left = [pair[0] for pair in pairs]
    right = [pair[1] for pair in pairs]
    numeric_x, numeric_y = _is_numeric(left), _is_numeric(right)
    if numeric_x and numeric_y:
        result = spearmanr(np.asarray(left, dtype=float), np.asarray(right, dtype=float))
        statistic = float(result.statistic)
        p_value = float(result.pvalue)
        return AssociationEvidence(test="spearman", statistic=statistic, p_value=p_value)
    if not numeric_x and not numeric_y:
        levels_x = sorted({str(value) for value in left})
        levels_y = sorted({str(value) for value in right})
        table = np.zeros((len(levels_x), len(levels_y)), dtype=int)
        for value_x, value_y in pairs:
            table[levels_x.index(str(value_x)), levels_y.index(str(value_y))] += 1
        if table.shape[0] < 2 or table.shape[1] < 2 or (table.sum(axis=0) == 0).any():
            return AssociationEvidence(test="degenerate_table", statistic=0.0, p_value=1.0)
        chi2, p_value, _, _ = chi2_contingency(table, correction=False)
        return AssociationEvidence(
            test="chi_square", statistic=float(chi2), p_value=float(p_value)
        )
    category = left if numeric_y else right
    measure = right if numeric_y else left
    groups: dict[str, list[float]] = {}
    for label, value in zip(category, measure, strict=True):
        groups.setdefault(str(label), []).append(float(value))
    usable = [values for values in groups.values() if len(values) >= 2]
    if len(usable) < 2:
        return AssociationEvidence(test="degenerate_groups", statistic=0.0, p_value=1.0)
    result = kruskal(*usable)
    return AssociationEvidence(
        test="kruskal_wallis", statistic=float(result.statistic), p_value=float(result.pvalue)
    )


def screen_confounders(
    records: Sequence[Mapping[str, Any]],
    treatment: str,
    outcome: str,
    *,
    alpha: float = 0.05,
) -> list[ConfounderEvidence]:
    """Return every candidate with both-endpoint tests and FDR-adjusted p-values.

    Sorted by ``priority`` (the worse of the two adjusted p-values), so the
    strongest potential confounders come first. Callers choose the significance
    threshold; no column name is consulted.
    """
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0,1)")
    if not records:
        return []
    columns = list(records[0])
    if treatment not in columns or outcome not in columns:
        raise ValueError("treatment and outcome must be columns of the supplied records")
    candidates = [column for column in columns if column not in (treatment, outcome)]
    tests: dict[tuple[str, str], AssociationEvidence] = {}
    for column in candidates:
        for endpoint in (treatment, outcome):
            tests[(column, endpoint)] = _association(
                [record[column] for record in records],
                [record[endpoint] for record in records],
            )
    adjusted = benjamini_hochberg([evidence.p_value for evidence in tests.values()])
    results: list[ConfounderEvidence] = []
    index = 0
    for column in candidates:
        treatment_evidence = tests[(column, treatment)]
        outcome_evidence = tests[(column, outcome)]
        treatment_evidence = replace(treatment_evidence, adjusted_p_value=adjusted[index])
        index += 1
        outcome_evidence = replace(outcome_evidence, adjusted_p_value=adjusted[index])
        index += 1
        significance = (
            treatment_evidence.adjusted_p_value is not None
            and outcome_evidence.adjusted_p_value is not None
            and treatment_evidence.adjusted_p_value < alpha
            and outcome_evidence.adjusted_p_value < alpha
        )
        priority = max(
            treatment_evidence.adjusted_p_value or 1.0,
            outcome_evidence.adjusted_p_value or 1.0,
        )
        results.append(
            ConfounderEvidence(
                column=column,
                treatment=treatment_evidence,
                outcome=outcome_evidence,
                both_significant=significance,
                priority=priority,
            )
        )
    return sorted(results, key=lambda evidence: evidence.priority)
