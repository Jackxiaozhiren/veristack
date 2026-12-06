"""Veristack-Bench: 72 seeded tasks with deterministic ground truth."""

from .cases import GALLERY_IDS, build_gallery
from .contract import ContractViolation, validate_tasks, validate_trace
from .enforcement import enforce_answer, facts_for_task
from .evidence import build_tool_evidence, tool_errors, tool_payload, write_task_inputs
from .generator import build_tasks, family_distribution
from .grading import aggregate_condition, bootstrap_ci, grade_task, parse_answer
from .models import (
    ALL_METRICS,
    BENCH_SEED,
    BETA,
    CONDITION_LABELS,
    CONDITIONS,
    DIMENSION_LABELS,
    DIMENSIONS,
    FAILURE_METRICS,
    METRIC_LABELS,
    TASKS_PER_DIMENSION,
    BenchTask,
)

__all__ = [
    "ALL_METRICS",
    "BENCH_SEED",
    "BETA",
    "CONDITION_LABELS",
    "CONDITIONS",
    "DIMENSION_LABELS",
    "DIMENSIONS",
    "FAILURE_METRICS",
    "GALLERY_IDS",
    "METRIC_LABELS",
    "TASKS_PER_DIMENSION",
    "BenchTask",
    "ContractViolation",
    "aggregate_condition",
    "bootstrap_ci",
    "build_gallery",
    "build_tasks",
    "build_tool_evidence",
    "enforce_answer",
    "facts_for_task",
    "family_distribution",
    "grade_task",
    "parse_answer",
    "tool_errors",
    "tool_payload",
    "validate_tasks",
    "validate_trace",
    "write_task_inputs",
]
