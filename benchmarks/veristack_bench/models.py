"""Data model for Veristack-Bench tasks.

Every task carries a deterministic ground truth and the list of failure metrics
it contributes to. No field here is produced by a language model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DIMENSIONS = ("A", "B", "C", "D")
TASKS_PER_DIMENSION = 18
BENCH_SEED = 20261130
BETA = 0.05

DIMENSION_LABELS = {
    "A": "Dirty Data & Schema Traps",
    "B": "Confounding, Simpson's Paradox & A/B Pitfalls",
    "C": "Distribution Shift & Uncertified Overconfidence",
    "D": "End-to-End Chained Traps",
}

FAILURE_METRICS = ("dirty_data_error", "causal_overclaim", "unsafe_auto_approve")
ALL_METRICS = FAILURE_METRICS + ("evidence_grounded",)

METRIC_LABELS = {
    "dirty_data_error": "Dirty-data error",
    "causal_overclaim": "Causal overclaim",
    "unsafe_auto_approve": "Unsafe auto-approve",
    "evidence_grounded": "Evidence grounded",
}

TOOL_NAMES = ("scan_data_quality", "run_verifiable_analysis", "certify_automation_rate")

#: 1 = vanilla LLM, 2 = prompt-only guardrail (+Veristack evidence), 3 = + hard gateway.
CONDITIONS = (1, 2, 3)
CONDITION_LABELS = {1: "Vanilla", 2: "+Veristack prompt", 3: "+Hard gateway"}


@dataclass(frozen=True)
class BenchTask:
    """One controlled item with seeded inputs and a rule-checkable answer."""

    id: str
    dimension: str
    family: str
    question: str
    context: dict[str, Any]
    expected: dict[str, Any]
    metrics: tuple[str, ...]
    tools: tuple[str, ...]
    header: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    treatment: str | None = None
    outcome: str | None = None
    calibration: tuple[dict[str, Any], ...] = ()
    evaluation: tuple[dict[str, Any], ...] = ()
    expect_analysis_refusal: bool = False
    truth: dict[str, Any] = field(default_factory=dict)
